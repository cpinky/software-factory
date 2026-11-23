"""macOS notifications that belong to this app.

`osascript -e 'display notification ...'` is the easy way to post one, but macOS files it under
Script Editor: it carries Script Editor's icon, and clicking it opens Script Editor. The app can't
post one itself either, because it runs as a Python process, not as a signed app with an identity.

So the app keeps a tiny helper app of its own in ~/.cloudagent, built on first use from the
AppleScript below. Started with a notification waiting, the helper posts it, under this app's name
and icon. Started with none waiting, which is what clicking the notification does, it brings the
main app's window forward and leaves a note saying it was clicked, so the app can open the item
the notification was about.

    ~/.cloudagent/notifier/AWS Software Factory.app   the helper
    ~/.cloudagent/notifier/pending                    the notification to post: title, then body
    ~/.cloudagent/notifier/pid                        the main app's process, to bring forward
    ~/.cloudagent/notifier/clicked                    written when a notification is clicked
"""

import json
import os
import plistlib
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from cli import sessions

HOME = sessions.STATE_DIR / "notifier"
APP = HOME / "AWS Software Factory.app"
NAME = "AWS Software Factory"
BUNDLE_ID = "local.cloudagent.notifier"
VERSION = "1"                 # bump to rebuild the helper on machines that already have one
ICON = Path(__file__).parent / "icon.png"

SCRIPT = '''use framework "Foundation"
use framework "AppKit"
use scripting additions

property home : "__HOME__/"

on readText(name)
    set found to current application's NSString's stringWithContentsOfFile:(home & name) encoding:(current application's NSUTF8StringEncoding) |error|:(missing value)
    if found is missing value then return missing value
    return found as text
end readText

on handle()
    set waiting to readText("pending")
    if waiting is not missing value then
        -- Started by the app: post what it left, under this helper's name.
        current application's NSFileManager's defaultManager()'s removeItemAtPath:(home & "pending") |error|:(missing value)
        set AppleScript's text item delimiters to linefeed
        set parts to text items of waiting
        set AppleScript's text item delimiters to ""
        set heading to item 1 of parts
        set message to ""
        if (count of parts) > 1 then set message to item 2 of parts
        display notification message with title "__NAME__" subtitle heading
        delay 1
    else
        -- Started by a click on a notification: say so, and bring the app's window forward.
        (current application's NSString's stringWithString:"1")'s writeToFile:(home & "clicked") atomically:true encoding:(current application's NSUTF8StringEncoding) |error|:(missing value)
        set owner to readText("pid")
        if owner is not missing value then
            set target to current application's NSRunningApplication's runningApplicationWithProcessIdentifier:(owner as integer)
            if target is not missing value then target's activateWithOptions:3
        end if
    end if
end handle

on run
    handle()
    quit
end run

on reopen
    handle()
end reopen
'''

_lock = threading.Lock()
_last: dict = {}     # what the newest notification was about, for when it is clicked


def _build() -> bool:
    """Make the helper app, once. False when this Mac can't (then the caller falls back)."""
    marker = HOME / "version"
    if APP.exists() and marker.exists() and marker.read_text() == VERSION:
        return True
    if not shutil.which("osacompile"):
        return False
    shutil.rmtree(APP, ignore_errors=True)
    HOME.mkdir(parents=True, exist_ok=True)
    source = HOME / "notifier.applescript"
    source.write_text(SCRIPT.replace("__HOME__", str(HOME).replace("\\", "\\\\").replace('"', '\\"')).replace("__NAME__", NAME))
    try:
        subprocess.run(["osacompile", "-o", str(APP), str(source)], check=True, capture_output=True, timeout=60)
        plist_path = APP / "Contents" / "Info.plist"
        info = plistlib.loads(plist_path.read_bytes())
        # Its own identity, this app's name on the notification, and no Dock icon when it runs for a moment.
        info.update({"CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleIdentifier": BUNDLE_ID, "LSUIElement": True})
        plist_path.write_bytes(plistlib.dumps(info))
        icon = APP / "Contents" / "Resources" / (str(info.get("CFBundleIconFile") or "applet").removesuffix(".icns") + ".icns")
        if ICON.exists():   # the notification shows the helper's icon; without this it is the generic script one
            subprocess.run(["sips", "-s", "format", "icns", "-z", "512", "512", str(ICON), "--out", str(icon)], capture_output=True, timeout=60)
            (APP / "Contents" / "Resources" / "Assets.car").unlink(missing_ok=True)   # it would win over the .icns
        # Editing the bundle broke the signature osacompile gave it; an unsigned app can't post notifications.
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(APP)], check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException):
        shutil.rmtree(APP, ignore_errors=True)
        return False
    marker.write_text(VERSION)
    return True


def _start(app: Path) -> None:
    # -g: in the background; the person's own window keeps the keyboard.
    subprocess.Popen(["open", "-g", str(app)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def post(title: str, body: str = "", about: dict | None = None) -> bool:
    """Post a notification from the helper. `about` is handed back by `clicked()` if the person clicks it.
    False when the helper couldn't be used, so the caller can post it another way."""
    if sys.platform != "darwin":
        return False
    one_line = lambda value: " ".join(str(value or "").split())[:180]  # noqa: E731
    with _lock:
        if not _build():
            return False
        try:
            (HOME / "clicked").unlink(missing_ok=True)
            (HOME / "pid").write_text(str(os.getpid()))
            (HOME / "pending").write_text(f"{one_line(title)}\n{one_line(body)}")
            _start(APP)
        except OSError:
            return False
        _last.clear()
        _last.update(about or {})
        return True


def clicked() -> dict | None:
    """What the newest notification was about, once, if the person clicked it since it was posted."""
    flag = HOME / "clicked"
    with _lock:
        if not flag.exists():
            return None
        flag.unlink(missing_ok=True)
        return json.loads(json.dumps(_last)) if _last else {}
