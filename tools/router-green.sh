#!/usr/bin/env bash
# Blue/green router change on the E5. Blue = the live router VM (100); green =
# a copy (101) that is upgraded and tested off to the side, then swapped in.
#
#   tools/router-green.sh clean      delete the last fallback (only if it isn't the live router)
#   tools/router-green.sh create     snapshot blue, clone green, isolate it, start it
#   tools/router-green.sh ssh [cmd]  shell on green (through the E5)
#   tools/router-green.sh upgrade    sysupgrade green to build/openwrt's image (keeps config)
#   make router-green                apply the router config + the app's commands to green
#   tools/router-green.sh compare    is anything the live router has missing on green?
#   tools/router-green.sh flip       green goes live, blue is kept as the fallback
#                                    (the E5 goes back to blue by itself if the
#                                    house isn't back in 3 min)
#   tools/router-green.sh flip 900   same, and also back to blue unless `confirm` follows
#                                    within 900 s (`reject`: back right away; `result`:
#                                    how it went). The update runner uses this.
#   tools/router-green.sh rollback   back to blue
#   (tofu/core finds the new VM ID by itself: tools/router-adopt.sh)
#   tools/router-green.sh status     where each VM is plugged in
#
# While green is being tested it never touches the live networks:
#   net0 (inside, all VLANs) -> vmbr9, a temporary bridge with no ports
#   net1 (internet side)     -> the admin Wi-Fi VLAN, so a laptop there can
#                               reach it "from outside" (gets a DHCP address)
#   net2 (servers)           -> unplugged
# The E5 reaches green's inside address through a network namespace on vmbr9
# (192.168.109.3), which also stands in for "a management service" in tests.
# vmbr9 and the namespace are not saved: an E5 reboot removes them.
set -euo pipefail

PVE=${PVE:-root@192.168.109.2}
SSH_KEY=${SSH_KEY:-$HOME/.ssh/homenet}
# Blue = the VM named "router" (the live one); green = the other of 100/101.
# After a flip the old blue is named "router-blue"; rollback goes back to it.
BLUE=${BLUE:-}
GREEN=${GREEN:-}
SNAP=${SNAP:-pre-green}
NS=green
VER=$(sed -n 's/^OPENWRT_VERSION=//p' "$(dirname "$0")/../image/router/image.conf")
IMAGE=${IMAGE:-build/openwrt/openwrt-$VER-homenet-x86-64-generic-ext4-combined-efi.img.gz}
PRIVATE=${HOMENET_PRIVATE:-$HOME/.config/home-network/private.yml}

pve() { ssh -i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=10 "$PVE" "$@"; }
green_ssh() {
  ssh -i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=10 \
    -o ProxyCommand="ssh -i $SSH_KEY -o BatchMode=yes $PVE ip netns exec $NS nc %h %p" \
    root@192.168.109.1 "$@"
}

# The admin Wi-Fi VLAN lives in private.yml only.
admin_vlan() {
  local py
  py=$(head -1 "$(command -v ansible)" | sed 's/^#! *//')
  "$py" -I -c 'import sys,yaml
for n in yaml.safe_load(open(sys.argv[1]))["private_networks"]:
    if n.get("ssid") and n["name"] == "admin": print(n["vlan"])' "$PRIVATE"
}

isolate() {  # temporary bridge + namespace on the E5 (idempotent)
  pve "set -e
    ip link show vmbr9 >/dev/null 2>&1 || { ip link add vmbr9 type bridge; ip link set vmbr9 up; }
    ip netns list | grep -qw $NS || ip netns add $NS
    if ! ip link show veth-$NS >/dev/null 2>&1; then
      ip link add veth-$NS type veth peer name veth-$NS-ns
      ip link set veth-$NS-ns netns $NS
      ip link set veth-$NS master vmbr9 up
      ip -n $NS addr add 192.168.109.3/24 dev veth-$NS-ns
      ip -n $NS link set veth-$NS-ns up
      ip -n $NS link set lo up
    fi
    ip -n $NS route replace default via 192.168.109.1   # replies to VPN clients"
}

vm_named() { pve "qm list" | awk -v n="$1" '$2 == n {print $1}'; }
pick() {  # sets BLUE/GREEN unless given in the environment
  if [ "${1:-}" = rollback ]; then
    : "${GREEN:=$(vm_named router)}" "${BLUE:=$(vm_named router-blue)}"
  else
    : "${BLUE:=$(vm_named router)}"
    : "${GREEN:=$([ "$BLUE" = 100 ] && echo 101 || echo 100)}"
  fi
  [ -n "$BLUE" ] && [ -n "$GREEN" ] || { echo "Couldn't work out blue/green (blue=$BLUE green=$GREEN)" >&2; exit 1; }
  echo "blue (live) = VM $BLUE, green = VM $GREEN"
}

