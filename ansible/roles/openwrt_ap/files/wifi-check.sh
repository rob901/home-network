#!/bin/sh
# Is every configured Wi-Fi network actually broadcasting?
#   wifi-check.sh [seconds to wait]
# hostapd can report a network as ENABLED while the radio isn't sending its
# beacons (seen on AP3's 5 GHz radio after `wifi reload`); iw then shows no
# SSID on that interface. Waits up to $1 seconds for everything to settle.
# Exit 0 = all broadcasting; 1 = something isn't (listed on stdout).
wait=${1:-30}
expected=$(uci show wireless | grep -c "\.mode='ap'")
end=$(( $(date +%s) + wait ))
while :; do
	bad=""
	n=0
	for obj in $(ubus list 'hostapd.*'); do
		i=${obj#hostapd.}
		n=$((n + 1))
		st=$(ubus call "$obj" get_status 2>/dev/null)
		status=$(echo "$st" | jsonfilter -e '@.status')
		want=$(echo "$st" | jsonfilter -e '@.ssid')
		have=$(iw dev "$i" info 2>/dev/null | sed -n 's/^\tssid //p')
		if [ "$status" != ENABLED ] || [ -z "$want" ] || [ "$have" != "$want" ]; then
			bad="$bad $i(${want:-?}:${status:-down})"
		fi
	done
	[ "$n" -ne "$expected" ] && bad="$bad running=$n/expected=$expected"
	if [ -z "$bad" ]; then
		echo "ok: $n Wi-Fi networks broadcasting"
		exit 0
	fi
	if [ "$(date +%s)" -ge "$end" ]; then
		echo "not broadcasting:$bad"
		exit 1
	fi
	sleep 3
done
