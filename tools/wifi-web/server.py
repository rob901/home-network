#!/usr/bin/env python3
"""Live Wi-Fi signal dashboard for a coverage walk-test.

Data: mesh links, Wi-Fi clients and wired ports from every AP; DHCP leases,
neighbours (every device seen on each network), networks and fixed names from
the router. Combined into one device list ("Connections"). Two modes:

  WIFI_SOURCE=push  (services VM, always on - http://services.home.arpa:8080)
      The APs and router POST their readings to /api/push/<name> (see the
      openwrt_wifipush Ansible role). The VM holds no keys to them and needs
      no access into management; pushes are accepted only from their IPs.
  WIFI_SOURCE=ssh   (default; admin laptop: make wifi-web)
      Polls every AP and the router over SSH.

Records (outside the repo - they include device names), in WIFI_SURVEY_DIR
(default ~/.local/share/home-network/wifi-survey):
  samples-<date>.csv  every reading
  spots.csv           "Save this spot"

Stdlib only. Read-only on the devices.
"""
import csv
import ipaddress
import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

APS = [a.split("=") for a in os.environ.get(
    "APS", "ap1=192.168.109.11 ap2=192.168.109.12 ap3=192.168.109.13").split()]
ROUTER = os.environ.get("ROUTER", "192.168.109.1")
BIND = os.environ.get("WIFI_WEB_BIND", "192.168.109.10")
PORT = int(os.environ.get("WIFI_WEB_PORT", "8080"))
SOURCE = os.environ.get("WIFI_SOURCE", "ssh")
PUSH_MAX_AGE = 10  # seconds before a silent AP is shown as down
INTERVAL = 2.0
HISTORY = 300  # samples per client (~10 min)
SPOT_WINDOW = 10  # seconds of readings averaged into a saved spot
KEEP_DAYS = int(os.environ.get("WIFI_KEEP_DAYS", "30"))  # daily sample files kept
DATA = Path(os.environ["WIFI_SURVEY_DIR"]) if os.environ.get("WIFI_SURVEY_DIR") \
    else Path.home() / ".local/share/home-network/wifi-survey"
SPOT_FIELDS = ["time", "spot", "ap", "signal_avg", "signal_min", "signal_max",
               "samples", "band", "ssid", "tx_mbps", "rx_mbps",
               "down_mbps", "up_mbps", "ping_ms", "device", "mac"]
SPEED_CHUNK = os.urandom(1 << 20)  # served repeatedly for download tests
SPEED_MAX = 4 << 30                # cap per download / upload request

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
       "-o", "ControlMaster=auto", "-o", "ControlPersist=120",
       "-o", "ControlPath=/tmp/homenet-wifiweb-%r@%h"]
if os.environ.get("SSH_KEY"):
    SSH += ["-i", os.environ["SSH_KEY"]]

# One round trip per AP: mesh MAC, each wireless interface + its stations, then
# the bridge ports and the MACs learned on them (wired devices). Keep in sync
# with ansible/roles/openwrt_wifipush/templates/homenet-wifipush.sh.j2.
AP_CMD = r'''
echo "MESHMAC $(cat /sys/class/net/phy1-mesh0/address 2>/dev/null)"
for i in $(iw dev | awk '/Interface phy/{print $2}'); do
  ch=$(iw dev "$i" info | awk '/channel/{print $2; exit}')
  ssid=$(iw dev "$i" info | sed -n 's/^\tssid //p')
  echo "IFACE $i $ch $ssid"
  iw dev "$i" station dump
done
echo "UPLINK @UPLINK@"
for p in /sys/class/net/br-lan/brif/*; do echo "PORT $(printf %d "$(cat "$p/port_no")") ${p##*/}"; done
brctl showmacs br-lan | awk '$3 == "no" {print "FDB", $1, $2, $4}'
'''
AP_IPS = {ip: name for name, ip in APS}
AP_UPLINKS = dict(a.split("=") for a in os.environ.get("AP_UPLINKS", "ap1=wan").split())

