variable "proxmox_endpoint" {
  description = "Proxmox API URL"
  type        = string
  default     = "https://192.168.109.2:8006/"
}

variable "node_name" {
  description = "Proxmox node (hostname) to manage"
  type        = string
  default     = "network"
}

variable "ssh_public_key_file" {
  description = "Public key allowed to log in as the admin user (from SSH_KEY in .env + .pub)"
  type        = string
}

# Static, outside the DHCP pool (.100-.249). Also listed in static_hosts
# (ansible/inventory/group_vars/all/network.yml) so it resolves as
# services.home.arpa (its reservation in private.yml must use the same IP).
variable "services_ip" {
  type    = string
  default = "10.10.10.5"
}

variable "private_file" {
  description = "Private network config outside the repo (HOMENET_PRIVATE). Holds the Pi-hole VM's admin-network address (pihole_vm: ip, gateway, vlan)."
  type        = string
}

variable "admin_services_vm_id" {
  type    = number
  default = 120
}

variable "pihole_vm_id" {
  type    = number
  default = 121
}

variable "services_vm_id" {
  type    = number
  default = 110
}

variable "services_cores" {
  type    = number
  default = 2
}

variable "services_memory_mb" {
  type    = number
  default = 4096
}

variable "services_disk_gb" {
  type    = number
  default = 32
}
