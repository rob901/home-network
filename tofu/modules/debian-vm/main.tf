# A Debian cloud-image VM on one network, static IP via cloud-init, SSH key
# login as `admin`. Default is server-network (vmbr2); set `bridge` and
# `vlan_id` to put it on a VLAN of the VLAN-aware LAN bridge (e.g. admin). Software inside is managed by Ansible.

terraform {
  required_providers {
    proxmox = {
      source = "bpg/proxmox"
    }
  }
}

variable "node_name" { type = string }
variable "name" { type = string }
variable "vm_id" { type = number }
variable "description" { type = string }
variable "tags" { type = list(string) }
variable "image_id" {
  description = "Imported cloud image (proxmox_download_file id)"
  type        = string
}
variable "ip" {
  description = "Static IPv4 on the VM's network (outside the DHCP pool)"
  type        = string
}
variable "gateway" {
  type    = string
  default = "10.10.10.1"
}
variable "bridge" {
  description = "Proxmox bridge for the single NIC"
  type        = string
  default     = "vmbr2"
}
variable "vlan_id" {
  description = "VLAN tag on the NIC (access port); null = untagged"
  type        = number
  default     = null
}
variable "listen_bridge" {
  description = "Second NIC on this bridge, without an address: only listens (Suricata). null = none"
  type        = string
  default     = null
}
variable "ssh_public_key" { type = string }
variable "cores" {
  type    = number
  default = 1
}
variable "memory_mb" {
  type    = number
  default = 1024
}
variable "disk_gb" {
  type    = number
  default = 8
}
variable "startup_order" {
  description = "Boot order after the router (1)"
  type        = number
}

resource "proxmox_virtual_environment_vm" "this" {
  node_name   = var.node_name
  vm_id       = var.vm_id
  name        = var.name
  description = var.description
  tags        = var.tags

  on_boot = true
  startup {
    order = var.startup_order
  }

  machine = "q35"

  cpu {
    type  = "host"
    cores = var.cores
  }

  memory {
    dedicated = var.memory_mb
  }

  operating_system {
    type = "l26"
  }

  # qemu-guest-agent is installed by Ansible (the cloud image lacks it).
  # Until then the agent just doesn't answer; short timeout so tofu doesn't hang.
  agent {
    enabled = true
    timeout = "1m"
  }

  disk {
    interface    = "virtio0"
    datastore_id = "local-lvm"
    import_from  = var.image_id
    size         = var.disk_gb
    discard      = "on"
    iothread     = true
  }

  boot_order = ["virtio0"]

  # One network only, no management NIC: the router's firewall decides what
  # the VM can reach. With vlan_id set, Proxmox makes the port an access port
  # for that VLAN alone (rehearsed: other VLANs are unreachable).
  network_device {
    bridge   = var.bridge
    vlan_id  = var.vlan_id
    model    = "virtio"
    firewall = false
  }

  dynamic "network_device" {
    for_each = var.listen_bridge == null ? [] : [var.listen_bridge]
    content {
      bridge   = network_device.value
      model    = "virtio"
      firewall = false
    }
  }

  serial_device {}
  vga {
    type = "serial0"
  }

  initialization {
    datastore_id = "local-lvm"

    ip_config {
      ipv4 {
        address = "${var.ip}/24"
        gateway = var.gateway
      }
    }

    dns {
      domain  = "home.arpa"
      servers = [var.gateway]
    }

    user_account {
      username = "admin"
      keys     = [var.ssh_public_key]
    }
  }

  started = true

  lifecycle {
    ignore_changes = [disk[0].import_from, initialization]
  }
}

output "vm_id" { value = proxmox_virtual_environment_vm.this.vm_id }
output "ip" { value = var.ip }