ROUTER_CMD = r'''
echo "@LEASES"; cat /tmp/dhcp.leases
echo "@NEIGH"; ip -4 -s neigh show
echo "@STATIC"
for n in $(ubus list 'network.interface.*' | cut -d. -f3); do
  s=$(ifstatus "$n")
  d=$(echo "$s" | jsonfilter -e '@.l3_device')
  a=$(echo "$s" | jsonfilter -e '@["ipv4-address"][0].address')
  m=$(echo "$s" | jsonfilter -e '@["ipv4-address"][0].mask')
  [ -n "$a" ] && echo "NET $n $d $a/$m"
done
uci -q show dhcp | grep -E '@(host|domain)\[[0-9]+\]\.(name|ip|mac)='
'''
NOT_LAN = {"wan", "wan6", "loopback"}           # router interfaces that aren't home networks
NET_LABEL = {"lan": "Management"}               # display names; others are capitalised
LIVE = {"REACHABLE", "DELAY", "PROBE", "PERMANENT"}
FDB_MAX_AGE = 300  # seconds a wired MAC counts as present on an AP port
OUI_FILE = Path(os.environ.get("OUI_FILE", "/usr/share/ieee-data/oui.csv"))

lock = threading.Lock()
pushed = {}   # name -> (time, text) - latest POST from each AP / the router
# The router sends from its address on the servers network, the APs from management.
PUSH_FROM = {ip: name for name, ip in APS} | {ip: "router" for ip in os.environ.get(
    "ROUTER_PUSH_IPS", f"{ROUTER} 10.10.10.1").split()}
state = {"aps": {}, "leases": {}, "router": None, "updated": 0}
history = {}  # mac -> deque of [t, signal, ap]
port_seen = {}  # mac -> (ap, port, time): APs forget a quiet wired device after ~5 min
PORT_MEMORY = 86400
spots = []    # saved spots (also in spots.csv)


def append_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():  # older file with fewer columns: rewrite with the new header
        with path.open(newline="") as f:
            r = csv.DictReader(f)
            if r.fieldnames and r.fieldnames != fields:
                old = list(r)
                with path.open("w", newline="") as g:
                    w = csv.DictWriter(g, fieldnames=fields, extrasaction="ignore")
                    w.writeheader()
                    w.writerows(old)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def prune_samples():
    """Delete samples-<date>.csv older than KEEP_DAYS (saved spots are kept)."""
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - KEEP_DAYS * 86400))
    for f in DATA.glob("samples-*.csv"):
        if f.stem.removeprefix("samples-") < cutoff:
            f.unlink(missing_ok=True)


def load_spots():
    path = DATA / "spots.csv"
    if path.exists():
        with path.open() as f:
            spots.extend(csv.DictReader(f))


def run(host, cmd, timeout=8):
    r = subprocess.run(SSH + [f"root@{host}", cmd], capture_output=True,
                       text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"ssh exit {r.returncode}")
    return r.stdout


STATION_INT = {"rx bytes": "rx_bytes", "tx bytes": "tx_bytes", "tx packets": "tx_packets",
               "tx retries": "tx_retries", "tx failed": "tx_failed", "connected time": "connected_s"}


def parse_ap(text):
    mesh_mac, stations, iface = None, [], None
    cur = None
    ports, fdb, uplink = {}, [], ""
    for line in text.splitlines():
        if line.startswith(("UPLINK", "PORT ", "FDB ")):
            f = line.split()
            if f[0] == "UPLINK":
                uplink = f[1] if len(f) > 1 else ""
            elif f[0] == "PORT" and len(f) == 3:
                ports[f[1]] = f[2]
            elif f[0] == "FDB" and len(f) == 4:
                fdb.append((f[1], f[2].lower(), float(f[3])))
            cur = None
            continue
        if line.startswith("MESHMAC "):
            mesh_mac = line.split()[1] if len(line.split()) > 1 else None
        elif line.startswith("IFACE "):
            parts = line.split(" ", 3)
            iface = {"iface": parts[1], "channel": int(parts[2] or 0),
                     "ssid": parts[3] if len(parts) > 3 else ""}
        elif line.startswith("Station "):
            cur = {"mac": line.split()[1], **iface}
            stations.append(cur)
        elif cur is not None:
            k, _, v = line.strip().partition(":")
            v = v.strip()
            if k == "signal avg":
                cur["signal"] = int(re.match(r"-?\d+", v).group())
            elif k == "signal" and "signal" not in cur:
                cur["signal"] = int(re.match(r"-?\d+", v).group())
            elif k in ("tx bitrate", "rx bitrate"):
                m = re.match(r"([\d.]+) MBit/s\s*(.*)", v)
                cur[k.split()[0]] = float(m.group(1)) if m else None
                cur[k.split()[0] + "_info"] = m.group(2) if m else ""
            elif k in STATION_INT:
                m = re.match(r"\d+", v)
                cur[STATION_INT[k]] = int(m.group()) if m else None
            elif k == "inactive time":
                cur["inactive_ms"] = int(v.split()[0])
    for s in stations:
        s["band"] = "5GHz" if s["channel"] > 14 else "2.4GHz"
        s["mesh"] = "mesh" in s["iface"]
    # wired devices: MACs learned on a physical port that isn't the uplink
    wired = {}
    for port_no, mac, age in fdb:
        port = ports.get(port_no, "")
        if re.fullmatch(r"lan\d+|wan", port) and port != uplink and age <= FDB_MAX_AGE:
            wired[mac] = {"port": port, "age": age}
    return mesh_mac, stations, wired, uplink


