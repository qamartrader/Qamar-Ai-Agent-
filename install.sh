#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

LOG_FILE="launch_log.txt"
{
    echo "=================================================="
    echo "Qamar AI agent FX - Linux Installer - $(date '+%Y-%m-%d %H:%M:%S')"
    echo "=================================================="
} > "$LOG_FILE"

echo ""
echo "=================================================="
echo "  Qamar AI agent FX - Linux Complete Installer"
echo "=================================================="
echo ""

show_log_tail() {
    echo ""
    echo "[FAIL] Setup encountered an error. Last 25 lines of launch_log.txt:"
    echo "--------------------------------------------------"
    if [[ -f "$LOG_FILE" ]]; then
        tail -n 25 "$LOG_FILE" || true
    fi
    echo "--------------------------------------------------"
}

trap 'rc=$?; if [[ $rc -ne 0 ]]; then show_log_tail; fi' ERR

SYS_PY=""
for cand in python3.12 python3.11 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
        if "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
            SYS_PY="$cand"
            break
        fi
    fi
done

if [[ -z "$SYS_PY" ]]; then
    echo "[ERROR] Python 3.10+ (3.11 or 3.12 recommended) not found!" | tee -a "$LOG_FILE"
    echo "Install Python, Tk, venv, and audio libraries first:"
    echo "  Ubuntu/Debian: sudo apt update && sudo apt install -y python3 python3-venv python3-tk portaudio19-dev ffmpeg"
    echo "  Fedora/RHEL:   sudo dnf install -y python3 python3-tkinter portaudio-devel ffmpeg"
    echo "  Arch/Manjaro:  sudo pacman -S --needed python tk portaudio ffmpeg"
    exit 1
fi

echo "[1/6] Using Python: $SYS_PY ($("$SYS_PY" --version))" | tee -a "$LOG_FILE"

ensure_linux_system_deps() {
    local need_tk=0
    local need_venv=0
    local need_pa=0

    "$SYS_PY" -c "import tkinter" >/dev/null 2>&1 || need_tk=1
    "$SYS_PY" -c "import venv, ensurepip" >/dev/null 2>&1 || need_venv=1
    "$SYS_PY" -c "import ctypes.util; raise SystemExit(0 if ctypes.util.find_library('portaudio') else 1)" >/dev/null 2>&1 || need_pa=1

    if [[ $need_tk -eq 0 && $need_venv -eq 0 && $need_pa -eq 0 ]]; then
        echo "[2/6] System libraries OK (Tkinter, venv, and sound audio driver present)." | tee -a "$LOG_FILE"
        return 0
    fi

    echo "[2/6] Missing native Linux packages detected (tk=$need_tk, venv=$need_venv, audio=$need_pa)..." | tee -a "$LOG_FILE"

    local sudo_cmd=""
    if [[ "$(id -u)" -ne 0 ]]; then
        if command -v sudo >/dev/null 2>&1; then
            sudo_cmd="sudo"
        fi
    fi

    if command -v apt-get >/dev/null 2>&1; then
        local py_ver
        py_ver="$("$SYS_PY" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")"
        local pkgs=("python3-tk" "python3-venv" "python${py_ver}-venv" "portaudio19-dev" "libportaudio2" "ffmpeg" "libxcb-xinerama0" "libnotify-bin")
        if [[ -n "$sudo_cmd" || "$(id -u)" -eq 0 ]]; then
            echo "Installing system packages via apt-get..." | tee -a "$LOG_FILE"
            $sudo_cmd apt-get update >> "$LOG_FILE" 2>&1 || true
            $sudo_cmd apt-get install -y "${pkgs[@]}" >> "$LOG_FILE" 2>&1 || true
        else
            echo "[WARNING] Run manually with root privileges: apt-get install -y python3-tk python3-venv portaudio19-dev ffmpeg"
        fi
    elif command -v dnf >/dev/null 2>&1; then
        local pkgs=("python3-tkinter" "portaudio-devel" "ffmpeg" "libnotify")
        if [[ -n "$sudo_cmd" || "$(id -u)" -eq 0 ]]; then
            echo "Installing system packages via dnf..." | tee -a "$LOG_FILE"
            $sudo_cmd dnf install -y "${pkgs[@]}" >> "$LOG_FILE" 2>&1 || true
        else
            echo "[WARNING] Run manually: dnf install -y ${pkgs[*]}"
        fi
    elif command -v pacman >/dev/null 2>&1; then
        local pkgs=("tk" "portaudio" "ffmpeg" "libnotify")
        if [[ -n "$sudo_cmd" || "$(id -u)" -eq 0 ]]; then
            echo "Installing system packages via pacman..." | tee -a "$LOG_FILE"
            $sudo_cmd pacman -S --noconfirm --needed "${pkgs[@]}" >> "$LOG_FILE" 2>&1 || true
        else
            echo "[WARNING] Run manually: pacman -S --needed ${pkgs[*]}"
        fi
    elif command -v zypper >/dev/null 2>&1; then
        local pkgs=("python3-tk" "portaudio-devel" "ffmpeg")
        if [[ -n "$sudo_cmd" || "$(id -u)" -eq 0 ]]; then
            echo "Installing system packages via zypper..." | tee -a "$LOG_FILE"
            $sudo_cmd zypper install -y "${pkgs[@]}" >> "$LOG_FILE" 2>&1 || true
        else
            echo "[WARNING] Run manually: zypper install -y ${pkgs[*]}"
        fi
    fi

    if ! "$SYS_PY" -c "import tkinter" >/dev/null 2>&1; then
        echo "[ERROR] Tkinter (python3-tk) is still missing. Install python3-tk and re-run ./install.sh." | tee -a "$LOG_FILE"
        exit 1
    fi
}

