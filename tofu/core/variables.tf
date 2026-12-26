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

variable "wan_nic" {
  description = "Physical NIC cabled to the modem. Dedicated to the OpenWrt VM."
  type        = string
  default     = "nic1"
}

variable "openwrt_version" {
  description = "OpenWrt release of the router image (must match image/openwrt-router.conf)"
  type        = string
  default     = "25.12.6"
}

variable "router_vm_id" {
  description = "Proxmox VM ID for the router (alternates 100/101 with each blue/green upgrade: tools/router-green.sh)"
  type        = number
  default     = 101
}

variable "router_cores" {
  type    = number
  default = 2
}

variable "router_memory_mb" {
  type    = number
  default = 1024
}

variable "router_disk_gb" {
  description = "VM disk size; must be >= the image (~2.1GB). Extra space is unpartitioned headroom."
  type        = number
  default     = 4
}
