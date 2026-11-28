# Virtual switches (Linux bridges) on the Proxmox host.
# These do NOT change the physical NICs — they attach software switches to them
# that VMs plug into.
#
#   nic1 (modem)  -> vmbr1 -> OpenWrt WAN
#   nic0 (LAN)    -> vmbr0 -> OpenWrt LAN + Proxmox mgmt (192.168.109.2)
#   (no port)     -> vmbr2 -> OpenWrt "servers" zone + services VMs
#
# vmbr0 was created by the Proxmox installer and carries the management IP.
# It is intentionally NOT managed here yet: a mistake on it would cut off
# access to Proxmox. We'll import it once the rest is proven.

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
