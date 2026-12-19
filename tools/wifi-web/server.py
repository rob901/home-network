#!/usr/bin/env python3
"""Live Wi-Fi signal dashboard for a coverage walk-test.

Data: mesh links, Wi-Fi clients, wired ports and channel use from every AP; DHCP leases,
neighbours (every device seen on each network), networks and fixed names from
the router. Combined into one device list ("Connections").

Every AP and the router is read over SSH by running `homenet-status` there
(ansible/roles/openwrt_status), which prints everything in one round trip:
  - admin-services VM (always on, make admin-services): its own key, which the
    devices accept ONLY for that command (forced command, no shell/forwarding),
    handed over as systemd credentials with the devices' known host keys.
  - admin laptop (make wifi-web): your own SSH key.

Blocking: on the router, `homenet-block` drops everything a device (MAC)
sends through it - internet and other networks - for a while or until
unblocked. The device stays on Wi-Fi. The dashboard refuses to block the
device you're using, the access points, the E5's VMs and management.

Records (outside the repo - they include device names), in WIFI_SURVEY_DIR
(default ~/.local/share/home-network/wifi-survey):
  samples-<date>.csv  every reading
  spots.csv           "Save this spot"
  blocks.csv          every block / unblock (who asked, from which address)

Stdlib only. Read-only on the devices, except blocking on the router.
"""
import csv
import ipaddress
import json
import os
import random
import re
import socket
import struct
import subprocess
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import urllib.request

APS = [a.split("=") for a in os.environ.get(
    "APS", "ap1=192.168.109.11 ap2=192.168.109.12 ap3=192.168.109.13 ap4=192.168.109.14").split()]
ROUTER = os.environ.get("ROUTER", "192.168.109.1")
PIHOLE = os.environ.get("PIHOLE", "")            # Pi-hole's address (private.yml), for the Home checks
GRAFANA_URL = os.environ.get("GRAFANA_URL", "")  # linked from Home
HEALTH_EVERY = 30  # seconds between the Home page's network checks (DNS, internet)
BLOCK_TEST = "doubleclick.net"  # on the blocklists: answered 0.0.0.0 when blocking works
SPEEDTEST_URL = os.environ.get("SPEEDTEST_URL", "").rstrip("/")  # speedtest-exporter, last result on Home
WAN_KEEP = 900     # internet traffic readings kept (router read every ~4 s: about an hour)
WAN_SHOW = 1800    # seconds of it sent to the page
BIND = os.environ.get("WIFI_WEB_BIND", "192.168.109.10")
PORT = int(os.environ.get("WIFI_WEB_PORT", "8080"))
ROUTER_EVERY = 4  # seconds between router reads (leases, neighbours)
INTERVAL = 2.0
HISTORY = 300  # samples per client (~10 min)
AIRTIME_KEEP = 330  # survey readings kept per radio (~11 min at 2 s)
AIRTIME_WINDOWS = {"now": 30, "avg10": 600}  # seconds averaged: "now" and 10 min
SPOT_WINDOW = 10  # seconds of readings averaged into a saved spot
KEEP_DAYS = int(os.environ.get("WIFI_KEEP_DAYS", "30"))  # daily sample files kept
DATA = Path(os.environ["WIFI_SURVEY_DIR"]) if os.environ.get("WIFI_SURVEY_DIR") \
    else Path.home() / ".local/share/home-network/wifi-survey"
SPOT_FIELDS = ["time", "spot", "ap", "signal_avg", "signal_min", "signal_max",
               "samples", "band", "ssid", "tx_mbps", "rx_mbps",
               "down_mbps", "up_mbps", "ping_ms", "device", "mac"]
SPEED_CHUNK = os.urandom(1 << 20)  # served repeatedly for download tests
SPEED_MAX = 4 << 30                # cap per download / upload request
BLOCK_MAX_MIN = 30 * 24 * 60       # longest timed pause; 0 = until unblocked
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
       "-o", "ControlMaster=auto", "-o", "ControlPersist=120",
       "-o", "ControlPath=/tmp/homenet-wifiweb-%r@%h"]