def parse_leases(text):
    leases = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 4:
            leases[f[1].lower()] = {"ip": f[2], "name": "" if f[3] == "*" else f[3],
                                    "expires": int(f[0]) if f[0].isdigit() else None}
    return leases


def parse_router(text):
    """Router push: @LEASES / @NEIGH / @STATIC sections (or just leases: older script)."""
    if "@LEASES" not in text:
        return {"leases": parse_leases(text), "neigh": {}, "nets": [], "hosts": {}, "domains": {}}
    sec, parts = None, {"@LEASES": [], "@NEIGH": [], "@STATIC": []}
    for line in text.splitlines():
        if line.strip() in parts:
            sec = line.strip()
        elif sec:
            parts[sec].append(line)
    neigh = {}
    for line in parts["@NEIGH"]:
        m = re.match(r"(\S+) dev (\S+) lladdr (\S+).*?used (\d+)/(\d+)/(\d+).*?(\w+)\s*$", line)
        if m and m.group(7) in LIVE | {"STALE"}:
            neigh[m.group(3).lower()] = {"ip": m.group(1), "dev": m.group(2), "state": m.group(7),
                                         "idle_s": min(int(m.group(i)) for i in (4, 5, 6))}
    nets, uci = [], {}
    for line in parts["@STATIC"]:
        f = line.split()
        if f and f[0] == "NET" and len(f) == 4 and f[1] not in NOT_LAN:
            try:
                nets.append({"name": f[1], "dev": f[2], "cidr": str(ipaddress.ip_interface(f[3]).network)})
            except ValueError:
                pass
        m = re.match(r"dhcp\.@(host|domain)\[(\d+)\]\.(\w+)='(.*)'", line)
        if m:
            uci.setdefault((m.group(1), m.group(2)), {})[m.group(3)] = m.group(4)
    hosts = {v["mac"].lower(): v for (kind, _), v in uci.items() if kind == "host" and "mac" in v}
    domains = {}  # first name wins when an address has several (dns + pihole)
    for (kind, idx), v in sorted(uci.items(), key=lambda kv: (kv[0][0], int(kv[0][1]))):
        if kind == "domain" and "ip" in v:
            domains.setdefault(v["ip"], v["name"])
    return {"leases": parse_leases("\n".join(parts["@LEASES"])), "neigh": neigh,
            "nets": nets, "hosts": hosts, "domains": domains}


_oui = None


def vendor(mac):
    """Manufacturer from the IEEE list (Debian ieee-data); '' if unknown or randomised."""
    global _oui
    if _oui is None:
        _oui = {}
        try:
            with OUI_FILE.open(newline="", encoding="utf-8", errors="replace") as f:
                for row in csv.DictReader(f):
                    _oui[row["Assignment"].upper()] = row["Organization Name"].strip()
        except OSError:
            pass
    return _oui.get(mac.replace(":", "").upper()[:6], "")


def randomised(mac):
    """Locally administered MAC: phones/laptops use these as private Wi-Fi addresses."""
    return bool(int(mac[1], 16) & 2)


