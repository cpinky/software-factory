"""The setup wizard's backend: account selection, token storage, and the deploy runner."""

import json
import os
import time

import boto3
import pytest
from moto import mock_aws

from desktop import setup_api
from desktop.setup_api import SetupApi
from factory import http


class Api(SetupApi):
    """SetupApi with the two things it borrows from the window's Api."""

    def _config(self):
        try:
            config = json.loads(setup_api.CONFIG_FILE.read_text())
        except FileNotFoundError:
            config = {}
        config.setdefault("region", "us-west-2")
        config.setdefault("arn", "")
        return config

    def _factory_config(self):
        return "us-west-2", "cloudagent-factory"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_api, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(SetupApi, "_setup_run", None)
    # moto has no AgentCore, and its CloudFormation needs extra packages; nothing is deployed in these tests.
    monkeypatch.setattr(SetupApi, "_setup_existing", lambda self, region: {"runtime_arn": None, "runtime_status": None, "stack_status": None})
    saved = {k: os.environ.get(k) for k in ("AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION")}
    with mock_aws():
        yield Api()
    for key, value in saved.items():
        os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
    boto3.setup_default_session()


def test_model_follows_the_region():
    assert setup_api.model_for_region("us-east-2").startswith("us.")
    assert setup_api.model_for_region("eu-west-1").startswith("eu.")
    assert setup_api.model_for_region("ap-northeast-1").startswith("apac.")


def test_choosing_an_account_saves_it_and_forgets_another_accounts_runtime(api):
    api._save_config(arn="arn:aws:bedrock-agentcore:us-west-2:999999999999:runtime/cloudagent-x")
    with pytest.raises(ValueError):
        api.setup_use_account("", "nowhere")
    result = api.setup_use_account("", "us-east-2")
    assert result["account"] == "123456789012" and result["existing"]["stack_status"] is None
    config = api._config()
    assert (config["region"], config["profile"], config["arn"]) == ("us-east-2", "", "")
    assert os.environ["AWS_REGION"] == "us-east-2" and api.setup_state()["model_id"].startswith("us.")

    api.setup_adopt("arn:aws:bedrock-agentcore:us-east-2:123456789012:runtime/cloudagent-y")
    api.setup_use_account("", "us-east-2")                         # same account and region: kept
    assert api._config()["arn"].endswith("cloudagent-y")
    with pytest.raises(ValueError):
        api.setup_adopt("arn:aws:s3:::bucket")


def test_token_is_checked_with_github_then_stored(api, monkeypatch):
    api.setup_use_account("", "us-west-2")
    assert api.setup_token_status() == {"stored": False}

    accounts = {"ghp_" + "a" * 36: {"login": "octo", "kind": "classic", "scopes": ["repo"]},
                "ghp_" + "b" * 36: {"login": "octo", "kind": "classic", "scopes": ["gist"]}}

    def account(token):
        if token not in accounts:
            raise http.HttpError(401, "Bad credentials", "https://api.github.com/user")
        return accounts[token]
    monkeypatch.setattr(SetupApi, "_github_account", staticmethod(account))

    with pytest.raises(ValueError, match="doesn't look like"):
        api.setup_save_token("not a token")
    with pytest.raises(ValueError, match="rejected"):
        api.setup_save_token("ghp_" + "z" * 36)
    with pytest.raises(ValueError, match="'repo' scope"):
        api.setup_save_token("ghp_" + "b" * 36)
    saved = api.setup_save_token("  ghp_" + "a" * 36 + "\n")
    assert saved["login"] == "octo" and "token" not in saved
    client = boto3.client("secretsmanager", region_name="us-west-2")
    assert client.get_secret_value(SecretId="cloudagent/github-token")["SecretString"] == "ghp_" + "a" * 36
    assert api.setup_token_status()["login"] == "octo"

    accounts["github_pat_" + "c" * 40] = {"login": "octo", "kind": "fine-grained", "scopes": []}
    api.setup_save_token("github_pat_" + "c" * 40)                 # replaces the existing secret
    assert client.get_secret_value(SecretId="cloudagent/github-token")["SecretString"].startswith("github_pat_")


def _wait(api):
    for _ in range(100):
        status = api.setup_deploy_status()
        if not status["running"]:
            return status
        time.sleep(0.05)
    raise AssertionError("the deploy never finished")


def test_deploy_follows_the_script_and_saves_the_runtime(api, tmp_path, monkeypatch):
    api.setup_use_account("", "us-east-2")
    script = tmp_path / "deploy" / "deploy.sh"
    script.parent.mkdir()
    script.write_text('echo "==> Account: 1   Region: $AWS_REGION"\necho "==> Building and pushing ARM64 image"\n'
                      'echo "model=$BEDROCK_MODEL_ID dotenv=$CLOUDAGENT_SKIP_DOTENV email=$FACTORY_ALARM_EMAIL"\n'
                      'echo "==> Creating/updating AgentCore Runtime"\n'
                      'echo "agentRuntimeArn: arn:aws:bedrock-agentcore:us-east-2:123456789012:runtime/cloudagent-new"\n'
                      'echo "==> Factory ready"\n')
    monkeypatch.setenv("CLOUDAGENT_DEPLOY_SCRIPT", str(script))
    with pytest.raises(ValueError):
        api.setup_deploy({"alarm_email": "nope"})
    api.setup_deploy({"alarm_email": "ops@example.com"})
    status = _wait(api)
    assert status["ok"] and status["stage"] == "ready" and status["runtime_arn"].endswith("cloudagent-new")
    assert "==> Account: 1   Region: us-east-2" in status["lines"]
    assert "model=us.anthropic.claude-sonnet-5 dotenv=1 email=ops@example.com" in status["lines"]
    assert api._config()["arn"].endswith("cloudagent-new")
    assert api.setup_deploy_status(since=status["total_lines"])["lines"] == []


def test_a_failed_deploy_says_where_and_why(api, tmp_path, monkeypatch):
    api.setup_use_account("", "us-west-2")
    script = tmp_path / "deploy" / "deploy.sh"
    script.parent.mkdir()
    script.write_text('echo "==> Ensuring IAM execution role"\necho "An error occurred (AccessDenied) when calling CreateRole" >&2\nexit 254\n')
    monkeypatch.setenv("CLOUDAGENT_DEPLOY_SCRIPT", str(script))
    api.setup_deploy({})
    status = _wait(api)
    assert status["ok"] is False and "IAM role" in status["error"] and "AccessDenied" in status["error"]
    assert api._config()["arn"] == ""
