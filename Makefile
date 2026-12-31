# Local settings from .env (gitignored) if present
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

# Secrets live OUTSIDE the repo (public). See bootstrap/secrets-init.sh
HOMENET_SECRETS ?= $(HOME)/.config/home-network/secrets.sops.yaml
SOPS_AGE_KEY_FILE ?= $(HOME)/.config/sops/age/keys.txt
# Private (non-secret) network config, e.g. the hidden admin network
HOMENET_PRIVATE ?= $(HOME)/.config/home-network/private.yml
export HOMENET_SECRETS HOMENET_PRIVATE SSH_KEY SOPS_AGE_KEY_FILE
# VMs get the matching public key (tofu/services)
export TF_VAR_ssh_public_key_file := $(SSH_KEY).pub
# Private addresses (e.g. the Pi-hole VM on the admin network) for tofu/services
export TF_VAR_private_file := $(HOMENET_PRIVATE)

ANSIBLE  := cd ansible && ansible-playbook

.PHONY: help bootstrap-token secrets-init secrets-edit wifi-passwords init fmt validate plan apply \
        image image-convert ap-image ap-images ap-flash router-rebuild-plan ansible-deps router-check router router-green router-metrics aps-check aps ap-metrics openwrt-status firmware-supervised firmware-log services-check services admin-services-check admin-services dns-check dns suricata-init suricata-check suricata pve-check pve runner-init runner-key runner-check runner e5-update-check e5-update-now mac-update-check mac-update-now mac-check mac mac-admin windows ssh-keys-check ssh-keys speedtest-now line-evidence wifi-status wifi-channels ntfy-phone android-key android android-install android-setup vpn-init vpn-client backup scan

