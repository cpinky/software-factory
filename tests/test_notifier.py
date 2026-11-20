"""The helper app that posts macOS notifications under this app's name."""

import plistlib
import shutil
import subprocess
import sys

import pytest

from desktop import notifier

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("osacompile"), reason="needs macOS")


@pytest.fixture
def helper(tmp_path, monkeypatch):
    monkeypatch.setattr(notifier, "HOME", tmp_path)
    monkeypatch.setattr(notifier, "APP", tmp_path / "AWS Software Factory.app")
    started = []
    monkeypatch.setattr(notifier, "_start", started.append)   # never really post one
    return started


def test_the_helper_is_built_once_with_this_apps_name_and_a_valid_signature(helper, tmp_path):
    assert notifier.post("demo #3 needs you", "Fix the login\nredirect:   review it", {"project": "demo", "item_id": "3"})
    app = tmp_path / "AWS Software Factory.app"
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert (info["CFBundleName"], info["CFBundleIdentifier"], info["LSUIElement"]) == ("AWS Software Factory", "local.cloudagent.notifier", True)
    assert subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True).returncode == 0
    assert str(tmp_path) in (tmp_path / "notifier.applescript").read_text()       # it reads its notes from here

    # What the helper is handed: one line each, this process to bring forward, and it is started in the background.
    assert (tmp_path / "pending").read_text() == "demo #3 needs you\nFix the login redirect: review it"
    assert (tmp_path / "pid").read_text().isdigit() and helper == [app]

    built = (app / "Contents" / "Info.plist").stat().st_mtime_ns
    assert notifier.post("demo #4 needs you") and (app / "Contents" / "Info.plist").stat().st_mtime_ns == built   # not rebuilt


def test_a_click_is_reported_once_with_what_the_notification_was_about(helper, tmp_path):
    assert notifier.clicked() is None
    notifier.post("demo #3 needs you", "", {"project": "demo", "item_id": "3"})
    assert notifier.clicked() is None                         # posted, not clicked
    (tmp_path / "clicked").write_text("1")                    # what the helper leaves when a notification is clicked
    assert notifier.clicked() == {"project": "demo", "item_id": "3"}
    assert notifier.clicked() is None
    (tmp_path / "clicked").write_text("1")
    notifier.post("demo #4 needs you", "", {"project": "demo", "item_id": "4"})
    assert notifier.clicked() is None                         # a click on an older one doesn't open the newer item
