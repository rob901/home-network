# Service VMs, each from the same Debian cloud image (tofu/modules/debian-vm).
# Software inside is managed by Ansible.
#
#   pihole    admin network (address in private.yml)  Pi-hole (make dns). Its
#             own VM: DNS is infrastructure and must not restart with app updates.
#   services  10.10.10.5 (servers)  Docker apps: speed test, Wi-Fi dashboard,
#             monitoring collectors (make services).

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
  # The admin network's VLAN and addresses are private: read them from
  # private.yml (outside the repo) instead of committing them.
  private   = yamldecode(file(pathexpand(var.private_file)))
  pihole_vm = local.private.pihole_vm
}

# Pi-hole on the private admin network: the router forwards every lookup to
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

module "services" {
  source         = "../modules/debian-vm"
  node_name      = var.node_name
  name           = "services"
  vm_id          = var.services_vm_id
  description    = "Debian + Docker for self-hosted services. Managed by OpenTofu (tofu/services) + Ansible."
  tags           = ["services", "debian"]
  image_id       = proxmox_download_file.debian.id
  ip             = var.services_ip
  ssh_public_key = local.ssh_public_key
  cores          = var.services_cores
  memory_mb      = var.services_memory_mb
  disk_gb        = var.services_disk_gb
  startup_order  = 3
}

# The services VM predates the module; keep the same VM (no rebuild).
moved {
  from = proxmox_virtual_environment_vm.services
  to   = module.services.proxmox_virtual_environment_vm.this
}
