#!/usr/bin/env bash
# One-time bootstrap: create a dedicated Proxmox API user + token for OpenTofu.
# Runs ON the Proxmox host. From the Mac:
#   ssh root@192.168.109.2 'bash -s' < bootstrap/create-tofu-token.sh
# Prints the token secret ONCE — save it (it cannot be shown again).
set -euo pipefail

USER_ID="tofu@pve"
ROLE="TofuProvisioner"
TOKEN_NAME="tofu"

# Privileges the bpg/proxmox provider needs. Filtered against what this
# Proxmox version actually supports, so renamed/removed privs don't break it.
WANTED="Datastore.Allocate Datastore.AllocateSpace Datastore.AllocateTemplate Datastore.Audit
Pool.Allocate Pool.Audit SDN.Use Sys.Audit Sys.Console Sys.Modify
VM.Allocate VM.Audit VM.Clone VM.Config.CDROM VM.Config.Cloudinit VM.Config.CPU VM.Config.Disk
VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options VM.Migrate VM.PowerMgmt
VM.GuestAgent.Audit VM.Snapshot VM.Snapshot.Rollback VM.Backup"

AVAILABLE=$(pveum role list --output-format json \
  | python3 -c 'import json,sys; r={x["roleid"]:x for x in json.load(sys.stdin)}; print(r["Administrator"]["privs"].replace(","," "))')

PRIVS=""
for p in $WANTED; do
  if grep -qw -- "$p" <<<"$AVAILABLE"; then PRIVS="$PRIVS,$p"; else echo "skip (not in this PVE version): $p" >&2; fi
done
PRIVS="${PRIVS#,}"

if pveum role list --output-format json | grep -q "\"roleid\":\"$ROLE\""; then
  pveum role modify "$ROLE" --privs "$PRIVS"
else
  pveum role add "$ROLE" --privs "$PRIVS"
fi

pveum user list --output-format json | grep -q "\"userid\":\"$USER_ID\"" \
  || pveum user add "$USER_ID" --comment "OpenTofu automation"

pveum acl modify / --users "$USER_ID" --roles "$ROLE"

if pveum user token list "$USER_ID" --output-format json | grep -q "\"tokenid\":\"$TOKEN_NAME\""; then
  echo "Token $USER_ID!$TOKEN_NAME already exists. To rotate: pveum user token remove $USER_ID $TOKEN_NAME, then re-run." >&2
  exit 0
fi

echo "=== Save this — the secret is shown only once ==="
pveum user token add "$USER_ID" "$TOKEN_NAME" --privsep 0 --output-format json \
  | python3 -c 'import json,sys; t=json.load(sys.stdin); print("PROXMOX_VE_API_TOKEN=" + t["full-tokenid"] + "=" + t["value"])'