help:
	@echo "Setup (one-time)"
	@echo "  bootstrap-token  create Proxmox API token for OpenTofu -> .env"
	@echo "  secrets-init     create encrypted secrets store in ~/.config (outside repo)"
	@echo "  ansible-deps     install Ansible collections"
	@echo "  runner-init      create the update runner's keys + ntfy logins (in secrets)"
	@echo "Secrets"
	@echo "  secrets-edit     view/edit secrets (decrypts in your \$$EDITOR)"
	@echo "  wifi-passwords   show each Wi-Fi network name with its password"
	@echo "  ntfy-phone       login for the ntfy Android app (notifications)"
	@echo "  runner-key       show the update runner's age key (it is also in the backup)"
	@echo "  backup           everything outside the repo -> ~/Downloads/files-<date-time>.zip (keep it offline)"
	@echo "Infrastructure (OpenTofu, STACK=$(STACK); STACK=services for the service VMs)"
	@echo "  init / plan / apply   (extra tofu args: make plan ARGS='...')"
	@echo "  router-rebuild-plan   plan recreating the router VM from the current image"
	@echo "Images"
	@echo "  image            build custom OpenWrt router image (Docker) + qcow2"
	@echo "  image-convert    re-run only the qcow2 conversion"
	@echo "  ap-image AP=ap1  build the access point image for one AP (sysupgrade .bin)"
	@echo "  ap-images        build all three AP images"
	@echo "  ap-flash AP=ap2  flash step 2: Cudy OpenWrt (192.168.1.1) -> our image, with backup"
	@echo "Configuration (Ansible)"
	@echo "  router-check     dry run: show what would change on the router"
	@echo "  router           apply router configuration"
	@echo "  router-metrics   only the router's stats parts (device names for Grafana)"
	@echo "  aps-check        dry run for the access points (LIMIT=ap1 for one)"
	@echo "  aps              apply access point configuration (LIMIT=ap1 for one; REPAIR=1 restarts Wi-Fi)"
	@echo "  ap-metrics       apply only the APs' stats for Prometheus (packages + listen address; Wi-Fi untouched)"
	@echo "  services-check   dry run for server-services (line monitoring collectors)"
	@echo "  services         apply server-services configuration"
	@echo "  speedtest-now    run an internet speed test now (recorded with the scheduled ones)"
	@echo "  line-evidence    copy the watchdog's line-loss evidence to ~/Downloads/comcast-evidence"
	@echo "  admin-services-check  dry run: admin-services VM + dashboard access on router/APs"
	@echo "  admin-services   apply: the app's API (tools/wifi-web), modem watchdog, iperf3 (admin network)"
	@echo "  dns-check        dry run for the Pi-hole VM (admin network)"
	@echo "  dns              apply Pi-hole VM configuration"
	@echo "  pve-check        dry run for the Proxmox host (E5): package sources + stats agent"
	@echo "  pve              apply: E5 package sources (no-subscription) + host stats agent + own updater"
	@echo "  e5-update-check  what the E5's weekly update would install (installs nothing)"
	@echo "  e5-update-now    install the E5's updates now, restarting if needed (asks first)"
	@echo "  mac-update-check what the Mac's weekly update would upgrade (Homebrew + Colima VM; changes nothing)"
	@echo "  mac-update-now   upgrade the Mac now, then restart it (asks first)"
	@echo "  suricata-check   dry run: intrusion detection VM"
	@echo "  suricata         apply: Suricata + its recaps (the traffic copy is part of make pve)"
	@echo "Automatic updates (runner on admin-services; slots in group_vars/all/updates.yml)"
	@echo "  runner-check     dry run for the update runner"
	@echo "  runner           apply the update runner (also refreshes its copy of the secrets)"
	@echo "  windows          install/update the stats exporters on the Windows PC"
	@echo "  mac-check        dry run for the Mac mini (Docker/Colima, Prometheus, Grafana)"
	@echo "  mac              apply Mac mini configuration"
	@echo "  mac-admin        one-time Mac admin setup (power, start Colima at boot); asks for the Mac password"
	@echo "  ssh-keys-check   dry run: SSH login keys on every device"
	@echo "  ssh-keys         add/retire SSH login keys (group_vars/all/ssh.yml)"
	@echo "  wifi-status      mesh links + connected clients with signal, per AP"
	@echo "  wifi-channels    how busy 2.4 GHz channels 1/6/11 are at each AP; best channel per AP (~3 min)"
	@echo "Android app (android/)"
	@echo "  android-key      make the app's signing key, once (outside the repo; in make backup)"
	@echo "  android          build the signed app: android/app/build/outputs/apk/release/"
	@echo "  android-install  build + install on the phone plugged in over USB [SERIAL=...]"
	@echo "  android-setup    give that phone its logins (ntfy + its own Grafana Viewer token)"
	@echo "Admin VPN (WireGuard on the router)"
	@echo "  vpn-init         create the router's VPN key, once (in the secrets)"
	@echo "  vpn-client NAME=mac [QR=1]  a device's VPN key + config file; QR=1 shows a QR code for a phone"
	@echo "Safety"
	@echo "  scan             secret scan of git history + staged changes"

# ---- setup ----
bootstrap-token:
	@test ! -f .env || ! grep -q '^PROXMOX_VE_API_TOKEN=' .env || { echo ".env already has a token; remove that line to re-bootstrap"; exit 1; }
	$(SSH) $(PVE_HOST) 'bash -s' < bootstrap/create-tofu-token.sh | grep '^PROXMOX_VE_API_TOKEN=' >> .env
	@chmod 600 .env
	@grep -q '^PROXMOX_VE_API_TOKEN=' .env && echo "Token saved to .env" || echo "No token written - see output above"

secrets-init:
	bootstrap/secrets-init.sh

secrets-edit:
	cd $(dir $(HOMENET_SECRETS)) && sops $(notdir $(HOMENET_SECRETS))

wifi-passwords:
	@bootstrap/wifi-passwords.sh

# Everything outside the repo needed to rebuild access, as one zip
backup:
	@bootstrap/backup.sh

