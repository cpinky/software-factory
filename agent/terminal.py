"""Run a user's command in the repo checkout and stream its output live.

This is the "Terminal" feature: no model involved, just a subprocess whose
stdout/stderr are forwarded as they're produced. Each command runs in its
own process group so kill() stops it and anything it spawned.
"""

import asyncio
import codecs
import os
import signal
import time
import uuid

from .workspace import WORKSPACE_ROOT

DEFAULT_TIMEOUT_SECONDS = 600
MAX_TIMEOUT_SECONDS = 3600
# Stop forwarding (but keep draining) after this much output per command.
MAX_OUTPUT_BYTES = 2_000_000

_running: dict[str, asyncio.subprocess.Process] = {}


def is_running() -> bool:
    return any(p.returncode is None for p in _running.values())


def _signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM the process group, then SIGKILL if it hasn't exited in 3s."""
    _signal_group(proc, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=3)
    except asyncio.TimeoutError:
        _signal_group(proc, signal.SIGKILL)


async def kill(exec_id: str) -> bool:
    proc = _running.get(exec_id)
    if proc is None or proc.returncode is not None:
        return False
    await _terminate(proc)
    return True


async def run(command: str, timeout: int = DEFAULT_TIMEOUT_SECONDS):
    """Yield exec_start, then exec_output chunks, then exec_exit."""
    timeout = max(1, min(int(timeout or DEFAULT_TIMEOUT_SECONDS), MAX_TIMEOUT_SECONDS))
    exec_id = uuid.uuid4().hex[:12]
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        "bash", "-lc", command,
        cwd=str(WORKSPACE_ROOT),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,  # own process group, so kill() reaches children too
        env={**os.environ, "PYTHONUNBUFFERED": "1", "FORCE_COLOR": "1", "CLICOLOR_FORCE": "1"},
    )
    _running[exec_id] = proc
    queue: asyncio.Queue = asyncio.Queue()

    async def pump(stream: asyncio.StreamReader, name: str) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while chunk := await stream.read(8192):
            await queue.put((name, decoder.decode(chunk)))
        await queue.put((name, decoder.decode(b"", final=True)))
        await queue.put((name, None))

    pumps = [asyncio.create_task(pump(proc.stdout, "stdout")), asyncio.create_task(pump(proc.stderr, "stderr"))]
    open_streams, sent, truncated, timed_out = 2, 0, False, False
    try:
        yield {"type": "exec_start", "id": exec_id, "command": command, "timeout": timeout}
        while open_streams:
            remaining = started + timeout - time.monotonic()
            if remaining <= 0 and not timed_out:
                timed_out = True
                yield {"type": "exec_output", "id": exec_id, "stream": "system",
                       "text": f"\nTimed out after {timeout}s - stopping the command.\n"}
                asyncio.create_task(_terminate(proc))
            try:
                name, text = await asyncio.wait_for(queue.get(), timeout=max(remaining, 0.5))
            except asyncio.TimeoutError:
                continue
            if text is None:
                open_streams -= 1
                continue
            if not text:
                continue
            if sent >= MAX_OUTPUT_BYTES:
                if not truncated:
                    truncated = True
                    yield {"type": "exec_output", "id": exec_id, "stream": "system",
                           "text": f"\nOutput limit ({MAX_OUTPUT_BYTES // 1_000_000} MB) reached - further output isn't shown.\n"}
                continue
            sent += len(text)
            yield {"type": "exec_output", "id": exec_id, "stream": name, "text": text}

        code = await proc.wait()
        yield {
            "type": "exec_exit",
            "id": exec_id,
            "code": code,
            "duration": round(time.monotonic() - started, 2),
            "timed_out": timed_out,
            "killed": code < 0 and not timed_out,  # negative = ended by a signal
            "truncated": truncated,
        }
    finally:
        # Also reached if the client disconnects mid-stream: don't leave the command running.
        if proc.returncode is None:
            await _terminate(proc)
        for task in pumps:
            task.cancel()
        _running.pop(exec_id, None)
