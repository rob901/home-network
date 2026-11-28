# Auth comes from the environment, never from files in git:
#   export PROXMOX_VE_API_TOKEN='tofu@pve!tofu=<secret>'
# (see ../.env.example; `make` targets load ../.env automatically)
provider "proxmox" {
  endpoint = var.proxmox_endpoint

  # Proxmox ships a self-signed cert. TODO: issue a cert from an internal CA
  # (or ACME) and flip this to false.
  insecure = true
}
