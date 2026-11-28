# Home Network Build & Flash Plan — OpenWrt

Nov 23, 2026 · Owner: @rob

A self-managed home network: an x86 router/firewall "brain" plus a set of OpenWrt access points, all running Linux, built for granular control and as a platform for custom management tooling.

## 1. Overview & architecture

## 1. Overview & architecture

The goal is control, not speed: network segmentation, device visibility, DNS filtering, remote access, and a platform for your own management tooling. The design splits the two jobs a consumer router fuses together — an x86 "brain" does routing, firewall, DNS and VPN, while dedicated access points do Wi-Fi.

Everything runs OpenWrt (which is Linux) end to end, so every box shares one config model and one API surface. That uniformity is what makes the custom management software in Phase 6 practical.

Internet is 600 Mbps (Comcast, self-owned modem). AP backhaul is wireless: one AP is wired to the brain as the "anchor," and the others join it over a Wi-Fi mesh. The only cable to run is one short brain-to-anchor link — no in-wall wiring. Expect wireless-backhauled APs to deliver a fraction of 600 Mbps to their clients (fine for this use); see Phase 4.

## Build decisions (updated Nov 27, 2026) — supersedes Phase 2 below

- **Brain runs Proxmox VE 9.3 bare-metal**, not bare-metal OpenWrt. OpenWrt runs as a VM (router), plus an Ubuntu Server VM for services (Docker, Grafana, Claude Code, management app).
- **Management subnet: `192.168.109.0/24`** (management only — no user devices). OpenWrt = `192.168.109.1`, Proxmox host = `192.168.109.2` (node name `network`), Mac static during setup = `192.168.109.10` (no router set).
- **NICs:** `nic0` = LAN / Proxmox management (bridge `vmbr0`, shared with OpenWrt LAN). `nic1` = WAN, dedicated to the OpenWrt VM only. Label the physical ports.
- **Services network:** an internal Proxmox bridge with no physical port, routed and firewalled by OpenWrt as its own zone.
- **Onboard Wi-Fi:** unused (Proxmox doesn't support it; not needed).
- **Setup is offline:** the E5 has no internet until the swap; images/ISOs are uploaded from the Mac via the Proxmox web UI.

### Addressing plan

Convention: user networks are `10.10.N.0/24` with N in steps of 10, and **VLAN ID = N** (VLAN 20 ↔ `10.10.20.0/24`). OpenWrt is `.1` on every network.

| Network | VLAN | Subnet | Carried on | Wi-Fi SSID | Who |
| --- | --- | --- | --- | --- | --- |
| Management | untagged | `192.168.109.0/24` | vmbr0 / nic0 | none (wired only) | Router `.1`, Proxmox `.2`, admin Mac `.10`, AP mgmt `.11`–`.13` |
| Servers | — (own bridge) | `10.10.10.0/24` | vmbr2 (internal) | none | Docker / Grafana / services VMs |
| Internal | 20 | `10.10.20.0/24` | vmbr0 tagged → APs | yes | Household laptops, phones |
| Guest | 30 | `10.10.30.0/24` | vmbr0 tagged → APs | yes | Guests — internet only |
| Lab | 40 | `10.10.40.0/24` | vmbr0 tagged → APs | yes | Experiments |
| *(future)* | 50, 60… | `10.10.50.0/24`… | | | e.g. IoT |

Firewall intent: management is reachable only from management (and later Internal admin devices); Guest → internet only; Lab isolated from Internal; Servers reachable from Internal/Management on specific ports.

## 2. Final hardware list

| Role | Device | Key specs | Notes |
| --- | --- | --- | --- |
| Brain (router/firewall) | BOSGAME E5 | Ryzen 3 5300U, 16GB DDR4, 512GB NVMe, 2x 2.5GbE | NICs are Realtek RTL8125 — see Phase 2 driver note. Runs OpenWrt x86. |
| Access points | 3x Cudy WR3000S | Wi-Fi 6 AX3000, MT7981 (Filogic 820), 128MB flash, 1x WAN + 4x LAN GbE | 128MB flash leaves room to run your own agents. No PoE needed. |
| Backhaul cable | 1x short Ethernet cable | Cat5e/Cat6, any length to reach anchor | Brain LAN port -> anchor AP. The only wire to run. |

Start with **3 APs**. The WR3000S is Wi-Fi 6 vs. your current Wi-Fi 5 units, so 3 may cover what 4 do today; add an identical 4th later if a dead spot appears — a drop-in clone, no reconfiguration of the design.

Buy all 3 APs from the same source at the same time (same hardware revision, to sidestep the flash-chip issue in Phase 1) and keep them returnable until one flashes cleanly.

## 3. Phase 1 — Flash the Cudy WR3000S access points

## 3. Phase 1 — Flash the Cudy WR3000S access points

Cudy ships a signed bootloader, so you flash a Cudy-provided OpenWrt image first, then the official one. Do this for all three units.

1. Check the hardware revision / flash chip. Cudy began shipping some AX3000 units with a newer NAND chip that early OpenWrt builds didn't support. Confirm your unit is covered by a current OpenWrt release (or recent snapshot) before flashing, and keep the box returnable until one flashes cleanly.
2. Download the two images: the Cudy-signed OpenWrt intermediary from Cudy's site, and the official OpenWrt `sysupgrade`/`factory` image for `cudy_wr3000s-v1` from the OpenWrt firmware selector.
3. From Cudy stock firmware, flash the Cudy-signed OpenWrt image through the stock web UI.
4. Once on Cudy-OpenWrt, flash the official OpenWrt image via LuCI (System > Backup/Flash Firmware). Don't keep settings when prompted.
5. Confirm you can reach LuCI at the new default (`192.168.1.1`) and SSH in as root.
6. Repeat for all three units. Label each physically (AP1/anchor, AP2, AP3).

Leave configuration for Phase 4 — right now you just want vanilla OpenWrt running on each box.

## 4. Phase 2 — Install OpenWrt on the Ryzen brain

## 4. Phase 2 — Install OpenWrt on the Ryzen brain

The E5 is a standard x86-64 PC, so it runs the OpenWrt x86-64 image directly.

1. Download the OpenWrt x86-64 EFI combined image (the `generic-ext4-combined-efi` or `squashfs-combined-efi` image) from the firmware selector.
2. Boot the E5 from a Linux live USB, then write the image to the internal NVMe with `dd` (target the whole disk, not a partition). A monitor + keyboard on the HDMI port makes this easy.
3. Expand the root partition. The x86 image ships a tiny rootfs; grow it to use the SSD so you have room for packages, logs, and containers. (OpenWrt wiki documents the resize steps.)
4. Reboot from the NVMe, connect a laptop to a LAN NIC, and reach LuCI at `192.168.1.1`; set a root password.
5. NIC driver note: the RTL8125 2.5GbE ports usually work out of the box, but if you see instability, install `kmod-r8125` (the vendor driver) and disable the generic `r8169` for those ports.
6. Disable the onboard Wi-Fi radio — the brain never serves Wi-Fi; the WR3000S units do.

Result: an OpenWrt Linux router you SSH into, with headroom to also host DNS filtering, VPN, monitoring, and your management software (Phases 5–6).

## 5. Phase 3 — Wire it up & base network

## 5. Phase 3 — Wire it up & base network

1. Modem to brain: cable from the Comcast modem to the brain's **WAN** NIC. If your modem is a pure modem, you're set; if it's a gateway/router, put it in bridge mode to avoid double-NAT (confirm the public IP lands on the brain's WAN).
2. Brain to anchor AP: short cable from the brain's **LAN** NIC to the WR3000S you've chosen as the anchor, placed next to the brain.
3. On the brain, set the LAN subnet and DHCP (e.g. `192.168.1.1/24`), and confirm a wired laptop on the LAN gets an address and reaches the internet.
4. Leave the other two APs powered but unplugged from Ethernet for now — they'll join by Wi-Fi in Phase 4.