CREDS = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent"))
if (CREDS / "ssh-key").exists():        # admin-services VM (systemd credentials)
    SSH += ["-i", str(CREDS / "ssh-key"), "-o", "IdentitiesOnly=yes",
            "-o", f"UserKnownHostsFile={CREDS / 'known-hosts'}",
            "-o", "StrictHostKeyChecking=yes"]
elif os.environ.get("SSH_KEY"):
    SSH += ["-i", os.environ["SSH_KEY"]]

# Same command on every device; its output format is parsed below
# (parse_ap / parse_router). On the VM's key it is forced anyway.
STATUS_CMD = "homenet-status"
AP_IPS = {ip: name for name, ip in APS}

NOT_LAN = {"wan", "wan6", "loopback"}           # router interfaces that aren't home networks
NET_LABEL = {"lan": "Management", "servers": "server-network", "adminnet": "admin-network"}  # display names; others are capitalised
LIVE = {"REACHABLE", "DELAY", "PROBE", "PERMANENT"}
FDB_MAX_AGE = 300  # seconds a wired MAC counts as present on an AP port
OUI_FILE = Path(os.environ.get("OUI_FILE", "/usr/share/ieee-data/oui.csv"))

lock = threading.Lock()
state = {"aps": {}, "leases": {}, "router": None, "blocked": {}, "updated": 0}
history = {}  # mac -> deque of [t, signal, ap]
port_seen = {}  # mac -> (ap, port, time): APs forget a quiet wired device after ~5 min
airtime = {}  # (ap, radio interface) -> deque of (t, survey reading)
wan_hist = deque(maxlen=WAN_KEEP)  # (t, download Mbit/s, upload Mbit/s), whole house
wan_last = None  # (t, rx bytes, tx bytes)
# Nearby networks: latest scan per AP, kept in memory only (neighbours' names
# are never written to disk). Scans run only when asked, one AP at a time.
scan_state = {"running": False, "current": None, "aps": {}}  # ap -> {time, nets, own, error}
SCAN_MIN_GAP = 30  # seconds between scan rounds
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
    ports, fdb, uplink, survey = {}, [], "", []
    for line in text.splitlines():
        if line.startswith(("UPLINK", "PORT ", "FDB ", "SURVEY ")):
            f = line.split()
            if f[0] == "SURVEY" and len(f) > 2:
                try:
                    r = json.loads(line.split(" ", 2)[2])
                    survey.append({"iface": f[1], "mhz": int(r["mhz"]),
                                   **{k: float(r.get(k + "_time") or 0) for k in ("active", "busy", "rx", "tx")}})
                except (ValueError, KeyError, TypeError):
                    pass
            elif f[0] == "UPLINK":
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
    return mesh_mac, stations, wired, uplink, survey


def _ch_mhz(ch, band):
    return 2407 + 5 * ch if band == "2.4GHz" else 5000 + 5 * ch


