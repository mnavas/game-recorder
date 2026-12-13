#!/usr/bin/env bash
# secureboot-sign.sh — sign the HD60 S driver so it loads with Secure Boot ON.
#
# Run in a terminal:   ./secureboot-sign.sh
#   1. Creates a Machine Owner Key (MOK) once, at /var/lib/shim-signed/mok/
#      (the standard Ubuntu location, also reused by DKMS later).
#   2. Signs drivers/hd60s-linux-driver/hd60s.ko with it.
#   3. If the key isn't enrolled yet, queues it with mokutil — you'll be asked
#      to invent a ONE-TIME password; you type it once more after the reboot.
#
# Re-run it after rebuilding the module (e.g. after a kernel update): it skips
# steps that are already done and just re-signs.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
KO="$HERE/drivers/hd60s-linux-driver/hd60s.ko"
MOKDIR=/var/lib/shim-signed/mok
PRIV="$MOKDIR/MOK.priv"
DER="$MOKDIR/MOK.der"
SIGN="/usr/src/linux-headers-$(uname -r)/scripts/sign-file"

[ -f "$KO" ]   || { echo "Module not built: run 'make' in drivers/hd60s-linux-driver first."; exit 1; }
[ -x "$SIGN" ] || { echo "sign-file not found at $SIGN (kernel headers missing?)"; exit 1; }

# 1. Key (once)
if sudo test -f "$PRIV" && sudo test -f "$DER"; then
    echo "[1/3] Using existing key in $MOKDIR"
else
    echo "[1/3] Creating Machine Owner Key in $MOKDIR"
    sudo mkdir -p "$MOKDIR"
    sudo openssl req -new -x509 -newkey rsa:2048 -nodes -days 36500 -outform DER \
        -keyout "$PRIV" -out "$DER" \
        -subj "/CN=$(hostname) module signing key/" \
        -addext "extendedKeyUsage=codeSigning,1.3.6.1.4.1.2312.16.1.2"
    sudo chmod 600 "$PRIV"
fi

# 2. Sign
echo "[2/3] Signing $(basename "$KO")"
sudo "$SIGN" sha256 "$PRIV" "$DER" "$KO"
sudo chown "$(id -u):$(id -g)" "$KO"
modinfo "$KO" | grep -E '^signer' || { echo "Signing failed"; exit 1; }

# 3. Enroll (once)
if mokutil --test-key "$DER" 2>&1 | grep -q "already enrolled"; then
    echo "[3/3] Key already enrolled. You're done: run ./load-driver.sh"
else
    echo "[3/3] Queuing key for enrollment. Pick a short one-time password:"
    sudo mokutil --import "$DER"
    cat <<'EOF'

Now REBOOT. A blue "MOK management" screen appears before Ubuntu starts:
  Enroll MOK  ->  Continue  ->  Yes  ->  type the one-time password  ->  Reboot
(Don't wait too long on that screen: it times out after a few seconds and
skips enrollment. If you miss it, re-run this script and reboot again.)

After the reboot, plug in the HD60 S and run ./load-driver.sh
EOF
fi
