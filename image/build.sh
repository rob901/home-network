#!/usr/bin/env bash
# Build the custom OpenWrt router image with the official Image Builder (Docker).
# Usage: image/build.sh            (or: make image)
# Env:   SSH_PUBKEY  public key to authorize for root (default: ${SSH_KEY}.pub, from .env)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=openwrt-router.conf
source "$ROOT/image/openwrt-router.conf"

SSH_PUBKEY="${SSH_PUBKEY:-${SSH_KEY:-$HOME/.ssh/id_ed25519}.pub}"
OUT="$ROOT/build/openwrt"
STAGE="$ROOT/build/stage/files"

[ -f "$SSH_PUBKEY" ] || { echo "missing $SSH_PUBKEY" >&2; exit 1; }

# Stage overlay files: repo files + build-time SSH key (not committed).
rm -rf "$ROOT/build/stage" && mkdir -p "$STAGE" "$OUT"
cp -R "$ROOT/image/files/." "$STAGE/"
mkdir -p "$STAGE/etc/dropbear"
cp "$SSH_PUBKEY" "$STAGE/etc/dropbear/authorized_keys"
chmod 700 "$STAGE/etc/dropbear"
chmod 600 "$STAGE/etc/dropbear/authorized_keys"
chmod 755 "$STAGE/etc/uci-defaults/"*

PKGS="$(echo "$PACKAGES" | tr -s '[:space:]' ' ')"
echo "Building OpenWrt $OPENWRT_VERSION ($PROFILE), rootfs ${ROOTFS_PARTSIZE}MB"
echo "Packages: $PKGS"

# The container runs as 'buildbot'; let it write to the output dir.
chmod 777 "$OUT"

LOG="$ROOT/build/image.log"
echo "Full log: $LOG   (follow with: tail -f build/image.log)"

# --init reaps child processes so the container exits promptly when make finishes
set +e
docker run --rm --init --platform linux/amd64 \
  -v "$ROOT/build/stage/files:/files:ro" \
  -v "$OUT:/out" \
  "$IB_IMAGE" \
  make image \
    PROFILE="$PROFILE" \
    PACKAGES="$PKGS" \
    FILES=/files \
    BIN_DIR=/out \
    ROOTFS_PARTSIZE="$ROOTFS_PARTSIZE" \
    EXTRA_IMAGE_NAME=homenet \
  2>&1 | tee "$LOG" | grep --line-buffered -iE "^(Building images|Calculating|Downloading|Installing|Configuring)|error"
rc=${PIPESTATUS[0]}
set -e
[ "$rc" -eq 0 ] || { echo "Image Builder failed (exit $rc) — see $LOG" >&2; exit 1; }

echo
echo "Output:"
ls -lh "$OUT"/*combined-efi* 2>/dev/null || ls -lh "$OUT"

"$ROOT/image/convert.sh"