def drop_stale(aps):
    """After a roam the old AP keeps a stale entry for a while. When a client
    shows up on several APs, keep only the entry heard from most recently."""
    best = {}
    for name, ap in aps.items():
        for s in ap["stations"]:
            if s["mesh"]:
                continue
            mac, idle = s["mac"].lower(), s.get("inactive_ms", 10**9)
            if mac not in best or idle < best[mac][1]:
                best[mac] = (name, idle)
    for name, ap in aps.items():
        ap["stations"] = [s for s in ap["stations"]
                          if s["mesh"] or best.get(s["mac"].lower(), (name,))[0] == name]


def fetch(name, host, cmd):
    """Latest readings from a device: pushed (push mode) or over SSH."""
    if SOURCE != "push":
        return run(host, cmd)
    with lock:
        t, text = pushed.get(name, (0, ""))
    age = time.time() - t
    if age > PUSH_MAX_AGE:
        raise RuntimeError("no data yet" if not t else f"no data for {int(age)}s")
    return text


def poll_ap(name, host, out):
    try:
        cmd = AP_CMD.replace("@UPLINK@", AP_UPLINKS.get(name, ""))
        mesh_mac, stations, wired, uplink = parse_ap(fetch(name, host, cmd))
        out[name] = {"ok": True, "mesh_mac": mesh_mac, "stations": stations,
                     "wired": wired, "uplink": uplink}
    except Exception as e:  # noqa: BLE001 - report any failure on the page
        out[name] = {"ok": False, "error": str(e)[:200], "stations": [], "wired": {}}


def poller():
    last_leases, last_prune = 0, 0
    while True:
        t0 = time.time()
        if t0 - last_prune > 3600:
            prune_samples()
            last_prune = t0
        aps = {}
        threads = [threading.Thread(target=poll_ap, args=(n, h, aps)) for n, h in APS]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        drop_stale(aps)
        router = None
        if t0 - last_leases > (2 if SOURCE == "push" else 10):
            try:
                router = parse_router(fetch("router", ROUTER, ROUTER_CMD))
                last_leases = t0
            except Exception:  # noqa: BLE001
                pass
        rows = []
        with lock:
            state["aps"] = aps
            if router is not None:
                state["router"] = router
                state["leases"] = router["leases"]
            state["updated"] = t0
            mesh_names = {a["mesh_mac"]: n for n, a in aps.items() if a.get("mesh_mac")}
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t0))
            for name, ap in aps.items():
                for s in ap["stations"]:
                    if "signal" not in s:
                        continue
                    peer = mesh_names.get(s["mac"], "") if s["mesh"] else \
                        state["leases"].get(s["mac"].lower(), {}).get("name", "")
                    rows.append({"time": stamp, "ap": name, "kind": "mesh" if s["mesh"] else "client",
                                 "mac": s["mac"], "name": peer, "ssid": s["ssid"], "band": s["band"],
                                 "signal": s["signal"], "tx_mbps": s.get("tx"), "rx_mbps": s.get("rx")})
                    if s["mesh"]:
                        continue
                    h = history.setdefault(s["mac"].lower(), deque(maxlen=HISTORY))
                    h.append([round(t0, 1), s["signal"], name])
        try:
            append_csv(DATA / f"samples-{time.strftime('%Y-%m-%d')}.csv",
                       ["time", "ap", "kind", "mac", "name", "ssid", "band",
                        "signal", "tx_mbps", "rx_mbps"], rows)
        except OSError as e:
            print("could not write samples:", e)
        time.sleep(max(0.2, INTERVAL - (time.time() - t0)))