# Login for the ntfy Android app (prints to your terminal only)
ntfy-phone:
	@echo "Server:   http://ntfy.home.arpa   (Android app: Settings -> Manage users / Default server)"
	@echo "Topic:    homenet-alerts"
	@echo "User:     phone"
	@printf "Password: "; cd $(dir $(HOMENET_SECRETS)) && sops -d --extract '["ntfy_phone_password"]' $(notdir $(HOMENET_SECRETS)); echo

ansible-deps:
	cd ansible && ansible-galaxy collection install -r requirements.yml

# ---- OpenTofu ----
init:
	$(TOFU) init

fmt:
	$(TOFU) fmt -recursive

validate:
	$(TOFU) validate

# The router's VM ID changes with each blue/green upgrade: look it up first.
ROUTER_ID = $(if $(filter core,$(STACK)),id=$$(tools/router-adopt.sh) && TF_VAR_router_vm_id=$$id)
plan:  ## extra args: make plan ARGS='-replace=...'
	$(ROUTER_ID) $(TOFU) plan -out=tfplan $(ARGS)

apply:
	$(TOFU) apply tfplan

router-rebuild-plan:  ## DESTROYS router VM config; re-run Ansible afterwards
	$(ROUTER_ID) $(TOFU) plan -out=tfplan \
	  -replace=proxmox_virtual_environment_file.openwrt_image \
	  -replace=proxmox_virtual_environment_vm.router

# ---- images ----
image:
	image/build.sh router

AP ?=
ap-image:
	@test -n "$(AP)" || { echo "usage: make ap-image AP=ap1"; exit 1; }
	image/build.sh ap $(AP)

ap-images:
	for ap in ap1 ap2 ap3 ap4; do image/build.sh ap $$ap || exit 1; done

ap-flash:
	@test -n "$(AP)" || { echo "usage: make ap-flash AP=ap2"; exit 1; }
	image/ap-flash.sh $(AP)

image-convert:
	image/convert.sh

# ---- Ansible ----
router-check:
	$(ANSIBLE) playbooks/router.yml --check --diff

router:
	$(ANSIBLE) playbooks/router.yml --diff

# Blue/green (tools/router-green.sh): the same config, applied to the green
# copy through the E5. Connection sharing is off so this can never reuse a
# connection to the live router (both answer on 192.168.109.1). Includes the
# app's status/blocking commands (an upgrade wipes them), so green is complete
# before it goes live.
GREEN_ARGS = -e '{"ansible_ssh_args": "-o ControlMaster=no -o ControlPath=none -o IdentitiesOnly=yes", "ansible_ssh_common_args": "-o ProxyCommand=\"ssh -i $(SSH_KEY) -o BatchMode=yes root@192.168.109.2 ip netns exec green nc %h %p\""}'
router-green:
	$(ANSIBLE) playbooks/router.yml --diff $(GREEN_ARGS)
	$(ANSIBLE) playbooks/openwrt-status.yml --diff --limit router $(GREEN_ARGS)

router-metrics:  ## only the router's stats parts (device names collector) - no network changes
	$(ANSIBLE) playbooks/router.yml --diff --tags router-metrics

LIMIT ?=
aps-check:
	$(ANSIBLE) playbooks/aps.yml --check --diff $(if $(LIMIT),--limit $(LIMIT))

aps:  ## REPAIR=1 forces a full Wi-Fi restart (after the broadcast check)
	$(ANSIBLE) playbooks/aps.yml --diff $(if $(LIMIT),--limit $(LIMIT)) $(if $(REPAIR),-e wifi_force_repair=true)

ap-metrics:  ## only the stats parts of the AP role - no network/Wi-Fi changes
	$(ANSIBLE) playbooks/aps.yml --diff --tags packages,ap-metrics $(if $(LIMIT),--limit $(LIMIT))

openwrt-status:  ## the app's status/blocking commands on the router + APs (an upgrade wipes them)
	$(ANSIBLE) playbooks/openwrt-status.yml --diff $(if $(LIMIT),--limit $(LIMIT))