def parse_scan(text):
    """homenet-scan output -> (own MACs, own SSIDs, networks heard, busy note).
    One network per BSSID: name, channel, width, centre frequency, signal."""
    own_macs, own_ssids, nets, busy = set(), set(), [], ""
    cur = None

    def done():
        if not cur or "freq" not in cur:
            return
        band = "2.4GHz" if cur["freq"] < 3000 else "5GHz"
        ch = cur.get("primary") or ((cur["freq"] - 2407) // 5 if band == "2.4GHz" else (cur["freq"] - 5000) // 5)
        width, centre = 20, ch
        vw, s1, s2 = cur.get("vht_width", 0), cur.get("seg1", 0), cur.get("seg2", 0)
        if vw == 2 or (vw == 1 and s2 and abs(s2 - s1) == 8):
            width, centre = 160, (s1 if vw == 2 else s2)
        elif vw in (1, 3) and s1:
            width, centre = 80, s1
        elif cur.get("offset") in ("above", "below") and cur.get("sta_any"):
            width, centre = 40, ch + (2 if cur["offset"] == "above" else -2)
        ssid = cur.get("ssid", "")
        hidden = not ssid.replace("\\x00", "").strip()
        nets.append({"bssid": cur["bssid"], "ssid": "" if hidden else ssid, "hidden": hidden and not cur.get("mesh"),
                     "mesh": bool(cur.get("mesh")), "band": band, "channel": ch, "width": width,
                     "centre_mhz": _ch_mhz(centre, band), "signal": cur.get("signal")})

    for line in text.splitlines():
        if line.startswith("BUSY"):
            busy = line[5:].strip()
        elif line.startswith("OWN "):
            f = line.split(" ", 3)
            if len(f) >= 3:
                own_macs.add(f[2].lower())
            if len(f) == 4 and f[3].strip():
                own_ssids.add(f[3].strip())
        elif line.startswith("BSS "):
            done()
            m = re.match(r"BSS ([0-9a-fA-F:]{17})", line)
            cur = {"bssid": m.group(1).lower()} if m else None
        elif cur is not None:
            t = line.strip()
            if line.startswith("\tfreq:"):
                cur["freq"] = int(float(t.split()[1]))
            elif line.startswith("\tsignal:"):
                cur["signal"] = round(float(t.split()[1]))
            elif line.startswith("\tSSID:"):
                cur["ssid"] = line[len("\tSSID:"):].strip()
            elif line.startswith("\tMESH ID:"):
                cur["ssid"], cur["mesh"] = line[len("\tMESH ID:"):].strip(), True
            elif t.startswith("* primary channel:"):
                cur["primary"] = int(t.split(":")[1])
            elif t.startswith("* secondary channel offset:"):
                cur["offset"] = t.split(":")[1].strip()
            elif t.startswith("* STA channel width:"):
                cur["sta_any"] = "any" in t
            elif t.startswith("* channel width:"):
                m = re.match(r"\* channel width: (\d)", t)
                cur["vht_width"] = int(m.group(1)) if m else 0
            elif t.startswith("* center freq segment 1:"):
                cur["seg1"] = int(t.split(":")[1])
            elif t.startswith("* center freq segment 2:"):
                cur["seg2"] = int(t.split(":")[1])
    done()
    return own_macs, own_ssids, nets, busy


def scan_round():
    """Scan from every AP, one after the other (each AP's devices see a lag
    spike of a second or three while it scans)."""
    for name, host in APS:
        with lock:
            scan_state["current"] = name
        try:
            own_macs, own_ssids, nets, busy = parse_scan(run(host, "homenet-scan", timeout=40))
            res = {"time": time.time(), "nets": nets, "own_macs": own_macs, "own_ssids": own_ssids,
                   "error": busy or None}
        except Exception as e:  # noqa: BLE001 - report any failure on the page
            res = {"time": time.time(), "nets": [], "own_macs": set(), "own_ssids": set(), "error": str(e)[:200]}
        with lock:
            if res["nets"] or name not in scan_state["aps"]:
                scan_state["aps"][name] = res
            else:
                scan_state["aps"][name]["error"] = res["error"]
    with lock:
        scan_state["running"], scan_state["current"] = False, None
        scan_state["last_round"] = time.time()


def start_scan():
    with lock:
        if scan_state["running"]:
            return True, None
        wait = SCAN_MIN_GAP - (time.time() - scan_state.get("last_round", 0))
        if wait > 0:
            return False, f"Scanned a moment ago - try again in {int(wait) + 1} s."
        scan_state["running"] = True
    threading.Thread(target=scan_round, daemon=True).start()
    return True, None


def scan_view():
    """Latest scan per AP, our own networks marked."""
    with lock:
        own_macs = set().union(*(r["own_macs"] for r in scan_state["aps"].values())) if scan_state["aps"] else set()
        own_ssids = set().union(*(r["own_ssids"] for r in scan_state["aps"].values())) if scan_state["aps"] else set()
        aps = {}
        for name, _ in APS:
            r = scan_state["aps"].get(name)
            if not r:
                continue
            aps[name] = {"time": r["time"], "error": r["error"],
                         "nets": [{**n, "own": n["bssid"] in own_macs or (n["ssid"] in own_ssids and not n["hidden"])}
                                  for n in r["nets"]]}
        return {"running": scan_state["running"], "current": scan_state["current"], "aps": aps,
                "min_gap_s": SCAN_MIN_GAP}


def dns_query(server, name, timeout=2.0):
    """One A-record lookup over UDP (stdlib only) -> (answered, first IPv4 or rcode text, ms)."""
    qid = random.randint(0, 0xFFFF)
    q = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + b"".join(
        bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + struct.pack(">HH", 1, 1)
    t0 = time.time()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
        sk.settimeout(timeout)
        try:
            sk.sendto(q, (server, 53))
            data = sk.recv(1500)
        except OSError:
            return False, "no answer", None
    ms = round((time.time() - t0) * 1000)
    if len(data) < 12 or struct.unpack(">H", data[:2])[0] != qid:
        return False, "bad answer", ms
    flags, qd, an = struct.unpack(">HHH", data[2:8])
    rcode = flags & 0xF
    if rcode:
        return True, {3: "NXDOMAIN", 2: "SERVFAIL", 5: "REFUSED"}.get(rcode, f"rcode {rcode}"), ms
    i = 12
    for _ in range(qd):  # skip the question
        while data[i]:
            i += data[i] + 1
        i += 5
    for _ in range(an):
        if data[i] & 0xC0 == 0xC0:
            i += 2
        else:
            while data[i]:
                i += data[i] + 1
            i += 1
        rtype, _, _, rdlen = struct.unpack(">HHIH", data[i:i + 10])
        i += 10
        if rtype == 1 and rdlen == 4:
            return True, socket.inet_ntoa(data[i:i + 4]), ms
        i += rdlen
    return True, "no address", ms


def tcp_ms(host, port, timeout=3.0):
    t0 = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return round((time.time() - t0) * 1000)
    except OSError:
        return None


def check_health():
    """The Home page's network checks: what devices get from DNS, whether ads
    are really blocked, Pi-hole itself, and the internet."""
    out = {"time": time.time()}
    ok, ans, ms = dns_query(ROUTER, "example.com")
    out["dns"] = {"ok": ok and ans[0:1].isdigit(), "answer": ans, "ms": ms}
    ok, ans, ms = dns_query(ROUTER, BLOCK_TEST)
    out["blocking"] = {"ok": ok and ans in ("0.0.0.0", "NXDOMAIN", "no address"), "answer": ans, "ms": ms,
                       "checked": ok}
    if PIHOLE:
        ok, ans, ms = dns_query(PIHOLE, "example.com")
        out["pihole"] = {"ok": ok and ans[0:1].isdigit(), "answer": ans, "ms": ms}
    ms = tcp_ms("1.1.1.1", 443)
    out["internet"] = {"ok": ms is not None, "ms": ms}
    if SPEEDTEST_URL:
        try:
            with urllib.request.urlopen(SPEEDTEST_URL + "/metrics", timeout=5) as r:
                m = dict(re.findall(r"^(speedtest_(?:download_mbps|upload_mbps|last_timestamp_seconds))\s+(\S+)",
                                    r.read().decode(), re.M))
            out["speedtest"] = {"down": float(m["speedtest_download_mbps"]), "up": float(m["speedtest_upload_mbps"]),
                                "time": float(m.get("speedtest_last_timestamp_seconds", 0)) or None}
        except Exception:  # noqa: BLE001 - optional
            pass
    return out


def health_loop():
    while True:
        try:
            h = check_health()
        except Exception as e:  # noqa: BLE001 - shown on the page
            h = {"time": time.time(), "error": str(e)[:200]}
        with lock:
            state["health"] = h
        time.sleep(HEALTH_EVERY)


def parse_leases(text):
    leases = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 4:
            leases[f[1].lower()] = {"ip": f[2], "name": "" if f[3] == "*" else f[3],
                                    "expires": int(f[0]) if f[0].isdigit() else None}
    return leases


def parse_router(text):
    """Router homenet-status: @LEASES / @NEIGH / @STATIC sections (or just leases)."""
    if "@LEASES" not in text:
        return {"leases": parse_leases(text), "neigh": {}, "nets": [], "hosts": {}, "domains": {}}
    sec, parts = None, {"@LEASES": [], "@NEIGH": [], "@STATIC": [], "@BLOCKED": [], "@WAN": []}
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
            "nets": nets, "hosts": hosts, "domains": domains,
            "blocked": parse_blocked("\n".join(parts["@BLOCKED"])),
            "wan": next(([int(x) for x in l.split()[:2]] for l in parts["@WAN"]
                         if len(l.split()) >= 2 and l.split()[0].isdigit() and l.split()[1].isdigit()), None)}


def parse_blocked(text):
    """homenet-block list: 'BLOCKED <mac> <until epoch, 0 = until unblocked>'."""
    out = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) == 3 and f[0] == "BLOCKED" and MAC_RE.match(f[1].lower()) and f[2].isdigit():
            out[f[1].lower()] = int(f[2])
    return out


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


