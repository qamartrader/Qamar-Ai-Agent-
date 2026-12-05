#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="$APP_DIR/run_agent.sh"
ICON="$APP_DIR/logo.png"

chmod +x "$APP_DIR"/*.sh 2>/dev/null || true

DESKTOP_DIR="${XDG_DESKTOP_DIR:-$HOME/Desktop}"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS_DIR"

DESKTOP_CONTENT="[Desktop Entry]
Version=1.0
Type=Application
Name=Trading Agent (Qamar AI FX)
Comment=Qamar AI agent FX - XAU/USD Exness Web Terminal
Exec=/bin/bash \"$TARGET\"
Path=$APP_DIR
Icon=$ICON
Terminal=true
StartupNotify=true
Categories=Office;Finance;
"

APP_ENTRY="$APPS_DIR/qamar-ai-agent-fx.desktop"
printf '%s' "$DESKTOP_CONTENT" > "$APP_ENTRY"
chmod +x "$APP_ENTRY"
echo "Application menu launcher created: $APP_ENTRY"

if [[ -d "$DESKTOP_DIR" ]]; then
    DESK_ENTRY="$DESKTOP_DIR/Qamar-AI-Agent-FX.desktop"
    printf '%s' "$DESKTOP_CONTENT" > "$DESK_ENTRY"
    chmod +x "$DESK_ENTRY"
    if command -v gio >/dev/null 2>&1; then
        gio set "$DESK_ENTRY" metadata::trusted true 2>/dev/null || true
    fi
    echo "Desktop shortcut created: $DESK_ENTRY"
else
    echo "Desktop folder not found ($DESKTOP_DIR); skipped desktop copy."
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" 2>/dev/null || true
fi
