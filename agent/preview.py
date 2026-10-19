"""Web app previews: run the repo's dev server in the background and take
screenshots of it with headless Chromium.

Used two ways:
  - by the agent, through the tools in tools/preview.py, so it can look at
    the UI it's building and fix what looks wrong;
  - by the client, through the "preview_*" actions in main.py, so the user
    can see the running app in the desktop app's Preview tab.

At most one server runs per session (each session is its own microVM). It
keeps running between invocations until it's stopped, replaced, or the
session ends. Nothing here is reachable from outside the sandbox: the
server listens on localhost and only screenshots leave the VM.
"""

import json
import os
import signal
import socket
import subprocess
import time
from pathlib import Path

from .workspace import WORKSPACE_ROOT

LOG_PATH = Path("/tmp/cloudagent-preview.log")
MAX_LOG_TAIL = 4000
MAX_PAGE_HEIGHT = 6000  # full-page screenshots are cut off here
VIEWPORTS = {"desktop": (1280, 800), "tablet": (820, 1180), "phone": (390, 844)}

_proc: subprocess.Popen | None = None
_command: str | None = None
_port: int | None = None
_started: float | None = None
last_shot: dict | None = None  # metadata of the most recent screenshot, for the client event


def _port_open(port: int) -> bool:
    # Dev servers on newer Node often bind "localhost" to ::1 only, so check both.
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                if s.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            pass
    return False


def log_tail(chars: int = MAX_LOG_TAIL) -> str:
    try:
        data = LOG_PATH.read_bytes()
    except FileNotFoundError:
        return ""
    return data[-chars:].decode("utf-8", errors="replace")


def running() -> bool:
    return _proc is not None and _proc.poll() is None


def status() -> dict:
    alive = running()
    return {
        "running": alive,
        "ready": alive and _port is not None and _port_open(_port),
        "command": _command,
        "port": _port,
        "url": f"http://localhost:{_port}" if _port else None,
        "started": _started,
        "exit_code": None if _proc is None or alive else _proc.returncode,
        "log": log_tail(),
        "suggestion": suggest(),
    }


def suggest() -> dict:
    """Best guess at how to run this repo's web app, for the Preview tab's form."""
    root = WORKSPACE_ROOT
    pkg = root / "package.json"
    if pkg.exists():
        try:
            scripts = json.loads(pkg.read_text()).get("scripts", {})
        except (json.JSONDecodeError, OSError):
            scripts = {}
        script = next((s for s in ("dev", "start", "serve", "preview") if s in scripts), None)
        if script:
            body = scripts[script]
            port = 5173 if "vite" in body else 4321 if "astro" in body else 3000
            if (root / "pnpm-lock.yaml").exists():
                pm = "pnpm"
            elif (root / "yarn.lock").exists():
                pm = "yarn"
            else:
                pm = "npm"
            install = "" if (root / "node_modules").exists() else f"{pm} install && "
            run = f"{pm} run {script}" if pm != "yarn" else f"yarn {script}"
            return {"command": install + run, "port": port}
    if (root / "manage.py").exists():
        return {"command": "python manage.py runserver 8000", "port": 8000}
    for app in ("app.py", "main.py"):
        if (root / app).exists() and "flask" in (root / app).read_text(errors="ignore").lower():
            return {"command": f"flask --app {app[:-3]} run --port 5000", "port": 5000}
    return {"command": "python -m http.server 8000", "port": 8000}


def stop() -> bool:
    global _proc
    if not running():
        _proc = None
        return False
    try:
        os.killpg(_proc.pid, signal.SIGTERM)
        _proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(_proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    _proc = None
    return True


def start(command: str, port: int, timeout: int = 180) -> dict:
    """Start `command` in the background and wait for it to listen on `port`.
    Replaces any server already running."""
    global _proc, _command, _port, _started
    stop()
    port = int(port)
    if _port_open(port):
        raise RuntimeError(f"something is already listening on port {port}; pick another port or stop it first")
    log = LOG_PATH.open("wb")
    _proc = subprocess.Popen(
        ["bash", "-lc", command],
        cwd=str(WORKSPACE_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,  # own process group, so stop() reaches its children
        env={**os.environ, "PORT": str(port), "BROWSER": "none", "FORCE_COLOR": "0", "NO_COLOR": "1"},
    )
    log.close()
    _command, _port, _started = command, port, time.time()

    deadline = time.monotonic() + max(5, min(int(timeout), 900))
    while time.monotonic() < deadline:
        if _proc.poll() is not None:
            return {**status(), "error": f"the server exited with code {_proc.returncode} before it opened port {port}"}
        if _port_open(port):
            time.sleep(0.5)  # give it a moment to finish booting after the port opens
            return status()
        time.sleep(0.5)
    return {**status(), "error": f"the server didn't open port {port} within {timeout}s (it's still running; check the log)"}


def warm_up() -> None:
    """Launch and close Chromium once. The first launch in a fresh sandbox takes
    a minute or more (cold disk and font caches); later ones take ~2s."""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch(args=["--disable-dev-shm-usage"]).close()
    except Exception:  # noqa: BLE001 - best effort; screenshot() reports real failures
        pass


def screenshot(path: str = "/", viewport: str = "desktop", full_page: bool = False,
               width: int | None = None, height: int | None = None, wait_ms: int = 800) -> tuple[bytes, dict]:
    """Load the page in headless Chromium and return (jpeg bytes, info)."""
    global last_shot
    if not running() or _port is None:
        raise RuntimeError("no preview server is running - start one first")
    if not _port_open(_port):
        raise RuntimeError(f"the preview server isn't listening on port {_port} (yet?)\n\n{log_tail(1500)}")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    w, h = VIEWPORTS.get(viewport, VIEWPORTS["desktop"])
    w, h = int(width or w), int(height or h)
    path = path if path.startswith("/") else "/" + path
    url = f"http://localhost:{_port}{path}"
    console_errors, failed = [], []

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-dev-shm-usage"])
        try:
            page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1,
                                    is_mobile=viewport == "phone", has_touch=viewport in ("phone", "tablet"))
            page.on("console", lambda m: m.type == "error" and console_errors.append(m.text[:300]))
            page.on("pageerror", lambda e: console_errors.append(str(e)[:300]))
            page.on("requestfailed", lambda r: failed.append(f"{r.method} {r.url} ({r.failure})"[:300]))
            response = None
            try:
                response = page.goto(url, wait_until="networkidle", timeout=30_000)
            except PlaywrightError:
                # Dev servers with hot-reload sockets never go idle; settle for "loaded".
                response = page.goto(url, wait_until="load", timeout=30_000)
            page.wait_for_timeout(max(0, min(int(wait_ms), 10_000)))
            clip = None
            if full_page:
                total = page.evaluate("document.documentElement.scrollHeight")
                clip = {"x": 0, "y": 0, "width": w, "height": min(total, MAX_PAGE_HEIGHT)}
            image = page.screenshot(type="jpeg", quality=82, full_page=full_page, clip=clip)
            info = {
                "url": page.url,
                "path": path,
                "title": page.title(),
                "status": response.status if response else None,
                "viewport": viewport,
                "width": w,
                "height": clip["height"] if clip else h,
                "full_page": full_page,
                "console_errors": console_errors[:20],
                "failed_requests": failed[:20],
                "ts": time.time(),
            }
        finally:
            browser.close()
    last_shot = info
    return image, info
