#!/usr/bin/env bash
# load-driver.sh — load the signed HD60 S driver and show the new capture device.
# Needed after every reboot (until/unless the module is installed system-wide).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
KO="$HERE/drivers/hd60s-linux-driver/hd60s.ko"

if [ -d /sys/module/hd60s ]; then
    echo "hd60s driver already loaded."
else
    [ -f "$KO" ] || { echo "Driver not built: run 'make -C drivers/hd60s-linux-driver'"; exit 1; }
    if mokutil --sb-state 2>/dev/null | grep -q "SecureBoot enabled" \
       && [ -z "$(modinfo -F signer "$KO")" ]; then
        echo "Secure Boot is on and the driver isn't signed: run ./secureboot-sign.sh"; exit 1
    fi
    sudo modprobe -a v4l2-dv-timings videodev videobuf2-vmalloc videobuf2-v4l2 snd-pcm
    sudo insmod "$KO"
    sleep 2
fi

echo
echo "Capture devices:"
for d in /sys/class/video4linux/video*; do
    printf '  /dev/%s -> %s\n' "${d##*/}" "$(cat "$d/name")"
done
