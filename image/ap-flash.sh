#!/usr/bin/env bash
# Flash step 2 for a Cudy WR3000S: from Cudy's signed OpenWrt (192.168.1.1, no
# root password) to our per-AP image. Run after flash step 1 (see README).
#
# Usage: image/ap-flash.sh <apN>          (make ap-flash AP=ap2)
#   1. checks the device model
#   2. backs up the unit-specific flash partitions (calibration, MACs, bootloader)
#      to ~/.config/home-network/backups/<apN>/ and verifies checksums
#   3. uploads build/openwrt-ap/...-<apN>-...-sysupgrade.bin, verifies checksum
#   4. runs `sysupgrade -T` (test only), asks for confirmation, then
#      `sysupgrade -n` (do not keep settings)
# Env: FLASH_YES=1 skips the confirmation prompt.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
AP="${1:?usage: image/ap-flash.sh <apN>}"
source "$ROOT/image/ap/image.conf"

TARGET=192.168.1.1
MODEL_EXPECTED="Cudy WR3000S v1"
IMG="$ROOT/$OUT_DIR/openwrt-${OPENWRT_VERSION}-homenet-${AP}-mediatek-filogic-${PROFILE}-squashfs-sysupgrade.bin"
BACKUP="${HOMENET_BACKUPS:-$HOME/.config/home-network/backups}/$AP"
MGMT_IP=""
for h in $HOSTS; do [ "${h%%=*}" = "$AP" ] && MGMT_IP="${h#*=}"; done
[ -n "$MGMT_IP" ] || { echo "unknown AP '$AP' (known: $HOSTS)" >&2; exit 1; }
[ -f "$IMG" ] || { echo "missing $IMG — run: make ap-image AP=$AP" >&2; exit 1; }

# Cudy's OpenWrt has no root password and a fresh host key on every unit.
dev() {
  ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
      -o ConnectTimeout=5 -o PreferredAuthentications=none,password \
      -o NumberOfPasswordPrompts=0 "root@$TARGET" "$@"
}

echo "== 1/4 device"
model="$(dev 'cat /tmp/sysinfo/model')" || { echo "cannot reach $TARGET (Mac adapter on 192.168.1.10?)" >&2; exit 1; }
release="$(dev '. /etc/openwrt_release; echo $DISTRIB_DESCRIPTION')"
echo "   $model | $release"
[ "$model" = "$MODEL_EXPECTED" ] || { echo "unexpected model (want: $MODEL_EXPECTED)" >&2; exit 1; }
case "$release" in *homenet*|25.*) echo "already on our image?" >&2; exit 1;; esac

echo "== 2/4 backup unit-specific partitions -> $BACKUP"
mkdir -p "$BACKUP" && chmod 700 "$BACKUP"
dev 'cat /proc/mtd' > "$BACKUP/proc_mtd.txt"
: > "$BACKUP/remote.sha256"
# Everything except "ubi" (the OS being replaced).
while read -r mtd name; do
  # </dev/null: keep ssh from eating the loop's input
  dev "cat /dev/${mtd}ro 2>/dev/null || cat /dev/$mtd" </dev/null > "$BACKUP/${mtd}_${name}.bin"
  remote="$(dev "sha256sum /dev/${mtd}ro 2>/dev/null || sha256sum /dev/$mtd" </dev/null | cut -d' ' -f1)"
  local_sum="$(shasum -a 256 "$BACKUP/${mtd}_${name}.bin" | cut -d' ' -f1)"
  [ "$remote" = "$local_sum" ] || { echo "checksum mismatch on $mtd ($name)" >&2; exit 1; }
  echo "$remote  ${mtd}_${name}.bin" >> "$BACKUP/remote.sha256"
  printf '   %-6s %-12s ok\n' "$mtd" "$name"
done < <(awk -F'[: "]+' 'NR>1 && $4 != "ubi" {print $1, $4}' "$BACKUP/proc_mtd.txt")
chmod 600 "$BACKUP"/*

echo "== 3/4 upload $(basename "$IMG")"
dev 'cat > /tmp/homenet.bin' < "$IMG"
want="$(shasum -a 256 "$IMG" | cut -d' ' -f1)"
got="$(dev 'sha256sum /tmp/homenet.bin' | cut -d' ' -f1)"
[ "$want" = "$got" ] || { echo "upload checksum mismatch" >&2; exit 1; }
echo "   checksum ok"

echo "== 4/4 sysupgrade"
dev 'sysupgrade -T /tmp/homenet.bin' >/dev/null || { echo "sysupgrade test FAILED — not flashing" >&2; exit 1; }
echo "   compatibility test passed"
if [ "${FLASH_YES:-}" != 1 ]; then
  read -r -p "   Flash $AP now (settings NOT kept)? [y/N] " ok
  [ "$ok" = y ] || [ "$ok" = Y ] || { echo "aborted, nothing flashed"; exit 1; }
fi
dev '(sleep 1; sysupgrade -n /tmp/homenet.bin >/dev/null 2>&1 &)'
cat <<EOF
   flashing started. Do not unplug. ~3-5 min.

Next: set the Mac adapter to 192.168.109.10 (no router), then:
  ssh-keygen -R $MGMT_IP; ssh -i \$SSH_KEY root@$MGMT_IP
EOF