def build_devices(aps, router, mesh_macs):
    """One entry per device seen on any home network, grouped by network.
    Sources: Wi-Fi clients (APs), wired ports (APs), neighbours + leases + fixed
    names (router). Must be called with `lock` held."""
    router = router or {"leases": {}, "neigh": {}, "nets": [], "hosts": {}, "domains": {}}
    leases, neigh, hosts, domains = router["leases"], router["neigh"], router["hosts"], router["domains"]
    nets = [{**n, "net": ipaddress.ip_network(n["cidr"])} for n in router["nets"]]
    wifi = {}   # mac -> (ap, station)
    for name, ap in aps.items():
        for st in ap["stations"]:
            if not st["mesh"]:
                wifi[st["mac"].lower()] = (name, st)
    wired = {}  # mac -> (ap, port info); prefer the most recently seen
    for name, ap in aps.items():
        for mac, w in ap.get("wired", {}).items():
            if mac not in wired or w["age"] < wired[mac][1]["age"]:
                wired[mac] = (name, w)
    now = time.time()
    for mac, (name, w) in wired.items():
        port_seen[mac] = (name, w["port"], now - w["age"])
    macs = (set(wifi) | set(wired) | set(neigh)) - mesh_macs

    def net_of(ip):
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return None
        return next((n for n in nets if a in n["net"]), None)

    devices = []
    for mac in macs:
        nb, lease, host = neigh.get(mac), leases.get(mac), hosts.get(mac)
        ip = (nb or {}).get("ip") or (lease or {}).get("ip") or (host or {}).get("ip") or ""
        net = net_of(ip) if ip else None
        if ip and not net:
            continue  # not a home network (e.g. the ISP gateway on WAN)
        v = vendor(mac)
        rnd = randomised(mac)
        # best name available, and where it came from
        if host and host.get("name"):
            name, src = host["name"], "DHCP reservation"
        elif ip in domains:
            name, src = domains[ip], "router's fixed name for this address"
        elif lease and lease["name"]:
            name, src = lease["name"], "reported by the device"
        elif v:
            name, src = v.split(",")[0].split(" ")[0] + " device", "guessed from the manufacturer"
        elif rnd:
            name, src = "Private-address device", "no name sent; private (randomised) Wi-Fi address"
        else:
            name, src = "Unknown device", "no name available"
        d = {"mac": mac, "ip": ip, "name": name, "name_source": src,
             "hostname": (lease or {}).get("name", ""), "vendor": v, "randomised": rnd,
             "reserved": bool(host), "fixed_name": ip in domains,
             "lease_expires": (lease or {}).get("expires"), "network": net["name"] if net else ""}
        if mac in wifi:
            ap, st = wifi[mac]
            d["conn"] = {"type": "wifi", "ap": ap, "via_mesh": not aps[ap].get("uplink"),
                         **{k: st.get(k) for k in ("ssid", "band", "channel", "signal", "tx", "rx", "tx_info",
                                                   "rx_info", "connected_s", "rx_bytes", "tx_bytes",
                                                   "tx_packets", "tx_retries", "tx_failed", "inactive_ms")}}
            d["status"], d["idle_s"] = "online", round((st.get("inactive_ms") or 0) / 1000)
        elif mac in wired:
            ap, w = wired[mac]
            d["conn"] = {"type": "wired", "ap": ap, "port": w["port"], "via_mesh": not aps[ap].get("uplink")}
            d["status"], d["idle_s"] = "online", round(w["age"])
        elif ip in AP_IPS:  # one of our access points (management network)
            ap = AP_IPS[ip]
            d["conn"] = {"type": "ap", "ap": ap, "port": "", "via_mesh": not aps.get(ap, {}).get("uplink")}
            d["status"] = "online" if aps.get(ap, {}).get("ok") else "idle"
            d["idle_s"] = nb["idle_s"] if nb else None
        else:
            vm = v.startswith("Proxmox")
            d["conn"] = {"type": "vm" if vm else "wired", "ap": "", "port": ""}
            seen = port_seen.get(mac)
            if seen and not vm and now - seen[2] < PORT_MEMORY:  # quiet, but we know where it plugs in
                d["conn"].update(ap=seen[0], port=seen[1], via_mesh=not aps.get(seen[0], {}).get("uplink"),
                                 port_seen_s=round(now - seen[2]))
            d["status"] = "online" if nb and nb["state"] in LIVE else "idle"
            d["idle_s"] = nb["idle_s"] if nb else None
        if nb and nb["state"] == "STALE" and d["conn"]["type"] in ("wired", "vm") and mac not in wired:
            d["status"] = "idle"
        devices.append(d)
    # Wi-Fi devices without an address yet: put them on the network their SSID belongs to
    ssid_net = {d["conn"]["ssid"]: d["network"] for d in devices
                if d["conn"]["type"] == "wifi" and d["network"]}
    for d in devices:
        if not d["network"] and d["conn"]["type"] == "wifi":
            d["network"] = ssid_net.get(d["conn"]["ssid"], "")
    order = sorted(nets, key=lambda n: (n["name"] == "lan", n["net"]))
    groups = []
    for n in order + [{"name": "", "cidr": "", "dev": ""}]:
        members = sorted((d for d in devices if d["network"] == n["name"]),
                         key=lambda d: (d["status"] != "online", d["name"].lower()))
        if members or n["name"]:
            vlan = n["dev"].rsplit(".", 1)[1] if "." in n["dev"] else ""
            groups.append({"name": n["name"], "label": NET_LABEL.get(n["name"], n["name"].capitalize())
                           if n["name"] else "No address yet", "cidr": n["cidr"], "vlan": vlan,
                           "ssids": sorted({d["conn"]["ssid"] for d in members if d["conn"].get("ssid")}),
                           "devices": members})
    return groups


