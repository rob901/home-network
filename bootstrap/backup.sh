#!/bin/bash
# One zip with everything that is NOT in the (public) repo and is needed to
# take the network back from a new laptop: SSH key, age key, secrets, private
# config, AP flash/calibration dumps, .env (Proxmox API token) and the OpenTofu
# state. Restore steps are in RESTORE.txt inside the zip.
#
#   make backup            -> ~/Downloads/files-YYYY-MM-DD-HHMM.zip
#   BACKUP_ZIP=... make backup
#
# The zip holds the keys to everything (unencrypted): upload it to the offline
# location, then delete it from this machine.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
OUT=${BACKUP_ZIP:-$HOME/Downloads/files-$(date +%Y-%m-%d-%H%M).zip}
SSH_KEY=${SSH_KEY:-$HOME/.ssh/homenet}
AGE_KEY=${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}
CONF=$(dirname "${HOMENET_SECRETS:-$HOME/.config/home-network/secrets.sops.yaml}")

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
missing=0

add() {  # add <source> <path in zip>
  if [ -e "$1" ]; then
    mkdir -p "$STAGE/$(dirname "$2")"
    cp -Rp "$1" "$STAGE/$2"
  else
    echo "  missing: $1" >&2
    missing=1
  fi
}

add "$SSH_KEY"                    "home/.ssh/$(basename "$SSH_KEY")"
add "$SSH_KEY.pub"                "home/.ssh/$(basename "$SSH_KEY").pub"
add "$AGE_KEY"                    "home/.config/sops/age/keys.txt"
add "$CONF/secrets.sops.yaml"     "home/.config/home-network/secrets.sops.yaml"
add "$CONF/private.yml"           "home/.config/home-network/private.yml"
add "$CONF/.sops.yaml"            "home/.config/home-network/.sops.yaml"
add "$CONF/backups"               "home/.config/home-network/backups"
# Admin VPN device keys (make vpn-client); only once it exists.
[ -e "$CONF/vpn-clients.sops.yaml" ] && add "$CONF/vpn-clients.sops.yaml" "home/.config/home-network/vpn-clients.sops.yaml"
add "$REPO/.env"                  "repo/.env"
# Android app signing key (make android-key); only once it exists.
for f in android-release.jks android-signing.properties; do
  [ -e "$CONF/$f" ] && add "$CONF/$f" "home/.config/home-network/$f"
done
for stack in core services; do
  for f in terraform.tfstate terraform.tfstate.backup; do
    [ -e "$REPO/tofu/$stack/$f" ] && add "$REPO/tofu/$stack/$f" "repo/tofu/$stack/$f"
  done
done
find "$STAGE" -name .DS_Store -delete

# Sanity: the secrets file must open with the age key going into the zip.
if ! SOPS_AGE_KEY_FILE="$AGE_KEY" sops -d "$CONF/secrets.sops.yaml" >/dev/null 2>&1; then
  echo "secrets.sops.yaml does not decrypt with $AGE_KEY - not writing a backup" >&2
  exit 1
fi

cat > "$STAGE/RESTORE.txt" <<EOF
Backup made $(date '+%Y-%m-%d %H:%M') from repo commit $(git -C "$REPO" rev-parse --short HEAD).

Restore on a new machine (macOS or Linux):
  1. git clone https://github.com/rob901/home-network.git
  2. unzip $(basename "$OUT") -d restore
  3. cp -Rp restore/home/. ~/            # SSH key, age key, secrets, private config
  4. cp -Rp restore/repo/. home-network/ # .env + OpenTofu state
  5. chmod 600 ~/.ssh/$(basename "$SSH_KEY") ~/.config/sops/age/keys.txt
  6. cd home-network && make help
Then delete the restore folder.

Reaching the network: management and admin services answer only over the
admin VPN (the admin Wi-Fi alone no longer reaches them).
  - VPN: make vpn-client NAME=mac   rebuilds the same config from the backed-up
    keys into ~/.config/home-network/vpn/home-mac.conf; import it into
    WireGuard and connect (from the admin Wi-Fi or from outside the house).
    For a phone: make vpn-client NAME=<its peer name> QR=1.
  - No VPN (router down or not built yet): a cable in a management port
    (192.168.109.x).
Not in here: the Proxmox root password (password manager).
EOF

mkdir -p "$(dirname "$OUT")"
rm -f "$OUT"
(cd "$STAGE" && zip -q -r -X "$OUT" .)
chmod 600 "$OUT"
echo "wrote $OUT ($(du -h "$OUT" | cut -f1)):"
unzip -Z1 "$OUT" | grep -v '/$' | sed 's/^/  /'
[ "$missing" = 0 ] || echo "WARNING: some files were missing (above)" >&2
echo "Upload it to the offline location, then delete it here."