Keep a wired path to the brain throughout so a bad Wi-Fi change can't lock you out.

## 6. Phase 4 — Configure the APs (anchor + wireless mesh)

## 6. Phase 4 — Configure the APs (anchor + wireless mesh)

1. Anchor AP (wired): configure the WR3000S plugged into the brain as a **dumb AP** — disable its DHCP server and firewall, put its LAN/Wi-Fi on a bridge, and give it a static IP on your subnet. Follow the OpenWrt "dumb AP" (bridged AP) guide.
2. Mesh the other APs: set up an **802.11s mesh** on the 5GHz radio so AP2 and AP3 join the anchor wirelessly, then bridge their Wi-Fi clients onto the LAN. (WDS/`relayd` is an alternative if mesh gives trouble.)
3. Same SSID on every AP (both bands), same password, so devices roam under one network name.
4. Enable roaming: turn on 802.11r/k/v and install `dawn` to coordinate band-steering and handoff between the three APs.
5. Placement: aim for a **star** — each AP within one wireless hop of the anchor — rather than a chain, to limit throughput loss.

Throughput expectation: a client on a wireless-backhauled AP shares the 5GHz radio between backhaul and clients, so expect roughly half of the link's rate (\~250–300 Mbps on a one-hop AP). That's expected and fine for your use; the anchor AP and any wired device still get full speed.

## 7. Phase 5 — Manage it properly: the control layer

## 7. Phase 5 — Manage it properly: the control layer

With routing centralized on the brain, layer these on one at a time (each is independent, so add in any order):

- **VLAN segmentation** — separate networks for trusted devices, IoT, guest, and a lab/test segment, with firewall rules governing what each can reach. Map each VLAN to its own SSID on the APs.
- **DNS filtering** — run AdGuard Home or Pi-hole on the brain for network-wide ad/tracker/malware blocking and per-client DNS visibility.
- **Traffic shaping (SQM)** — enable `cake`/`fq_codel` to kill bufferbloat; the Ryzen handles this comfortably at 600 Mbps.
- **Remote access** — WireGuard on the brain to reach your LAN securely from anywhere.
- **Monitoring** — start with `collectd` + the LuCI statistics UI, then graduate to Prometheus + Grafana scraping all the boxes.

This is the payoff versus the old Google Wifi: per-device visibility, segmentation, filtering, and control that stock mesh firmware never exposed.

## 8. Phase 6 — Roadmap to your management software

## 9. Gotchas, tips & reference links
