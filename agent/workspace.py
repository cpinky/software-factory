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
    _run(["git", "config", "--global", "user.name", os.environ.get("GIT_AUTHOR_NAME", "CloudAgent")], check=False)
    _run(
        ["git", "config", "--global", "user.email", os.environ.get("GIT_AUTHOR_EMAIL", "cloudagent@users.noreply.github.com")],
        check=False,
    )
    _run(["git", "config", "--global", "init.defaultBranch", "main"], check=False)


def ensure_repo(repo_url: str, base: str, task: str) -> Path:
    """Clone repo_url into WORKSPACE_ROOT and create a working branch.

    Safe to call more than once per session: if the workspace already has a
    checkout, it's reused as-is (this is what makes follow-up messages in the
    same session continue working on the same branch).
    """
    global base_branch
    base_branch = base
    WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
    if (WORKSPACE_ROOT / ".git").exists():
        return WORKSPACE_ROOT

    configure_git_identity()
    authed_url = _with_token(repo_url, get_github_token())
    _run(["git", "clone", "--branch", base, "--single-branch", authed_url, str(WORKSPACE_ROOT)])

    branch_name = f"cloudagent/{_slugify(task)}-{int(time.time())}"
    _run(["git", "checkout", "-b", branch_name], cwd=WORKSPACE_ROOT)
    return WORKSPACE_ROOT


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
