# Load secrets from .env (gitignored) if present
ifneq (,$(wildcard .env))
include .env
export
endif

PVE_HOST ?= root@192.168.109.2
# Default key; override with SSH_KEY=... in .env
SSH_KEY  ?= $(HOME)/.ssh/id_ed25519
SSH      := ssh -i $(SSH_KEY) -o IdentitiesOnly=yes
STACK    ?= core
TOFU     := tofu -chdir=tofu/$(STACK)

.PHONY: scan help bootstrap-token init fmt validate plan apply image image-convert

help:
	@echo "bootstrap-token  create Proxmox API token for OpenTofu (one-time)"
	@echo "init             tofu init"
	@echo "plan             tofu plan (review before apply)"
	@echo "apply            tofu apply"
	@echo "image            build custom OpenWrt router image (Docker)"
	@echo "scan             scan repo for secrets (gitleaks) — runs on every commit too"
	@echo "image-convert    convert built image to qcow2 for Proxmox"

bootstrap-token:
	@test ! -f .env || ! grep -q '^PROXMOX_VE_API_TOKEN=' .env || { echo ".env already has a token; remove that line to re-bootstrap"; exit 1; }
	$(SSH) $(PVE_HOST) 'bash -s' < bootstrap/create-tofu-token.sh | grep '^PROXMOX_VE_API_TOKEN=' >> .env
	@chmod 600 .env
	@grep -q '^PROXMOX_VE_API_TOKEN=' .env && echo "Token saved to .env" || echo "No token written - see output above" 

init:
	$(TOFU) init

fmt:
	$(TOFU) fmt -recursive

validate:
	$(TOFU) validate

plan:
	$(TOFU) plan -out=tfplan

apply:
	$(TOFU) apply tfplan

image:
	image/build.sh

image-convert:
	image/convert.sh

scan:  ## scans committed history + staged changes (ignored files like build/ are excluded)
	gitleaks git . --redact --no-banner
	gitleaks git --pre-commit --staged --redact --no-banner
