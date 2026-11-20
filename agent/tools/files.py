from pathlib import Path

from strands import tool

from .. import steer, workspace


def _resolve(path: str, reading: bool = False) -> Path:
    """A path inside the checkout. Reads may also reach the project's related
    repositories (../related/<name>/...), which are read-only context."""
    root = workspace.WORKSPACE_ROOT.resolve()
    resolved = (root / path).resolve()
    if resolved == root or root in resolved.parents:
        return resolved
    related = workspace.related_root().resolve()
    if related in resolved.parents:
        name = resolved.relative_to(related).parts[0]
        inside_git = ".git" in resolved.relative_to(related).parts
        if reading or (name in workspace.writable_related and resolved != related / name and not inside_git):
            return resolved
    elif reading and resolved == related:
        return resolved
    raise ValueError(f"path escapes the repo root: {path}" + (
        " (related repositories are read-only)" if related in resolved.parents else ""))


@tool
def read_file(path: str) -> str:
    """Read a text file's contents. Path is relative to the repo root.

    Args:
        path: File path relative to the repo root, e.g. "src/main.py". A related
            repository is read as "../related/<name>/<path>".
    """
    p = _resolve(path, reading=True)
    if not p.exists():
        return f"error: {path} does not exist"
    if p.is_dir():
        return f"error: {path} is a directory, use list_dir instead"
    return steer.attach(p.read_text(errors="replace"))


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
    return steer.attach(f"wrote {len(content)} chars to {path}")


@tool
def edit_file(path: str, old_text: str, new_text: str) -> str:
    """Change part of an existing text file: replace one exact piece of text with
    another. Prefer this to rewriting a file. Keep each edit small: enough lines of
    old_text to be unique in the file, and only the lines that change.

    Args:
        path: File path relative to the repo root, e.g. "src/main.py".
        old_text: The exact text to replace, including indentation. It must appear
            exactly once in the file.
        new_text: What to put in its place. Empty removes old_text.
    """
    p = _resolve(path)
    if not p.is_file():
        return f"error: {path} does not exist; create it with write_file"
    content = p.read_text(errors="replace")
    count = content.count(old_text) if old_text else 0
    if count == 0:
        return f"error: old_text was not found in {path}. Read the file again and copy the text exactly, including indentation."
    if count > 1:
        return f"error: old_text appears {count} times in {path}. Include more of the surrounding lines so it is unique."
    p.write_text(content.replace(old_text, new_text, 1))
    return steer.attach(f"edited {path}: replaced {len(old_text)} chars with {len(new_text)}")


@tool
def list_dir(path: str = ".") -> str:
    """List files and directories at a path relative to the repo root.

    Args:
        path: Directory to list, relative to the repo root. Defaults to the
            repo root itself. "../related" lists the project's related repositories.
    """
    p = _resolve(path, reading=True)
    if not p.exists():
        return f"error: {path} does not exist"
    if not p.is_dir():
        return f"error: {path} is not a directory"
    entries = sorted(p.iterdir(), key=lambda e: (e.is_file(), e.name))
    return "\n".join(f"{'d' if e.is_dir() else 'f'}  {e.name}" for e in entries) or "(empty)"
