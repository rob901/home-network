#!/usr/bin/env python3
"""Live Wi-Fi signal dashboard for a coverage walk-test.

Data: mesh links + connected clients from every AP, and DHCP leases from the
router (to name clients and recognise the phone viewing the page). Two modes:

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
import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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

# One round trip per AP: mesh MAC, then each wireless interface + its stations.
AP_CMD = r'''
echo "MESHMAC $(cat /sys/class/net/phy1-mesh0/address 2>/dev/null)"
for i in $(iw dev | awk '/Interface phy/{print $2}'); do
  ch=$(iw dev "$i" info | awk '/channel/{print $2; exit}')
  ssid=$(iw dev "$i" info | sed -n 's/^\tssid //p')
  echo "IFACE $i $ch $ssid"
  iw dev "$i" station dump
done
'''

lock = threading.Lock()
pushed = {}   # name -> (time, text) - latest POST from each AP / the router
# The router sends from its address on the servers network, the APs from management.
PUSH_FROM = {ip: name for name, ip in APS} | {ip: "router" for ip in os.environ.get(
    "ROUTER_PUSH_IPS", f"{ROUTER} 10.10.10.1").split()}
state = {"aps": {}, "leases": {}, "updated": 0}
history = {}  # mac -> deque of [t, signal, ap]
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


def parse_ap(text):
    mesh_mac, stations, iface = None, [], None
    cur = None
    for line in text.splitlines():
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
                m = re.match(r"[\d.]+", v)
                cur[k.split()[0]] = float(m.group()) if m else None
            elif k == "inactive time":
                cur["inactive_ms"] = int(v.split()[0])
    for s in stations:
        s["band"] = "5GHz" if s["channel"] > 14 else "2.4GHz"
        s["mesh"] = "mesh" in s["iface"]
    return mesh_mac, stations


def parse_leases(text):
    leases = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 4:
            leases[f[1].lower()] = {"ip": f[2], "name": "" if f[3] == "*" else f[3]}
    return leases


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
        mesh_mac, stations = parse_ap(fetch(name, host, AP_CMD))
        out[name] = {"ok": True, "mesh_mac": mesh_mac, "stations": stations}
    except Exception as e:  # noqa: BLE001 - report any failure on the page
        out[name] = {"ok": False, "error": str(e)[:200], "stations": []}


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
        leases = None
        if t0 - last_leases > (2 if SOURCE == "push" else 10):
            try:
                leases = parse_leases(fetch("router", ROUTER, "cat /tmp/dhcp.leases"))
                last_leases = t0
            except Exception:  # noqa: BLE001
                pass
        rows = []
        with lock:
            state["aps"] = aps
            if leases is not None:
                state["leases"] = leases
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


def snapshot(client_ip):
    with lock:
        aps, leases = state["aps"], state["leases"]
        mesh_names = {a["mesh_mac"]: n for n, a in aps.items() if a.get("mesh_mac")}
        you = next((m for m, l in leases.items() if l["ip"] == client_ip), None)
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
        return {"updated": state["updated"], "you": you, "client_ip": client_ip,
                "aps": out_aps, "links": links, "spots": spots[-50:],
                "history": list(history.get(you, [])) if you else []}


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
        if self.path.startswith("/api"):
            body = json.dumps(snapshot(self.client_address[0])).encode()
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
