#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

echo "=================================================="
echo "  Qamar AI agent FX - Linux System Diagnosis"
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
    echo "[FAIL] Python not found!"
    exit 1
fi

echo "[1] Python version:"
"$PY_CMD" --version
echo ""

echo "[2] Packages & GUI check:"
"$PY_CMD" -c "import tkinter, playwright, yaml, requests, openai, faster_whisper, sounddevice, webrtcvad, numpy, av, edge_tts, ddgs, keyboard, tzdata; print('OK - all packages installed')"
echo ""

echo "[3] Config check:"
"$PY_CMD" -c "from config_loader import load_config; c = load_config('config.yaml'); print('OK - Agent:', c['agent_name'], '| Symbol:', c['terminal']['symbol'])"
echo ""

echo "[4] Google Chrome check:"
"$PY_CMD" -c "from qamar_browser import find_chrome_executable; print('Chrome:', find_chrome_executable() or 'NOT FOUND')"
echo ""

echo "[5] Display & Audio check:"
echo "DISPLAY=${DISPLAY:-unset} | WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-unset}"
"$PY_CMD" -c "import sounddevice as sd; devs = sd.query_devices(); print('Audio devices detected:', len(devs))" || echo "Audio warning: check portaudio / PulseAudio / PipeWire"
echo ""

echo "[6] Profile and Lock check:"
if [[ -d "qamar-browser" ]]; then
    echo "qamar-browser profile: EXISTS"
else
    echo "qamar-browser profile: NOT CREATED YET"
fi
if [[ -f "agent.lock" ]]; then
    echo "agent.lock: ACTIVE"
else
    echo "agent.lock: CLEAR"
fi
echo ""

echo "[7] Docs vs Config check:"
"$PY_CMD" check_docs_vs_config.py
echo ""

echo "[8] Logic tests:"
"$PY_CMD" tests/test_logic.py
