#!/usr/bin/env bash
# Convert the Image Builder output (.img.gz) into a qcow2 that Proxmox can
# import as a VM disk. Runs qemu-img in a small native Alpine container.
# Usage: image/convert.sh   (called by build.sh; also: make image-convert)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=openwrt-router.conf
source "$ROOT/image/openwrt-router.conf"

OUT="$ROOT/build/openwrt"
SRC="openwrt-${OPENWRT_VERSION}-homenet-x86-64-generic-ext4-combined-efi.img.gz"
DST="openwrt-router-${OPENWRT_VERSION}.qcow2"

[ -f "$OUT/$SRC" ] || { echo "missing $OUT/$SRC — run make image first" >&2; exit 1; }

docker run --rm -v "$OUT:/work" -w /work alpine:3 sh -euc "
  apk add --no-cache -q qemu-img
  # gunzip exits 2 on 'trailing garbage' (harmless image metadata) — tolerate it
  gunzip -c '$SRC' > /tmp/router.img || [ \$? -eq 2 ]
  qemu-img convert -f raw -O qcow2 /tmp/router.img '$DST'
  qemu-img info '$DST' | grep -E 'virtual size|disk size'
"
echo "Ready: build/openwrt/$DST"
