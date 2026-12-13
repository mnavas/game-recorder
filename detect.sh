#!/usr/bin/env bash
# detect.sh — show capture video devices, their formats, and audio sources.
# Uses only tools already on this machine (ffmpeg, PipeWire's wpctl, arecord if present).
set -euo pipefail

bold() { printf '\033[1m%s\033[0m\n' "$*"; }

bold "=== Video capture devices (/dev/video*) ==="
found_capture=0
for dev in /dev/video*; do
    [ -e "$dev" ] || continue
    idx="${dev##*video}"
    name="$(cat "/sys/class/video4linux/video${idx}/name" 2>/dev/null || echo '?')"
    tag=""
    case "$name" in
        *[Ii]ntegrated*|*[Ww]ebcam*) tag="  <- built-in webcam (not the Elgato)";;
        *[Ee]lgato*|*[Gg]ame*[Cc]apture*|*[Cc]am[Ll]ink*) tag="  <- looks like an Elgato!"; found_capture=1;;
    esac
    printf '  %s : %s%s\n' "$dev" "$name" "$tag"
done
echo

bold "=== Supported formats per device ==="
for dev in /dev/video*; do
    [ -e "$dev" ] || continue
    echo "--- $dev ---"
    ffmpeg -hide_banner -f v4l2 -list_formats all -i "$dev" 2>&1 \
        | grep -E 'Raw|Compressed' || echo "  (could not read formats — device busy or no permission)"
done
echo

bold "=== Audio sources (PipeWire via wpctl) ==="
if command -v wpctl >/dev/null 2>&1; then
    wpctl status 2>/dev/null | sed -n '/Sources:/,/Source endpoints:/p' | sed 's/^/  /'
else
    echo "  wpctl not found"
fi
echo

if command -v arecord >/dev/null 2>&1; then
    bold "=== ALSA capture cards (arecord -l) ==="
    arecord -l 2>/dev/null | sed 's/^/  /'
    echo
fi

bold "Tip:"
echo "  - The Elgato HDMI audio usually shows up as its own source above."
echo "  - Note the video device path (e.g. /dev/video2) and the audio source name,"
echo "    then run:   ./record.sh -d /dev/video2 -a <audio-source-name>"