# One firmware upgrade now, by the update runner, armed or not. DEVICE=images
# builds the images first. It runs on admin-services on its own: Ctrl-C or a
# lost connection only stops the log here (firmware-log picks it up again).
# REFLASH=1: also when the device is on that version already (to test an image or the process).
# Address from private.yml (admin_services_vm), like Ansible: its host key is known by address.
ADMIN_HOST ?= admin@$(shell awk '/^admin_services_vm:/{f=1;next} f&&$$1=="ip:"{print $$2;exit}' $(HOMENET_PRIVATE))
DEVICE ?=
firmware-supervised:
	@test -n "$(DEVICE)" || { echo "usage: make firmware-supervised DEVICE=images|ap4|ap3|ap2|ap1|router"; exit 1; }
	@printf 'Run "%s" now on the live network? [y/N] ' "$(DEVICE)"; read -r a; [ "$$a" = y ]
	$(SSH) $(ADMIN_HOST) sudo homenet-runner supervised $(DEVICE) $(if $(REFLASH),reflash)
	@$(MAKE) --no-print-directory firmware-log

firmware-log:
	$(SSH) $(ADMIN_HOST) sudo journalctl -u homenet-runner-supervised -n 50 -f

services-check:
	$(ANSIBLE) playbooks/services.yml --check --diff

services:
	$(ANSIBLE) playbooks/services.yml --diff

mac-check:
	$(ANSIBLE) playbooks/mac.yml --check --diff

mac:
	$(ANSIBLE) playbooks/mac.yml --diff

mac-admin:
	$(ANSIBLE) playbooks/mac-admin.yml --diff --ask-become-pass

# Stats exporters on the Windows PC: installs or updates them (nothing to do
# when they are current). WINPC = its name in ~/.ssh/config.
WINPC   ?= winpc
MONVAR   = $$(awk '/^$(1):/{print $$2}' ansible/inventory/group_vars/all/monitoring.yml)
windows:
	@scp -q tools/windows-exporters/install.ps1 $(WINPC):homenet-exporters.ps1
	@ssh $(WINPC) "powershell -NoProfile -ExecutionPolicy Bypass -File homenet-exporters.ps1 -WindowsExporter $(call MONVAR,windows_exporter_version) -GpuExporter $(call MONVAR,gpu_exporter_version) -Reader $(call MONVAR,monitoring_host_ip) -WindowsPort $(call MONVAR,windows_exporter_port) -GpuPort $(call MONVAR,gpu_exporter_port)"; \
	  r=$$?; ssh $(WINPC) "del homenet-exporters.ps1"; exit $$r

ssh-keys-check:
	$(ANSIBLE) playbooks/ssh-keys.yml --check --diff $(if $(LIMIT),--limit $(LIMIT))

ssh-keys:
	$(ANSIBLE) playbooks/ssh-keys.yml --diff $(if $(LIMIT),--limit $(LIMIT))

speedtest-now:
	$(SSH) admin@10.10.10.5 'curl -s -X POST http://127.0.0.1:9106/run'

# Line-loss evidence bundles (modem watchdog on admin-services) -> this Mac.
# They hold ISP addresses and line details: never put them in the repo.
EVIDENCE_DIR ?= $(HOME)/Downloads/comcast-evidence
line-evidence:
	@mkdir -p "$(EVIDENCE_DIR)"
	@cd ansible && ansible admin_service_vms -b -m shell -a \
	  'tar -C /var/lib/private/modem-watchdog -czf /root/line-evidence.tgz evidence' >/dev/null
	@cd ansible && ansible admin_service_vms -b -m fetch -a \
	  'src=/root/line-evidence.tgz dest=$(EVIDENCE_DIR)/line-evidence.tgz flat=yes' >/dev/null
	@tar -xzf "$(EVIDENCE_DIR)/line-evidence.tgz" -C "$(EVIDENCE_DIR)" && rm "$(EVIDENCE_DIR)/line-evidence.tgz"
	@ls -1 "$(EVIDENCE_DIR)/evidence"

admin-services-check:
	$(ANSIBLE) playbooks/admin-services.yml --check --diff

admin-services:
	$(ANSIBLE) playbooks/admin-services.yml --diff

