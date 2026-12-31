#!/usr/bin/env bash
# One-time: the suricata VM's two logins, into the encrypted secrets file.
#   ntfy_suricata_*           post recaps to the alert topic
#   metrics_push_suricata_*   push its stats to the Mac mini
# Never prints a secret. Safe to re-run: only missing pieces are created.
set -euo pipefail

export SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}"
SECRETS="${HOMENET_SECRETS:-$HOME/.config/home-network/secrets.sops.yaml}"
DIR="$(dirname "$SECRETS")"
FILE="$(basename "$SECRETS")"
[ -f "$SECRETS" ] || { echo "run make secrets-init first" >&2; exit 1; }
for t in htpasswd sops; do command -v "$t" >/dev/null || { echo "missing: $t" >&2; exit 1; }; done

umask 077
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
present="$(cd "$DIR" && sops --decrypt "$FILE" | sed -nE 's/^([a-z_0-9]+):.*/\1/p')"
put() { python3 -c 'import json,sys; print(json.dumps(open(sys.argv[1]).read()))' "$2" \
          | (cd "$DIR" && sops set --value-stdin "$FILE" "[\"$1\"]"); echo "Added secret: $1"; }

for login in ntfy_suricata metrics_push_suricata; do
  # Both or neither: a hash without its password is useless.
  if ! grep -qx "${login}_password" <<<"$present" || ! grep -qx "${login}_hash" <<<"$present"; then
    (set +o pipefail; LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32) > "$TMP/pw"
    htpasswd -niBC 10 x < "$TMP/pw" | head -1 | cut -d: -f2 | sed 's/^\$2y\$/$2a$/' | tr -d '\n' > "$TMP/hash"
    put "${login}_password" "$TMP/pw"
    put "${login}_hash" "$TMP/hash"
  fi
done
echo "The suricata VM's logins are in place."
