#!/usr/bin/env bash
# Print each Wi-Fi network name with its passphrase, for joining devices.
# Reads secrets.sops.yaml + private.yml (both outside the repo). Prints to YOUR
# terminal only — don't paste the output anywhere.
#   make wifi-passwords
set -euo pipefail
: "${HOMENET_SECRETS:?}" "${HOMENET_PRIVATE:?}"
export SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}"

secret() { sops -d --extract "[\"$1\"]" "$HOMENET_SECRETS" 2>/dev/null || echo "(missing: $1)"; }
ssid_from_private() { sed -nE "/^wifi_ssids:/,/^[^ ]/ s/^  $1: *(.*)$/\1/p" "$HOMENET_PRIVATE"; }

printf '%-16s %-10s %s\n' "SSID" "NETWORK" "PASSWORD"
for net in internal guest lab; do
  printf '%-16s %-10s %s\n' "$(ssid_from_private "$net")" "$net" "$(secret "${net}_wifi_password")"
done
printf '%-16s %-10s %s   (hidden: add manually, security WPA3 Personal)\n' \
  "$(secret admin_ssid)" "admin" "$(secret admin_wifi_password)"
