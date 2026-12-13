#!/usr/bin/env bash
# preview.sh — show the HD60 S picture in a window (not recorded).
# Close it before running ./record.sh: only one program can use the card at a time.
set -euo pipefail
DEV="${1:-}"
if [ -z "$DEV" ]; then
    for d in /sys/class/video4linux/video*; do
        grep -qs "HD60 S" "$d/name" && { DEV="/dev/${d##*/}"; break; }
    done
fi
[ -n "$DEV" ] || { echo "HD60 S not found. Run ./load-driver.sh?"; exit 1; }
exec ffplay -hide_banner -loglevel warning -fflags nobuffer -window_title "HD60 S" \
    -f v4l2 -input_format yuyv422 -i "$DEV"
