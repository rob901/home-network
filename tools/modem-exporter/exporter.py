#!/usr/bin/env python3
"""Cable modem exporter for Prometheus (Netgear CM1200 web UI).

Polls the modem's status page every POLL seconds and serves the last reading
at http://BIND:PORT/metrics. Event-log entries are appended (deduplicated) to
EVENTS_FILE as JSON lines and pruned after KEEP_DAYS.

Config (environment):
  MODEM_URL      http://192.168.100.1
  MODEM_USER     admin
  MODEM_PASSWORD_FILE  file holding the password (systemd credential)
  POLL           300        seconds between modem reads
  BIND / PORT    127.0.0.1 / 9105
  EVENTS_FILE    /var/lib/modem-exporter/events.jsonl
  KEEP_DAYS      30

Stdlib only. Read-only on the modem.
"""
import base64
import http.cookiejar
import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

URL = os.environ.get("MODEM_URL", "http://192.168.100.1").rstrip("/")
USER = os.environ.get("MODEM_USER", "admin")
PW_FILE = os.environ.get("MODEM_PASSWORD_FILE", "")
POLL = int(os.environ.get("POLL", "300"))
BIND = os.environ.get("BIND", "127.0.0.1")
PORT = int(os.environ.get("PORT", "9105"))
EVENTS = Path(os.environ.get("EVENTS_FILE", "/var/lib/modem-exporter/events.jsonl"))
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", "30"))

lock = threading.Lock()
metrics_text = "# no reading yet\n"
state = {"ok": 0, "last_ok": 0, "last_try": 0, "errors": 0, "events_new": {}}


# ---------- modem access ----------
def opener():
    pw = Path(PW_FILE).read_text().rstrip("\n") if PW_FILE else ""
    auth = base64.b64encode(f"{USER}:{pw}".encode()).decode()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    op.addheaders = [("Authorization", f"Basic {auth}"), ("User-Agent", "modem-exporter")]
    return op


def fetch(op, path):
    for attempt in (1, 2):
        try:
            with op.open(URL + path, timeout=20) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 1:
                try:  # some firmware wants the front page first (sets a cookie)
                    op.open(URL + "/", timeout=20).read()
                except urllib.error.HTTPError:
                    pass
                continue
            raise
    raise RuntimeError("unreachable")


def tag_values(page, fn):
    """Netgear pages embed data as JS: var tagValueList = 'a|b|c'; (last one wins)."""
    i = page.index("function " + fn + "(")
    j = page.find("\nfunction ", i + 10)
    body = page[i:j if j > 0 else None]
    lines = [l for l in body.splitlines() if re.match(r"\s*var tagValueList = '", l)]
    return re.search(r"'([^']*)'", lines[-1]).group(1).split("|")


def num(v):
    m = re.match(r"\s*(-?[\d.]+)", v or "")
    return float(m.group(1)) if m else None


def hms(v):
    """'03:34:30' or '2 days 03:34:30' -> seconds"""
    m = re.match(r"(?:(\d+)\s*days?\s*)?(\d+):(\d+):(\d+)", v or "")
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def parse_status(page):
    out = {}
    g = tag_values(page, "InitTagValue")
    out["uptime"] = hms(g[14]) if len(g) > 14 else None
    out["operational"] = 1 if len(g) > 3 and g[3] == "Operational" else 0

    d = tag_values(page, "InitDsTableTagValue")
    ds = []
    for i in range(int(d[0])):
        c = d[1 + i * 9: 1 + (i + 1) * 9]
        if len(c) == 9 and c[1] == "Locked":
            ds.append({"ch": c[3], "freq": int(num(c[4]) / 1e6), "mod": c[2], "power": num(c[5]),
                       "snr": num(c[6]), "corr": int(c[7]), "unc": int(c[8])})
    out["ds"] = ds

    u = tag_values(page, "InitUsTableTagValue")
    us = []
    for i in range(int(u[0])):
        c = u[1 + i * 7: 1 + (i + 1) * 7]
        if len(c) == 7 and c[1] == "Locked":
            us.append({"ch": c[3], "freq": round(num(c[5]) / 1e6, 1), "power": num(c[6])})
    out["us"] = us

    o = tag_values(page, "InitDsOfdmTableTagValue")
    ofdm = []
    for i in range(int(o[0])):
        c = o[1 + i * 11: 1 + (i + 1) * 11]
        if len(c) == 11 and c[1] == "Locked":
            ofdm.append({"ch": c[3], "freq": int(num(c[4]) / 1e6), "power": num(c[5]), "mer": num(c[6]),
                         "unerrored": int(c[8]), "corr": int(c[9]), "unc": int(c[10])})
    out["ofdm"] = ofdm
    return out


def parse_events(page):
    x = re.search(r"var xmlFormat = '(.*?)';\n", page, re.S)
    if not x:
        return []
    rows = re.findall(r"<docsDevEvTime>(.*?)<\\?/docsDevEvTime><docsDevEvLevel>(.*?)<\\?/docsDevEvLevel>"
                      r"<docsDevEvText>(.*?)<\\?/docsDevEvText>", x.group(1))
    # Strip the modem/CMTS MAC addresses appended to every message.
    return [{"time": t, "level": l, "text": re.sub(r";CM-MAC=.*$", "", txt)} for t, l, txt in rows]


