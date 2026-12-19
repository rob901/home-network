#!/usr/bin/env bash
# Wi-Fi snapshot from every AP: mesh links between APs, and each connected
# client (which AP, network, band, signal, link speed). Re-run while walking
# around with a phone for a coverage walk-test.   Usage: make wifi-status
set -uo pipefail
APS="${APS:-ap1=192.168.109.11 ap2=192.168.109.12 ap3=192.168.109.13 ap4=192.168.109.14}"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=5 ${SSH_KEY:+-i "$SSH_KEY"})

# Map each AP's mesh MAC to its name (bash 3 on macOS: no associative arrays)
MESHMAP=""
for e in $APS; do
  mac=$("${SSH[@]}" "root@${e#*=}" 'cat /sys/class/net/phy1-mesh0/address' 2>/dev/null) && MESHMAP="$MESHMAP $mac=${e%%=*}"
done
apname() { local p; for p in $MESHMAP; do [ "${p%%=*}" = "$1" ] && { echo "${p#*=}"; return; }; done; echo "$1"; }

rate() { # signal dBm -> rating
  local s=${1%%[!0-9-]*}; [ -z "$s" ] && { echo "?"; return; }
  if   [ "$s" -ge -60 ]; then echo "excellent"
  elif [ "$s" -ge -67 ]; then echo "good"
  elif [ "$s" -ge -72 ]; then echo "fair"
  elif [ "$s" -ge -78 ]; then echo "weak"
  else echo "poor"; fi
}

for e in $APS; do
  ap="${e%%=*}"; ip="${e#*=}"
  out=$("${SSH[@]}" "root@$ip" '
    for i in $(iw dev | awk "/Interface phy/{print \$2}"); do
      ssid=$(iwinfo "$i" info | sed -n "s/.*ESSID: \"\(.*\)\"/\1/p")
      band=$(iwinfo "$i" info | grep -q "Channel: 1[0-9][0-9]\|Channel: [3-9][0-9] " && echo 5GHz || echo 2.4GHz)
      iw dev "$i" station dump | awk -v i="$i" -v s="$ssid" -v b="$band" "
        /^Station/{m=\$2} /signal:/{sig=\$2} /tx bitrate:/{tx=\$3} /rx bitrate:/{print i, m, s, b, sig, tx, \$3}"
    done' 2>/dev/null) || { echo "== $ap ($ip): unreachable"; continue; }
  echo "== $ap"
  while read -r i m s b sig tx rx; do
    [ -z "${i:-}" ] && continue
    if [[ $i == *mesh* ]]; then
      printf "   mesh -> %-4s  %4s dBm %-9s  %6s Mbit/s\n" "$(apname "$m")" "$sig" "($(rate "$sig"))" "$tx"
    else
      printf "   client %s  %-14s %-6s %4s dBm %-9s  %6s/%s Mbit/s\n" "$m" "$s" "$b" "$sig" "($(rate "$sig"))" "$tx" "$rx"
    fi
  done <<<"$out"
done
