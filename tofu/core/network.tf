# Virtual switches (Linux bridges) on the Proxmox host.
# These do NOT change the physical NICs — they attach software switches to them
# that VMs plug into.
#
#   nic1 (modem)  -> vmbr1 -> OpenWrt WAN
#   nic0 (LAN)    -> vmbr0 -> OpenWrt LAN + Proxmox mgmt (192.168.109.2)
#   (no port)     -> vmbr2 -> OpenWrt "servers" zone + services VMs
#

# WAN: only the OpenWrt VM attaches here. No address => Proxmox itself is
# never reachable from the internet side.
resource "proxmox_network_linux_bridge" "wan" {
  node_name = var.node_name
  name      = "vmbr1"
  comment   = "WAN - modem on ${var.wan_nic}, OpenWrt VM only, no host IP"
  ports     = [var.wan_nic]
  autostart = true
}

# Services: internal-only switch, no physical port. OpenWrt routes and
# firewalls it as its own zone; Docker/Grafana/etc. VMs attach here.
resource "proxmox_network_linux_bridge" "services" {
  node_name = var.node_name
  name      = "vmbr2"
  comment   = "Services - internal only, routed by OpenWrt"
  autostart = true
}

# LAN / management: nic0 + the router's LAN port + the Proxmox host IP.
# Created by the installer, imported here once it was made VLAN-aware
# (bootstrap/vmbr0-vlan-aware.sh, rehearsed first on a throwaway bridge).
# VLAN-aware so a VM NIC can sit directly on one network with a tag (e.g.
# admin) and the router port stays a trunk. Careful: a bad change here cuts
# off access to Proxmox - plan must show no surprises before any apply.
import {
  to = proxmox_network_linux_bridge.lan
  id = "${var.node_name}:vmbr0"
}

resource "proxmox_network_linux_bridge" "lan" {
  node_name  = var.node_name
  name       = "vmbr0"
  address    = "192.168.109.2/24"
  gateway    = "192.168.109.1"
  ports      = ["nic0"]
  vlan_aware = true
  autostart  = true
}
