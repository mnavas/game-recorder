#!/usr/bin/env bash
# record.sh — record a gaming session from the Elgato HD60 S to a file.
#
#   ./record.sh                 record until you press Ctrl+C (or q)
#   ./record.sh -t 01:30:00     stop automatically after 1 h 30 min
#   ./record.sh -n zelda        name the file  recordings/<date>_zelda.mkv
#
# Options:
#   -t DURATION   stop after DURATION (seconds or HH:MM:SS)
#   -n NAME       add NAME to the file name
#   -q CRF        quality, lower = better/bigger (default 20; 18 near-lossless, 23 smaller)
#   -p PRESET     x264 preset (default veryfast; superfast uses less CPU)
#   -d DEVICE     video device (default: auto-detect the HD60 S)
#   -A            no audio
#
# Records whatever resolution the console sends (e.g. 1080p60), H.264 + AAC
# in .mkv — an .mkv stays playable even if the recording is cut off abruptly.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
OUTDIR="$HERE/recordings"
DURATION="" NAME="" CRF=20 PRESET=veryfast DEV="" AUDIO=1

while getopts "t:n:q:p:d:Ah" opt; do
    case $opt in
        t) DURATION=$OPTARG ;;
        n) NAME=$OPTARG ;;
        q) CRF=$OPTARG ;;
        p) PRESET=$OPTARG ;;
        d) DEV=$OPTARG ;;
        A) AUDIO=0 ;;
        *) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    esac
done

# --- driver + video device ---------------------------------------------------
if [ ! -d /sys/module/hd60s ]; then
    echo "The HD60 S driver isn't loaded. Run ./load-driver.sh first."; exit 1
fi
if [ -z "$DEV" ]; then
    for d in /sys/class/video4linux/video*; do
        if grep -qs "HD60 S" "$d/name"; then DEV="/dev/${d##*/}"; break; fi
    done
fi
[ -n "$DEV" ] || { echo "HD60 S not found. Is it plugged in (USB 3 port + cable)?"; exit 1; }

# Warn if it's on a USB 2 link: no video gets through then.
for u in /sys/bus/usb/devices/*; do
    if grep -qs "Game Capture HD60 S" "$u/product" && [ "$(cat "$u/speed")" != 5000 ]; then
        echo "WARNING: HD60 S is on a USB 2 link ($(cat "$u/speed") Mbit/s): no video will arrive."
        echo "         Use a USB 3 cable/port (the HD60 S's own cable)."
    fi
done

# --- audio source (PipeWire) ---------------------------------------------------
AUDIO_ARGS=()
if [ "$AUDIO" = 1 ]; then
    SRC="$(pw-dump 2>/dev/null | grep -oE '"node.name": "alsa_input\.usb-Elgato[^"]*"' \
           | head -1 | cut -d'"' -f4 || true)"
    if [ -n "$SRC" ]; then
        AUDIO_ARGS=(-thread_queue_size 1024 -f pulse -i "$SRC")
    else
        echo "WARNING: HD60 S audio source not found, recording video only."
        AUDIO=0
    fi
fi

# --- output file ---------------------------------------------------------------
mkdir -p "$OUTDIR"
OUT="$OUTDIR/$(date +%Y-%m-%d_%H-%M-%S)${NAME:+_$NAME}.mkv"

ARGS=(-hide_banner -loglevel warning -stats
      -thread_queue_size 1024 -f v4l2 -input_format yuyv422 -i "$DEV"
      "${AUDIO_ARGS[@]}")
[ -n "$DURATION" ] && ARGS+=(-t "$DURATION")
ARGS+=(-map 0:v)
[ "$AUDIO" = 1 ] && ARGS+=(-map 1:a -c:a aac -b:a 192k)
ARGS+=(-c:v libx264 -preset "$PRESET" -crf "$CRF" -pix_fmt yuv420p "$OUT")

echo "Recording $DEV$([ "$AUDIO" = 1 ] && echo " + HDMI audio") -> $OUT"
echo "Press Ctrl+C (or q) to stop.  If 'frame=' never appears: is the console on?"
echo
trap : INT          # Ctrl+C stops ffmpeg (it finalizes the file); the script carries on
ffmpeg "${ARGS[@]}" || true   # Ctrl+C makes ffmpeg exit non-zero; the file is still fine
trap - INT

echo
if [ -s "$OUT" ]; then
    LEN="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$OUT" | cut -d. -f1)"
    printf 'Saved %s  (%s, %s)\n' "$OUT" "$(du -h "$OUT" | cut -f1)" \
        "$(date -u -d @"${LEN:-0}" +%H:%M:%S)"
else
    rm -f "$OUT"; echo "Nothing was recorded."
fi