def poll_ap(name, host, out):
    try:
        mesh_mac, stations, wired, uplink, survey = parse_ap(run(host, STATUS_CMD))
        out[name] = {"ok": True, "mesh_mac": mesh_mac, "stations": stations,
                     "wired": wired, "uplink": uplink, "survey": survey}
    except Exception as e:  # noqa: BLE001 - report any failure on the page
        out[name] = {"ok": False, "error": str(e)[:200], "stations": [], "wired": {}}


def poller():
    global wan_last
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
        if t0 - last_leases > ROUTER_EVERY:
            try:
                router = parse_router(run(ROUTER, STATUS_CMD))
                last_leases = t0
            except Exception:  # noqa: BLE001
                pass
        rows = []
        with lock:
            state["aps"] = aps
            for name, ap in aps.items():
                for r in ap.get("survey", []):
                    airtime.setdefault((name, r["iface"]), deque(maxlen=AIRTIME_KEEP)).append((t0, r))
            if router is not None and router.get("wan"):
                rx, tx = router["wan"]
                if wan_last and t0 > wan_last[0] and rx >= wan_last[1] and tx >= wan_last[2]:
                    dt = t0 - wan_last[0]
                    wan_hist.append((round(t0, 1), round((rx - wan_last[1]) * 8 / dt / 1e6, 2),
                                     round((tx - wan_last[2]) * 8 / dt / 1e6, 2)))
                wan_last = (t0, rx, tx)
            if router is not None:
                state["router"] = router
                state["leases"] = router["leases"]
                state["blocked"] = router["blocked"]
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


