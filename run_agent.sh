#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

LOG_FILE="launch_log.txt"
{
    echo "=================================================="
    echo "Qamar AI agent FX Linux Launcher - $(date '+%Y-%m-%d %H:%M:%S')"
    echo "=================================================="
} > "$LOG_FILE"

echo ""
echo "=================================================="
echo "  Qamar AI agent FX - XAU/USD Exness Web Terminal"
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
    echo "[ERROR] Python not found! Run ./install.sh first or install Python 3.11 / 3.12." | tee -a "$LOG_FILE"
    exit 1
fi

{
    echo "Python found: $PY_CMD"
    "$PY_CMD" --version
} >> "$LOG_FILE" 2>&1

if [[ ! -f "setup_done.txt" ]]; then
    echo "Running first-time setup..."
    if [[ ! -x ".venv/bin/python" ]]; then
        echo "[Step 0/3] Creating .venv environment..."
        echo "[Step 0/3] Creating .venv environment" >> "$LOG_FILE"
        if "$PY_CMD" -m venv .venv >> "$LOG_FILE" 2>&1; then
            PY_CMD=".venv/bin/python"
        fi
    fi

    echo "[Step 1/3] pip install -r requirements.txt ..."
    echo "[Step 1/3] pip install -r requirements.txt" >> "$LOG_FILE"
    if ! "$PY_CMD" -m pip install -r requirements.txt >> "$LOG_FILE" 2>&1; then
        echo "[FAIL] Step 1 failed: pip install -r requirements.txt"
        tail -n 25 "$LOG_FILE" || true
        exit 1
    fi

    echo "[Step 2/3] playwright install chromium ..."
    echo "[Step 2/3] playwright install chromium" >> "$LOG_FILE"
    if ! "$PY_CMD" -m playwright install chromium >> "$LOG_FILE" 2>&1; then
        echo "[FAIL] Step 2 failed: playwright install chromium"
        tail -n 25 "$LOG_FILE" || true
        exit 1
    fi

    echo "[Step 3/3] Checking Python module imports ..."
    echo "[Step 3/3] Checking Python module imports" >> "$LOG_FILE"
    if ! "$PY_CMD" -c "import tkinter, playwright, yaml, requests, openai, faster_whisper, sounddevice, webrtcvad, numpy, av, edge_tts, ddgs, keyboard, tzdata" >> "$LOG_FILE" 2>&1; then
        echo "[FAIL] Step 3 failed: Python module check (check python3-tk / portaudio19-dev, or run ./install.sh)"
        tail -n 25 "$LOG_FILE" || true
        exit 1
    fi

    echo "Setup complete (Linux) - $(date '+%Y-%m-%d %H:%M:%S')" > "setup_done.txt"
    echo "Setup completed successfully." >> "$LOG_FILE"
fi

if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
    echo "[WARNING] Neither DISPLAY nor WAYLAND_DISPLAY is set. Tkinter GUI needs a desktop session (or Xvfb)." | tee -a "$LOG_FILE"
fi

echo ""
echo "To stop: Click KILL SWITCH on the panel, press Ctrl+Shift+X in window, or press Ctrl+C here."
echo "Starting agent..." >> "$LOG_FILE"

set +e
"$PY_CMD" agent.py "$@"
AGENT_RC=$?
set -e

if [[ $AGENT_RC -ne 0 ]]; then
    echo "[ERROR] agent.py exited with code: $AGENT_RC" >> "$LOG_FILE"
    echo ""
    echo "Agent exited with error code $AGENT_RC. Last 25 lines of launch_log.txt:"
    tail -n 25 "$LOG_FILE" || true
    exit "$AGENT_RC"
fi

echo "Agent stopped." >> "$LOG_FILE"
exit 0
