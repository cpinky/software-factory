"""Repo checkout for the sandbox.

Every AgentCore Runtime session runs in its own dedicated, isolated microVM
(see docs.aws.amazon.com/bedrock-agentcore -> "Use isolated sessions for
agents"), so a single fixed workspace directory is naturally scoped to one
task - there's no risk of two tasks' checkouts colliding.
"""

import os
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

from .secrets import get_github_token

WORKSPACE_ROOT = Path(os.environ.get("WORKSPACE_ROOT", "/app/workspace"))
RELATED_DIR = "related"          # sibling repos live in <workspace's parent>/related/<name>, read-only
MAX_RELATED = 8
MAX_DIFF_CHARS = 200_000

# Set once per session by ensure_repo(); the branch the working branch forked from.
base_branch = "main"


def _run(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, check=check)


def _slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return slug[:max_len] or "task"


def _with_token(repo_url: str, token: str | None) -> str:
    if not token or not repo_url.startswith("https://"):
        return repo_url
    return repo_url.replace("https://", f"https://x-access-token:{token}@", 1)


def owner_repo(repo_url: str) -> tuple[str, str]:
    path = urlparse(repo_url).path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    owner, repo = path.split("/", 1)
    return owner, repo


def configure_git_identity() -> None:
    _run(["git", "config", "--global", "user.name", os.environ.get("GIT_AUTHOR_NAME", "AWS Startup Factory")], check=False)
    _run(
        ["git", "config", "--global", "user.email", os.environ.get("GIT_AUTHOR_EMAIL", "cloudagent@users.noreply.github.com")],
        check=False,
    )
    _run(["git", "config", "--global", "init.defaultBranch", "main"], check=False)


def ensure_repo(repo_url: str, base: str, task: str, branch: str | None = None,
                resume_branch: str | None = None, keep_credentials: bool = True) -> Path:
    """Clone repo_url into WORKSPACE_ROOT and create a working branch.

    Safe to call more than once per session: if the workspace already has a
    checkout, it's reused as-is (this is what makes follow-up messages in the
    same session continue working on the same branch).

    Factory runs pass `branch` (the name to create), `resume_branch` (an
    earlier attempt's pushed branch to continue from, for rework), and
    keep_credentials=False, which leaves the token out of the checkout's
    remote so only the harness - via push() - can publish.
    """
    global base_branch
    base_branch = base
    WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
    if (WORKSPACE_ROOT / ".git").exists():
        return WORKSPACE_ROOT

    configure_git_identity()
    authed_url = _with_token(repo_url, get_github_token())
    _run(["git", "clone", "--branch", base, "--single-branch", authed_url, str(WORKSPACE_ROOT)])

    resumed = False
    if resume_branch:
        fetched = _run(["git", "fetch", authed_url, f"+refs/heads/{resume_branch}:refs/remotes/origin/{resume_branch}"],
                       cwd=WORKSPACE_ROOT, check=False)
        if fetched.returncode == 0:
            _run(["git", "checkout", "-b", resume_branch, f"origin/{resume_branch}"], cwd=WORKSPACE_ROOT)
            resumed = True
    if not resumed:
        branch_name = branch or f"cloudagent/{_slugify(task)}-{int(time.time())}"
        _run(["git", "checkout", "-b", branch_name], cwd=WORKSPACE_ROOT)
    if not keep_credentials:
        _run(["git", "remote", "set-url", "origin", repo_url], cwd=WORKSPACE_ROOT)
    return WORKSPACE_ROOT


def related_root() -> Path:
    return WORKSPACE_ROOT.parent / RELATED_DIR