def snapshot(client_ip, detail=None):
    with lock:
        aps, leases = state["aps"], state["leases"]
        mesh_names = {a["mesh_mac"]: n for n, a in aps.items() if a.get("mesh_mac")}
        mesh_macs = {m.lower() for m in mesh_names} | {
            s["mac"].lower() for a in aps.values() for s in a["stations"] if s["mesh"]}
        networks = build_devices(aps, state["router"], mesh_macs)
        you = next((d["mac"] for g in networks for d in g["devices"] if d["ip"] == client_ip), None) \
            or next((m for m, l in leases.items() if l["ip"] == client_ip), None)
        for g in networks:
            for d in g["devices"]:
                d["you"] = d["mac"] == you
        out_aps, links = [], []
        for name, _ in APS:
            ap = aps.get(name, {"ok": False, "error": "no data yet", "stations": []})
            clients = []
            for s in ap["stations"]:
                if s["mesh"]:
                    links.append({"from": name, "to": mesh_names.get(s["mac"], s["mac"]),
                                  "signal": s.get("signal"), "tx": s.get("tx")})
                else:
                    l = leases.get(s["mac"].lower(), {})
                    clients.append({**{k: s.get(k) for k in
                                       ("mac", "ssid", "band", "signal", "tx", "rx", "inactive_ms")},
                                    "ip": l.get("ip", ""), "name": l.get("name", ""),
                                    "you": s["mac"].lower() == you})
            clients.sort(key=lambda c: -(c["signal"] or -999))
            out_aps.append({"name": name, "ok": ap["ok"], "error": ap.get("error"),
                            "clients": clients})
        detail = (detail or "").lower()
        return {"updated": state["updated"], "you": you, "client_ip": client_ip,
                "aps": out_aps, "links": links, "spots": spots[-50:], "networks": networks,
                "history": list(history.get(you, [])) if you else [],
                "detail_history": list(history.get(detail, [])) if detail else []}


def num(v, lo=0, hi=100000):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return ""
    return round(v, 1) if lo <= v <= hi else ""


def save_spot(client_ip, label, speed=None):
    """Average the viewer's last SPOT_WINDOW seconds into a named spot."""
    snap = snapshot(client_ip)
    you = snap["you"]
    if not you:
        return None, "can't identify this device (it needs an address from the router's DHCP)"
    now = time.time()
    recent = [h for h in snap["history"] if now - h[0] <= SPOT_WINDOW]
    cur = next(({**c, "ap": a["name"]} for a in snap["aps"] for c in a["clients"] if c["you"]), None)
    if not recent or not cur:
        return None, "no recent readings for this device"
    sig = [h[1] for h in recent]
    spot = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "spot": label[:60], "ap": cur["ap"],
            "signal_avg": round(sum(sig) / len(sig)), "signal_min": min(sig), "signal_max": max(sig),
            "samples": len(sig), "band": cur["band"], "ssid": cur["ssid"],
            "tx_mbps": cur["tx"], "rx_mbps": cur["rx"],
            "down_mbps": num((speed or {}).get("down")), "up_mbps": num((speed or {}).get("up")),
            "ping_ms": num((speed or {}).get("ping")),
            "device": cur["name"], "mac": cur["mac"]}
    with lock:
        spots.append(spot)
    append_csv(DATA / "spots.csv", SPOT_FIELDS, [spot])
    return spot, None


