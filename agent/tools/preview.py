from strands import tool

from .. import preview


def _format_status(s: dict) -> str:
    lines = [
        f"running: {s['running']}  listening: {s['ready']}",
        f"command: {s['command']}",
        f"url: {s['url']}",
    ]
    if s.get("error"):
        lines.insert(0, f"error: {s['error']}")
    if s["log"]:
        lines.append(f"--- server log (tail) ---\n{s['log'][-2500:]}")
    return "\n".join(lines)


@tool
def start_preview_server(command: str, port: int, timeout: int = 180) -> str:
    """Start the repo's web app (dev server) in the background so you can take
    screenshots of it with screenshot_preview. Waits until it listens on
    `port`. Replaces any preview server already running. Use this instead of
    running a server through `shell`, which would block until it times out.

    Install dependencies in the same command if needed, e.g.
    "npm install && npm run dev -- --port 5173". Make the server listen on
    `port` (the PORT env var is also set to it). Don't use port 8080: the
    sandbox's own server uses it.

    Args:
        command: Shell command that starts the server, run from the repo root.
        port: The port the server will listen on.
        timeout: Max seconds to wait for the port to open (installs can be slow).
    """
    try:
        return _format_status(preview.start(command, port, timeout))
    except Exception as exc:  # noqa: BLE001 - report to the model instead of failing the turn
        return f"error: {exc}"


@tool
def screenshot_preview(path: str = "/", viewport: str = "desktop", full_page: bool = False, wait_ms: int = 800) -> dict:
    """Take a screenshot of a page of the running preview server and look at
    it. Use this to check UI work visually: layout, styling, content, and
    whether the page renders at all. Also reports console errors and failed
    requests. The user sees every screenshot you take.

    Args:
        path: URL path to load, e.g. "/" or "/settings?tab=billing".
        viewport: "desktop" (1280x800), "tablet" (820x1180) or "phone" (390x844).
        full_page: Capture the whole scrollable page (cut off at 6000px) instead of one screen.
        wait_ms: Extra milliseconds to wait after load, for animations or data fetching.
    """
    try:
        image, info = preview.screenshot(path, viewport, full_page, wait_ms=wait_ms)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "content": [{"text": f"error: {exc}"}]}
    notes = [f"{info['url']} - \"{info['title']}\" - HTTP {info['status']} - {info['width']}x{info['height']} ({viewport})"]
    if info["console_errors"]:
        notes.append("console errors:\n" + "\n".join(f"  {e}" for e in info["console_errors"]))
    if info["failed_requests"]:
        notes.append("failed requests:\n" + "\n".join(f"  {r}" for r in info["failed_requests"]))
    return {
        "status": "success",
        "content": [{"image": {"format": "jpeg", "source": {"bytes": image}}}, {"text": "\n".join(notes)}],
    }


@tool
def stop_preview_server() -> str:
    """Stop the running preview server, e.g. before restarting it with a different command."""
    return "stopped" if preview.stop() else "no preview server was running"
