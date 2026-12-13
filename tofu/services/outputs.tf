output "vms" {
  value = {
    pihole         = { vm_id = module.pihole.vm_id }
    admin_services = { vm_id = module.admin_services.vm_id }
    services       = { vm_id = module.services.vm_id, ip = module.services.ip, ssh = "ssh admin@${module.services.ip}" }
  }
}
