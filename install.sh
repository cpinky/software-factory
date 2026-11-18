#!/usr/bin/env bash
# One-step install for the AWS Software Factory desktop app on macOS.
#
#   ./install.sh
#
# Creates .venv, installs the app into it, puts AWS Software Factory.app in
# ~/Applications and opens it. The app's setup wizard does the rest: choosing
# your AWS account, storing your GitHub token, and deploying into your account.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

[ "$(uname)" = "Darwin" ] || { echo "error: the desktop app is macOS-only. On other systems use ./deploy/deploy.sh and the 'cloudagent' CLI (see README.md)." >&2; exit 1; }

PYTHON=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PYTHON="$candidate"; break
  fi
done
[ -n "$PYTHON" ] || { echo "error: Python 3.11 or newer is required. Install it with 'brew install python@3.12' or from https://www.python.org/downloads/." >&2; exit 1; }

echo "==> Creating .venv with $($PYTHON --version)"
[ -x .venv/bin/python ] || "$PYTHON" -m venv .venv
echo "==> Installing AWS Software Factory"
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -e '.[desktop]'
echo "==> Installing AWS Software Factory.app into ~/Applications"
./desktop/make_app.sh >/dev/null

# The wizard checks these too and explains each one; this is just an early heads-up.
command -v aws >/dev/null 2>&1 || echo "note: the AWS CLI isn't installed yet (https://aws.amazon.com/cli/). Setup needs it."
command -v docker >/dev/null 2>&1 || echo "note: Docker isn't installed yet (https://www.docker.com/products/docker-desktop/). Setup needs it running."

echo "==> Opening AWS Software Factory. Setup starts by itself on first launch."
open "$HOME/Applications/AWS Software Factory.app"
