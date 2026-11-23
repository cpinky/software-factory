"""Load a local page in a headless browser, optionally run a script in it, and report what happened:
what the script returned, the console, uncaught errors, failed requests and every navigation.

It is how the assistant checks behavior that only exists in a running page (a click that reloads
the page, a handler that never fires), which reading the code or testing the backend cannot show.

No dependencies: it starts the Chrome-family browser already installed and speaks the DevTools
protocol to it over a pipe (`--remote-debugging-pipe`: JSON messages ending in a NUL byte, the
browser reading on file descriptor 3 and writing on 4).
"""

import atexit
import fcntl
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

LOCAL_URL = re.compile(r"^http://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(/\S*)?$")
BROWSERS = [
    "Google Chrome.app/Contents/MacOS/Google Chrome", "Chromium.app/Contents/MacOS/Chromium",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "Brave Browser.app/Contents/MacOS/Brave Browser",
]
COMMANDS = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"]
LOAD_SECONDS = 20          # how long a page may take to load
MAX_SCRIPT_SECONDS = 120
MAX_LINES = 60             # console lines, errors and navigations kept, each
MAX_LINE_CHARS = 600

# What every script can use. `until` polls for something that appears a moment later.
HELPERS = """
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const until = async (fn, label = "condition", ms = 10000) => {
  const start = Date.now();
  while (Date.now() - start < ms) { const v = await fn(); if (v) return v; await sleep(100); }
  throw new Error("Timed out waiting for " + label);
};
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
"""


def find_browser() -> str:
    override = os.environ.get("CLOUDAGENT_BROWSER")
    if override:
        return override
    for root in (Path("/Applications"), Path.home() / "Applications"):
        for name in BROWSERS:
            if (root / name).exists():
                return str(root / name)
    for name in COMMANDS:
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("No Chrome, Chromium, Edge or Brave is installed on this Mac, so a page can't be checked this way.")


_open: set = set()   # browsers still running, so quitting the app mid-check doesn't leave one behind


@atexit.register
def _close_all() -> None:
    for running in list(_open):
        running.close()


class _Browser:
    """One headless browser with one tab, driven over the DevTools pipe."""

    def __init__(self):
        self.profile = tempfile.mkdtemp(prefix="cloudagent-browser-")
        to_browser_r, to_browser_w = os.pipe()
        from_browser_r, from_browser_w = os.pipe()
        # Park the child's ends above 9 so the shell's `3<&` and `4>&` can't overwrite one with the other.
        child_in = fcntl.fcntl(to_browser_r, fcntl.F_DUPFD, 10)
        child_out = fcntl.fcntl(from_browser_w, fcntl.F_DUPFD, 10)
        args = [find_browser(), "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={self.profile}", "--no-first-run",
                "--no-default-browser-check", "--disable-gpu", "--disable-extensions", "--window-size=1400,1000", "about:blank"]
        try:
            self.proc = subprocess.Popen(["/bin/sh", "-c", f'exec "$@" 3<&{child_in} 4>&{child_out}', "sh", *args],
                                         pass_fds=(child_in, child_out), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, start_new_session=True)
        finally:
            for fd in (to_browser_r, from_browser_w, child_in, child_out):
                os.close(fd)
        self.out = os.fdopen(to_browser_w, "wb", buffering=0)
        self.inbox: queue.Queue = queue.Queue()
        self.events: list[dict] = []
        self.next_id = 0
        self.session = None
        _open.add(self)
        threading.Thread(target=self._read, args=(from_browser_r,), daemon=True).start()

    def _read(self, fd: int) -> None:
        pending = b""
        with os.fdopen(fd, "rb", buffering=0) as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                pending += chunk
                *whole, pending = pending.split(b"\0")
                for raw in whole:
                    try:
                        self.inbox.put(json.loads(raw))
                    except json.JSONDecodeError:
                        pass
        self.inbox.put(None)   # the browser went away

    def _next(self, deadline: float, should_stop) -> dict:
        while True:
            if should_stop and should_stop():
                raise InterruptedError("Stopped.")
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError
            try:
                message = self.inbox.get(timeout=min(left, 0.2))
            except queue.Empty:
                continue
            if message is None:
                raise RuntimeError("The browser closed unexpectedly.")
            return message

    def send(self, method: str, params: dict | None = None) -> int:
        self.next_id += 1
        message = {"id": self.next_id, "method": method, "params": params or {}}
        if self.session:
            message["sessionId"] = self.session
        self.out.write(json.dumps(message).encode() + b"\0")
        return self.next_id

    def call(self, method: str, params: dict | None = None, timeout: float = 15, should_stop=None) -> dict:
        """Send a command and wait for its answer; events that arrive meanwhile are kept."""
        ident = self.send(method, params)
        deadline = time.time() + timeout
        while True:
            message = self._next(deadline, should_stop)
            if message.get("id") == ident:
                if "error" in message:
                    raise RuntimeError(message["error"].get("message") or "The browser refused that.")
                return message.get("result") or {}
            if "method" in message:
                self.on_event(message)

    def pump(self, seconds: float, until_event: str = "", should_stop=None) -> bool:
        """Collect events for a while, or until one named `until_event` arrives."""
        deadline = time.time() + seconds
        while True:
            try:
                message = self._next(deadline, should_stop)
            except TimeoutError:
                return False
            if "method" in message:
                self.on_event(message)
                if until_event and message["method"] == until_event:
                    return True

    def on_event(self, message: dict) -> None:
        self.events.append(message)
        if message["method"] == "Page.javascriptDialogOpening":   # an alert or confirm would otherwise hang the page
            self.send("Page.handleJavaScriptDialog", {"accept": True})

    def close(self) -> None:
        _open.discard(self)
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        try:
            self.out.close()
        except OSError:
            pass
        shutil.rmtree(self.profile, ignore_errors=True)


