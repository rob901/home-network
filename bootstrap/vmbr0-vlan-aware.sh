#!/bin/bash
# One-time change on the Proxmox host: make vmbr0 (LAN/management) VLAN-aware
# so VMs can sit directly on a VLAN (e.g. admin) with a tag on their NIC.
#
# Rehearsed on a throwaway bridge first. Findings that shaped this script:
#   - ifreload applies it without dropping the other bridges.
#   - Ports already attached when the bridge flips (the router's tap100i0)
#     keep only VLAN 1, so every tagged network through the router dies until
#     `bridge vlan add ... vid 2-4094` is run (or the VM restarts). Done below.
#   - VMs started later get the right VLANs from Proxmox automatically.
#
# Safety: a dead-man timer restores the old config after 3 minutes unless
# `confirm` is run, so a lockout heals itself. Keyboard + screen on the E5
# are the last resort: `cp /root/interfaces.pre-vlan-aware
# /etc/network/interfaces && ifreload -a`.
#
# Usage (on the E5, as root):
#   vmbr0-vlan-aware.sh check     show the change, touch nothing
#   vmbr0-vlan-aware.sh apply     apply with 3-minute auto-rollback
#   vmbr0-vlan-aware.sh confirm   keep it (cancels the rollback)
#   vmbr0-vlan-aware.sh rollback  restore the previous config now
set -euo pipefail

IF=/etc/network/interfaces
BACKUP=/root/interfaces.pre-vlan-aware
OK=/run/vmbr0-vlan-aware.ok
ROUTER_TAP=tap100i0
TIMEOUT=180

new_config() {
  # Add the two lines after "bridge-fd 0" inside the vmbr0 stanza only.
  awk '
    /^iface /        { inside = ($2 == "vmbr0") }
    { print }
    inside && $1 == "bridge-fd" {
      print "\tbridge-vlan-aware yes"
      print "\tbridge-vids 2-4094"
    }
  ' "$IF"
}

is_aware() { [ "$(cat /sys/class/net/vmbr0/bridge/vlan_filtering)" = 1 ]; }

case "${1:-}" in
check)
  if is_aware; then echo "vmbr0 is already VLAN-aware"; exit 0; fi
  grep -q 'bridge-vlan-aware' <(sed -n '/^iface vmbr0 /,/^$/p' "$IF") &&
    { echo "config already edited but not applied?"; exit 1; }
  diff <(cat "$IF") <(new_config) || true
  echo "ports on vmbr0: $(ls /sys/class/net/vmbr0/brif | tr '\n' ' ')"
  ;;
apply)
  if is_aware; then echo "vmbr0 is already VLAN-aware"; exit 0; fi
  cp -a "$IF" "$BACKUP"
  rm -f "$OK"
  new_config > "$IF.new-vlan" && cat "$IF.new-vlan" > "$IF" && rm -f "$IF.new-vlan"
  # Dead-man timer, detached so it survives this SSH session dying.
  setsid bash -c "sleep $TIMEOUT; [ -e $OK ] || { cp -a $BACKUP $IF; ifreload -a; logger -t vmbr0-vlan 'not confirmed: rolled back'; }" \
    </dev/null >/dev/null 2>&1 &
  if ! ifreload -a; then
    cp -a "$BACKUP" "$IF"; touch "$OK"; ifreload -a || true
    echo "ifreload failed: previous config restored"; exit 1
  fi
  bridge vlan add dev "$ROUTER_TAP" vid 2-4094
  echo "vlan_filtering=$(cat /sys/class/net/vmbr0/bridge/vlan_filtering)"
  for p in nic0 "$ROUTER_TAP" vmbr0; do bridge -c vlan show dev "$p" | tail -n +2; done
  echo "Applied. Verify every network, then run: $0 confirm  (auto-rollback in ${TIMEOUT}s)"
  ;;
confirm)
  touch "$OK"
  echo "Confirmed; rollback cancelled. Backup kept at $BACKUP."
  ;;
rollback)
  cp -a "$BACKUP" "$IF"
  ifreload -a
  echo "Rolled back. vlan_filtering=$(cat /sys/class/net/vmbr0/bridge/vlan_filtering)"
  ;;
*)
  sed -n '2,/^set -euo/p' "$0" | sed '$d'
  exit 1
  ;;
esac
