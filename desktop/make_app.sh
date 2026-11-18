#!/usr/bin/env bash
# Install "AWS Software Factory.app" into ~/Applications so it launches from Spotlight,
# Launchpad, or the Dock. The bundle is a thin launcher that runs this
# project's .venv, so re-run this script if you move the project folder.
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="${1:-$HOME/Applications}/AWS Software Factory.app"
OLD_APPS=("${1:-$HOME/Applications}/CloudAgent.app" "${1:-$HOME/Applications}/AWS Startup Factory.app")   # the launcher's earlier names

if [ ! -x "$PROJECT_ROOT/.venv/bin/python" ]; then
  echo "error: $PROJECT_ROOT/.venv not found - run: python3 -m venv .venv && .venv/bin/pip install -e '.[desktop]'" >&2
  exit 1
fi

rm -rf "$APP" "${OLD_APPS[@]}"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>AWS Software Factory</string>
  <key>CFBundleDisplayName</key><string>AWS Software Factory</string>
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

# App icon: desktop/icon.png (1024px, rendered by desktop/make_logo.py)
# scaled to each size an .icns needs.
ICONSET="$(mktemp -d)/CloudAgent.iconset"
mkdir -p "$ICONSET"
for size in 16 32 128 256 512; do
  sips -z $size $size "$PROJECT_ROOT/desktop/icon.png" --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
  sips -z $((size * 2)) $((size * 2)) "$PROJECT_ROOT/desktop/icon.png" --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/CloudAgent.icns"
touch "$APP"

echo "Installed $APP"
echo "Open it from Spotlight/Launchpad, or: open '$APP'"
