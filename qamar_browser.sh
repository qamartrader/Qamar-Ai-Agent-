#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

echo "=================================================="
echo "  Qamar browser - Exness Login Helper (Linux)"
echo "=================================================="
echo ""

PY_CMD=""
if [[ -x ".venv/bin/python" ]]; then
    PY_CMD=".venv/bin/python"
else
    for cand in python3.12 python3.11 python3; do
        if command -v "$cand" >/dev/null 2>&1; then
            PY_CMD="$cand"
            break
        fi
    done
fi

if [[ -z "$PY_CMD" ]]; then
    echo "[ERROR] Python not found. Run ./install.sh first or install Python 3.11 / 3.12."
    exit 1
fi

set +e
"$PY_CMD" qamar_browser.py "$@"
QB_RC=$?
set -e

if [[ $QB_RC -ne 0 ]]; then
    echo ""
    echo "Failed to open Qamar browser - exit code $QB_RC."
    exit "$QB_RC"
fi

exit 0
