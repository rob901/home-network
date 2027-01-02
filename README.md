# home-network

A self-managed home network built like a small business would build it:
everything defined as code, deployed with standard open-source tooling.

- **Router:** OpenWrt VM on a Proxmox host (BOSGAME E5, Ryzen 5300U)
- **Wi-Fi:** 3× Cudy WR3000S running OpenWrt as "dumb" APs (one wired anchor, two wireless mesh nodes)
- **Tooling:** OpenTofu, Ansible, OpenWrt Image Builder, SOPS + age, Make

> This repository is **public**. It contains no secrets and no private network
> details — those live outside the repo (see [Secrets & private config](#secrets--private-config)).

## Architecture

```
Internet ── Modem ── [nic1] E5 / Proxmox [nic0] ── AP1 (anchor) ┄┄ mesh ┄┄ AP2, AP3
                         │                 │
                     vmbr1 (WAN)       vmbr0 (LAN trunk: mgmt untagged + VLANs tagged)
                         └──► OpenWrt VM ◄─┘
                                  │
                              vmbr2 (servers, + VLAN 10) ──► services VMs
```

The Proxmox host only provides virtual switches (Linux bridges); the OpenWrt
VM does all routing, firewalling, DHCP and DNS. Proxmox has **no IP on the
WAN side**; it lives on the management network and reaches the internet
through the OpenWrt VM.

| Bridge | Physical NIC | Purpose |
| --- | --- | --- |
| `vmbr0` | `nic0` | LAN trunk to the anchor AP. Management untagged, user VLANs tagged. Proxmox mgmt IP lives here. VLAN-aware, so a VM can join one VLAN with a tag on its NIC (`bridge`/`vlan_id` in `tofu/modules/debian-vm`). Made VLAN-aware once with `bootstrap/vmbr0-vlan-aware.sh` (auto-rollback), then imported into `tofu/core`. |
| `vmbr1` | `nic1` | WAN — modem. OpenWrt only, no host IP. |
| `vmbr2` | none | server-network (`servers` in config) for service VMs. The router bridges it with VLAN 10, so VMs and wired hosts on AP ports share one network. |

## Networks

Convention: user networks are `10.10.N.0/24` with **VLAN ID = N**. The router is `.1` everywhere.

| Network | VLAN | Subnet | DHCP | Wi-Fi | May reach |
| --- | --- | --- | --- | --- | --- |
| Management (`lan`) | untagged | `192.168.109.0/24` | no (static) | none — wired | everything except guest |
| server-network (`servers`) | 10 + vmbr2 | `10.10.10.0/24` | yes | none — wired AP ports | internet |
| Guest | 30 | `10.10.30.0/24` | yes | yes | internet only — isolated |
| Lab (`lab`) | 50 | `10.10.50.0/24` | yes | none — AP1 `lan4` only | internet only — isolated; for a macOS VM on the Mac mini that tests untrusted software |
| *Private admin network* | *private* | *private* | yes | yes (WPA3 only) | management — see below |
| *admin-network* (`adminnet`) | *private* | *private* | no (static) | none — E5 VMs only, not on the APs | admin VMs: Pi-hole, admin-services, suricata |

Fixed management addresses: router `.1`, Proxmox `.2`, setup laptop `.10`, APs `.11`–`.13`.

Only management (and the private admin network) can log in to the router;
every other network gets DHCP, DNS and ping from it and nothing else. No public
network can reach management. Guest is isolated: internet only, only the admin
network can reach into it, and guest devices can't see each other on Wi-Fi.
Lab is isolated the same way, and private addresses on the internet side (the
modem's page) are closed to it too. Only the admin VPN can reach into it. The
Mac mini has no address on it: its second network adapter only serves the VM.

## Private admin network

Management is reachable over Wi-Fi **only** through a dedicated admin network.
Its specifics (VLAN ID, subnet, SSID name, password) are deliberately **not in
this repo**. This section explains how it works so it can be rebuilt or
reasoned about without them.

**How it works**

1. A **Wi-Fi network** on the APs (not hidden: hiding it adds no security, and makes devices call out its name everywhere), **WPA3-SAE only** (no WPA2 fallback) with
   **management frame protection required** (802.11w) and a long random passphrase.
2. The APs map that SSID to a **dedicated VLAN**, carried tagged over the
   trunk (`vmbr0`) to the router like any other VLAN. VLAN IDs and IP
   addresses are never visible over the air — WPA encryption covers them.
3. The router gives that VLAN its own interface, subnet, DHCP pool and
   **firewall zone**. The zone may log in to the router and is the **only
   zone with a forwarding into management** (`lan`).
4. Hiding the SSID is for the human side only (keeps it off casual Wi-Fi
   lists). Security comes from WPA3, the firewall, and key-only SSH.

**Where its pieces live**

| What | Where | In repo? |
| --- | --- | --- |
| VLAN ID, subnet, firewall zone + forwardings | `~/.config/home-network/private.yml` | No |
| SSID name (`admin_ssid`), passphrase (`admin_wifi_password`) | `~/.config/home-network/secrets.sops.yaml` (encrypted) | No |
| File structure / placeholder example | [`ansible/private.example.yml`](ansible/private.example.yml) | Yes |
| Merge logic | [`ansible/playbooks/router.yml`](ansible/playbooks/router.yml) (`private_networks`, `private_firewall_zones`, `private_firewall_forwardings`, `private_firewall_rules`) | Yes |

Ansible merges `private.yml` into the public inventory at run time, so the
router templates treat the admin network exactly like the others.

**admin-network** (`adminnet` in config) is a second private VLAN for the admin
VMs (Pi-hole, admin-services) only. It exists only on the E5 (`vmbr0`) and the
router: `aps: false` keeps it off the APs and the mesh, there is no SSID, and
`dhcp: false` turns DHCP off. Keeping the VMs off the Wi-Fi VLAN means the
router's firewall sits between your devices and them (devices on the same
VLAN talk directly, past the router). Its zone takes DHCP/DNS/ping from the
router plus rules for one host (`private_firewall_rules`): SSH to the router
and access to management, both for admin-services only (dashboard and update
runner). Pi-hole can't open anything in management. The two VMs share a
network, so the router can't separate them: admin-services itself refuses
connections from its own network (`homenet-neighbours-firewall`,
`roles/admin_services`), because the Homenet app's API has no login.

**Telling a new session (or future you) about it:** "The admin network is
defined in `~/.config/home-network/private.yml` (VLAN/subnet/firewall) with
its SSID and passphrase in `secrets.sops.yaml`. Read `private.yml` for the
values; don't copy them into the repo."

## Secrets & private config

Nothing secret or private is committed. Everything lives under your home directory:

| File | Contents | Notes |
| --- | --- | --- |
| `.env` (repo root, gitignored) | `PROXMOX_VE_API_TOKEN`, `SSH_KEY` path | Created by `make bootstrap-token` |
| `~/.config/sops/age/keys.txt` | age private key | **Back up in a password manager.** Losing it loses the secrets. |
| `~/.config/home-network/secrets.sops.yaml` | Router root password, Wi-Fi passphrases | Encrypted with SOPS/age; safe to back up |
| `~/.config/home-network/private.yml` | Private network definitions, DHCP reservations (MACs), retired SSH keys | Not secret, just not public |
| `~/.ssh/<key>` (path = `SSH_KEY` in `.env`) | SSH login key for every device | **Back up with the age key.** Personal key, used only for this network. |

**Backup:** `make backup` puts all of the above in one zip,
`~/Downloads/files-YYYY-MM-DD-HHMM.zip` (date and time to the minute, so
several backups a day each keep their own file). It also includes `~/.config/home-network/backups`
(AP flash dumps) and the OpenTofu state, plus `RESTORE.txt` with the restore
steps. It refuses to write the zip if the age key can't open the secrets.
The zip is unencrypted and holds the keys to everything: upload it to the
offline location, then delete it. Re-run it after changing secrets,
`private.yml`, keys or infrastructure. The Proxmox root password is not in it
(keep that in the password manager).

Guards: `.gitignore` excludes all of the above patterns; a **gitleaks
pre-commit hook** blocks commits containing secrets; `make scan` scans history.

### SSH keys

One key (`SSH_KEY` in `.env`) logs in to the router, APs, Proxmox and VMs.
`make ssh-keys` keeps it authorized everywhere and removes any key listed in
`ssh_retired_key_files` (`private.yml`); other keys on a host, such as
Proxmox's own `root@<node>` key, are left alone. It refuses to retire the key
it is using, then checks that a fresh login still works. New images and VMs
pick up `SSH_KEY` automatically.

**Keys only, everywhere.** No device accepts an SSH password: the router and
APs (dropbear), the VMs, the E5 (`make pve`, `roles/proxmox_host`) and the Mac
mini (`make mac-admin`, `roles/mac_admin`). The key is in `make backup`. Ways
in without it: the E5 web UI (root password + one-time code; its Shell button)
or its own keyboard and screen (password only); the Mac mini's keyboard and screen or Screen Sharing; an
AP's break-glass port. A failed SSH login anywhere sends an alert (below).

The E5 web UI's one-time code was set up by hand (Datacenter -> Permissions ->
Two Factor), with recovery keys. Lost both: over SSH, `pveum user tfa list
root@pam`, then `pveum user tfa delete root@pam --id <id>`. SSH, the update
runner and OpenTofu (its own API token) don't use it.

Rotating: create the new key, list both in `ssh_key_files` in `private.yml`,
`make ssh-keys`, switch `SSH_KEY` in `.env`, run the `make *-check` targets,
then drop `ssh_key_files`, add the old key to `ssh_retired_key_files` and
`make ssh-keys` again.

## Repository layout

```
bootstrap/        one-time setup: Proxmox API token, secrets store
image/            OpenWrt Image Builder: router/ (Proxmox VM) and ap/ (Cudy WR3000S), each
                  an image.conf + first-boot defaults; built by image/build.sh
tofu/core/        OpenTofu "core" stack: Proxmox bridges + OpenWrt router VM
tofu/services/    OpenTofu stack: pihole + admin-services + suricata (admin-network) and server-services (servers) VMs
tofu/modules/     shared OpenTofu modules (debian-vm)
tools/            Wi-Fi status script and the Homenet app's API server (tools/wifi-web)
ansible/          inventory (network design as data), roles, playbooks
android/          Homenet Android app (Kotlin/Compose): status tiles + alerts (`make android-install`)
Makefile          entry point for everything — run `make help`
```

OpenTofu stacks are split by blast radius: `tofu/core` holds the network
foundation; `tofu/services` holds the service VMs (`make plan STACK=services`).

## Common tasks

```bash
make help                 # list everything

# one-time setup
make bootstrap-token      # Proxmox API token for OpenTofu -> .env
make secrets-init         # create/extend encrypted secrets (random values)
make ansible-deps         # Ansible collections

# infrastructure (Proxmox)
make plan && make apply

# router image
make image                # build custom OpenWrt image (Docker; ~10 min on Apple Silicon)
make router-rebuild-plan  # recreate the router VM from the current image, then: make apply

# access point images (one per AP: hostname + mgmt IP baked in)
make ap-image AP=ap1      # -> build/openwrt-ap/*-ap1-*-sysupgrade.bin
make ap-images            # ap1, ap2, ap3

# router configuration
make router-check         # dry run with diffs
make router               # apply (auto-rolls back within 90s if the router becomes unreachable)

# server-services VM (server-network, 10.10.10.5)
make plan STACK=services && make apply STACK=services
make services-check       # dry run
make services             # Docker + line monitoring collectors
make admin-services-check / make admin-services   # admin-services VM (from admin)
make suricata-check / make suricata   # intrusion detection VM (from admin)
make dns-check / make dns # Pi-hole VM (from admin)

# Mac mini (server-network): Docker via Colima
make mac-check / make mac # packages, Colima VM, Wi-Fi off (no password needed)
make mac-admin            # one-time: power settings + start Colima at boot (asks for the Mac password)
make ssh-keys-check / make ssh-keys   # SSH login keys on every device (see "SSH keys")

make secrets-edit         # view/change secrets
make scan                 # secret scan
```

### Rebuilding the router from scratch

```bash
make router-rebuild-plan && make apply
ssh-keygen -R 192.168.109.1     # new VM, new host key
make router
```

### Flashing an access point (one-time, per AP)

The stock Cudy firmware only accepts Cudy-signed files, and OpenWrt publishes
no `factory` image for the WR3000S, so it's a two-step flash. Mac connected
straight to the AP, E5 unplugged; set the Mac's adapter to a manual IP with
**no router** at each step so internet stays on Wi-Fi.

1. Check the label: **WR3000S V1.0** (OpenWrt profile `cudy_wr3000s-v1`, Cudy code `R59`).
2. Stock UI `http://192.168.10.1` (Mac `192.168.10.10`) → General settings →
   Local update → Cudy's signed OpenWrt file (`cudy_wr3000s-v1-sysupgrade_<date>.bin`
   from the "WR3000S 1.0" zip linked on Cudy's
   [OpenWrt Software Download](https://www.cudy.com/en-us/blogs/faq/openwrt-software-download) page).
3. Cudy OpenWrt at `192.168.1.1` (Mac `192.168.1.10`) → `make ap-flash AP=apN`: checks the
   model, backs up the unit's calibration/MAC partitions to
   `~/.config/home-network/backups/apN/`, uploads + tests our image, then flashes it
   without keeping settings. (Manual alternative: LuCI → System → Backup/Flash
   Firmware, **Keep settings off** — but take the backup.)
4. AP comes up at `192.168.109.1N`, radios off, key-only SSH (Mac back to `192.168.109.10`).

Tip: if Cudy's upload page bounces back without flashing, retry in a private browser window.
Use the standard image, not the `ubootmod` variant (that one rewrites the bootloader).

## Access points and mesh

AP1 is wired to the E5 (its `wan` port is the trunk). AP2 and AP3 reach it over
an encrypted 802.11s mesh on the 5 GHz channel, with **batman-adv** on top so
every network crosses the mesh. Every AP has the same wired ports:

| Port | AP1 | AP2 / AP3 | AP4 (garage) |
| --- | --- | --- | --- |
| `wan` | uplink to the E5 (trunk) | servers | off |
| `lan3` | management | management | management |
| `lan1`, `lan2`, `lan4` | servers | servers | off |

A device plugged into a servers port raises the "new device" alert the first
time, like one on management (security alerts, below).

Each VLAN crosses the mesh as its own `bat0.<vlan>` device, bridged untagged
into that VLAN (`bat0` itself is not a bridge port: batman-adv only carries
VLANs registered this way, and a registered `bat0.<vlan>` captures its frames
before the bridge would see them). Guest also gets batman-adv `ap_isolation`,
so guests can't reach each other across APs.

```bash
make aps-check            # dry run, all APs
make aps LIMIT=ap2        # apply to one AP
make wifi-status          # mesh links + every client's AP, band, signal, speed
make wifi-channels        # how busy 2.4 GHz ch 1/6/11 are at each AP; best channel plan (~3 min, read-only)
```

Roaming: **usteer** runs on every AP. The APs share what they hear over
management and steer clients (802.11k/v) to an AP that hears them clearly
better (thresholds in `group_vars/aps.yml`, tuned from walk-tests). Extra
packages like usteer are installed offline: Ansible copies the feed's signed
index plus the sha256-pinned package, and apk verifies OpenWrt's signature.

**The Homenet app's API** (tools/wifi-web) — always on at
`http://admin-services.home.arpa:8080/api`, **admin network only**. It feeds
the Android app's network pages (Home, This Device, Speed Check, Connections,
Blocked Devices, Join Guest; see *Android app* below). It had its own web page
until 2026-12-19, when the app replaced it; now it answers only the app's exact
paths (`/api`, `/api/guest`, `/api/spot`, `/api/block`, `/api/unblock`,
`/api/speed/*`). It reads each AP (Wi-Fi clients, which wired port each MAC is on)
every 2 s and the router (DHCP leases, neighbour table, networks, fixed names)
every 4 s over SSH, by running `homenet-status` on them (`openwrt_status`
role). The VM has its own SSH key, created on the VM and never copied off it,
and the router and APs accept that key **only** for an allow-list
(`homenet-remote`): `homenet-status` everywhere, plus `homenet-block
list|block|unblock` on the router. Dropbear forces that gate and allows no
terminal and no forwarding. The key, the
devices' real host keys and the guest Wi-Fi details reach the service as
systemd credentials. Recordings: `/var/lib/wifi-web` on the VM. Re-run
`make admin-services` after reflashing an AP or the router.

**Blocking devices.** In the app, on a device's page: *Pause 30 min / 1 hour / 2 hours* or
*Block device connection* (until unblocked); **Blocked Devices** lists them
with *Unblock*. The router drops everything a blocked MAC sends through it -
internet and every other network - in its own nftables table
(`inet homenet_block`, a set with timeouts, so pauses end by themselves;
firewall reloads don't touch it). The device stays on Wi-Fi or its cable and
keeps its address, so unblocking is instant. Blocks are runtime state, not
code: saved on the router in `/etc/homenet-blocked` and restored at boot (lost
if the router VM is rebuilt). The API refuses to block the device you're
using, the APs, the E5 and its VMs, and management, and logs every change to
`/var/lib/wifi-web/blocks.csv`. From a shell: `ssh root@router homenet-block
list`. Note: devices with a private (randomised) Wi-Fi address can get a new
one by forgetting the network, which ends the block; admin-network approvals
(next) close that gap for admin.

Wired ports can be turned off per AP for places where anyone could plug in:
`ap_ports_disabled` in `hosts.yml`, and a port's network changed with
`ap_port_overrides`. AP4 (garage): only `lan3` is on, as management for
recovery; the other four are off. Disabled ports belong to no network and stay
down.

Adding or rebuilding a mesh AP: flash it, wire a laptop to its `lan3`
(`192.168.109.10`, no router), uncomment it in `ansible/inventory/hosts.yml`,
`make aps LIMIT=apN`. It needs the cable only for this first run. Allow a minute
or two after a node joins for the mesh to learn where everything is.

Changes to how **management** crosses the mesh must be applied from the AP1
side first (laptop on AP1 `lan3`): a node configured differently from AP1 is
unreachable over the mesh.

## Admin services VM

`admin-services` (VM 120) sits on admin-network (a VLAN-tagged NIC on `vmbr0`;
its address is `admin_services_vm` in `private.yml`), so only admin devices can
open it. Debian 13 cloud image from `tofu/services`, configured by
`make admin-services` (run from admin).

| Service | Address |
| --- | --- |
| Homenet app API | `http://admin-services.home.arpa:8080/api` |
| iperf3 | `iperf3 -c admin-services.home.arpa` |

**Modem watchdog** (`tools/modem-watchdog`, systemd, settings in
`group_vars/admin_service_vms.yml`). Every 2 minutes it reads the modem,
pings the modem / ISP hop / Cloudflare / Google and checks the latest internet
speed test (it may read `server-services:9106` and ask for a test now). It
acts only on problems people would feel:

- modem page unreachable, not Operational, or fewer than 32 down / 4 up
  channels locked - for 10 minutes;
- 20%+ ping loss to every internet target, averaged over 10 minutes (loss to
  the modem alone doesn't count);
- 2 speed tests in a row below 400 Mbit/s (after one slow result it asks for
  a confirmation test right away, which always uses another test server).

Losing an OFDM channel by itself is only written down. When a problem lasts it
saves a snapshot, runs a speed test (not for ping loss: it can't finish then)
and notifies the phone (ntfy). In
`act` mode (on since 2026-12-17, after a week of `observe`) it says "rebooting
in 2 min" (`watchdog_grace_minutes`), with **Cancel** / **Reboot now** buttons,
and reboots unless you tap Cancel. In `observe` mode the notification only
says it *would* reboot now, with a **Reboot now** button. After a reboot it sends a
before/after summary. At most one reboot (or "would reboot") per 6 hours. The
reboot is the modem page's own Reboot button (`buttonSelect=2`, fixed in the
code - `3` would be a factory reset).

The buttons post to `homenet-control` as a third ntfy account (`buttons`, may
only post there). They carry a one-time code that came with that alert. The
watchdog ignores anything without a current code.

It keeps its own history for 30 days, longer than the modem's ~50-entry log,
in `/var/lib/private/modem-watchdog`:

- `readings/` - every reading, with channels and pings;
- `events.jsonl` - the modem's event log;
- `journal.jsonl` - problems, notes, decisions;
- `incidents/` - a full snapshot each time it would act.

## Line monitoring (server-services VM + Mac mini)

`server-services` (VM 110, `10.10.10.5`, 1 CPU / 2 GB) runs on the servers
network: Debian 13 cloud image created by `tofu/services`, configured by
Ansible (`make services`) with Docker, unattended upgrades, the guest agent and
the collectors below. It has no management NIC. The collectors answer **only
the Mac mini** (`collectors_reader`): an nftables table of its own drops their
ports for everyone else (Debian's `nftables.service` is not used - it would
flush Docker's rules).

Prometheus + Grafana and ntfy run on the Mac mini (`make mac`,
`roles/mac_services`), behind Caddy on port 80 (one name per app):

| Service | Address |
| --- | --- |
| Grafana | `http://grafana.home.arpa` - from servers or admin. User `admin`, password `grafana_admin_password` in secrets |
| ntfy (push notifications) | `http://ntfy.home.arpa` - see below |
| Prometheus | Mac mini only (`127.0.0.1:9090`); UI via `ssh -L 9090:127.0.0.1:9090 <user>@mac-mini.home.arpa` |

Grafana opens on **Home**: one screen of tiles (alerts firing, internet,
modem signal, hosts, access points, Wi-Fi devices, mesh link, security fixes)
plus the firing alerts, ping and speed tests. Click a tile for its detail
dashboard (Internet line, Cable modem signal, Hosts, Access points, Updates);
the "Home network" links at the top lead back. Set as the organisation's home
page by `make mac` (through Grafana's API).

**Notifications (ntfy).** Alerts (e.g. from the modem watchdog) appear on the
phone through the ntfy Android app, on the home network (admin).
Nobody gets in without an account (`auth-default-access: deny-all`); three
accounts are defined in its config, passwords in secrets, only bcrypt hashes on
the Mac: `phone` reads `homenet-alerts` and `homenet-info` and may post to `homenet-control` (the
notification buttons: cancel / reboot now), `watchdog` the reverse, and
`buttons` (sent with the alerts' buttons) may only post to `homenet-control`. Nothing
connects into the admin network: the watchdog on admin-services posts out and
reads its commands from ntfy. Phone setup: install **ntfy** (Play Store or
F-Droid), Settings → Manage users → add `http://ntfy.home.arpa` with the login
from `make ntfy-phone`, then subscribe to `homenet-alerts` and `homenet-info`
on that server (info: FYI messages - priority 2, no buttons - which can be set
to silent), and set Settings → Connection protocol → **WebSockets** (better for
the battery; Caddy passes WebSockets through as is).

**Priorities** (every sender): 5 urgent (something failed, or the internet is
about to drop), 4 heads-up or problem, 3 waiting for you, 2 FYI (info topic).

**Dashboards** (Grafana → Dashboards → Home network) are code: written by
`tools/grafana-dashboards/build.py` into `roles/mac_services/files/dashboards`,
installed by `make mac`, read-only in Grafana. To change one: edit `build.py`,
run it, then `make mac`.

- **Internet line**: status tiles (the modem ones open Cable modem signal),
  then speed tests coloured by test server, ping latency, loss and jitter per target (10th-90th
  percentile spread over 5 min; the prober uses fine buckets,
  `smokeping_buckets`), and whole-house WAN traffic.
- **Cable modem signal**: a "signal now" row (lowest/highest downstream
  power, lowest SNR, highest upstream power, DOCSIS 3.1 lock, online - green
  inside the usual DOCSIS ranges), downstream power/SNR by frequency (tilt) and
  over time, upstream power, OFDM MER/power/uncorrectable %, codeword errors,
  modem log events, uptime.
- Home, Internet line and Cable modem signal mark every **modem restart**
  (uptime under 15 min) on their graphs - the watchdog's, by hand or by itself;
  the ntfy messages say which.

Grafana's admin password is applied when Grafana first creates its database;
afterwards change it in Grafana. Of the admin network, only the admin VMs'
host health is pushed out (Hosts dashboard, alerts); Wi-Fi and Pi-hole data
stay in their own pages.

- **Modem exporter** (`tools/modem-exporter`, systemd): reads the cable modem's
  status page (`192.168.100.1`, Netgear CM1200) every 5 minutes - downstream
  power/SNR/errors per channel, the DOCSIS 3.1 (OFDM) channel, upstream power,
  and new event-log entries (`/var/lib/modem-exporter/events.jsonl`, MAC
  addresses stripped). Metrics on `:9105` for Prometheus. Password:
  `modem_password` in secrets, handed to the service as a systemd credential.
- **Internet speed tests** (`tools/speedtest-exporter`, official Ookla CLI,
  sha256-pinned): every 4 h (~1.6 GB per test at 940 Mbit/s - mind data caps),
  taking turns between a few servers (`speedtest_servers` in `private.yml`), so one slow server
  doesn't look like a slow line; a server that fails is skipped for the next,
  results with Ookla's shareable link in `/var/lib/speedtest-exporter/results.jsonl`.
  Run one now (e.g. during a slowdown): `make speedtest-now`.
- **Constant pings** (smokeping_prober, pinned): every second to the modem,
  the ISP's first answering router (`line_ping_targets_private` in
  `private.yml` - it reveals your area), Cloudflare and Google. Latency and
  packet loss per target; loss starting at the ISP hop points at the line.
- **WAN traffic** (the router's built-in node exporter): byte/packet/error
  counters for the WAN port only (`eth1`), so a slow speed test can be checked
  against what the rest of the house was using at that moment. The exporter
  listens only on the router's servers address (`10.10.10.1:9100`) and one
  firewall rule (`router_metrics` in `group_vars/routers.yml`) lets only the
  Mac mini reach that port. Nothing on server-network can reach the
  management network. WAN Mbit/s: `rate(node_network_receive_bytes_total{job="router"}[2m]) * 8 / 1e6`.
- **Prometheus** (Docker on the Mac mini, pinned): scrapes every 60 s. Useful queries:
  `min(modem_ds_power_dbmv)`, `rate(modem_ds_uncorrectable_total[15m])`,
  `modem_ofdm_mer_db`, `speedtest_download_mbps`, and ping loss:
  `1 - rate(smokeping_response_duration_seconds_count[5m]) / rate(smokeping_requests_total[5m])`.
  The Prometheus config is checked with promtool before Prometheus restarts.
- **Retention: 30 days everywhere** - Prometheus (8 GB backstop), the modem
  event log, speed test results, Wi-Fi dashboard recordings, Pi-hole's query history, system logs;
  Docker container logs capped at 3 x 10 MB each.

## Host monitoring (Hosts dashboard)

CPU, memory and storage for every monitored host, on one Grafana dashboard
(**Hosts**): an overview table (status, CPU, memory, fullest disk, VM disk
pool, uptime), then charts per host, the E5's thin pool and temperatures. Click
a host in the table to show only that one.

Hosts are listed once, in `monitored_hosts` (`group_vars/all/monitoring.yml`),
each with the same four labels: `host`, `zone`, `os`, `role`. Prometheus rules
(`roles/mac_services/templates/prometheus-rules.yml.j2`) turn each OS's raw
numbers into the same `host:*` stats, so Linux, macOS and Windows hosts all fit
the same dashboard.

How a host's stats reach Prometheus depends on its network:

- **Same network as the Mac mini (servers): read directly.** The Mac mini's
  own exporter (Homebrew `node_exporter`, started at boot by `make mac-admin`)
  listens on the Mac only; Prometheus, in Colima, reaches it as
  `host.docker.internal`.
- **More trusted networks (management, admin): pushed out.** Nothing may
  connect into those networks, so the host runs its own agent
  (`roles/host_agent`: `make pve` for the E5, `make admin-services` and
  `make dns` for the admin VMs - host health only, no app or DNS data). That is node_exporter on loopback plus Prometheus in agent mode,
  which sends to `http://metrics.home.arpa`. Caddy accepts only `POST
  /api/v1/write`, with one login per host (`metrics_push_<host>_password` in
  secrets, bcrypt hash on the Mac). The agent keeps unsent data while the Mac
  mini is away. The E5 also reports how full Proxmox's LVM-thin pool is (VM
  disks; if it fills, VMs stop) - node_exporter can't see that by itself.
- **Devices that can't run an agent (the OpenWrt APs): read by one that does.**
  `via: e5` in `monitored_hosts`: the E5's agent reads them over management and
  pushes their stats with its own (`make pve` after a change).

- **The Windows PC (`windows-pc`): read directly**, every 15 s. Two exporters run
  on it as Windows services, installed or updated by hand with `make windows`
  (`tools/windows-exporters/install.ps1`, over SSH; versions in
  `group_vars/all/monitoring.yml`): `windows_exporter` and, for the graphics
  card, `nvidia_gpu_exporter`. Its firewall lets only the Mac mini reach them.

**PCs that aren't always on** (`always_on: false`): no Host down alert. One FYI
message when the PC has been offline for 5 min, one when it is back, and nothing
in between. The dashboards show it as "Off", and the morning check skips it.

**Local AI dashboard:** what each AI model uses on the Windows PC. Graphs over
time (card load, power, memory, temperature, CPU, PC memory, speed) are coloured
by the model that was loaded, and bars compare the models over the time range
shown, counting only the time the card was busy. The model stats come from the home-ai project (its own repo) as a
text file in `C:\ProgramData\homenet\textfile`; the format is in
`tools/grafana-dashboards/build.py`.

Adding a host: add it to `monitored_hosts` (and a colour in
`tools/grafana-dashboards/build.py`), set up its exporter, then `make mac`.
History is kept 30 days, like everything else; it is lab data and not backed up.

## Alerts (Alertmanager -> ntfy)

Prometheus checks the alert rules every minute
(`roles/mac_services/templates/prometheus-alerts.yml.j2`); **Alertmanager**
(next to it on the Mac mini) groups them **per host** and posts to the ntfy
alerts topic: one message per machine listing its problems, a reminder every
12 h while still broken, and "back to normal" when it clears. ntfy turns
Alertmanager's JSON into that message with a template
(`roles/mac_services/files/ntfy-templates/homenet-alertmanager.yml`), priority
included. Alertmanager has its own ntfy login (write-only on alerts).

| Alert | Fires when | Wait | Priority |
| --- | --- | --- | --- |
| Host down | a host stops answering, or a pushed/relayed one sends nothing (every host in `monitored_hosts`, plus the router) | 5 min | 5 for the E5, router and Pi-hole; 4 others |
| Host restarted | an always-on machine (every one above) started less than 15 min ago, even if it was back too fast for "Host down". One message for machines that restart together, no "back to normal". Not 02:00-06:00, the update hours (`planned_restarts_*`): the morning check lists those | 2 min | 3 |
| Container down | an expected container isn't running | 3 min | 5 Pi-hole, 4 others |
| Service down | an expected systemd service isn't active | 3 min | 4 |
| Failed unit | anything systemd marks failed (catch-all, e.g. a nightly job that errored) | 5 min | 3 |
| Collector down | the modem, speed test or ping collector doesn't answer Prometheus | 5 min | 4 |
| Data stopped | no pings for 10 min, no modem reading for 15 min, no speed test for two runs | - | 3 |

The waits ride out planned restarts (VMs and the Mac ~1 min, the E5 ~2 min).
Add a minute or two on top: the health check, Prometheus' read and the rule
check each run once a minute.

**One root alert instead of a flood** (inhibit rules in
`alertmanager.yml.j2`): the router down mutes everything that reports through
it or runs on the E5; the E5's agent down mutes the APs it reads; a host down
mutes its own container/service/data alerts. If the router (or the whole E5)
is down, the phone can't be reached either - the alert arrives once it is back.

**What is checked on each host** (`homenet-health-metrics`, every minute,
node_exporter's textfile collector): failed systemd units, the services in
`host_agent_services` and the containers in `host_agent_containers` (Docker
Compose service names), set per group in `group_vars`. On the Mac mini a boot
service (`make mac-admin`) checks `mac_health_containers`.

**Security alerts** (title "Security", or the host for failed logins). These
are events: one message each, no "back to normal" (`kind=event`, their own
receiver in `alertmanager.yml.j2`).

| Alert | Fires when | Priority |
| --- | --- | --- |
| New device | the router hears a MAC on a network it hasn't seen there for 30 days. Every network except those in `router_unwatched_networks` (guest) | 5 on management / admin-network, 4 others |
| Blocked connections (tripwire) | a device on a network in `router_tripwire_networks` (guest, servers) opens a connection the firewall refuses: to the router's own ports beyond DHCP/DNS/NTP/ping, or into another network inside. Nothing there does that in normal use | 4; 5 for 50+ in 5 min (a scan) |
| Let in | a connection from the internet gets past the firewall (anything but the VPN port, DHCP, ping). Nothing is open, so a port was opened | 5 |
| Failed logins | a failed SSH login on the router, an AP, the E5, a VM or the Mac mini (keys only, so never in normal use), or a failed E5 web UI login | 4 |
| Lookalike network | an AP's hourly scan hears one of our Wi-Fi names (or a near copy: case, spaces, punctuation) from a radio that isn't ours (a fake "evil twin" network) | 5 admin, 4 guest |

Where they come from: the router's `homenet_security.lua` (neighbour table,
the counting-only nft table `inet homenet_security`) and `homenet_logins.lua`
(dropbear's log; also on the APs); the health script on the hosts (journal;
on the Mac mini the unified log, `health-metrics.sh.j2`);
on the APs `homenet-airscan` (cron, one AP at a time: :05, :20, :35, :50) and
`homenet_wifi_lookalike.lua`. Network names are exported, never the SSIDs.

**Internet security dashboard** (Grafana): what the internet tries (refused
attempts, ports, senders), whether anything got in, and where the servers
connect to. The router counts all of it in its own nftables table
(`inet homenet_traffic`, `traffic.nft.j2` + `homenet_traffic.lua`,
`make router-metrics`), which never blocks anything. Outgoing connections
(device, internet address, port, bytes) are recorded for
`router_record_networks` only: management, server-network and admin-network,
not guest or the admin Wi-Fi. Kept 30 days in Prometheus. Site names are in
Pi-hole's query log.

**Silencing** (planned work):
`docker compose exec alertmanager amtool --alertmanager.url=http://localhost:9093 silence add host=e5 --duration=1h --comment=...`
in `~/homenet/monitoring` on the Mac mini.

Not covered yet: the Mac mini itself, Alertmanager or ntfy dying (nothing is
left to send) - a "home stopped checking in" check from outside, later. Disk,
temperature and the like: later (the Android app now exists, see below).

## Intrusion detection (Suricata)

`suricata` (VM 122, admin-network) compares a **copy** of the traffic through
the router with about 49,000 published rules (ET Open), each describing
something known to be bad: contact with a malware server, a known attack, a
scan. It only reports. Nothing passes through it, so if it stops, the internet
keeps working.

- **The copy** is made on the E5 (`homenet-ids-copy`, `roles/proxmox_host`):
  both directions of the live router's `net0` (management and every VLAN) and
  `net2` (server-network's VMs), sent to the VM's second network card, which
  has no address. It is checked every minute, so it follows the router when an
  upgrade swaps VM 100 and 101. Off at once: `homenet-ids-copy off` and
  `systemctl disable --now homenet-ids-copy.timer` on the E5.
- **It sees** every network, guest included, as long as the traffic passes the
  router. Not: two devices on the same network talking to each other, or what
  is inside encrypted connections.
- **It keeps** findings only, 30 days, on the VM: no log of connections, sites
  or lookups. A finding does include the address or site it is about.
- **Findings** are on the *Intrusion detection* dashboard, and in a recap on
  the phone every six hours while it is being tuned. On the VM:
  `sudo homenet-ids show 24`.
- **Tuning:** look into every new finding first; nothing is ignored
  automatically. If it is our own traffic setting off a rule by mistake, add
  the rule, sender and destination to `suricata_expected`
  (`roles/suricata/defaults/main.yml`), then `make suricata`: it is then
  counted as "expected", and the rule still reports every other device. Only a
  rule that is no use here at all goes in `suricata_disabled_rules`. When it
  has settled: `suricata_recap_times: []`, and `suricata_alert_serious: true`
  (`group_vars/all/monitoring.yml`) for an alert as soon as something serious
  is found.
- **Updates:** Suricata with the VM's nightly Debian updates, rules every night
  at 04:20. Alerts when it gets no traffic, misses over 5% of it, or has had no
  new rules for 3 days.

First install: `suricata_vm` in `private.yml` (see `ansible/private.example.yml`),
`make suricata-init` (its logins), `make init STACK=services`, `make plan` / `make apply
STACK=services`, `make ssh-keys`, `make mac`, `make suricata`, `make pve`,
`make runner`.

## Android app (Homenet)

`android/` is the phone app for the home network: it takes over home alerts
from the ntfy app and replaces the old Wi-Fi dashboard web page (its data
comes from the same server, `tools/wifi-web`, now an API only). Kotlin + Jetpack Compose, Android 10+,
installed over USB (no Play Store, no Google/Firebase push). Side menu:

- **Home:** the whole network on one scrolling page: a status line (tap an
  issue to jump to it), internet use (download and upload as two charts, last
  speed test), the Grafana Home dashboard's stat panels as tiles (same queries,
  value texts, thresholds and links, so changing `build.py` changes the app
  too), access points, DNS and ad blocking, internet, and devices online.
  The **Problems now** tile opens the list of alerts firing right now
  (Prometheus' alerts through Grafana: summary, host, since when).
- **Notifications:** every home alert and FYI message, newest first, by day
  (filters: All / Needs you / Alerts / FYI). Kept on the phone for 30 days
  (newest 300); opening the page also pulls whatever ntfy still holds. Tapping
  a phone notification opens it here; its buttons work here too. "Needs you"
  holds alerts with buttons until one is pressed or their deadline passes
  (the senders' `until-<time>` tag; a day without one); the phone
  notification goes away at the deadline too.
- **This Device:** the phone's own signal, link rates and signal over time.
- **Speed Check:** save a named spot (signal averaged over 10 s) with an
  optional phone ↔ E5 speed test.
- **Connections, Blocked Devices:** every device by network; a device's page
  has its details and Pause / Block / Unblock.
- **Join Guest:** QR code (and password) for the guest Wi-Fi.
- **Settings:** alerts on/off, quiet hours, server addresses and logins, phone
  settings.

How alerts work: one WebSocket to ntfy (`homenet-alerts`, `homenet-info`, where
every sender posts) held by a foreground service ("Home alerts – Connected");
it reconnects on its own, after network changes and after a restart, and
catches up on missed messages. Priority 5/4/3/1-2 go to separate Android
channels (sound per channel in the app's notification settings). **Quiet
hours** (default 22:00-07:00): only priority 5 rings; the rest arrive silently.

Logins: ntfy user `phone` (read-only on the two topics), a Grafana token of the
**Viewer** service account `android-app` (one per phone, named model + serial
end; revoke in Grafana → Service accounts), and the Access points dashboard
API (admin network only, no login yet). Stored on the phone encrypted
with an Android Keystore key; the app is excluded from backups. Plain HTTP only
to `*.home.arpa`.

```
make android-key                  # once: release signing key -> ~/.config/home-network (in make backup)
make android-install [SERIAL=..]  # build the signed APK and install it on the phone plugged in
make android-setup   [SERIAL=..]  # give that phone its logins (nothing is printed)
```

Then on the phone: allow notifications, Settings → **Don't put to sleep**
(Samsung otherwise may delay alerts). The ntfy phone app isn't needed (retired
2026-12-19); the ntfy server stays as the home's message hub. Away from home it shows "Can't reach home" until the VPN; the
guest Wi-Fi can't reach it either.

## Access points (Access points dashboard)

The three APs on one Grafana dashboard (**Access points**): an overview table
(status, clients per band, CPU, memory, temperature, uptime, OpenWrt version,
channels), clients per AP and band, the weakest client signal per AP, every
Wi-Fi device now (signal, usable speed), active connections (download/upload
speed and totals per device), the mesh links between APs (signal and
speed, both directions), client and mesh traffic, radio noise, temperature
and channel use (how busy each channel is, and why). The device tables show
each device's name and IP from the router. Active connections also lists the
wired devices on the servers and admin networks (AP = `wired`), with traffic
the router counts per address (`homenet_wired` nft table and collector,
`router_wired_networks` in group_vars/routers.yml; `make router-metrics`).
Only traffic through the router is counted, not traffic between two devices
on the same network. The APs also appear on the Hosts dashboard.

- **On the APs:** OpenWrt's own exporter (`prometheus-node-exporter-lua` with
  the `wifi`, `wifi_stations`, `openwrt` and `thermal` collectors, in the image
  and in `ap_packages`), listening on the management address.
  `make ap-metrics` applies only this part of the AP role (packages + listen
  address; no network or Wi-Fi changes). Plus one small collector of our own,
  `roles/openwrt_ap/files/homenet_wifi_bytes.lua`: bytes per Wi-Fi device,
  read from hostapd (the standard collectors don't report them), and
  `homenet_wifi_survey.lua`: channel use per radio (time busy, receiving,
  sending on the channel in use).
- **Device names:** a collector on the router
  (`roles/openwrt_router/files/homenet_devices.lua`, `make router-metrics`)
  reports MAC, name and IP for every device it knows (fixed names, then DHCP
  leases). Prometheus keeps the newest name per MAC for 2 days
  (`device:name:info`), so names survive a router restart (its lease list is
  in RAM); devices that send no name show their MAC.
- **Getting out:** the E5's agent reads the APs (`via: e5`) and pushes. It keeps
  only the useful network counters and lower-cases MAC addresses so a mesh
  peer's MAC matches that AP's own radio.
- **Rules** (`ap:*` in `prometheus-rules.yml.j2`): clients per AP/network/band,
  which AP is at the other end of each mesh link (from each AP's own mesh BSSID,
  so no MAC addresses are in the repo), temperature, channel busy / sending /
  receiving (`ap:channel_*:ratio`, 5 min average).
- **Device MAC addresses and names** are kept in Prometheus (30 days) - never
  in the repo.

## Update status (Updates dashboard)

What is out of date, everywhere, on one Grafana dashboard (**Updates**). Check
only: nothing installs from here.

- **OS packages, per Debian host** (`roles/host_agent`): every 6 h each host
  refreshes its package list and simulates an upgrade, then writes the result
  for its node_exporter (`apt.prom`). That covers every waiting package and
  whether it's a security fix or a new kernel, whether a restart is needed,
  and when it last checked and last installed. It reaches Prometheus like
  the host's other stats.
- **Pinned software** (`roles/update_checks`, on server-services): daily at
  01:30 it compares each version pinned in the repo (`tracked_software` in
  `group_vars/all/updates.yml`: containers, the E5's agent, OpenWrt images)
  with the newest release on GitHub or downloads.openwrt.org.

server-services is in host monitoring too (read directly; its firewall allows
only the Mac mini). Not covered yet: the admin-network VMs, the Windows PC.
The Mac mini's Homebrew tools and Colima VM update themselves weekly (below);
macOS itself is not covered.

## Automatic updates

Lowest impact first, all in the 2-6 AM (Eastern) window. Every change that
takes the network down is announced on ntfy first, with **Accept** and
**Postpone 24 hours** buttons, and checked afterwards. Accept only answers the
notice (the update goes ahead as planned); Postpone moves it to the same time
the next day, and can be pressed again then. The notices carry their deadline,
so the Homenet app takes them out of "Needs you" once the update has started.

| What | Done by | When | Notes |
| --- | --- | --- | --- |
| Grafana, Prometheus, Caddy, ntfy (Mac mini); smokeping (server-services); E5 stats agent | Renovate → runner | nightly 02:00 | 3 days after release |
| VM operating systems (server-services, admin-services, Pi-hole, suricata) | each VM (Debian `unattended-upgrades`) | 02:30; restart only if needed: 03:00 / 05:15 / 03:20 / 03:40 | security updates; Suricata's rules at 04:20 |
| Pi-hole | Renovate → runner | Tue 03:00 | 7 days after release; DNS checked afterwards |
| Access points | Renovate → runner builds the images | Wed 03:00, one AP at a time (ap3 first: easiest to reach; then ap2, ap4, ap1), stops at a failure | OpenWrt releases, 7 days after release |
| Router | Renovate → runner builds the image | Thu 03:15 warning, ~03:30 upgrade | ntfy Wed 20:00; blue/green: a copy is upgraded and tested, then swapped in (~1 min offline) |
| E5 (Proxmox OS) | the E5 itself | Sat 03:45 warning, ~04:00 install | ntfy Fri 20:00; restart only if needed; self-check after boot |
| Mac mini (Homebrew tools + Colima VM) | the Mac itself | Sun 03:30 warning, ~03:45 upgrade | ntfy Sat 20:00; restart only if something was upgraded; self-check after boot |

**Renovate** (GitHub app; `renovate.json`) watches every version pinned in the
repo: container images in `group_vars`, binaries marked
`# renovate: github-releases`, and OpenWrt (`image/*/image.conf`, from
OpenWrt's release tags). It opens a pull request per update, once the
release is 3 days old (Pi-hole and OpenWrt 7). **Minor and patch updates
merge on their own** (auto-merge on since 2026-12-17); **major** updates
(label `major`) wait for you to merge, and the runner sends an ntfy alert for
each open one (`runner_pr_alerts: major`). Pi-hole merges every update, majors
included. A `0.x` tool gets its own rule (smokeping_prober: minors automatic).
The **Android app's** libraries, build plugins and Gradle come as one pull
request on the 1st of each month (majors in a separate one) and never merge on
their own: merge it, then `make android-install` with the phone plugged in.
The **Windows PC's** two stats services also wait for you: merge, then
`make windows`. The runner sends an ntfy alert for both kinds, with the command.
To go back to pull requests only, see the description in `renovate.json`.

**The update runner** (`tools/update-runner/runner.py`, `roles/update_runner`,
on admin-services, the only network that reaches every device) pulls the
public repo each night. Each job watches some files; when they changed since
the job last deployed, it runs in its slot: the same `make` target as by hand
(`mac`, `services`, `pve`, `dns`), image builds, or the OpenWrt rollouts.
Then health checks, and the result goes to ntfy. A failed job keeps its last
good commit and is tried again in its next slot. Nightly, it also sends one
ntfy alert per open Renovate pull request that waits for you. Jobs and slots:
`runner_jobs` / `runner_slots` in `group_vars/all/updates.yml`.

**Morning check (05:45 daily)**, after the VMs' own restart times: each VM
finished starting with no failed services, the ping monitor container and
Pi-hole answer, the Wi-Fi dashboard and modem watchdog run, and nothing
Prometheus watches is down (targets, or a host that stopped reporting).
Silent when all is well; otherwise one ntfy alert with what failed and which
machines restarted overnight (E5, VMs, router, APs, Mac mini). Run it by hand on admin-services with
`homenet-runner check morning`. It can't report admin-services itself not
coming back, since the runner lives there.

- It has **its own keys**, so yours never leave the laptop: an age key (the
  secrets file is encrypted to yours and the runner's) and an SSH key that
  devices accept only from admin-services' address (OpenWrt's dropbear has no
  such option). Both live in the secrets file (`make runner-init` created
  them; `make runner-key` shows the age key; `make backup` covers them).
- `make runner` installs it and copies the encrypted secrets file and
  `private.yml` to it. **Run it again after changing secrets or `private.yml`.**
- On admin-services: `homenet-runner status` (what is waiting), logs in
  `/var/lib/homenet-runner/logs/`.
- The router and AP rollouts are **armed** since their supervised runs on
  2026-12-27 (router: 29 s offline). `runner_firmware_armed: false` + `make
  runner` turns them off: images are still built, nothing is flashed. To upgrade
  one device now, watching: `make firmware-supervised DEVICE=ap4` (`images`
  first, if they aren't built; `REFLASH=1` for the same version again; `make
  firmware-log` picks the log up again after a lost connection).
- After each flash the runner applies the device's settings and puts back the
  app's status and blocking commands (`make openwrt-status`), which an upgrade
  wipes; the saved blocks are on the router's keep list. The APs have no
  automatic undo.
- **The router is always upgraded blue/green** (`tools/router-green.sh`, by
  hand or by the runner): delete the last fallback, copy the live router to
  the other VM (100 or 101), upgrade and set up the copy on an isolated
  bridge, compare it with the live one, then swap (~1 min offline). The E5
  does the swap alone. It goes back to the old router if the house isn't back
  in 3 min, or if the runner's internet, Pi-hole, E5 and **admin VPN** checks
  aren't confirmed within 15. The old router stays, switched off, until the
  next upgrade. `make plan` finds the live VM by itself (`tools/router-adopt.sh`).

**The E5 updates itself** (`roles/proxmox_updates`): a runner inside a VM would
be switched off by the E5's own restart. `homenet-e5-update` does pre-checks
(disk space, no backup running, dpkg healthy), the full upgrade, then restarts
only for a new kernel, C library, systemd or firmware. After the restart it
checks the VMs, router, internet, DNS and stats, then reports "back after N
min". `make e5-update-check` shows what is waiting; `make e5-update-now` runs
it by hand (asks first). The weekly timers are on (notice Fri 20:00, run Sat
03:45; the run's timer fires daily and goes ahead only on Saturday or the day
it was postponed to: `e5_update_days`, `e5_update_at`); `e5_auto_update_enabled: false` in
`roles/proxmox_updates/defaults` turns them off. The first batch (51
packages, new kernel) ran by hand on 2026-12-17: back after 2 min.

**The Mac mini updates itself** (`roles/mac_updates`,
`tools/update-runner/mac_update.py`), the same way: `homenet-mac-update` runs
as the admin user (Homebrew refuses root) and upgrades the Homebrew tools that
run the services (`mac_update_formulae`: Colima, Lima, the Docker CLIs,
node_exporter; nothing else you installed with brew), then Colima's Linux VM
(Ubuntu packages), then the Docker engine with `colima update` (Colima holds
the engine at the version it supports). If anything was upgraded it restarts
the Mac: Grafana, ntfy and Prometheus are off ~3 min, the network is not
affected. After the restart it checks Colima, the containers, Grafana, ntfy
and the host stats, then reports on ntfy. The only thing it may do as root is
`shutdown -r now` (a sudo rule from `make mac-admin`). `make mac-update-check`
shows what is waiting; `make mac-update-now` runs it by hand (asks first). The
weekly run is on (notice Sat 20:00, run Sun 03:30; launchd starts the run daily
and it goes ahead only on Sunday or the day it was postponed to:
`mac_update_days`, `mac_update_run`);
`mac_auto_update_enabled: false` in `roles/mac_updates/defaults` plus
`make mac-admin` turns it off. The first batch (149 VM packages, Docker
engine 29.5.2 → 29.10.2) ran by hand on 2026-12-17: back after 1 min.

Not automatic yet: macOS itself, the modem (Comcast pushes its firmware).

## Mac mini (server-network)

`mac-mini.home.arpa` (DHCP reservation) runs Docker for extra services:
Colima (a small Linux VM, 2 CPU / 4 GB / 60 GB) plus the Homebrew docker and
compose CLIs. Published ports are reachable from the network
(`mac-mini.home.arpa:<port>`).

- Managed over SSH as the Mac's admin user; the username is personal, so it is
  `mac_user` in `private.yml`, not in the repo.
- Colima starts **at boot** from a LaunchDaemon running as that user, so it
  works with no one logged in (the screen is used by a separate account).
  Installing it and the power settings (never sleep, restart after a power cut,
  wake for network) needs admin rights once: `make mac-admin`.
- Wi-Fi is kept **off** (`mac_wifi_enabled: false`): wired only, so the Mac
  can't also join the admin network (the only path into management).
- **Exposure** (set by hand in System Settings, not by Ansible): firewall on
  with stealth mode; Sharing keeps only Remote Login (the admin user only) and
  Screen Sharing; File Sharing and Remote Application Scripting are off.
  Built-in Apple services pass the firewall anyway, so turning a service off
  is what closes its port. Listening: 22, 80 (Caddy), 5900/88 (Screen
  Sharing), 5000/7000 (AirPlay Receiver), 53 (Colima's own DNS helper).

## DNS filtering (Pi-hole)

`pihole` (VM 121) runs Pi-hole in Docker (`make dns`). Its own VM because DNS
is infrastructure: app updates on other VMs never touch it. It sits on
**admin-network** (a VLAN-tagged NIC on `vmbr0`), so its address comes
from `pihole_vm` in `private.yml` (read by `tofu/services` and Ansible) rather
than this repo, and only admin devices can open its page. Other networks still
get filtering through the router, which is the only thing that talks to it.

- The router forwards every lookup it can't answer itself (all but
  `*.home.arpa`) to Pi-hole first, so **every network is filtered, guest
  included**, with no per-device setup (`dns_forwarders` in `network.yml`).
- If Pi-hole is down, the router falls back to Quad9 (strict order): the
  internet keeps working, unfiltered, with lookups ~3 s slower until it's back.
- Pi-hole's upstream is Quad9. Blocked names get NXDOMAIN.
- Blocklists live in code (`pihole_blocklists` in `group_vars/dns_vms.yml`):
  StevenBlack + HaGeZi Multi PRO. `make dns` adds/removes lists to match and
  rebuilds Pi-hole's database; Pi-hole refreshes the lists weekly on its own.
- **Allowing a blocked site:** quick fix in the admin page (Query Log → filter
  by device → Allow), instant. To keep it, add it to `pihole_allowlist` in
  `private.yml` (allowed domains reveal which services you use, so not in this
  public repo) and run `make dns`. Code entries are labelled `[code]` in Pi-hole
  and removed when deleted from the file; admin-page allows are never removed,
  only listed by `make dns` as "not in code yet".
- Per-device Query Log: the router tags each lookup with the device's address
  (EDNS client subnet) and doesn't cache, so Pi-hole sees every lookup per device.
- Admin UI, from the admin network only: `http://pihole.home.arpa/admin`
  (password: `pihole_admin_password` in secrets). Run `make dns` from admin too.
- Image pinned in `group_vars/dns_vms.yml`; bump it deliberately.

## DHCP reservations

Fixed addresses live in `private.yml` (MAC addresses stay out of this repo):

```yaml
dhcp_reservations:
  - { name: media-mac, mac: "aa:bb:cc:dd:ee:ff", ip: 10.10.10.10, description: "Media Mac" }
```

Each device gets the IP and a DNS name (`media-mac.home.arpa`). Use addresses
outside the automatic pool (`.100–.249`); `make router` refuses entries inside
it, duplicates, or malformed MACs. Quote descriptions that contain commas.
Current leases: LuCI → Status → Overview → Active DHCP Leases (view only —
`make router` replaces anything added in LuCI).

## Access

| Target | Address |
| --- | --- |
| Proxmox UI | `https://192.168.109.2:8006` |
| Router (LuCI) | `https://192.168.109.1` |
| SSH | `ssh -i <your key> root@192.168.109.1` (router), `root@192.168.109.2` (Proxmox), `admin@10.10.10.5` (server-services VM) |

## Status / roadmap

- [x] Proxmox on the E5, WAN + servers bridges (OpenTofu)
- [x] Custom OpenWrt router image + VM (Image Builder, OpenTofu)
- [x] Router config: networks, VLANs, DHCP, DNS, firewall (Ansible)
- [x] AP image + flash, dumb-AP config, SSID ↔ VLAN mapping (Ansible)
- [x] Wireless mesh backhaul: 802.11s + batman-adv, every network carried
- [x] Roaming (usteer, 802.11k/v/r), Wi-Fi + speed dashboard
- [x] Swap day: modem → E5, retire the old Wi-Fi
- [x] Services VM (Debian + Docker), DHCP reservations
- [ ] AP placement: AP3's mesh link (backhaul to AP2)
- [x] DNS filtering: Pi-hole on its own VM, router forwards, Quad9 fallback
- [x] VLAN-aware LAN bridge; Pi-hole moved to the private admin network
- [x] admin-services VM: dashboard (restricted SSH reads), iperf3
- [x] Modem monitoring: exporter + Prometheus (30 days)
- [x] Modem watchdog with phone notifications (ntfy) - `act` mode since 2026-12-17
- [x] Internet speed tests + constant pings (Prometheus)
- [x] WAN traffic counters from the router (Prometheus)
- [x] Mac mini: Docker via Colima, starts at boot (Ansible)
- [x] Dashboard: menu, Connections (all devices by network + details), Join Guest QR
- [x] server-services VM (collectors only) + Prometheus/Grafana on the Mac mini
- [x] Device blocking / timed pauses from the dashboard
- [x] Grafana dashboards (internet line, cable modem)
- [x] Host monitoring: Mac mini, E5, Windows PC (Hosts, Local AI dashboards)
- [x] AI model stats on the Local AI dashboard (written by the home-ai project)
- [x] Access points dashboard (clients, signal, mesh links, radio, temperature)
- [x] Update status (Updates dashboard)
- [x] Automatic updates: Renovate + update runner, VM security updates, E5 self-update (first E5 batch by hand; router/AP rollouts armed 2026-12-27)
- [ ] WireGuard, SQM

Design notes and the original build plan: [Home Network Build & Flash Plan](<Home Network Build & Flash Plan — OpenWrt.md>).
