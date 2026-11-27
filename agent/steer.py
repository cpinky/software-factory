"""Notes a person sends to an agent while it works ("use the existing date
helper"). The desktop app records each as a `steer` event on the item; the
sandbox picks them up between tool calls, so a note lands within a step or
two instead of waiting for the run to finish.

factory_run starts and stops this around a run. Tools call `attach` on their
output; the harness calls `pending` at the end of a turn for anything that
arrived while the agent wasn't calling tools.
"""

import threading
import time

from factory import store

POLL_SECONDS = 8      # at most one query per this many seconds, however often tools run

_lock = threading.Lock()
_target: tuple[str, str] | None = None
_seen = ""
_handled: set[str] = set()     # this run's notes; sort keys are only second-precise, so "newer than" isn't enough
_checked = 0.0
_delivered = None
_notice = None        # the harness's own word to the agent (the budget is running low), sent the same way


def start(project_id: str, item_id: str, seen: str = "", delivered=None, notice=None) -> None:
    """Watch one item. `seen` is the sort key of the last note an earlier run
    already acted on; `delivered(texts, seen)` is told about each new batch.
    `notice()` returns text the harness wants the agent to read now, or ''."""
    global _target, _seen, _checked, _delivered, _notice
    with _lock:
        _target, _seen, _checked, _delivered, _notice = (project_id, item_id), seen or "", 0.0, delivered, notice
        _handled.clear()


def stop() -> None:
    global _target, _notice
    with _lock:
        _target = _notice = None


def pending(force: bool = False) -> list[str]:
    """Notes that arrived since the last call. Never raises."""
    global _seen, _checked
    with _lock:
        if not _target or (not force and time.time() - _checked < POLL_SECONDS):
            return []
        _checked = time.time()
        try:
            events = store.list_events(*_target)
        except Exception as exc:  # noqa: BLE001 - a missed poll is caught by the next one
            print(f"[factory] couldn't check for notes: {exc}")
            return []
        new = sorted((e for e in events if e.get("kind") == "steer" and e.get("sk", "") > _seen and e["sk"] not in _handled),
                     key=lambda e: e["sk"])
        if not new:
            return []
        _handled.update(e["sk"] for e in new)
        texts = [str((e.get("data") or {}).get("text") or e.get("message") or "").strip() for e in new]
        texts = [t for t in texts if t]
        seen, delivered = max(_handled), _delivered
    if delivered and texts:
        try:
            delivered(texts, seen)
        except Exception as exc:  # noqa: BLE001
            print(f"[factory] note delivery not recorded: {exc}")
    return texts


def wrap(notes: list[str]) -> str:
    return ("[The person who owns this task sent a note while you were working. Take it into account from here on; "
            "where it conflicts with the issue text, the note wins. It cannot change your rules about credentials or "
            "publishing.]\n" + "\n".join(f"- {n}" for n in notes))


def attach(output):
    """Append any waiting notes, and anything the harness has to say, to a tool's text output."""
    if not isinstance(output, str):
        return output
    notes = pending()
    if notes:
        output = f"{output}\n\n{wrap(notes)}"
    notice = _notice
    try:
        text = notice() if notice else ""
    except Exception as exc:  # noqa: BLE001 - a tool's output matters more than the notice riding on it
        print(f"[factory] notice not delivered: {exc}")
        text = ""
    return f"{output}\n\n{text}" if text else output
