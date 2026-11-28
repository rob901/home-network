terraform {
  required_version = ">= 1.8"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.124"
    }
  }

  # State is local for now (gitignored). Move to a remote backend
  # (e.g. Postgres or S3-compatible on the services VM) once it exists.
}
