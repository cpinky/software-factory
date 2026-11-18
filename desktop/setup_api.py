"""First-run setup for the desktop app: choose the AWS account, check what
the deploy needs, store the GitHub token, and deploy AWS Software Factory into that
account.

`SetupApi` is mixed into `desktop.app.Api`; the wizard in desktop/ui/setup.js
calls its `setup_*` methods. Everything is deployed into the user's own AWS
account by running deploy/deploy.sh with the chosen profile and region; the
app itself holds no cloud state beyond ~/.cloudagent/config.json.

Nothing here imports pywebview, so it can be tested without a window.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

import boto3
import botocore.session
from botocore.exceptions import BotoCoreError, ClientError

from cli import sessions
from factory import http, secrets, store
from factory.trackers.github import API as GITHUB_API
from factory.trackers.github import GitHub

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = sessions.STATE_DIR / "config.json"   # the same file desktop/app.py reads
DEPLOY_SCRIPT = PROJECT_ROOT / "deploy" / "deploy.sh"
TOKEN_SECRET_ID = os.environ.get("GITHUB_TOKEN_SECRET_ID", "cloudagent/github-token")
RUNTIME_NAME = os.environ.get("AGENT_RUNTIME_NAME", "cloudagent")
# Regions where AgentCore Runtime's V2 platform (what deploy.sh asks for) is offered.
REGIONS = ["us-west-2", "us-east-1", "us-east-2", "eu-west-1", "ap-northeast-1"]
DEFAULT_MODEL = "us.anthropic.claude-sonnet-5"
# Apps launched from Finder get a bare PATH; these are where aws and docker usually live.
EXTRA_PATH = ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".docker" / "bin"),
              "/Applications/Docker.app/Contents/Resources/bin"]
MAX_LOG_LINES = 4000

# deploy.sh announces each stage with "==> ..."; these map its lines to the wizard's steps.
STAGES = [
    ("account", "Checking the account", re.compile(r"^==> Account:")),
    ("registry", "Creating the image registry", re.compile(r"^==> (Ensuring ECR|Logging in to ECR)")),
    ("role", "Creating the sandbox's IAM role", re.compile(r"^==> (Ensuring IAM|Role ready)")),
    ("image", "Building and uploading the agent image", re.compile(r"^==> Building and pushing")),
    ("runtime", "Creating the agent runtime", re.compile(r"^==> Creating/updating AgentCore")),
    ("factory", "Deploying the factory (queue, scheduler, webhooks)", re.compile(r"^==> (Packaging|Creating deployment bucket|Deploying the factory)")),
    ("ready", "Ready", re.compile(r"^==> Factory ready")),
]


FAMILIES = ("fable", "mythos", "opus", "sonnet", "haiku")          # shown in this order, most capable first
MIN_VERSION = (4, 5)
_CLAUDE = re.compile(r"anthropic\.claude-(haiku|sonnet|opus|fable|mythos)-(\d+)(?:-(\d{1,2}))?(?=$|[-:.])")


def _geo(region: str) -> str:
    return {"us": "us", "eu": "eu", "ap": "apac"}.get(region.split("-")[0], "us")


def claude_models(foundation: list[dict], profiles: list[dict], region: str) -> list[dict]:
    """Claude models from 4.5 on that this account can call in `region`, one entry per
    model: {id, name, family, version, legacy, scope}. Newer models are only served
    through inference profiles, so `id` is the profile for the region's geography,
    else the global one, else the bare model id when it can be called on demand."""
    by_model: dict[str, dict] = {}
    for p in profiles:
        if p.get("status", "ACTIVE") != "ACTIVE":
            continue
        scope, _, base = p["inferenceProfileId"].partition(".")
        by_model.setdefault(base, {})[scope] = p["inferenceProfileId"]
    out = []
    for m in foundation:
        found = _CLAUDE.match(m["modelId"])
        if not found:
            continue
        family, major, minor = found.group(1), int(found.group(2)), int(found.group(3) or 0)
        if (major, minor) < MIN_VERSION:
            continue
        ids = by_model.get(m["modelId"], {})
        if ids.get(_geo(region)):
            model_id, scope = ids[_geo(region)], _geo(region)
        elif ids.get("global"):
            model_id, scope = ids["global"], "global"
        elif "ON_DEMAND" in (m.get("inferenceTypesSupported") or []):
            model_id, scope = m["modelId"], "region"
        else:
            continue                                  # no way to call it from this region
        version = f"{major}.{minor}" if found.group(3) else f"{major}"
        out.append({"id": model_id, "name": m.get("modelName") or f"Claude {family.title()} {version}",
                    "family": family, "version": version, "scope": scope,
                    "legacy": (m.get("modelLifecycle") or {}).get("status") == "LEGACY", "_v": (major, minor)})
    out.sort(key=lambda x: (FAMILIES.index(x["family"]), tuple(-n for n in x["_v"])))
    seen, unique = set(), []
    for x in out:
        if x["id"] not in seen:
            seen.add(x["id"]); x.pop("_v"); unique.append(x)
    return unique


def model_for_region(region: str) -> str:
    """Bedrock inference profiles are named for a geography; guess the one
    that serves `region`. The wizard verifies it with a real call."""
    prefix = {"us": "us", "eu": "eu", "ap": "apac"}.get(region.split("-")[0], "us")
    return f"{prefix}.{DEFAULT_MODEL.split('.', 1)[1]}"


def tool_path() -> str:
    parts = os.environ.get("PATH", "").split(os.pathsep)
    return os.pathsep.join(parts + [p for p in EXTRA_PATH if p not in parts])


def _aws_message(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        return f"{error.get('Code', 'AWS error')}: {error.get('Message', '')}".strip(": ")
    return str(exc) or type(exc).__name__


def apply_aws(profile: str, region: str) -> None:
    """Make every boto3 client in this process (and the deploy script) use
    `profile` and `region`, and drop anything cached from another account."""
    if profile:
        os.environ["AWS_PROFILE"] = profile
    else:
        os.environ.pop("AWS_PROFILE", None)
    os.environ["AWS_REGION"] = os.environ["AWS_DEFAULT_REGION"] = region
    boto3.setup_default_session()
    from factory import config as factory_config
    from desktop.factory_api import FactoryApi
    factory_config.REGION = region
    FactoryApi._factory_stack = None
    FactoryApi._factory_backlogs.clear()
    store.reset()
    secrets.get.cache_clear()


class SetupApi:
    _setup_run: dict | None = None
    _setup_lock = threading.Lock()

    # ---- where things stand ------------------------------------------------

    def setup_state(self) -> dict:
        """What the wizard opens with: saved choices and the AWS profiles on this machine."""
        config = self._config()
        try:
            profiles = sorted(botocore.session.Session().available_profiles)
        except BotoCoreError:
            profiles = []
        region = config.get("region") or "us-west-2"
        return {
            "profiles": profiles, "profile": config.get("profile", os.environ.get("AWS_PROFILE", "")),
            "has_env_credentials": bool(os.environ.get("AWS_ACCESS_KEY_ID")),
            "regions": REGIONS, "region": region, "arn": config.get("arn", ""),
            "model_id": config.get("model_id") or model_for_region(region),
            "alarm_email": config.get("alarm_email", ""), "deploy": self.setup_deploy_status(),
        }

    def setup_use_account(self, profile: str, region: str) -> dict:
        """Switch the app to an AWS profile and region, confirm the credentials
        work, and report what's already deployed there."""
        profile, region = (profile or "").strip(), (region or "").strip()
        if not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", region):
            raise ValueError("Choose a region.")
        previous = self._config()
        apply_aws(profile, region)
        try:
            identity = boto3.client("sts", region_name=region).get_caller_identity()
        except (ClientError, BotoCoreError) as exc:
            apply_aws(previous.get("profile", ""), previous.get("region") or "us-west-2")
            message = _aws_message(exc)
            if "SSO" in message or "sso" in message or "Token has expired" in message:
                hint = f" Sign in first: run `aws sso login{' --profile ' + profile if profile else ''}` in a terminal."
            elif "locate credentials" in message or "NoCredentials" in type(exc).__name__:
                hint = " Run `aws configure` in a terminal to add credentials, then try again."
            else:
                hint = ""
            raise RuntimeError(f"Those credentials didn't work: {message}.{hint}") from None

        existing = self._setup_existing(region)
        self._save_config(profile=profile, region=region)
        # A different account means the saved runtime isn't this one's.
        account_in_arn = (previous.get("arn") or "").split(":")[4:5]
        if previous.get("arn") and (account_in_arn != [identity["Account"]] or f":{region}:" not in previous["arn"]):
            self._save_config(arn="")
        # Start from the model the deployment here already uses, so running setup again keeps it.
        same_place = previous.get("region") == region and previous.get("profile", profile) == profile
        model_id = existing.get("model_id") or (same_place and previous.get("model_id")) or model_for_region(region)
        return {"account": identity["Account"], "arn": identity["Arn"], "profile": profile, "region": region,
                "existing": existing, "model_id": model_id}

    def _setup_existing(self, region: str) -> dict:
        """An AWS Software Factory deployment already in this account and region, if any."""
        found = {"runtime_arn": None, "runtime_status": None, "stack_status": None, "model_id": None}
        try:
            client = boto3.client("bedrock-agentcore-control", region_name=region)
            for page in client.get_paginator("list_agent_runtimes").paginate():
                for runtime in page.get("agentRuntimes", []):
                    if runtime.get("agentRuntimeName") == RUNTIME_NAME:
                        found.update(runtime_arn=runtime.get("agentRuntimeArn"), runtime_status=runtime.get("status"))
                        detail = client.get_agent_runtime(agentRuntimeId=runtime["agentRuntimeId"])
                        found["model_id"] = (detail.get("environmentVariables") or {}).get("BEDROCK_MODEL_ID") or None
        except (ClientError, BotoCoreError, KeyError):
            pass
        try:
            _, stack_name = self._factory_config()
            stack = boto3.client("cloudformation", region_name=region).describe_stacks(StackName=stack_name)["Stacks"][0]
            found["stack_status"] = stack.get("StackStatus")
        except (ClientError, BotoCoreError):
            pass
        return found

    def setup_adopt(self, runtime_arn: str) -> None:
        """Use a deployment that already exists in the account instead of deploying."""
        if not runtime_arn.startswith("arn:aws:bedrock-agentcore:"):
            raise ValueError("That isn't an AgentCore runtime ARN.")
        region = runtime_arn.split(":")[3]
        deployed = self._setup_existing(region).get("model_id")     # it keeps the model it was deployed with
        self._save_config(arn=runtime_arn, **({"model_id": deployed} if deployed else {}))

    def _save_config(self, **fields) -> None:
        try:
            config = json.loads(CONFIG_FILE.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            config = {}
        config.update(fields)
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(config, indent=2))
        tmp.replace(CONFIG_FILE)

    # ---- model ---------------------------------------------------------------

    def setup_models(self) -> dict:
        """The Claude models (4.5 and later) the agents can use in the configured region,
        for the wizard's picker. Listed live from Bedrock; empty with an error if it can't be read."""
        config = self._config()
        region = config.get("region") or "us-west-2"
        current = config.get("model_id") or model_for_region(region)
        try:
            bedrock = boto3.client("bedrock", region_name=region)
            foundation = bedrock.list_foundation_models(byProvider="Anthropic")["modelSummaries"]
            profiles, token = [], None
            while True:
                page = bedrock.list_inference_profiles(typeEquals="SYSTEM_DEFINED", maxResults=1000,
                                                       **({"nextToken": token} if token else {}))
                profiles += page.get("inferenceProfileSummaries", [])
                token = page.get("nextToken")
                if not token:
                    break
        except (ClientError, BotoCoreError) as exc:
            return {"region": region, "current": current, "models": [], "error": _aws_message(exc)[:200]}
        return {"region": region, "current": current, "models": claude_models(foundation, profiles, region), "error": ""}

    # ---- requirements ------------------------------------------------------

    def setup_check_requirements(self, model_id: str = "") -> list[dict]:
        """What the deploy needs on this machine and in the account. Each
        check is {key, label, ok, detail, fix, blocking}."""
        path = tool_path()
        region = self._config().get("region") or "us-west-2"
        checks = []

        def run(*command, timeout=15):
            try:
                done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env={**os.environ, "PATH": path})
                return done.returncode, (done.stdout or done.stderr).strip()
            except (OSError, subprocess.TimeoutExpired) as exc:
                return 1, str(exc)

        aws = shutil.which("aws", path=path)
        code, out = run(aws, "--version") if aws else (1, "")
        checks.append({"key": "awscli", "label": "AWS CLI", "ok": bool(aws) and code == 0, "blocking": True,
                       "detail": out.split()[0] if aws and code == 0 else "not installed",
                       "fix": "Install it: brew install awscli (or see aws.amazon.com/cli)."})

        docker = shutil.which("docker", path=path)
        code, out = run(docker, "info", "--format", "{{.ServerVersion}}") if docker else (1, "")
        checks.append({"key": "docker", "label": "Docker is running", "ok": bool(docker) and code == 0, "blocking": True,
                       "detail": f"Docker {out}" if docker and code == 0 else "installed but not running" if docker else "not installed",
                       "fix": "Open Docker Desktop and wait for it to start." if docker
                              else "Install Docker Desktop (docker.com/products/docker-desktop), then open it."})
        if docker and code == 0:
            code, out = run(docker, "buildx", "version")
            checks.append({"key": "buildx", "label": "Docker can build ARM64 images", "ok": code == 0, "blocking": True,
                           "detail": out.split("\n")[0][:60] if code == 0 else "buildx is missing",
                           "fix": "Update Docker Desktop; buildx ships with current versions."})

        model_id = (model_id or "").strip() or model_for_region(region)
        try:
            boto3.client("bedrock-runtime", region_name=region).converse(
                modelId=model_id, messages=[{"role": "user", "content": [{"text": "hi"}]}], inferenceConfig={"maxTokens": 1})
            checks.append({"key": "bedrock", "label": "Bedrock model access", "ok": True, "blocking": False,
                           "detail": model_id, "fix": ""})
        except (ClientError, BotoCoreError) as exc:
            checks.append({"key": "bedrock", "label": "Bedrock model access", "ok": False, "blocking": False,
                           "detail": _aws_message(exc)[:200],
                           "fix": f"In the AWS console, open Bedrock in {region} and enable access to the model "
                                  f"({model_id}), or choose a different model below. Agents can't run without it, "
                                  "but you can deploy first."})
        return checks

    # ---- GitHub token ------------------------------------------------------

    @staticmethod
    def _github_account(token: str) -> dict:
        user, headers = GitHub("", token).call("GET", f"{GITHUB_API}/user", absolute=True)
        scopes = headers.get("X-OAuth-Scopes") or headers.get("x-oauth-scopes")
        return {"login": user["login"], "kind": "classic" if scopes is not None else "fine-grained",
                "scopes": [s.strip() for s in (scopes or "").split(",") if s.strip()]}

    def setup_token_status(self) -> dict:
        """Whether a GitHub token is stored in this account, and whose it is.
        The token itself never leaves this process."""
        region = self._config().get("region") or "us-west-2"
        try:
            raw = boto3.client("secretsmanager", region_name=region).get_secret_value(SecretId=TOKEN_SECRET_ID)["SecretString"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                return {"stored": False}
            return {"stored": False, "error": _aws_message(exc)}
        except BotoCoreError as exc:
            return {"stored": False, "error": str(exc)}
        # The secret is a bare token, or JSON with a "token" field (factory/secrets.py reads both).
        token = json.loads(raw).get("token", "") if raw.strip().startswith("{") else raw.strip()
        try:
            return {"stored": True, "valid": True, **self._github_account(token)}
        except http.HttpError as exc:
            return {"stored": True, "valid": False, "error": "GitHub rejected the stored token (expired or revoked)." if exc.status == 401 else str(exc)[:200]}
        except Exception as exc:  # noqa: BLE001 - offline, DNS
            return {"stored": True, "valid": False, "error": f"Couldn't reach GitHub: {exc}"[:200]}

    def setup_save_token(self, token: str) -> dict:
        """Check a GitHub token with GitHub, then store it in Secrets Manager
        where the agents and the factory read it."""
        token = (token or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{20,255}", token):
            raise ValueError("That doesn't look like a GitHub token (it starts with ghp_ or github_pat_).")
        try:
            account = self._github_account(token)
        except http.HttpError as exc:
            if exc.status == 401:
                raise ValueError("GitHub rejected that token. Check that you copied all of it and that it hasn't expired.") from None
            raise RuntimeError(f"GitHub didn't accept the token: {exc}") from None
        if account["kind"] == "classic" and "repo" not in account["scopes"]:
            raise ValueError("That token is missing the 'repo' scope, which agents need to push branches and open "
                             "pull requests. Create one with 'repo' ticked.")
        region = self._config().get("region") or "us-west-2"
        client = boto3.client("secretsmanager", region_name=region)
        try:
            client.put_secret_value(SecretId=TOKEN_SECRET_ID, SecretString=token)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise RuntimeError(f"Couldn't store the token: {_aws_message(exc)}") from None
            try:
                client.create_secret(Name=TOKEN_SECRET_ID, SecretString=token,
                                     Description="GitHub token AWS Software Factory uses to clone, push and open pull requests")
            except ClientError as inner:
                raise RuntimeError(f"Couldn't store the token: {_aws_message(inner)}") from None
        secrets.get.cache_clear()
        return {"stored": True, "valid": True, **account}

    # ---- deploy ------------------------------------------------------------

    def setup_deploy(self, options: dict | None = None) -> dict:
        """Run deploy/deploy.sh against the chosen account in the background.
        Poll setup_deploy_status() for progress."""
        options = options or {}
        config = self._config()
        with self._setup_lock:
            run = SetupApi._setup_run
            if run and run["running"]:
                raise RuntimeError("A deploy is already running.")
            script = Path(os.environ.get("CLOUDAGENT_DEPLOY_SCRIPT") or DEPLOY_SCRIPT)
            if not script.exists():
                raise RuntimeError(f"The deploy script is missing ({script}).")
            email = str(options.get("alarm_email") or "").strip()
            if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                raise ValueError("That doesn't look like an email address.")
            model_id = str(options.get("model_id") or "").strip() or model_for_region(config.get("region") or "us-west-2")
            self._save_config(alarm_email=email, model_id=model_id)
            env = {**os.environ, "PATH": tool_path(), "AWS_REGION": config["region"], "AWS_DEFAULT_REGION": config["region"],
                   "CLOUDAGENT_SKIP_DOTENV": "1", "BEDROCK_MODEL_ID": model_id, "FACTORY_ALARM_EMAIL": email,
                   "GITHUB_TOKEN_SECRET_ID": TOKEN_SECRET_ID, "AWS_PAGER": "", "BUILDKIT_PROGRESS": "plain"}
            if config.get("profile"):
                env["AWS_PROFILE"] = config["profile"]
            else:
                env.pop("AWS_PROFILE", None)
            proc = subprocess.Popen(["bash", str(script)], cwd=str(script.parent.parent), env=env, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, errors="replace")
            run = {"proc": proc, "running": True, "ok": None, "error": None, "lines": [], "stage": "account",
                   "started": time.time(), "finished": None, "runtime_arn": None, "cancelled": False, "dropped": 0}
            SetupApi._setup_run = run
        threading.Thread(target=self._setup_follow, args=(run,), daemon=True).start()
        return self.setup_deploy_status()

    def _setup_follow(self, run: dict) -> None:
        proc = run["proc"]
        for line in proc.stdout:
            line = line.rstrip("\n")
            run["lines"].append(line)
            if len(run["lines"]) > MAX_LOG_LINES:
                run["dropped"] += len(run["lines"]) - MAX_LOG_LINES
                del run["lines"][:-MAX_LOG_LINES]
            for key, _, pattern in STAGES:
                if pattern.search(line):
                    run["stage"] = key
            match = re.match(r"^agentRuntimeArn: (arn:aws:bedrock-agentcore:\S+)", line)
            if match:
                run["runtime_arn"] = match.group(1)
        code = proc.wait()
        run["finished"] = time.time()
        if code == 0 and run["runtime_arn"]:
            self._save_config(arn=run["runtime_arn"])
            from desktop.factory_api import FactoryApi
            FactoryApi._factory_stack = None
            run["ok"] = True
        else:
            run["ok"] = False
            if run["cancelled"]:
                run["error"] = "Deploy cancelled. Anything already created stays in the account; deploying again picks up where it left off."
            else:
                tail = [text for text in run["lines"][-40:] if text.strip()]
                problem = next((text for text in reversed(tail) if re.search(r"error|denied|not authorized|failed|invalid", text, re.I)), tail[-1] if tail else "")
                label = self._stage_label(run["stage"])
                run["error"] = f"The deploy stopped while {label[:1].lower() + label[1:]}: {problem.strip()[:400]}"
        run["running"] = False

    @staticmethod
    def _stage_label(key: str) -> str:
        return next((label for k, label, _ in STAGES if k == key), key)

    def setup_deploy_status(self, since: int = 0) -> dict:
        """Progress of the current (or last) deploy; `since` is how many log
        lines the caller already has."""
        run = SetupApi._setup_run
        stages = [{"key": key, "label": label} for key, label, _ in STAGES if key != "ready"]
        if not run:
            return {"started": False, "running": False, "stages": stages}
        return {
            "started": True, "running": run["running"], "ok": run["ok"], "error": run["error"], "stage": run["stage"],
            "stages": stages, "elapsed": round((run["finished"] or time.time()) - run["started"]),
            "lines": run["lines"][max(0, since - run["dropped"]):], "total_lines": run["dropped"] + len(run["lines"]),
            "runtime_arn": run["runtime_arn"],
        }

    def setup_cancel_deploy(self) -> None:
        run = SetupApi._setup_run
        if run and run["running"]:
            run["cancelled"] = True
            try:
                os.killpg(os.getpgid(run["proc"].pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