# ---------- event log file (deduplicated, pruned) ----------
def record_events(events):
    EVENTS.parent.mkdir(parents=True, exist_ok=True)
    seen, keep = set(), []
    cutoff = datetime.now() - timedelta(days=KEEP_DAYS)
    if EVENTS.exists():
        for line in EVENTS.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if datetime.fromisoformat(e["recorded"]) >= cutoff:
                keep.append(e)
                seen.add((e["time"], e["text"]))
    new = [e for e in reversed(events) if (e["time"], e["text"]) not in seen]  # oldest first
    now = datetime.now().isoformat(timespec="seconds")
    for e in new:
        keep.append({**e, "recorded": now})
    tmp = EVENTS.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(e) + "\n" for e in keep))
    tmp.replace(EVENTS)
    return new


# ---------- metrics ----------
def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"')


def render(r):
    lines = []

    def metric(name, help_, typ, samples):
        lines.append(f"# HELP {name} {help_}")
        lines.append(f"# TYPE {name} {typ}")
        for labels, value in samples:
            if value is None:
                continue
            lab = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
            lines.append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")

    ok = state["ok"]
    metric("modem_up", "1 if the last poll of the modem succeeded", "gauge", [({}, ok)])
    metric("modem_last_success_timestamp_seconds", "Time of the last successful poll", "gauge", [({}, state["last_ok"])])
    metric("modem_poll_errors_total", "Failed polls since the exporter started", "counter", [({}, state["errors"])])
    if r:
        metric("modem_operational", "1 if the modem reports Operational", "gauge", [({}, r["operational"])])
        metric("modem_uptime_seconds", "Modem uptime", "gauge", [({}, r["uptime"])])
        lab = lambda c: {"channel": c["ch"], "freq_mhz": c["freq"]}
        metric("modem_ds_power_dbmv", "Downstream SC-QAM channel power", "gauge", [(lab(c), c["power"]) for c in r["ds"]])
        metric("modem_ds_snr_db", "Downstream SC-QAM channel SNR/MER", "gauge", [(lab(c), c["snr"]) for c in r["ds"]])
        metric("modem_ds_corrected_total", "Downstream codewords corrected (since modem boot)", "counter", [(lab(c), c["corr"]) for c in r["ds"]])
        metric("modem_ds_uncorrectable_total", "Downstream codewords uncorrectable (since modem boot)", "counter", [(lab(c), c["unc"]) for c in r["ds"]])
        metric("modem_ds_channels_locked", "Locked downstream SC-QAM channels", "gauge", [({}, len(r["ds"]))])
        metric("modem_us_power_dbmv", "Upstream channel transmit power", "gauge", [(lab(c), c["power"]) for c in r["us"]])
        metric("modem_us_channels_locked", "Locked upstream channels", "gauge", [({}, len(r["us"]))])
        metric("modem_ofdm_power_dbmv", "Downstream OFDM (DOCSIS 3.1) channel power", "gauge", [(lab(c), c["power"]) for c in r["ofdm"]])
        metric("modem_ofdm_mer_db", "Downstream OFDM channel MER", "gauge", [(lab(c), c["mer"]) for c in r["ofdm"]])
        metric("modem_ofdm_codewords_total", "Downstream OFDM codewords by result (since modem boot)", "counter",
               [({**lab(c), "result": k}, c[v]) for c in r["ofdm"] for k, v in
                (("unerrored", "unerrored"), ("corrected", "corr"), ("uncorrectable", "unc"))])
    metric("modem_events_total", "Modem event-log entries seen, by level (since exporter start)", "counter",
           [({"level": l}, n) for l, n in sorted(state["events_new"].items())])
    return "\n".join(lines) + "\n"


def poll_once():
    global metrics_text
    state["last_try"] = time.time()
    reading = None
    try:
        op = opener()
        reading = parse_status(fetch(op, "/DocsisStatus.htm"))
        try:
            for e in record_events(parse_events(fetch(op, "/eventLog.htm"))):
                lvl = re.sub(r"\s*\(\d+\)", "", e["level"]).lower() or "unknown"
                state["events_new"][lvl] = state["events_new"].get(lvl, 0) + 1
        except Exception as e:  # noqa: BLE001 - events are best effort
            print("event log:", e, flush=True)
        state["ok"], state["last_ok"] = 1, time.time()
    except Exception as e:  # noqa: BLE001
        state["ok"] = 0
        state["errors"] += 1
        print("poll failed:", e, flush=True)
    with lock:
        metrics_text = render(reading)


def poller():
    while True:
        t0 = time.time()
        poll_once()
        time.sleep(max(10, POLL - (time.time() - t0)))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        with lock:
            body = metrics_text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=poller, daemon=True).start()
    print(f"modem exporter: {URL} every {POLL}s -> http://{BIND}:{PORT}/metrics", flush=True)
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