ensure_linux_system_deps

if [[ ! -x ".venv/bin/python" ]]; then
    echo "[3/6] Creating virtual environment (.venv)..."
    "$SYS_PY" -m venv .venv >> "$LOG_FILE" 2>&1
else
    echo "[3/6] Using existing .venv environment..."
fi

VENV_PY=".venv/bin/python"
echo "[4/6] Upgrading pip and installing Python dependencies..."
"$VENV_PY" -m pip install --upgrade pip >> "$LOG_FILE" 2>&1
"$VENV_PY" -m pip install -r requirements.txt >> "$LOG_FILE" 2>&1

echo "[5/6] Installing Playwright browser runtime and checking Google Chrome..."
"$VENV_PY" -m playwright install chromium >> "$LOG_FILE" 2>&1
if [[ "$(id -u)" -eq 0 ]]; then
    "$VENV_PY" -m playwright install-deps chromium >> "$LOG_FILE" 2>&1 || true
elif command -v sudo >/dev/null 2>&1; then
    sudo -n "$VENV_PY" -m playwright install-deps chromium >> "$LOG_FILE" 2>&1 || true
fi

if ! "$VENV_PY" -c "from qamar_browser import find_chrome_executable; import sys; sys.exit(0 if find_chrome_executable() else 1)" >/dev/null 2>&1; then
    echo "[NOTICE] Google Chrome was not detected on this Linux system." | tee -a "$LOG_FILE"
    echo "         Exness Web Terminal needs installed Google Chrome for login & anti-bot clearance."
    echo "         Install official Google Chrome (Ubuntu/Debian 64-bit):"
    echo "           wget -qO /tmp/google-chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb"
    echo "           sudo apt install -y /tmp/google-chrome.deb && rm -f /tmp/google-chrome.deb"
    echo "         Fedora/RHEL: sudo dnf install -y https://dl.google.com/linux/direct/google-chrome-stable_current_x86_64.rpm"
fi

echo "[6/6] Verifying installed modules and configuration..."
"$VENV_PY" -c "import tkinter, playwright, yaml, requests, openai, faster_whisper, sounddevice, webrtcvad, numpy, av, edge_tts, ddgs, keyboard, tzdata; from config_loader import load_config; c = load_config('config.yaml'); print('Verified OK:', c['agent_name'])" >> "$LOG_FILE" 2>&1

chmod +x "$APP_DIR"/*.sh 2>/dev/null || true
echo "Setup complete (Linux) - $(date '+%Y-%m-%d %H:%M:%S')" > "setup_done.txt"

echo ""
echo "=================================================="
echo "  Linux Installation Complete! Next Steps:"
echo "=================================================="
echo "  1. Run ./qamar_browser.sh and log into Exness (XAU/USD)."
echo "  2. Run ./run_agent.sh to open the Qamar Panel."
echo "  3. Click 'AI Key' on the panel to save your NVIDIA API key."
echo "  4. (Optional) Run ./make_desktop_icon.sh for a Linux Desktop/Menu launcher."
echo ""
