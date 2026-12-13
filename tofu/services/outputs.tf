output "services" {
  value = {
    vm_id = proxmox_virtual_environment_vm.services.vm_id
    ip    = var.services_ip
    ssh   = "ssh admin@${var.services_ip}"
  }
}
