output "bridges" {
  description = "Bridges managed by OpenTofu"
  value = {
    wan      = proxmox_network_linux_bridge.wan.name
    services = proxmox_network_linux_bridge.services.name
  }
}

output "router" {
  description = "OpenWrt router VM"
  value = {
    vm_id = proxmox_virtual_environment_vm.router.vm_id
    lan   = "192.168.109.1"
    luci  = "https://192.168.109.1"
    ssh   = "ssh root@192.168.109.1"
  }
}
