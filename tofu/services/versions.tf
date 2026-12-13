terraform {
  required_version = ">= 1.8"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.124"
    }
  }

  # State is local (gitignored), separate from tofu/core so a mistake here
  # can never touch the router.
}
