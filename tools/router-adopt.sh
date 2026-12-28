#!/usr/bin/env bash
# The live router alternates between VM 100 and 101 (tools/router-green.sh).
# This points OpenTofu's state (tofu/core) at the VM that is live now, and
# prints its ID. It only changes the state, never a VM. `make plan` runs it.
# Without it, a plan after a swap would start the old router next to the new one.
set -euo pipefail
cd "$(dirname "$0")/.."
PVE=${PVE_HOST:-root@192.168.109.2}
SSH_KEY=${SSH_KEY:-$HOME/.ssh/homenet}
ADDR=proxmox_virtual_environment_vm.router
say() { echo "$*" >&2; }

vms=$(ssh -i "$SSH_KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 "$PVE" "qm list") \
  || { say "Can't ask the E5 which VM is the router; stopping."; exit 1; }
live=$(awk '$2 == "router" {print $1}' <<<"$vms")
case "$live" in
  "")       if grep -qE '^ *10[01] ' <<<"$vms"; then say "VM 100/101 exists but none is named 'router'; stopping."; exit 1; fi
            echo 100; exit 0 ;;                       # first install
  100|101)  ;;
  *)        say "Expected one VM named 'router' (100 or 101), found: $live"; exit 1 ;;
esac
export TF_VAR_router_vm_id=$live
state=$(tofu -chdir=tofu/core state list)
if grep -qx "$ADDR" <<<"$state"; then
  known=$(tofu -chdir=tofu/core state show -no-color "$ADDR" | sed -nE 's/^ *vm_id *= *([0-9]+).*/\1/p')
  [ "$known" = "$live" ] && { echo "$live"; exit 0; }
  say "The live router is VM $live; OpenTofu still has VM $known. Updating its state."
  tofu -chdir=tofu/core state rm "$ADDR" >&2          # tofu keeps a backup of the state
fi
node=$(ssh -i "$SSH_KEY" -o IdentitiesOnly=yes -o BatchMode=yes "$PVE" hostname)
tofu -chdir=tofu/core import "$ADDR" "$node/$live" >&2
echo "$live"
