import os
import subprocess

import requests
from strands import tool

from ..secrets import get_github_token
from .. import workspace
from ..workspace import WORKSPACE_ROOT, current_branch, owner_repo

# Set by agent/main.py for each invocation. Only true when the user explicitly
# asked for a PR (`cloudagent pr`), so the model can't open one on its own.
pr_requested = False


@tool
def open_pull_request(title: str, body: str = "", base_branch: str = "") -> str:
    """Push the current branch to GitHub and open a pull request against
    base_branch. Only works when the user has explicitly asked for the PR;
    otherwise it refuses and you should stop at committed changes.

    Args:
        title: Pull request title.
        body: Pull request description - summarize what changed and how you
            verified it.
        base_branch: Branch to merge into. Defaults to the branch this
            session's working branch was created from.
    """
    if not pr_requested:
        return (
            "error: the user has not asked for a pull request yet. Leave your work committed "
            "and tell them to review it with `cloudagent diff <session>` and open the PR with "
            "`cloudagent pr <session>`."
        )
    base_branch = base_branch or workspace.base_branch
    token = get_github_token()
    if not token:
        return "error: no GitHub token available (set GITHUB_TOKEN_SECRET_ID or GITHUB_TOKEN)"

    repo_url = os.environ.get("REPO_URL")
    if not repo_url:
        return "error: REPO_URL is not set for this session"

    branch = current_branch()
    if branch == base_branch:
        return f"error: currently on {base_branch}, refusing to open a PR from it - create a branch first"

    push = subprocess.run(
        ["git", "push", "-u", "origin", branch],
        cwd=str(WORKSPACE_ROOT),
        capture_output=True,
        text=True,
    )
    if push.returncode != 0:
        return f"error pushing branch: {push.stderr.strip()}"

    owner, repo = owner_repo(repo_url)
    resp = requests.post(
        f"https://api.github.com/repos/{owner}/{repo}/pulls",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        json={"title": title, "body": body, "head": branch, "base": base_branch},
        timeout=30,
    )
    if resp.status_code >= 300:
        return f"error creating PR ({resp.status_code}): {resp.text[:500]}"

    return f"opened pull request: {resp.json()['html_url']}"