def _short(text, limit: int = MAX_LINE_CHARS) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def _value(remote: dict) -> str:
    """A console argument or a result, as text."""
    if "value" in remote:
        value = remote["value"]
        return value if isinstance(value, str) else json.dumps(value, default=str)
    preview = remote.get("preview") or {}
    if preview.get("properties"):
        inner = ", ".join(p["value"] if preview.get("subtype") == "array" else f"{p['name']}: {p.get('value')}" for p in preview["properties"])
        more = ", …" if preview.get("overflow") else ""
        return f"[{inner}{more}]" if preview.get("subtype") == "array" else f"{{{inner}{more}}}"
    return remote.get("description") or remote.get("unserializableValue") or remote.get("type", "")


def _exception(details: dict) -> str:
    thrown = details.get("exception") or {}
    text = thrown.get("description") or _value(thrown) or details.get("text") or "error"
    where = f" ({details['url'].split('?')[0].rsplit('/', 1)[-1] or 'the page'}:{details.get('lineNumber', 0) + 1})" if details.get("url") else ""
    return _short(text.split("\n    at ")[0] + where)


def _lines(title: str, rows: list[str]) -> list[str]:
    if not rows:
        return []
    kept = rows[-MAX_LINES:]
    dropped = f" (the last {MAX_LINES} of {len(rows)})" if len(rows) > len(kept) else ""
    return [f"\n{title}{dropped}:"] + [f"- {r}" for r in kept]


