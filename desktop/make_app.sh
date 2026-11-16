#!/usr/bin/env bash
# Install "AWS Startup Factory.app" into ~/Applications so it launches from Spotlight,
# Launchpad, or the Dock. The bundle is a thin launcher that runs this
# project's .venv, so re-run this script if you move the project folder.
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="${1:-$HOME/Applications}/AWS Startup Factory.app"
OLD_APP="${1:-$HOME/Applications}/CloudAgent.app"   # the launcher's name before the rename

if [ ! -x "$PROJECT_ROOT/.venv/bin/python" ]; then
  echo "error: $PROJECT_ROOT/.venv not found - run: python3 -m venv .venv && .venv/bin/pip install -e '.[desktop]'" >&2
  exit 1
fi

rm -rf "$APP" "$OLD_APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>AWS Startup Factory</string>
  <key>CFBundleDisplayName</key><string>AWS Startup Factory</string>
  <key>CFBundleIdentifier</key><string>local.cloudagent.desktop</string>
  <key>CFBundleVersion</key><string>0.1.0</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>CloudAgent</string>
  <key>CFBundleIconFile</key><string>CloudAgent</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST

cat > "$APP/Contents/MacOS/CloudAgent" <<LAUNCH
#!/usr/bin/env bash
# Finder-launched apps don't inherit your shell env; AWS credentials still come
# from ~/.aws, and the runtime ARN from ~/.cloudagent/config.json.
cd "$PROJECT_ROOT"
mkdir -p "\$HOME/.cloudagent"   # first launch: the log below lives here
exec "$PROJECT_ROOT/.venv/bin/python" -m desktop.app >> "\$HOME/.cloudagent/desktop.log" 2>&1
LAUNCH
chmod +x "$APP/Contents/MacOS/CloudAgent"

# App icon: render the cloud mark to a PNG with AppKit, then build an .icns.
ICONSET="$(mktemp -d)/CloudAgent.iconset"
mkdir -p "$ICONSET"
"$PROJECT_ROOT/.venv/bin/python" - "$ICONSET" <<'PY'
import sys
from AppKit import NSBezierPath, NSBitmapImageRep, NSColor, NSGraphicsContext, NSPNGFileType, NSMakeRect
out = sys.argv[1]
def render(px, name):
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, px, px, 8, 4, True, False, "NSDeviceRGBColorSpace", 0, 0)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    s = px / 1024
    inset = 100 * s
    tile = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(inset, inset, px - 2 * inset, px - 2 * inset), 185 * s, 185 * s)
    NSColor.colorWithSRGBRed_green_blue_alpha_(0.31, 0.36, 0.84, 1).setFill(); tile.fill()
    white = NSColor.whiteColor()
    cloud = NSBezierPath.bezierPath()
    for x, y, r in [(380, 470, 120), (520, 540, 165), (660, 470, 120)]:
        cloud.appendBezierPathWithOvalInRect_(NSMakeRect((x - r) * s, (y - r) * s, 2 * r * s, 2 * r * s))
    cloud.appendBezierPathWithRect_(NSMakeRect(380 * s, 350 * s, 280 * s, 120 * s))
    white.setFill(); cloud.fill()
    NSColor.colorWithSRGBRed_green_blue_alpha_(0.31, 0.36, 0.84, 1).setStroke()
    for pts in [[(470, 480), (425, 435), (470, 390)], [(570, 480), (615, 435), (570, 390)]]:
        p = NSBezierPath.bezierPath(); p.setLineWidth_(34 * s); p.setLineCapStyle_(1); p.setLineJoinStyle_(1)
        p.moveToPoint_((pts[0][0] * s, pts[0][1] * s))
        for x, y in pts[1:]: p.lineToPoint_((x * s, y * s))
        p.stroke()
    NSGraphicsContext.restoreGraphicsState()
    rep.representationUsingType_properties_(NSPNGFileType, None).writeToFile_atomically_(f"{out}/{name}", True)
for size in (16, 32, 128, 256, 512):
    render(size, f"icon_{size}x{size}.png")
    render(size * 2, f"icon_{size}x{size}@2x.png")
PY
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/CloudAgent.icns"
touch "$APP"

echo "Installed $APP"
echo "Open it from Spotlight/Launchpad, or: open '$APP'"