# Intrusion detection VM (Suricata). suricata-init: its logins, once.
suricata-init:
	@bootstrap/suricata-init.sh

suricata-check:
	$(ANSIBLE) playbooks/suricata.yml --check --diff

suricata:
	$(ANSIBLE) playbooks/suricata.yml --diff

dns-check:
	$(ANSIBLE) playbooks/dns.yml --check --diff

dns:
	$(ANSIBLE) playbooks/dns.yml --diff

pve-check:
	$(ANSIBLE) playbooks/pve.yml --check --diff

pve:
	$(ANSIBLE) playbooks/pve.yml --diff

# ---- automatic updates ----
runner-init:
	@bootstrap/runner-init.sh

# The runner's private age key (prints to your terminal only)
runner-key:
	@cd $(dir $(HOMENET_SECRETS)) && sops -d --extract '["runner_age_key"]' $(notdir $(HOMENET_SECRETS))

runner-check:
	$(ANSIBLE) playbooks/runner.yml --check --diff

runner:
	$(ANSIBLE) playbooks/runner.yml --diff

e5-update-check:
	$(SSH) $(PVE_HOST) homenet-e5-update check

# Interactive: shows what will be installed, asks, then runs with the same
# script as the weekly timer (warning on ntfy, restart if needed, self-check).
e5-update-now:
	$(SSH) -t $(PVE_HOST) homenet-e5-update run --now

# The Mac's weekly update (roles/mac_updates), by hand. The login user is in
# private.yml (mac_user).
MAC_LOGIN = $$(awk '/^mac_user:/{print $$2}' $(HOMENET_PRIVATE))@mac-mini.home.arpa
mac-update-check:
	@$(SSH) $(MAC_LOGIN) homenet/mac-update/homenet-mac-update check

mac-update-now:
	@$(SSH) -t $(MAC_LOGIN) homenet/mac-update/homenet-mac-update run --now

wifi-status:
	@tools/wifi-status.sh

wifi-channels:  ## read-only; ROUNDS=10 GAP=20 (seconds) to change the sampling
	@python3 tools/wifi-channels.py

# ---- Android app (android/) ----
# Built with Android Studio's Java; the SDK is the one Android Studio installed.
ANDROID_JAVA ?= /Applications/Android Studio.app/Contents/jbr/Contents/Home
ANDROID_SDK  ?= $(HOME)/Library/Android/sdk
GRADLE   := cd android && JAVA_HOME="$(ANDROID_JAVA)" ANDROID_HOME="$(ANDROID_SDK)" ./gradlew -q
ADB      := adb $(if $(SERIAL),-s $(SERIAL))
ANDROID_APK := android/app/build/outputs/apk/release/app-release.apk

android-key:
	@ANDROID_JAVA="$(ANDROID_JAVA)" tools/android-key.sh

android:
	@test -e $(dir $(HOMENET_SECRETS))android-signing.properties || { echo "No signing key yet: run make android-key"; exit 1; }
	$(GRADLE) :app:assembleRelease
	@echo "Built $(ANDROID_APK)"

android-install: android
	$(ADB) install -r $(ANDROID_APK)

android-setup:
	@python3 tools/android-setup.py

# ---- admin VPN (WireGuard) ----
# Ansible's Python has the YAML and crypto libraries tools/vpn.py needs.
ANSIBLE_PY = $(shell head -1 "$$(command -v ansible)" | cut -c3-)
vpn-init:
	@$(ANSIBLE_PY) -I tools/vpn.py init

NAME ?=
QR ?=
vpn-client:
	@test -n "$(NAME)" || { echo "usage: make vpn-client NAME=mac   (QR=1 for a phone)"; exit 1; }
	@$(ANSIBLE_PY) -I tools/vpn.py client $(NAME) $(if $(QR),--qr)

# ---- safety ----
scan:  ## committed history + staged changes (ignored files like build/ are excluded)
	gitleaks git . --redact --no-banner
	gitleaks git --pre-commit --staged --redact --no-banner
