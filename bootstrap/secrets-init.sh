#!/usr/bin/env bash
# One-time: set up encrypted secret storage OUTSIDE the repo (this repo is public).
#
#   age key      ~/.config/sops/age/keys.txt          (BACK THIS UP in a password manager)
#   sops config  ~/.config/home-network/.sops.yaml
#   secrets      ~/.config/home-network/secrets.sops.yaml  (encrypted; safe to back up)
#
# Generates random values for any secret that doesn't exist yet. Never prints them.
# View/change later with: make secrets-edit
set -euo pipefail

AGE_KEY="${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}"
export SOPS_AGE_KEY_FILE="$AGE_KEY"   # macOS sops otherwise looks in ~/Library
DIR="${HOMENET_CONFIG_DIR:-$HOME/.config/home-network}"
SECRETS="$DIR/secrets.sops.yaml"

umask 077
mkdir -p "$(dirname "$AGE_KEY")" "$DIR"

if [ ! -f "$AGE_KEY" ]; then
  age-keygen -o "$AGE_KEY" 2>/dev/null
  echo "Created age key: $AGE_KEY  <-- back this up (password manager). Losing it = losing the secrets."
fi
RECIPIENT="$(age-keygen -y "$AGE_KEY")"

# Written once. Later recipients (the update runner's key, added by
# bootstrap/runner-init.sh) must survive a re-run, so an existing file stays.
if [ ! -f "$DIR/.sops.yaml" ]; then
cat > "$DIR/.sops.yaml" <<EOF
creation_rules:
  - path_regex: secrets\.sops\.yaml$
    age: $RECIPIENT
EOF
elif ! grep -q "$RECIPIENT" "$DIR/.sops.yaml"; then
  echo "warning: $DIR/.sops.yaml does not list your age key ($RECIPIENT)" >&2
fi

gen() { (set +o pipefail; LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c "${1:-24}"); }  # head closes the pipe early; that's expected

# Typeable passphrases, e.g. COPPER-lantern-brook-quiet-7391 (first word upper,
# rest lower, hyphens, 4 digits). Words: EFF large wordlist, a-z only, 3-7 letters
# (~4400 words, ~12 bits each): 4 words + digits ~= 62 bits, 5 words ~= 74 bits.
WORDLIST_URL=https://www.eff.org/files/2016/07/18/eff_large_wordlist.txt
WORDLIST_SHA256=addd35536511597a02fa0a9ff1e5284677b8883b83e986e43f15a3db996b903e
WORDLIST="${XDG_CACHE_HOME:-$HOME/.cache}/home-network/eff_large_wordlist.txt"
words() {
  if [ ! -f "$WORDLIST" ]; then
    mkdir -p "$(dirname "$WORDLIST")"
    curl -sfL -o "$WORDLIST" "$WORDLIST_URL"
  fi
  [ "$(shasum -a 256 "$WORDLIST" | cut -d' ' -f1)" = "$WORDLIST_SHA256" ] \
    || { echo "wordlist checksum mismatch: $WORDLIST" >&2; rm -f "$WORDLIST"; exit 1; }
  python3 -I -c '
import re, secrets, sys
words = [l.split()[1] for l in open(sys.argv[1]) if re.fullmatch(r"[a-z]{3,7}", l.split()[1])]
picked = [secrets.choice(words) for _ in range(int(sys.argv[2]))]
picked[0] = picked[0].upper()
print("-".join(picked) + "-%04d" % secrets.randbelow(10000))
' "$WORDLIST" "$1"
}

# Secrets this project expects. Missing ones are added with random values;
# existing ones are never touched (to regenerate one: sops unset it, re-run).
# Format: key:spec   spec = N (N random chars) | wN (N-word passphrase) | 0 (placeholder)
# Wi-Fi SSID names for the public networks live in private.yml (wifi_ssids).
EXPECTED="
router_root_password:24
ap_root_password:24
admin_ssid:0
admin_wifi_password:w5
internal_wifi_password:w4
guest_wifi_password:0
lab_wifi_password:w4
mesh_key:32
pihole_admin_password:24
modem_password:0
"

if [ ! -f "$SECRETS" ]; then
  tmp="$(mktemp "$DIR/.secrets.XXXXXX.yaml")"
  trap 'rm -f "$tmp"' EXIT
  echo "# Home network secrets. Edit with: make secrets-edit" > "$tmp"
  echo "placeholder: x" >> "$tmp"
  (cd "$DIR" && sops --encrypt --filename-override secrets.sops.yaml "$tmp" > "$SECRETS")
  (cd "$DIR" && sops unset secrets.sops.yaml '["placeholder"]')
  echo "Created encrypted secrets: $SECRETS"
fi

present="$(sops --decrypt "$SECRETS" | sed -nE 's/^([a-z_]+):.*/\1/p')"
for entry in $EXPECTED; do
  key="${entry%%:*}"; len="${entry##*:}"
  grep -qx "$key" <<<"$present" && continue
  case "$len" in
    0)  val="CHANGE_ME" ;;
    w*) val="$(words "${len#w}")" ;;
    *)  val="$(gen "$len")" ;;
  esac
  (cd "$DIR" && sops set secrets.sops.yaml "[\"$key\"]" "\"$val\"")
  echo "Added secret: $key$( [ "$len" = 0 ] && echo '  <-- set a real value with: make secrets-edit')"
done

echo "Keys present (values hidden):"
sops --decrypt "$SECRETS" | sed -nE 's/^([a-z_]+):.*/  - \1/p'