def guest_join():
    """Guest Wi-Fi name, password and a scan-to-join QR code (SVG). The details
    come from a systemd credential (services_host role), never the repo."""
    cred = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent")) / "guest-wifi"
    try:
        g = json.loads(cred.read_text())
    except (OSError, ValueError):
        return {"ok": False, "error": "Guest Wi-Fi details aren't configured on this server."}
    esc = lambda t: re.sub(r'([\\;,:"])', r"\\\1", str(t))  # escaping rules of the WIFI: QR format
    data = f"WIFI:T:WPA;S:{esc(g['ssid'])};P:{esc(g['password'])};;"
    try:
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, border=2, box_size=10)
        svg = img.to_string().decode()
        svg = svg[svg.index("<svg"):]
    except ImportError:
        return {"ok": False, "error": "QR code library (python3-qrcode) isn't installed."}
    return {"ok": True, "ssid": g["ssid"], "password": g["password"], "svg": svg}


PAGE = (Path(__file__).parent / "index.html").read_bytes()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api/speed/down"):
            self.speed_down()
            return
        if self.path.startswith("/api/speed/ping"):
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path.startswith("/api/guest"):
            body, ctype = json.dumps(guest_join()).encode(), "application/json"
        elif self.path.startswith("/api"):
            q = parse_qs(urlparse(self.path).query)
            body = json.dumps(snapshot(self.client_address[0], (q.get("mac") or [""])[0])).encode()
            ctype = "application/json"
        elif self.path in ("/", "/index.html"):
            body, ctype = PAGE, "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path.startswith("/api/push/"):
            self.push()
            return
        if self.path.startswith("/api/speed/up"):
            self.speed_up()
            return
        if self.path != "/api/spot":
            self.send_error(404)
            return
        n = min(int(self.headers.get("Content-Length") or 0), 2048)
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            req = {}
        label = str(req.get("spot", "")).strip()
        spot, err = save_spot(self.client_address[0], label or "unnamed", req.get("speed"))
        body = json.dumps({"ok": spot is not None, "spot": spot, "error": err}).encode()
        self.send_response(200 if spot else 400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def push(self):
        name = self.path.rsplit("/", 1)[-1]
        if SOURCE != "push" or PUSH_FROM.get(self.client_address[0]) != name:
            self.send_error(403)
            return
        body = self.read_body(1_000_000)
        if body is None:
            self.send_error(413)
            return
        text = body.decode("utf-8", "replace")
        with lock:
            pushed[name] = (time.time(), text)
        self.send_response(204)
        self.end_headers()

    def speed_down(self):
        """Stream random bytes until the browser stops reading (it aborts)."""
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(SPEED_MAX))
        self.end_headers()
        try:
            for _ in range(SPEED_MAX // len(SPEED_CHUNK)):
                self.wfile.write(SPEED_CHUNK)
        except OSError:
            pass  # client aborted - normal end of a test
        self.close_connection = True

    def speed_up(self):
        """Read and discard an upload."""
        left = min(int(self.headers.get("Content-Length") or 0), SPEED_MAX)
        try:
            while left > 0:
                got = self.rfile.read(min(left, 1 << 20))
                if not got:
                    break
                left -= len(got)
        except OSError:
            return
        self.send_response(204)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def read_body(self, limit):
        """Request body; OpenWrt's uclient-fetch sends it chunked."""
        if "chunked" not in (self.headers.get("Transfer-Encoding") or "").lower():
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n <= limit else None
        out = b""
        while True:
            size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
            if size == 0:
                self.rfile.readline()  # blank line after the last chunk
                return out
            out += self.rfile.read(size)
            self.rfile.readline()      # CRLF after each chunk
            if len(out) > limit:
                return None

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    load_spots()
    threading.Thread(target=poller, daemon=True).start()
    print(f"Recording to {DATA}")
    print(f"Wi-Fi dashboard ({SOURCE} mode): http://{BIND}:{PORT}  (Ctrl-C to stop)", flush=True)
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
