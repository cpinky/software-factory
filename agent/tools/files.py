from pathlib import Path

from strands import tool

from ..workspace import WORKSPACE_ROOT


def _resolve(path: str) -> Path:
    root = WORKSPACE_ROOT.resolve()
    resolved = (root / path).resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(f"path escapes the repo root: {path}")
    return resolved


@tool
def read_file(path: str) -> str:
    """Read a text file's contents. Path is relative to the repo root.

    Args:
        path: File path relative to the repo root, e.g. "src/main.py".
    """
    p = _resolve(path)
    if not p.exists():
        return f"error: {path} does not exist"
    if p.is_dir():
        return f"error: {path} is a directory, use list_dir instead"
    return p.read_text(errors="replace")


@tool
def write_file(path: str, content: str) -> str:
    """Create or overwrite a text file with the given content. Creates parent
    directories as needed. Path is relative to the repo root.

    Args:
        path: File path relative to the repo root, e.g. "src/main.py".
        content: Full new contents of the file.
    """
    p = _resolve(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return f"wrote {len(content)} chars to {path}"


@tool
def list_dir(path: str = ".") -> str:
    """List files and directories at a path relative to the repo root.

    Args:
        path: Directory to list, relative to the repo root. Defaults to the
            repo root itself.
    """
    p = _resolve(path)
    if not p.exists():
        return f"error: {path} does not exist"
    if not p.is_dir():
        return f"error: {path} is not a directory"
    entries = sorted(p.iterdir(), key=lambda e: (e.is_file(), e.name))
    return "\n".join(f"{'d' if e.is_dir() else 'f'}  {e.name}" for e in entries) or "(empty)"
