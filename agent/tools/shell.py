import subprocess

from strands import tool

from .. import steer
from ..workspace import WORKSPACE_ROOT

MAX_OUTPUT_CHARS = 12000


@tool
def shell(command: str, timeout: int = 300) -> str:
    """Run a bash command in the sandboxed repo checkout and return its output.

    This is the primary way to inspect and change the codebase: run tests,
    linters, builds, `git diff`/`git add`/`git commit`, package managers,
    etc. The command runs with the repo root as the working directory.

    Args:
        command: A bash command line to execute (runs via `bash -lc`).
        timeout: Max seconds to let the command run before it's killed.
    """
    try:
        result = subprocess.run(
            ["bash", "-lc", command],
            cwd=str(WORKSPACE_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"error: command timed out after {timeout}s"

    output = (result.stdout or "") + (result.stderr or "")
    if len(output) > MAX_OUTPUT_CHARS:
        output = output[:MAX_OUTPUT_CHARS] + "\n...[truncated]"
    return steer.attach(f"exit_code={result.returncode}\n{output}")
