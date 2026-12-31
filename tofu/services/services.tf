# Service VMs, each from the same Debian cloud image (tofu/modules/debian-vm).
# Software inside is managed by Ansible.
#
#   pihole    admin-network (address in private.yml)  Pi-hole (make dns). Its
#             own VM: DNS is infrastructure and must not restart with app updates.
#   admin-services  admin-network  Wi-Fi dashboard, modem watchdog, iperf3,
#             update runner (make admin-services, make runner).
#   suricata  admin-network  Intrusion detection: reads a copy of the router's
#             inside traffic, never in its path (make suricata, make pve).
#   server-services  10.10.10.5 (servers)  line monitoring collectors, read
#             only by Prometheus on the Mac mini (make services).

# Debian 13 cloud image, downloaded by Proxmox itself into the import area.
resource "proxmox_download_file" "debian" {
  node_name    = var.node_name
  datastore_id = "local"
  content_type = "import"
  url          = "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2"
  file_name    = "debian-13-genericcloud-amd64.qcow2"
  overwrite    = false # a newer upstream image must not replace the VMs
}

locals {
  ssh_public_key = trimspace(file(pathexpand(var.ssh_public_key_file)))
  # admin-network's VLAN and addresses are private: read them from
  # private.yml (outside the repo) instead of committing them.
  private           = yamldecode(file(pathexpand(var.private_file)))
  pihole_vm         = local.private.pihole_vm
  admin_services_vm = local.private.admin_services_vm
  suricata_vm       = local.private.suricata_vm
}

# Pi-hole on admin-network (wired-only VLAN, E5 VMs only): the router forwards every lookup to
# it, and only admin devices can open its page. A tagged NIC on the
# VLAN-aware LAN bridge makes it an access port for that VLAN alone.
module "pihole" {
  source         = "../modules/debian-vm"
  node_name      = var.node_name
  name           = "pihole"
  vm_id          = var.pihole_vm_id
  description    = "Pi-hole DNS filtering on the admin network. Managed by OpenTofu (tofu/services) + Ansible (make dns)."
  tags           = ["dns", "admin", "debian"]
  image_id       = proxmox_download_file.debian.id
  bridge         = "vmbr0"
  vlan_id        = local.pihole_vm.vlan
  ip             = local.pihole_vm.ip
  gateway        = local.pihole_vm.gateway
  ssh_public_key = local.ssh_public_key
  cores          = 1
  memory_mb      = 1024
  disk_gb        = 8
  startup_order  = 2 # right after the router
}

# Admin apps on admin-network: Wi-Fi dashboard + Join Guest, modem
# watchdog, iperf3, update runner (make admin-services, make runner).
# Reachable from admin only.
module "admin_services" {
  source         = "../modules/debian-vm"
  node_name      = var.node_name
  name           = "admin-services"
  vm_id          = var.admin_services_vm_id
  description    = "Admin apps: Wi-Fi dashboard, modem watchdog, iperf3, update runner. Managed by OpenTofu (tofu/services) + Ansible (make admin-services)."
  tags           = ["admin", "debian"]
  image_id       = proxmox_download_file.debian.id
  bridge         = "vmbr0"
  vlan_id        = local.admin_services_vm.vlan
  ip             = local.admin_services_vm.ip
  gateway        = local.admin_services_vm.gateway
  ssh_public_key = local.ssh_public_key
  cores          = 2
  memory_mb      = 4096 # router image build pads a 2 GB rootfs in RAM
  disk_gb        = 32   # image builds: a toolkit per OpenWrt version + several GB while building (16 filled up 2026-12-27)
  startup_order  = 3
}

# Line monitoring collectors on server-network (make services): modem,
# internet speed tests, constant pings. They answer only the Mac mini, where
# Prometheus + Grafana run. Rebuilt fresh from the old all-in-one services VM.
module "server_services" {
  source         = "../modules/debian-vm"
  node_name      = var.node_name
  name           = "server-services"
  vm_id          = var.server_services_vm_id
  description    = "Line monitoring collectors (modem, speed tests, pings). Managed by OpenTofu (tofu/services) + Ansible (make services)."
  tags           = ["servers", "monitoring", "debian"]
  image_id       = proxmox_download_file.debian.id
  ip             = var.server_services_ip
  ssh_public_key = local.ssh_public_key
  cores          = 1
  memory_mb      = 1024 # uses ~0.4 GB
  disk_gb        = 16
  startup_order  = 3
}

# A switch with nothing on it but Suricata's listening port: the E5 copies the
# router's inside traffic straight to that port (roles/proxmox_host, ids-copy).
# No physical port and no address, so the copy can't get back into the network.
resource "proxmox_network_linux_bridge" "listen" {
  node_name = var.node_name
  name      = "vmbr3"
  comment   = "Suricata's listening port only (copied traffic), no host IP"
  autostart = true
}

# Intrusion detection (make suricata). Alert only: if it stops, the internet
# keeps working.
module "suricata" {
  source         = "../modules/debian-vm"
  node_name      = var.node_name
  name           = "suricata"
  vm_id          = var.suricata_vm_id
  description    = "Intrusion detection on a copy of the router's inside traffic. Managed by OpenTofu (tofu/services) + Ansible (make suricata)."
  tags           = ["admin", "security", "debian"]
  image_id       = proxmox_download_file.debian.id
  bridge         = "vmbr0"
  vlan_id        = local.suricata_vm.vlan
  ip             = local.suricata_vm.ip
  gateway        = local.suricata_vm.gateway
  listen_bridge  = proxmox_network_linux_bridge.listen.name
  ssh_public_key = local.ssh_public_key
  cores          = 2
  memory_mb      = 2048 # the rules take ~0.6 GB, twice that for a moment while new ones are tested
  disk_gb        = 16
  startup_order  = 4
}