case "${1:-}" in
  clean|create|flip|rollback|status) pick "$1" ;;
esac
case "${1:-}" in
  clean)
    # Only ever the other one of VM 100/101, and only when its name says it is a
    # leftover (router-blue / router-green) and the live router is running.
    [[ "$BLUE $GREEN" =~ ^(100\ 101|101\ 100)$ ]] || { echo "Not cleaning: blue=$BLUE green=$GREEN" >&2; exit 1; }
    [ "$(pve "qm status $BLUE")" = "status: running" ] || { echo "The live router (VM $BLUE) isn't running; not cleaning." >&2; exit 1; }
    name=$(pve "qm list" | awk -v id="$GREEN" '$1 == id {print $2}')
    case "$name" in
      "") echo "No fallback to delete." ;;
      router-blue)
        [ "$(pve "qm status $GREEN")" = "status: stopped" ] || { echo "VM $GREEN (router-blue) is running; not deleting it." >&2; exit 1; }
        echo "Deleting the last fallback, VM $GREEN"; pve "qm destroy $GREEN --purge 1 >/dev/null" ;;
      router-green)
        echo "Deleting the unused copy, VM $GREEN"; pve "qm stop $GREEN --skiplock 1; qm destroy $GREEN --purge 1 >/dev/null" ;;
      *) echo "VM $GREEN is '$name', not a router copy; not touching it." >&2; exit 1 ;;
    esac
    if pve "qm listsnapshot $BLUE" | grep -qw "$SNAP"; then pve "qm delsnapshot $BLUE $SNAP"; fi
    ;;
  compare)
    isolate
    tmp=$(mktemp -d)
    state=$(cat "$(dirname "$0")/router-state.sh")
    for try in 1 2 3 4; do   # services may still be starting on green
      ssh -i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=10 root@192.168.109.1 "$state" | sort > "$tmp/live"
      green_ssh "$state" | sort > "$tmp/green"
      [ -s "$tmp/live" ] && [ -s "$tmp/green" ] || { echo "Couldn't read both routers" >&2; exit 1; }
      missing=$(comm -23 "$tmp/live" "$tmp/green" | grep -v '^cfg ' || true)
      [ -z "$missing" ] && break
      [ "$try" = 4 ] || sleep 10
    done
    # Different settings are not an error: the repo may be ahead of the live router.
    diffcfg=$(comm -13 "$tmp/live" "$tmp/green" | awk '$1 == "cfg" {print $2}' | tr '\n' ' ')
    [ -z "$diffcfg" ] || echo "NOTE: settings that differ from the live router: $diffcfg"
    [ -z "$missing" ] || { echo "Missing or different on green:"; echo "$missing"; exit 1; }
    echo "Green has everything the live router has."
    ;;
  confirm|reject)
    pve "touch /run/router-flip.$1"
    ;;
  result)
    pve "grep -E '^(RESULT|WAITING)' /root/router-flip.log | tail -1"
    ;;
  create)
    vlan=$(admin_vlan); [ -n "$vlan" ] || { echo "admin VLAN not found in private.yml" >&2; exit 1; }
    pve "qm status $GREEN" >/dev/null 2>&1 && { echo "VM $GREEN already exists" >&2; exit 1; }
    isolate
    echo "Snapshot of blue ($BLUE): $SNAP"
    pve "qm listsnapshot $BLUE | grep -qw $SNAP || qm snapshot $BLUE $SNAP --description 'before blue/green'"
    echo "Cloning green ($GREEN) from the snapshot (full copy)..."
    pve "qm clone $BLUE $GREEN --name router-green --full 1 --snapname $SNAP --storage local-lvm >/dev/null"
    pve "qm set $GREEN --description 'OpenWrt $VER router (blue/green copy of VM $BLUE). Managed by OpenTofu (tofu/core) + Ansible.' --onboot 0 --net0 virtio,bridge=vmbr9 --net1 virtio,bridge=vmbr0,tag=$vlan --net2 virtio,bridge=vmbr9,link_down=1 >/dev/null"
    pve "qm start $GREEN"
    echo "Green started. Waiting for it to answer..."
    for _ in $(seq 1 30); do green_ssh true 2>/dev/null && { echo "Green is up."; exit 0; }; sleep 5; done
    echo "Green didn't answer within 150 s (check: qm terminal $GREEN on the E5)" >&2; exit 1
    ;;
  ssh)
    shift; isolate; green_ssh "$@"
    ;;
  upgrade)
    [ -f "$IMAGE" ] || { echo "No image at $IMAGE (make image)" >&2; exit 1; }
    isolate
    echo "Copying $(basename "$IMAGE") to green..."
    green_ssh "cat > /tmp/sysupgrade.img.gz" < "$IMAGE"
    green_ssh "sysupgrade -T /tmp/sysupgrade.img.gz" || { echo "Image check failed" >&2; exit 1; }
    echo "Upgrading green (keeps its settings); it reboots..."
    green_ssh "sysupgrade /tmp/sysupgrade.img.gz" || true
    sleep 30
    for _ in $(seq 1 30); do green_ssh true 2>/dev/null && { green_ssh "grep DISTRIB_DESCRIPTION /etc/openwrt_release; apk list --installed 2>/dev/null | grep -c wireguard"; echo "Green is back. Next: make router-green"; exit 0; }; sleep 5; done
    echo "Green didn't come back within 3 min (check: qm terminal $GREEN on the E5)" >&2; exit 1
    ;;
  flip|rollback)
    # Runs ON the E5, detached: the laptop loses its connection mid-way.
    # flip:     green takes blue's bridges + hardware addresses (the modem
    #           knows the WAN one); blue is stopped and kept as the fallback.
    #           If the house isn't back in 3 min, it rolls back by itself.
    # rollback: stop green, start blue again (blue is unchanged).
    # With a number of seconds, the flip must also be confirmed: that covers a
    # router that answers the E5 but fails for everyone else.
    confirm=${2:-0}
    [[ "$confirm" =~ ^[0-9]+$ ]] || { echo "usage: $0 flip [seconds to confirm]" >&2; exit 1; }
    pve "rm -f /root/router-$1.log /run/router-flip.confirm /run/router-flip.reject"
    pve "cat > /root/router-$1.sh" <<EOF