def check_page(url: str, script: str = "", wait_seconds: float = 1, timeout_seconds: float = 30, should_stop=None,
               width: int = 1400, height: int = 1000) -> str:
    """Load `url` (this machine only), wait `wait_seconds`, run `script` in the page, and describe what happened.

    The script is the body of an async function: it can `await`, `return` a JSON-able value, and use the
    helpers `sleep(ms)`, `until(fn, label, ms)`, `$(selector)` and `$$(selector)`. If the page navigates
    or reloads while it runs, the script ends there and the report says so. `width` and `height` are the
    size of the window the page is shown in, for layouts that depend on it."""
    url = url.strip()
    if not LOCAL_URL.match(url):
        raise ValueError("Only pages served from this Mac can be checked: a http://localhost or http://127.0.0.1 URL.")
    wait_seconds = max(0.0, min(float(wait_seconds or 0), 30))
    timeout_seconds = max(1.0, min(float(timeout_seconds or 30), MAX_SCRIPT_SECONDS))
    address = urlsplit(url)
    try:
        socket.create_connection((address.hostname, address.port or 80), timeout=3).close()
    except OSError:
        raise RuntimeError(f"Nothing is listening at {address.hostname}:{address.port or 80}. Start the server first "
                           "(run_command with background=true) and check its output for the port.") from None
    report: list[str] = []
    browser = _Browser()
    try:
        target = browser.call("Target.createTarget", {"url": "about:blank"}, should_stop=should_stop)["targetId"]
        browser.session = browser.call("Target.attachToTarget", {"targetId": target, "flatten": True}, should_stop=should_stop)["sessionId"]
        for domain in ("Page", "Runtime", "Log"):
            browser.call(f"{domain}.enable", should_stop=should_stop)
        size = {"width": max(320, min(int(width or 1400), 3000)), "height": max(240, min(int(height or 1000), 3000))}
        browser.call("Emulation.setDeviceMetricsOverride", {**size, "deviceScaleFactor": 1, "mobile": False}, should_stop=should_stop)
        browser.events.clear()
        failed = browser.call("Page.navigate", {"url": url}, timeout=LOAD_SECONDS, should_stop=should_stop).get("errorText")
        if failed:
            hint = " Nothing is listening there: is the server running?" if "CONNECTION_REFUSED" in failed else ""
            raise RuntimeError(f"The page didn't load: {failed}.{hint}")
        if not browser.pump(LOAD_SECONDS, "Page.loadEventFired", should_stop):
            report.append(f"The page had not finished loading after {LOAD_SECONDS}s; carried on anyway.")
        browser.pump(wait_seconds, should_stop=should_stop)
        loaded_events = len(browser.events)

        if script.strip():
            source = f"(async () => {{{HELPERS}\n{script}\n}})()"
            try:
                result = browser.call("Runtime.evaluate", {"expression": source, "awaitPromise": True, "returnByValue": True,
                                                           "userGesture": True}, timeout=timeout_seconds, should_stop=should_stop)
            except TimeoutError:
                report.append(f"The script was still running after {timeout_seconds:.0f}s and was abandoned.")
            except RuntimeError as exc:
                gone = any(w in str(exc).lower() for w in ("navigat", "context was destroyed", "cannot find context", "target closed"))
                report.append("The page navigated or reloaded while the script was running, which ended the script. "
                              "See the navigations below." if gone else f"The script could not run: {exc}")
            else:
                if result.get("exceptionDetails"):
                    report.append(f"The script threw: {_exception(result['exceptionDetails'])}")
                else:
                    returned = result.get("result") or {}
                    report.append("The script finished and returned nothing." if returned.get("type") == "undefined"
                                  else f"The script returned:\n{_short(_value(returned), 6000)}")
            browser.pump(0.7, should_stop=should_stop)   # let a navigation the script set off show up

        try:
            now = browser.call("Runtime.evaluate", {"expression": "JSON.stringify({url: location.href, title: document.title})",
                                                    "returnByValue": True}, timeout=5, should_stop=should_stop)
            page = json.loads(now["result"]["value"])
        except (RuntimeError, TimeoutError, KeyError, ValueError):
            page = {"url": "unknown", "title": ""}

        console, errors, requests, navigations, dialogs = [], [], [], [], []
        after_load = []
        for index, event in enumerate(browser.events):
            name, params = event["method"], event.get("params") or {}
            if name == "Runtime.consoleAPICalled":
                console.append(_short(f"[{params.get('type')}] " + " ".join(_value(a) for a in params.get("args", []))))
            elif name == "Runtime.exceptionThrown":
                errors.append(_exception(params.get("exceptionDetails") or {}))
            elif name == "Log.entryAdded":
                entry = params.get("entry") or {}
                if entry.get("level") in ("error", "warning"):
                    requests.append(_short(f"[{entry.get('level')}] {entry.get('text')}" + (f" ({entry['url']})" if entry.get("url") else "")))
            elif name == "Page.frameNavigated" and not (params.get("frame") or {}).get("parentId"):
                navigations.append(_short(params["frame"].get("url", "")))
                if index >= loaded_events:
                    after_load.append(navigations[-1])
            elif name == "Page.javascriptDialogOpening":
                dialogs.append(_short(f"{params.get('type')}: {params.get('message')}"))

        head = [f"Loaded {url}", f"Now at {page['url']}" + (f" (title: {_short(page['title'], 120)})" if page.get("title") else "")]
        if after_load:
            head.append(f"The page navigated {len(after_load)} time(s) after it first loaded. A full page load discards whatever "
                        "the page had in memory; a form that submits natively (its submit handler did not call preventDefault) looks like this.")
        return "\n".join(head + report + _lines("Navigations of the page, in order", navigations)
                         + _lines("Uncaught errors", errors) + _lines("Failed requests and browser warnings", requests)
                         + _lines("Dialogs the page opened (accepted automatically)", dialogs) + _lines("Console", console))
    except TimeoutError:
        raise RuntimeError("The browser did not answer in time.") from None
    finally:
        browser.close()
