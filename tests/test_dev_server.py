"""The desktop UI itself, in a headless browser against the demo server: the things only a running page shows."""

import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from desktop import browser

ROOT = Path(__file__).resolve().parent.parent

OPEN_CONFIGURATION = """
await until(() => $('#f-project-list [data-project="demo"]'), "the demo project").then((row) => row.click());
await until(() => $('[data-ftab="settings"]'), "the Configuration tab").then((tab) => tab.click());
const form = await until(() => $("#f-settings-form"), "the settings form");
await sleep(1200);   // the account and model pickers load and repaint their fields
"""


@pytest.fixture(scope="module")
def demo():
    """The demo server on a free port, in its own process: it replaces HOME and AWS for the whole process."""
    try:
        browser.find_browser()
    except RuntimeError:
        pytest.skip("no Chrome-family browser installed")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "desktop.dev_server", "--port", str(port)], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.time() + 60
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                assert server.poll() is None, f"the demo server exited:\n{server.stdout.read()}"
                assert time.time() < deadline, "the demo server never came up"
                time.sleep(0.2)
        yield f"http://127.0.0.1:{port}/"
    finally:
        server.terminate()
        server.wait(timeout=10)


def returned(report: str) -> dict:
    assert "The script returned:\n" in report, report
    return json.loads(report.split("The script returned:\n", 1)[1].split("\n", 1)[0])


def test_the_board_shows_the_demo_project(demo):
    report = browser.check_page(demo, """
        await until(() => $('#f-project-list [data-project="demo"]'), "the demo project").then((row) => row.click());
        await until(() => $("#view-factory").innerText.includes("Fix the login redirect"), "the board");
        return { text: $("#view-factory").innerText, failed: (await demo.calls()).filter((c) => !c.ok).map((c) => c.name + ": " + c.error) };
    """, wait_seconds=1, timeout_seconds=40)
    seen = returned(report)
    assert all(title in seen["text"] for title in ("Add a dark mode toggle", "Speed up the search page", "Tidy the README", "Write a changelog"))
    assert seen["failed"] == [] and "Uncaught errors" not in report


def test_saving_the_configuration_tab_saves(demo):
    """It once reloaded the page instead: the form has a field named "id", which hid the form's own id from the submit handler."""
    report = browser.check_page(demo, OPEN_CONFIGURATION + """
        const field = form.elements.max_tokens, before = field.value;
        field.value = "10000000"; field.dispatchEvent(new Event("input", { bubbles: true }));
        await demo.reset();
        $('button[type="submit"]', form).click();
        const saved = await until(async () => (await demo.calls()).find((c) => c.name === "factory_save_project"), "the save call", 5000);
        await until(() => $$(".toast").some((t) => t.textContent.includes("Saved")), "the Saved message", 5000);
        return { before, sent: saved.args[0].max_tokens, ok: saved.ok, shown: $("#f-settings-form").elements.max_tokens.value };
    """, wait_seconds=1, timeout_seconds=40)
    assert "navigated" not in report.split("Navigations")[0], report
    assert returned(report) == {"before": "4000000", "sent": "10000000", "ok": True, "shown": "10000000"}

    # And it is what the app shows the next time it is opened.
    again = browser.check_page(demo, OPEN_CONFIGURATION + "return { shown: form.elements.max_tokens.value };", wait_seconds=1, timeout_seconds=40)
    assert returned(again) == {"shown": "10000000"}
