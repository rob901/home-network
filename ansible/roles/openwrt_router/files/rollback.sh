#!/bin/sh
# Armed by Ansible before applying config. If Ansible doesn't confirm (kill
# this process) within $1 seconds, restore the previous config.
sleep "${1:-90}"
logger -t homenet "config change not confirmed - rolling back"
cp /etc/homenet/rollback/network /etc/homenet/rollback/dhcp \
   /etc/homenet/rollback/firewall /etc/homenet/rollback/system /etc/config/
/etc/init.d/system reload
/etc/init.d/network reload
/etc/init.d/firewall reload
/etc/init.d/dnsmasq restart
/etc/init.d/odhcpd restart
logger -t homenet "rollback complete"
