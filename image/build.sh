#!/usr/bin/env bash
# Build a custom OpenWrt image with the official Image Builder (Docker).
#
# Usage: image/build.sh <image> [host]
#   image/build.sh router          (make image)      -> router VM disk
#   image/build.sh ap ap1          (make ap-image AP=ap1)
#
# Each image is a directory image/<image>/ with:
#   image.conf   OPENWRT_VERSION, IB_IMAGE, PROFILE, PACKAGES, OUT_DIR, ...
#   files/       overlay copied into the image (uci-defaults first-boot scripts)
#
# Per-host images (APs): image.conf defines HOSTS="name=ip ...". Placeholders
# @HOSTNAME@ and @MGMT_IP@ in files/etc/uci-defaults/* are filled in per host.
#
# Env: SSH_PUBKEY  public key to authorize for root (default: ${SSH_KEY}.pub, from .env)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAME="${1:?usage: image/build.sh <image> [host]}"
HOST="${2:-}"
DIR="$ROOT/image/$NAME"
[ -f "$DIR/image.conf" ] || { echo "no such image: $DIR/image.conf" >&2; exit 1; }

ROOTFS_PARTSIZE="" POST_BUILD="" HOSTS=""
# shellcheck source=router/image.conf
source "$DIR/image.conf"

SSH_PUBKEY="${SSH_PUBKEY:-${SSH_KEY:-$HOME/.ssh/id_ed25519}.pub}"
[ -f "$SSH_PUBKEY" ] || { echo "missing $SSH_PUBKEY" >&2; exit 1; }

# Resolve per-host values
EXTRA_NAME=homenet
if [ -n "$HOSTS" ]; then
  [ -n "$HOST" ] || { echo "image '$NAME' is per-host; pass one of: $HOSTS" >&2; exit 1; }
  MGMT_IP=""
  for h in $HOSTS; do [ "${h%%=*}" = "$HOST" ] && MGMT_IP="${h#*=}"; done
  [ -n "$MGMT_IP" ] || { echo "unknown host '$HOST' (known: $HOSTS)" >&2; exit 1; }
  EXTRA_NAME="homenet-$HOST"
fi

OUT="$ROOT/$OUT_DIR"
STAGE="$ROOT/build/stage/$NAME${HOST:+-$HOST}"
LOG="$ROOT/build/image-$NAME${HOST:+-$HOST}.log"

# Stage overlay files: repo files + build-time SSH key (not committed).
rm -rf "$STAGE" && mkdir -p "$STAGE" "$OUT"
cp -R "$DIR/files/." "$STAGE/"
mkdir -p "$STAGE/etc/dropbear"
cp "$SSH_PUBKEY" "$STAGE/etc/dropbear/authorized_keys"
# Staged readable: on Linux docker the container's build user is not the
# file owner and could not read a 700 folder (on the Mac, file sharing hid
# this). The device locks it down itself at first boot.
chmod 755 "$STAGE/etc/dropbear"
chmod 644 "$STAGE/etc/dropbear/authorized_keys"
mkdir -p "$STAGE/etc/uci-defaults"
printf '%s\n' 'chmod 700 /etc/dropbear' 'chmod 600 /etc/dropbear/authorized_keys' 'exit 0' \
  > "$STAGE/etc/uci-defaults/05-dropbear-perms"
if [ -n "$HOST" ]; then
  sed -i.bak -e "s/@HOSTNAME@/$HOST/g" -e "s/@MGMT_IP@/$MGMT_IP/g" "$STAGE"/etc/uci-defaults/*
  rm -f "$STAGE"/etc/uci-defaults/*.bak
fi
if grep -q '@[A-Z_]*@' "$STAGE"/etc/uci-defaults/*; then
  echo "unfilled placeholder in uci-defaults" >&2; exit 1
fi
chmod 755 "$STAGE/etc/uci-defaults/"*

PKGS="$(echo "$PACKAGES" | tr -s '[:space:]' ' ')"
echo "Building $NAME${HOST:+ ($HOST, $MGMT_IP)}: OpenWrt $OPENWRT_VERSION, profile $PROFILE"
echo "Packages: $PKGS"
echo "Full log: $LOG   (follow with: tail -f ${LOG#"$ROOT"/})"

# The container runs as 'buildbot'; let it write to the output dir.
chmod 777 "$OUT"

# --init reaps child processes so the container exits promptly when make finishes.
# --ulimit: Debian's docker gives containers an open-file limit of ~1 billion;
# the Image Builder's fakeroot then spins for hours closing every possible
# file handle ("Building package index..." never ends; seen 2026-12-18).
set +e
docker run --rm --init --ulimit nofile=65536:65536 --platform linux/amd64 \
  -v "$STAGE:/files:ro" \
  -v "$OUT:/out" \
  "$IB_IMAGE" \
  make image \
    PROFILE="$PROFILE" \
    PACKAGES="$PKGS" \
    FILES=/files \
    BIN_DIR=/out \
    ${ROOTFS_PARTSIZE:+ROOTFS_PARTSIZE="$ROOTFS_PARTSIZE"} \
    EXTRA_IMAGE_NAME="$EXTRA_NAME" \
  2>&1 | tee "$LOG" | grep --line-buffered -iE "^(Building images|Calculating|Downloading|Installing|Configuring)|error|too big"
rc=${PIPESTATUS[0]}
set -e
[ "$rc" -eq 0 ] || { echo "Image Builder failed (exit $rc) — see $LOG" >&2; exit 1; }

echo
echo "Output ($OUT_DIR):"
ls -lh "$OUT" | grep -- "$EXTRA_NAME" || ls -lh "$OUT"

if [ -n "$POST_BUILD" ]; then "$ROOT/$POST_BUILD"; fi
