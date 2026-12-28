# Runs ON a router (tools/router-green.sh compare): prints what it is made of,
# one item per line, so green can be compared with the live one. Read-only, and
# no secrets: settings appear only as checksums.
cd /etc/config && for f in *; do echo "cfg $f $(sha256sum < "$f" | cut -c1-16)"; done
echo "keys $(sha256sum < /etc/dropbear/authorized_keys | cut -c1-12)"
for s in /etc/init.d/*; do
  n=${s##*/}
  "$s" enabled 2>/dev/null && echo "enabled $n"
  ubus call service list "{\"name\":\"$n\"}" | grep -q '"running": true' && echo "running $n"
done
for i in /sys/class/net/*; do echo "interface ${i##*/}"; done
echo "vpn interfaces $(wg show interfaces 2>/dev/null | wc -w), devices $(wg show all peers 2>/dev/null | wc -l)"
echo "timezone $(date +%Z)"
for t in $(nft list tables | awk '{print $2 "/" $3}'); do echo "firewall table $t"; done
find /usr/bin /usr/lib/lua /etc/init.d /etc/rc.d -name '*homenet*' | while read -r f; do echo "file $f"; done
true
