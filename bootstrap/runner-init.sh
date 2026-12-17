#!/usr/bin/env bash
# One-time: everything the update runner (admin-services) and the E5's and
# Mac's own updaters need that is secret. All of it goes into the encrypted secrets file,
# so `make backup` covers it. Never prints a secret. Safe to re-run: only
# missing pieces are created.
#
#   runner_age_key          the runner's own age key: it can decrypt the
#                           secrets file too (added as a second recipient), so
#                           your own key never leaves this laptop
#   runner_ssh_key/_public  the runner's SSH login (make ssh-keys authorizes it
#                           on every device, from admin-services' address only)
#   ntfy_runner_*/ntfy_e5_*/ntfy_mac_* ntfy logins: post alerts, read the phone's buttons
#
# Show the runner's age key later: make runner-key
set -euo pipefail

export SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}"
SECRETS="${HOMENET_SECRETS:-$HOME/.config/home-network/secrets.sops.yaml}"
DIR="$(dirname "$SECRETS")"
FILE="$(basename "$SECRETS")"
SOPS_CFG="$DIR/.sops.yaml"
[ -f "$SECRETS" ] && [ -f "$SOPS_CFG" ] || { echo "run make secrets-init first" >&2; exit 1; }
for t in age-keygen ssh-keygen htpasswd sops; do command -v "$t" >/dev/null || { echo "missing: $t" >&2; exit 1; }; done

umask 077
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
present="$(cd "$DIR" && sops --decrypt "$FILE" | sed -nE 's/^([a-z_0-9]+):.*/\1/p')"
has() { grep -qx "$1" <<<"$present"; }
# value from a file -> JSON string on stdin (multi-line keys stay intact)
put() { python3 -c 'import json,sys; print(json.dumps(open(sys.argv[1]).read()))' "$2" \
          | (cd "$DIR" && sops set --value-stdin "$FILE" "[\"$1\"]"); echo "Added secret: $1"; }
get() { (cd "$DIR" && sops --decrypt --extract "[\"$1\"]" "$FILE"); }

# ---- the runner's age key ----
if ! has runner_age_key; then
  age-keygen -o "$TMP/age.key" 2>/dev/null
  put runner_age_key "$TMP/age.key"
fi

# ---- the runner's SSH key ----
if ! has runner_ssh_key; then
  ssh-keygen -q -t ed25519 -N '' -C homenet-runner -f "$TMP/ssh"
  put runner_ssh_key "$TMP/ssh"
  printf '%s' "$(cat "$TMP/ssh.pub")" > "$TMP/ssh.pub.trim"
  put runner_ssh_public_key "$TMP/ssh.pub.trim"
fi

# ---- ntfy logins (password + bcrypt hash for the ntfy server) ----
for who in runner e5 mac; do
  if ! has "ntfy_${who}_password"; then
    (set +o pipefail; LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32) > "$TMP/pw"
    put "ntfy_${who}_password" "$TMP/pw"
    htpasswd -niBC 10 x < "$TMP/pw" | head -1 | cut -d: -f2 | sed 's/^\$2y\$/$2a$/' | tr -d '\n' > "$TMP/hash"
    put "ntfy_${who}_hash" "$TMP/hash"
  fi
done

# ---- second recipient: the runner's key can decrypt the secrets file ----
get runner_age_key > "$TMP/age.key"
RUNNER_RECIPIENT="$(age-keygen -y "$TMP/age.key")"
if ! grep -q "$RUNNER_RECIPIENT" "$SOPS_CFG"; then
  python3 - "$SOPS_CFG" "$RUNNER_RECIPIENT" <<'PY'
import re, sys
path, extra = sys.argv[1], sys.argv[2]
text = open(path).read()
m = re.search(r"^(\s*age:\s*)(\S+)\s*$", text, re.M)
if not m:
    sys.exit("no 'age:' line in " + path)
text = text[:m.start()] + f"{m.group(1)}{m.group(2)},{extra}" + text[m.end():]
open(path, "w").write(text)
PY
  echo "Added the runner's key to $SOPS_CFG"
fi
(cd "$DIR" && sops updatekeys --yes "$FILE" >/dev/null 2>&1)
echo "Secrets file is encrypted to: your key + the runner's key"
