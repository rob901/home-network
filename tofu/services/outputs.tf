output "vms" {
  value = {
    pihole          = { vm_id = module.pihole.vm_id }
    admin_services  = { vm_id = module.admin_services.vm_id }
    suricata        = { vm_id = module.suricata.vm_id }
    server_services = { vm_id = module.server_services.vm_id, ip = module.server_services.ip, ssh = "ssh admin@${module.server_services.ip}" }
  }
}
