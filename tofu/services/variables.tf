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

# Static, outside the DHCP pool (.100-.249). Also server_services_ip in
# ansible/inventory/group_vars/all/monitoring.yml and named
# server-services.home.arpa via static_hosts (network.yml).
variable "server_services_ip" {
  type    = string
  default = "10.10.10.5"
}

variable "private_file" {
  description = "Private network config outside the repo (HOMENET_PRIVATE). Holds the admin-network VMs' addresses (pihole_vm, admin_services_vm, suricata_vm: ip, gateway, vlan)."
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

# Also proxmox_suricata_vm_id in ansible/roles/proxmox_host/defaults/main.yml.
variable "suricata_vm_id" {
  type    = number
  default = 122
}

variable "server_services_vm_id" {
  type    = number
  default = 110
}