def airtime_view():
    """Channel use per AP radio: busy / sending / receiving / other, as % of
    the time the radio listened, over the last 30 s ("now") and 10 min.
    From the survey counters' change between readings (same channel only).
    Must be called with `lock` held."""
    out, now = [], time.time()
    for name, _ in APS:
        for (ap, iface), readings in sorted(airtime.items()):
            if ap != name or not readings:
                continue
            t1, last = readings[-1]
            if now - t1 > 60:
                continue  # AP not answering: show nothing rather than old numbers
            mhz = last["mhz"]
            row = {"ap": ap, "band": "2.4GHz" if mhz < 3000 else "5GHz",
                   "channel": (mhz - 2407) // 5 if mhz < 3000 else (mhz - 5000) // 5}
            for key, secs in AIRTIME_WINDOWS.items():
                first = next(((t, r) for t, r in readings
                              if t >= t1 - secs - 1 and r["mhz"] == mhz and r["active"] <= last["active"]), None)
                d = {k: last[k] - first[1][k] for k in ("active", "busy", "rx", "tx")} if first else None
                if not d or d["active"] <= 0 or t1 - first[0] < min(secs / 2, 10):
                    row[key] = None
                    continue
                p = {k: max(0.0, min(100.0, 100 * d[k] / d["active"])) for k in ("busy", "rx", "tx")}
                row[key] = {"busy": round(p["busy"], 1), "sending": round(p["tx"], 1), "receiving": round(p["rx"], 1),
                            "other": round(max(0.0, p["busy"] - p["rx"] - p["tx"]), 1),
                            "span_s": round(t1 - first[0])}
            out.append(row)
    return out


def snapshot(client_ip, detail=None):
    with lock:
        aps, leases = state["aps"], state["leases"]
        mesh_names = {a["mesh_mac"]: n for n, a in aps.items() if a.get("mesh_mac")}
        mesh_macs = {m.lower() for m in mesh_names} | {
            s["mac"].lower() for a in aps.values() for s in a["stations"] if s["mesh"]}
        networks = build_devices(aps, state["router"], mesh_macs)
        you = next((d["mac"] for g in networks for d in g["devices"] if d["ip"] == client_ip), None) \
            or next((m for m, l in leases.items() if l["ip"] == client_ip), None)
        blocked = dict(state["blocked"])
        for g in networks:
            for d in g["devices"]:
                d["you"] = d["mac"] == you
                d["blocked_until"] = blocked.get(d["mac"])
                d["blockable"] = block_refusal(d, you) is None
        seen = {d["mac"]: d for g in networks for d in g["devices"]}
        blocked_list = sorted(({"mac": m, "until": u, "name": seen[m]["name"] if m in seen
                                else leases.get(m, {}).get("name") or "Unknown device",
                                "network": seen[m]["network"] if m in seen else "",
                                "online": m in seen and seen[m]["status"] == "online"}
                               for m, u in blocked.items()), key=lambda b: b["name"].lower())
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
                            "clients": clients, "uplink": ap.get("uplink", "")})
        detail = (detail or "").lower()
        return {"updated": state["updated"], "you": you, "client_ip": client_ip,
                "aps": out_aps, "links": links, "spots": spots[-50:], "networks": networks,
                "blocked": blocked_list, "airtime": airtime_view(),
                "health": state.get("health"), "grafana": GRAFANA_URL, "pihole_set": bool(PIHOLE),
                "wan": [w for w in wan_hist if w[0] >= time.time() - WAN_SHOW],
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


def block_refusal(d, you):
    """Why this device can't be blocked from the dashboard, or None."""
    if d["mac"] == you:
        return "That's the device you're using."
    if d["conn"]["type"] in ("ap", "vm") or d["network"] == "lan":
        return "Network equipment (access points, the E5 and its VMs, management) can't be blocked here."
    return None


def set_block(client_ip, mac, minutes):
    """Block (minutes >= 0) or unblock (minutes None) a device on the router."""
    mac = str(mac or "").strip().lower()
    if not MAC_RE.match(mac):
        return False, "Not a valid MAC address."
    snap = snapshot(client_ip)
    dev = next((d for g in snap["networks"] for d in g["devices"] if d["mac"] == mac), None)
    if minutes is not None:
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            return False, "Not a valid duration."
        if not 0 <= minutes <= BLOCK_MAX_MIN:
            return False, "Not a valid duration."
        if dev is None:
            return False, "That device isn't connected right now."
        why = block_refusal(dev, snap["you"])
        if why:
            return False, why
        cmd = f"homenet-block block {mac} {minutes}"
    else:
        cmd = f"homenet-block unblock {mac}"
    try:
        out = run(ROUTER, cmd)
    except Exception as e:  # noqa: BLE001
        return False, f"The router didn't accept it: {str(e)[:120]}"
    if "OK" not in out.split():
        return False, "The router didn't confirm it."
    with lock:
        if minutes is None:
            state["blocked"].pop(mac, None)
        else:
            state["blocked"][mac] = 0 if minutes == 0 else int(time.time()) + minutes * 60
    try:
        append_csv(DATA / "blocks.csv", ["time", "action", "mac", "name", "minutes", "by_ip"],
                   [{"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "action": "unblock" if minutes is None else "block",
                     "mac": mac, "name": dev["name"] if dev else "", "minutes": "" if minutes is None else minutes,
                     "by_ip": client_ip}])
    except OSError as e:
        print("could not write blocks.csv:", e)
    return True, ""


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
        elif self.path.startswith("/api/scan"):
            body, ctype = json.dumps(scan_view()).encode(), "application/json"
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
        if self.path.startswith("/api/speed/up"):
            self.speed_up()
            return
        if self.path == "/api/scan":
            ok, err = start_scan()
            self.send_json({"ok": ok, "error": err}, 200 if ok else 429)
            return
        if self.path in ("/api/block", "/api/unblock"):
            req = self.json_body()
            ok, err = set_block(self.client_address[0], req.get("mac"),
                                req.get("minutes", 0) if self.path == "/api/block" else None)
            self.send_json({"ok": ok, "error": err}, 200 if ok else 400)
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

    def json_body(self):
        n = min(int(self.headers.get("Content-Length") or 0), 2048)
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            req = {}
        return req if isinstance(req, dict) else {}

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    load_spots()
    threading.Thread(target=poller, daemon=True).start()
    threading.Thread(target=health_loop, daemon=True).start()
    print(f"Recording to {DATA}")
    print(f"Wi-Fi dashboard: http://{BIND}:{PORT}  (Ctrl-C to stop)", flush=True)
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
