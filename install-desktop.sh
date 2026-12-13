#!/usr/bin/env bash
# install-desktop.sh — add Game Recorder to the GNOME app grid (your user only).
#   ./install-desktop.sh            install / update
#   ./install-desktop.sh --remove   remove it again
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ID=io.github.mnavas.GameRecorder
APPS="$HOME/.local/share/applications"
ICONS="$HOME/.local/share/icons/hicolor/scalable/apps"

if [ "${1:-}" = "--remove" ]; then
    rm -f "$APPS/$ID.desktop" "$ICONS/$ID.svg"
    echo "Removed."
    exit 0
fi
mkdir -p "$APPS" "$ICONS"
cp "$HERE/assets/$ID.svg" "$ICONS/$ID.svg"
cat > "$APPS/$ID.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Game Recorder
GenericName=Capture card recorder
Comment=Record and stream from the Elgato HD60 S
Exec="$HERE/game-recorder"
Icon=$ID
Terminal=false
Categories=AudioVideo;Video;Recorder;
Keywords=elgato;capture;record;stream;twitch;youtube;game;
StartupNotify=true
DBusActivatable=false
Actions=record;marker;

[Desktop Action record]
Name=Start / stop recording
Exec="$HERE/game-recorder" --toggle-record

[Desktop Action marker]
Name=Add marker
Exec="$HERE/game-recorder" --marker
DESKTOP
gtk-update-icon-cache -q -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
update-desktop-database -q "$APPS" 2>/dev/null || true
echo "Installed: look for “Game Recorder” in your apps."
