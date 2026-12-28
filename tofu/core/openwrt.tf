# OpenWrt router VM — the network's core.
#
# NIC order is load-bearing: OpenWrt x86 maps the first NIC to LAN and the
# second to WAN by default, and our image's first-boot script assumes:
#   net0 -> vmbr0 -> eth0  LAN / management (192.168.109.1)
#   net1 -> vmbr1 -> eth1  WAN (Comcast DHCP)
#   net2 -> vmbr2 -> eth2  servers (10.10.10.1, configured by Ansible)
# Do not reorder the network_device blocks.

# Upload the custom image (built by `make image`) to Proxmox's import area.
resource "proxmox_virtual_environment_file" "openwrt_image" {
  node_name    = var.node_name
  datastore_id = "local"
  content_type = "import"

  source_file {
    path = abspath("${path.root}/../../build/openwrt/openwrt-router-${var.openwrt_version}.qcow2")
  }
}

resource "proxmox_virtual_environment_vm" "router" {
  node_name   = var.node_name
  vm_id       = var.router_vm_id
  name        = "router"
  description = "OpenWrt ${var.openwrt_version} router. Managed by OpenTofu (tofu/core) + Ansible."
  tags        = ["core", "openwrt", "router"]

  # Boot first, automatically, and give it time to bring up routing before
  # anything that depends on the network starts.
  on_boot = true
  startup {
    order    = 1
    up_delay = 30
  }

  machine = "q35"
  bios    = "ovmf" # UEFI, matching the combined-efi image

  efi_disk {
    datastore_id      = "local-lvm"
    type              = "4m"
    pre_enrolled_keys = false # Secure Boot off — OpenWrt isn't signed
  }

  cpu {
    type  = "host"
    cores = var.router_cores
  }

  memory {
    dedicated = var.router_memory_mb
  }

  operating_system {
    type = "l26"
  }

  # qemu-ga is baked into the image: Proxmox shows the VM's IPs and can shut
  # it down cleanly. Short timeout so a broken agent doesn't hang tofu.
  agent {
    enabled = true
    timeout = "2m"
  }

  disk {
    interface    = "virtio0"
    datastore_id = "local-lvm"
    import_from  = proxmox_virtual_environment_file.openwrt_image.id
    size         = var.router_disk_gb
    discard      = "on"
    iothread     = true
  }

  boot_order = ["virtio0"]

  # net0 — LAN / management
  network_device {
    bridge   = "vmbr0"
    model    = "virtio"
    firewall = false
  }

  # net1 — WAN
  network_device {
    bridge   = proxmox_network_linux_bridge.wan.name
    model    = "virtio"
    firewall = false
  }

  # net2 — servers
  network_device {
    bridge   = proxmox_network_linux_bridge.services.name
    model    = "virtio"
    firewall = false
  }

  # Serial console in addition to the web (noVNC) console:
  #   ssh root@192.168.109.2 qm terminal 100
  serial_device {}

  started = true

  lifecycle {
    # The disk is imported once at creation. Rebuilding the image later must
    # NOT silently replace a running router — upgrades go through sysupgrade.
    # description and the agent timeout differ on every blue/green copy; an
    # agent change could make the provider restart the live router.
    ignore_changes = [disk[0].import_from, description, agent[0].timeout]
  }
}
