#!/usr/bin/env bash
#
# One-command install for current-rms-mcp (read-only Current RMS MCP server).
#
#   ./install.sh
#
# Creates a virtualenv, installs the package, and prepares your local config
# files (.env and .mcp.json) from the templates. It NEVER writes a real token —
# you paste that yourself afterwards.

set -euo pipefail

cd "$(dirname "$0")"
ROOT="$(pwd)"
PY="${PYTHON:-python3}"

echo "==> current-rms-mcp installer"
echo "    repo: $ROOT"

# 1. Python check
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "ERROR: '$PY' not found. Install Python 3.10+ first." >&2
  exit 1
fi
echo "    python: $($PY --version)"

# 2. Virtualenv
if [ ! -d ".venv" ]; then
  echo "==> creating virtualenv (.venv)"
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
echo "==> installing package (pip install -e .)"
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -e .

VENV_PY="$ROOT/.venv/bin/python"

# 3. Local config from templates (never overwrites an existing file)
if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "==> created .env  (paste your API key into it)"
else
  echo "==> .env already exists — left untouched"
fi

if [ ! -f ".mcp.json" ]; then
  # Substitute the real venv python path into the template's command field.
  sed "s|/ABSOLUTE/PATH/TO/current-rms-mcp/.venv/bin/python|$VENV_PY|" \
    .mcp.json.example > .mcp.json
  echo "==> created .mcp.json  (paste your token into it)"
else
  echo "==> .mcp.json already exists — left untouched"
fi

# 4. Verify the read-only guarantee
echo "==> verifying read-only build"
python tests/validate_guard.py >/dev/null && echo "    OK: server is read-only"

cat <<EOF

Done. Next steps:

  1. Add your Current RMS API key. Either:
       • edit .env            -> CURRENT_RMS_API_KEY=...
       • or edit .mcp.json    -> "CURRENT_RMS_API_KEY": "..."
     (find it in Current RMS: Profile -> System Setup -> API)

  2. Use it from your MCP client. Python interpreter path:
       $VENV_PY

  3. Quick smoke test:
       $VENV_PY -m current_rms_mcp   # waits on stdio for an MCP client (Ctrl-C to stop)

Your real .env / .mcp.json are gitignored and never committed.
EOF
