output "vms" {
  value = {
    dns      = { vm_id = module.dns.vm_id, ip = module.dns.ip, ssh = "ssh admin@${module.dns.ip}" }
    services = { vm_id = module.services.vm_id, ip = module.services.ip, ssh = "ssh admin@${module.services.ip}" }
  }
}