#!/bin/sh
exec >/root/router-$1.log 2>&1
set -x
back() { for i in \$(seq 1 36); do ping -c1 -W2 192.168.109.1 >/dev/null && ping -c1 -W2 1.1.1.1 >/dev/null && return 0; sleep 5; done; return 1; }
to_blue() {
  qm stop $GREEN --skiplock 1
  qm set $GREEN --onboot 0 --name router-green
  qm set $BLUE --onboot 1 --name router
  qm start $BLUE
  back && echo "RESULT: blue is live again" || echo "RESULT: blue started but the house is not back - check the console"
}
if [ "$1" = flip ]; then
  m() { qm config $BLUE | sed -nE "s/^net\$1: virtio=([0-9A-Fa-f:]+),.*/\\1/p"; }
  M0=\$(m 0); M1=\$(m 1); M2=\$(m 2)
  [ -n "\$M0" ] && [ -n "\$M1" ] && [ -n "\$M2" ] || { echo "RESULT: couldn't read blue's addresses; nothing changed"; exit 1; }
  qm shutdown $GREEN --timeout 60 || qm stop $GREEN
  qm set $GREEN --net0 virtio=\$M0,bridge=vmbr0,firewall=0 --net1 virtio=\$M1,bridge=vmbr1,firewall=0 \\
                --net2 virtio=\$M2,bridge=vmbr2,firewall=0 --onboot 1 --startup order=1,up=30 --name router
  qm shutdown $BLUE --timeout 60 || qm stop $BLUE
  qm set $BLUE --onboot 0 --name router-blue
  qm start $GREEN
  confirmed() {
    [ $confirm -gt 0 ] || return 0
    echo "WAITING: green is up, not confirmed yet"
    for i in \$(seq 1 $((confirm / 3))); do
      [ -e /run/router-flip.reject ] && return 1
      [ -e /run/router-flip.confirm ] && return 0
      sleep 3
    done
    return 1
  }
  if back && confirmed; then echo "RESULT: green is live"; else echo "green is not good - going back to blue"; to_blue; fi
else
  to_blue
fi
EOF
    pve "chmod 700 /root/router-$1.sh; setsid /root/router-$1.sh $1 </dev/null >/dev/null 2>&1 &"
    echo "Started on the E5. The house is offline for about a minute."
    echo "Afterwards: ssh root@192.168.109.2 cat /root/router-$1.log | grep RESULT"
    ;;
  status)
    pve "for v in $BLUE $GREEN; do echo \"VM \$v: \$(qm status \$v 2>/dev/null)\"; qm config \$v 2>/dev/null | grep -E '^(name|onboot|net[0-9])' | sed -E 's/virtio=[0-9A-F:]+,//'; done; qm listsnapshot $BLUE"
    ;;
  *)
    sed -n '2,29p' "$0"; exit 1
    ;;
esac
