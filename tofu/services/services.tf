# Services VM: Debian + Docker, on the servers network (vmbr2).
# Hosts self-hosted apps: the LAN speed test now, the monitoring collectors
# (Prometheus, Speedtest Tracker, modem scraper) next. Software inside is
# managed by Ansible (make services); this stack only creates the VM.

# Debian 13 cloud image, downloaded by Proxmox itself into the import area.
resource "proxmox_download_file" "debian" {
  node_name    = var.node_name
  datastore_id = "local"
  content_type = "import"
  url          = "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2"
  file_name    = "debian-13-genericcloud-amd64.qcow2"
  overwrite    = false # a newer upstream image must not replace the VM
}

resource "proxmox_virtual_environment_vm" "services" {
  node_name   = var.node_name
  vm_id       = var.services_vm_id
  name        = "services"
  description = "Debian + Docker for self-hosted services. Managed by OpenTofu (tofu/services) + Ansible."
  tags        = ["services", "debian"]

  # Start after the router (order 1) is up.
  on_boot = true
  startup {
    order = 2
  }

  machine = "q35"

  cpu {
    type  = "host"
    cores = var.services_cores
  }

  memory {
    dedicated = var.services_memory_mb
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
    import_from  = proxmox_download_file.debian.id
    size         = var.services_disk_gb
    discard      = "on"
    iothread     = true
  }

  boot_order = ["virtio0"]

  # servers network only. No management NIC: Proxmox and the router are not
  # reachable from here (servers -> mgmt is blocked by the router).
  network_device {
    bridge   = "vmbr2"
    model    = "virtio"
    firewall = false
  }

  serial_device {}
  vga {
    type = "serial0"
  }

  initialization {
    datastore_id = "local-lvm"

    ip_config {
      ipv4 {
        address = "${var.services_ip}/24"
        gateway = "10.10.10.1"
      }
    }

    dns {
      domain  = "home.arpa"
      servers = ["10.10.10.1"]
    }

    user_account {
      username = "admin"
      keys     = [trimspace(file(pathexpand(var.ssh_public_key_file)))]
    }
  }

  started = true

  lifecycle {
    ignore_changes = [disk[0].import_from, initialization]
  }
}