def clone_related(repos: list | None) -> list[dict]:
    """Clone a project's related repositories next to the checkout so the agent can
    read the code its change has to fit (the API a client calls, a shared schema).

    They are context only: a shallow copy of the default branch, with the files made
    read-only and no token in the remote, and nothing here is ever pushed. Returns one
    entry per repo: {name, url, note, path, ok, error}. A repo that can't be cloned is
    reported, not fatal."""
    out, token = [], get_github_token()
    root = related_root()
    for repo in (repos or [])[:MAX_RELATED]:
        url = str((repo or {}).get("url") or "").strip().rstrip("/")
        if not url:
            continue
        try:
            owner, name = owner_repo(url)
        except ValueError:
            continue
        name = re.sub(r"[^A-Za-z0-9._-]", "-", name.rsplit("/", 1)[-1])
        if any(r["name"] == name for r in out):
            name = f"{re.sub(r'[^A-Za-z0-9._-]', '-', owner)}-{name}"
        target = root / name
        entry = {"name": name, "url": url, "note": str(repo.get("note") or "").strip()[:300],
                 "path": f"../{RELATED_DIR}/{name}", "ok": True, "error": ""}
        if not (target / ".git").exists():
            root.mkdir(parents=True, exist_ok=True)
            done = _run(["git", "clone", "--depth", "1", "--quiet", _with_token(url, token), str(target)], check=False)
            if done.returncode != 0:
                message = (done.stderr or done.stdout).strip()[-300:]
                entry.update(ok=False, error=message.replace(token, "***") if token else message)
                out.append(entry)
                continue
            _run(["git", "remote", "set-url", "origin", url], cwd=target, check=False)
            _run(["chmod", "-R", "a-w", str(target)], check=False)
        out.append(entry)
    return out


def related_overview(related: list[dict], max_chars: int = 6000) -> str:
    """What the agent is told about the related repos: where they are, what each is,
    and enough of a map (top level + start of the README) to know where to look."""
    parts = []
    for repo in related:
        if not repo.get("ok"):
            continue
        target = related_root() / repo["name"]
        top = sorted((e.name + ("/" if e.is_dir() else "") for e in target.iterdir() if e.name != ".git"),
                     key=lambda n: (not n.endswith("/"), n.lower()))[:40]
        readme = next((f for f in sorted(target.iterdir()) if f.is_file() and f.name.lower().startswith("readme")), None)
        intro = " ".join(readme.read_text(errors="replace")[:1500].split())[:600] if readme else ""
        parts.append(f"### {repo['name']} (`{repo['path']}/`)\n"
                     + (f"{repo['note']}\n" if repo["note"] else "")
                     + f"Top level: {', '.join(top) or '(empty)'}\n"
                     + (f"README begins: {intro}\n" if intro else ""))
    if not parts:
        return ""
    return ("## Related repositories\n"
            "This project has other repositories, checked out read-only beside this one. Read them when your change "
            "has to match something that lives there (an API you call or serve, a shared type, a config format): use "
            "read_file and list_dir with the paths below, or the shell. You cannot change them and nothing in them is "
            "published; if the issue needs a change over there, do your side here and say what is needed there in "
            "your summary.\n\n" + "\n".join(parts))[:max_chars]


def push(repo_url: str, branch: str) -> None:
    """Push the working branch using the token directly, for checkouts whose
    remote doesn't carry it. Raises with git's message if the push is refused."""
    token = get_github_token()
    result = _run(["git", "push", _with_token(repo_url, token), f"HEAD:refs/heads/{branch}"], cwd=WORKSPACE_ROOT, check=False)
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise RuntimeError("git push failed: " + (message.replace(token, "***") if token else message))


def git(*args: str) -> str:
    """Output of a git command in the checkout ('' if it fails)."""
    return _run(["git", *args], cwd=WORKSPACE_ROOT, check=False).stdout.strip()


def current_branch() -> str:
    result = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=WORKSPACE_ROOT)
    return result.stdout.strip()


def branch_diff() -> dict:
    """Everything on the working branch vs. where it forked from base_branch:
    commits plus uncommitted edits to tracked files, and untracked files."""
    fork_point = _run(["git", "merge-base", f"origin/{base_branch}", "HEAD"], cwd=WORKSPACE_ROOT).stdout.strip()
    diff = _run(["git", "diff", fork_point], cwd=WORKSPACE_ROOT).stdout
    stat = _run(["git", "diff", "--stat", fork_point], cwd=WORKSPACE_ROOT).stdout
    commits = _run(["git", "log", "--oneline", f"{fork_point}..HEAD"], cwd=WORKSPACE_ROOT).stdout
    untracked = _run(["git", "ls-files", "--others", "--exclude-standard"], cwd=WORKSPACE_ROOT).stdout.split()
    truncated = len(diff) > MAX_DIFF_CHARS
    return {
        "branch": current_branch(),
        "base": base_branch,
        "commits": commits.splitlines(),
        "stat": stat,
        "diff": diff[:MAX_DIFF_CHARS],
        "truncated": truncated,
        "untracked": untracked,
    }
