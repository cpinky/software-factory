"""The baseline: which checks were already failing before the agent touched anything.

Running the checks once up front is what lets the factory excuse a failure the agent didn't
cause. It is also most of the wait before an agent starts: the whole test suite, every run. But
the answer depends only on the code, the commands and the sandbox they run in, so a result is
remembered under a key made from exactly those, and a later run with the same key reuses it.

    key      the checkout's tree hash (the files' contents, not the commit), the related
             repositories' commits, the setup and check commands, the check timeout, and the
             sandbox image's id. Any of them changing is a different key, so nothing is ever
             invalidated: an entry is simply not found again, and expires.
    written  after a baseline run, and after a verify run in which every check passed on a
             clean checkout. The second is what makes the next run start warm: a branch
             squash-merged while up to date gives the base branch the very tree that was verified.
    read     a remembered pass is trusted. A remembered failure is not: it excuses the agent from
             that check, so the check is run again, and only that check. One flaky failure
             can't excuse every later run.

Best effort throughout. Without an image id (an older deployment), or when the table can't be
reached, the checks just run, as they did before there was a cache.
"""

import hashlib
import json
import os
import subprocess
import time
from dataclasses import asdict
from pathlib import Path

from factory import store

from . import checks, workspace

TTL_DAYS = 7              # also bounds how long a result can outlive a change the key can't see (an unpinned dependency's new release)
_STREAM_CHARS = (8000, 2000, 0)   # output kept per stream; shortened until the entry fits in one DynamoDB item
_MAX_BYTES = 300_000


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def key(root: Path, setup: list[str], check_list: list[checks.Check], timeout: int) -> str | None:
    """The cache key for the checkout as committed, or None when a result can't safely be shared."""
    image = os.environ.get("FACTORY_IMAGE_ID", "").strip()
    tree = _git(root, "rev-parse", "HEAD^{tree}")
    if not image or not tree or not check_list:
        return None
    related_root = workspace.related_root()
    related = sorted((d.name, _git(d, "rev-parse", "HEAD")) for d in (related_root.iterdir() if related_root.is_dir() else [])
                     if (d / ".git").exists())
    parts = [tree, related, setup, [[c.name, c.command] for c in check_list], timeout, image]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:40]


def _entry(results: list[checks.CheckResult], chars: int) -> list[dict]:
    return [{**asdict(r), "stdout": r.stdout[-chars:] if chars else "", "stderr": r.stderr[-chars:] if chars else "", "reused": False}
            for r in results]


def remember(project_id: str, cache_key: str | None, results: list[checks.CheckResult], item_id: str, source: str) -> None:
    """Keep these results for later runs with the same key. `source` is "baseline" or "verify"."""
    if not cache_key or not results:
        return
    try:
        for chars in _STREAM_CHARS:
            stored = _entry(results, chars)
            if len(json.dumps(stored).encode()) <= _MAX_BYTES:
                break
        store.put_baseline(project_id, cache_key, {"results": stored, "item_id": str(item_id), "source": source}, TTL_DAYS * 86400)
    except Exception as exc:  # noqa: BLE001 - the cache is an optimisation; the run goes on without it
        print(f"[factory] baseline not remembered: {exc}")


def results(project_id: str, item_id: str, cache_key: str | None, check_list: list[checks.Check], root: Path,
            timeout: int, remember_run: bool = True) -> tuple[list[checks.CheckResult], dict | None]:
    """The baseline results for `check_list`, reusing remembered passes and running the rest.

    Returns (results in check order, where the reused ones came from or None when nothing was reused).
    `remember_run=False` keeps a run whose setup went wrong from being remembered as how this code behaves."""
    found = None
    if cache_key:
        try:
            found = store.get_baseline(project_id, cache_key)
        except Exception as exc:  # noqa: BLE001
            print(f"[factory] baseline not looked up: {exc}")
    known = {}
    for stored in (found or {}).get("results") or []:
        try:
            known[stored["name"]] = checks.CheckResult(**{**stored, "reused": True})
        except (KeyError, TypeError):   # written by a version with other fields: as good as not there
            known = {}
            break
    out, ran = [], False
    for check in check_list:
        earlier = known.get(check.name)
        if earlier and earlier.passed and earlier.command == check.command:
            out.append(earlier)
        else:
            out.append(checks.run(check.command, root, timeout, check.name))
            ran = True
    if ran and remember_run:
        remember(project_id, cache_key, out, item_id, "baseline")
    reused = [r.name for r in out if r.reused]
    origin = {"checks": reused, "item_id": found.get("item_id"), "source": found.get("source"), "at": found.get("at"),
              "age_seconds": int(time.time() - found["stored"]) if found.get("stored") else None} if reused else None
    return out, origin
