#!/usr/bin/env python3
"""Internet speed test recorder + Prometheus exporter (Ookla Speedtest CLI).

Runs `speedtest` every INTERVAL seconds (and on demand), keeps each result -
including Ookla's shareable result link - in RESULTS_FILE (JSON lines, pruned
after KEEP_DAYS), and serves the latest result at http://BIND:PORT/metrics.

With SERVERS set, tests take turns between those servers, so one slow server
doesn't look like a slow line: the test after a slow one (the modem watchdog
asks for it) always uses another server. A server that fails is skipped for the
next on the list. Without it, Ookla picks the server.

  POST http://BIND:PORT/run   start a test now (e.g. during a slowdown)

Config (environment): SPEEDTEST_BIN, INTERVAL (s, default 14400 = 4 h),
FIRST_DELAY (s), SERVERS (Ookla server ids, space separated), BIND/PORT (127.0.0.1:9106), RESULTS_FILE, KEEP_DAYS (30).
The public IP in Ookla's output is not stored. Stdlib only.
"""
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BIN = os.environ.get("SPEEDTEST_BIN", "/opt/speedtest/speedtest")
INTERVAL = int(os.environ.get("INTERVAL", "14400"))
FIRST_DELAY = int(os.environ.get("FIRST_DELAY", "120"))
SERVERS = os.environ.get("SERVERS", "").split()
RETRY_WITHIN = 60  # s: try the next server only if the failure came this quickly
BIND = os.environ.get("BIND", "127.0.0.1")
PORT = int(os.environ.get("PORT", "9106"))
RESULTS = Path(os.environ.get("RESULTS_FILE", "/var/lib/speedtest-exporter/results.jsonl"))
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", "30"))

lock = threading.Lock()
run_now = threading.Event()
state = {"last": None, "runs": 0, "failures": 0, "running": 0, "last_attempt": 0}


def turn(last_id):
    """Servers to try, the next in turn first. Never the last one used (unless
    it is the only one), so two tests in a row are always from two places."""
    if not SERVERS:
        return [None]
    i = SERVERS.index(last_id) + 1 if last_id in SERVERS else 0
    return (SERVERS[i:] + SERVERS[:i])[:max(1, len(SERVERS) - (last_id in SERVERS))]


def server_id(result):
    m = re.search(r"#(\d+)$", (result or {}).get("server", ""))
    return m.group(1) if m else None


def next_result():
    """A test from the next server in turn; on a quick failure, the one after."""
    t0, errors = time.time(), []
    for sid in turn(server_id(state["last"])):
        try:
            return run_test(sid)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{sid or 'auto'}: {str(e)[-120:]}")
            print(f"speedtest failed on server {sid or 'auto'}:", e, flush=True)
        if time.time() - t0 > RETRY_WITHIN:
            break
    raise RuntimeError("; ".join(errors))


def run_test(sid=None):
    """One Ookla test -> compact dict (no public IP)."""
    p = subprocess.run([BIN, "--format=json", "--accept-license", "--accept-gdpr"]
                       + ([f"--server-id={sid}"] if sid else []),
                       capture_output=True, text=True, timeout=180,
                       env={**os.environ, "HOME": os.environ.get("STATE_DIRECTORY", "/tmp")})
    data = None
    for line in p.stdout.splitlines():  # the CLI prints log lines too; take the result object
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("type") == "result":
            data = obj
    if p.returncode != 0 or not data:
        raise RuntimeError((p.stderr or p.stdout).strip()[-300:] or f"exit {p.returncode}")
    srv = data.get("server", {})
    return {
        "time": datetime.now().isoformat(timespec="seconds"),
        "download_mbps": round(data["download"]["bandwidth"] * 8 / 1e6, 1),
        "upload_mbps": round(data["upload"]["bandwidth"] * 8 / 1e6, 1),
        "ping_ms": data["ping"]["latency"],
        "jitter_ms": data["ping"]["jitter"],
        "download_latency_ms": data.get("download", {}).get("latency", {}).get("iqm"),
        "upload_latency_ms": data.get("upload", {}).get("latency", {}).get("iqm"),
        "packet_loss_pct": data.get("packetLoss"),
        "download_mb": round(data["download"]["bytes"] / 1e6),
        "upload_mb": round(data["upload"]["bytes"] / 1e6),
        "isp": data.get("isp"),
        "server": f'{srv.get("name")} ({srv.get("location")}) #{srv.get("id")}',
        "url": data.get("result", {}).get("url"),
    }


def save(result):
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    cutoff = datetime.now() - timedelta(days=KEEP_DAYS)
    keep = []
    if RESULTS.exists():
        for line in RESULTS.read_text().splitlines():
            try:
                r = json.loads(line)
                if datetime.fromisoformat(r["time"]) >= cutoff:
                    keep.append(line)
            except (ValueError, KeyError):
                pass
    keep.append(json.dumps(result))
    tmp = RESULTS.with_suffix(".tmp")
    tmp.write_text("\n".join(keep) + "\n")
    tmp.replace(RESULTS)


def load_last():
    if RESULTS.exists():
        lines = [l for l in RESULTS.read_text().splitlines() if l.strip()]
        for line in reversed(lines):
            try:
                r = json.loads(line)
                if "download_mbps" in r:
                    return r
            except ValueError:
                pass
    return None


def worker():
    run_now.wait(FIRST_DELAY)
    while True:
        run_now.clear()
        with lock:
            state["running"], state["last_attempt"] = 1, time.time()
        try:
            r = next_result()
            save(r)
            with lock:
                state["last"], state["runs"] = r, state["runs"] + 1
            print(f"speedtest: {r['download_mbps']} down / {r['upload_mbps']} up, "
                  f"ping {r['ping_ms']} ms, loss {r['packet_loss_pct']} - {r['url']}", flush=True)
        except Exception as e:  # noqa: BLE001
            with lock:
                state["failures"] += 1
            save({"time": datetime.now().isoformat(timespec="seconds"), "error": str(e)[:300]})
            print("speedtest failed:", e, flush=True)
        with lock:
            state["running"] = 0
        run_now.wait(INTERVAL)


def metrics():
    with lock:
        s = dict(state)
    out = []

    def m(name, help_, typ, value):
        if value is not None:
            out.extend([f"# HELP {name} {help_}", f"# TYPE {name} {typ}", f"{name} {value}"])
    r = s["last"]
    m("speedtest_runs_total", "Completed speed tests since start", "counter", s["runs"])
    m("speedtest_failures_total", "Failed speed tests since start", "counter", s["failures"])
    m("speedtest_running", "1 while a test is in progress", "gauge", s["running"])
    if r:
        m("speedtest_last_timestamp_seconds", "When the latest result was measured", "gauge",
          datetime.fromisoformat(r["time"]).timestamp())
        m("speedtest_download_mbps", "Latest download speed", "gauge", r["download_mbps"])
        m("speedtest_upload_mbps", "Latest upload speed", "gauge", r["upload_mbps"])
        m("speedtest_ping_ms", "Latest idle latency", "gauge", r["ping_ms"])
        m("speedtest_jitter_ms", "Latest idle jitter", "gauge", r["jitter_ms"])
        m("speedtest_download_latency_ms", "Latency while downloading (bufferbloat)", "gauge", r.get("download_latency_ms"))
        m("speedtest_upload_latency_ms", "Latency while uploading (bufferbloat)", "gauge", r.get("upload_latency_ms"))
        m("speedtest_packet_loss_percent", "Latest packet loss reported by the test", "gauge", r.get("packet_loss_pct"))
        # Same numbers by server, for the graphs; the plain ones above stay as they are.
        name = re.sub(r" #\d+$", "", r.get("server", "")).replace("\\", "").replace('"', "")
        for way in ("download", "upload"):
            out.extend([f"# HELP speedtest_server_{way}_mbps Latest {way} speed, by test server",
                        f"# TYPE speedtest_server_{way}_mbps gauge",
                        f'speedtest_server_{way}_mbps{{server="{name}"}} {r[way + "_mbps"]}'])
    return "\n".join(out) + "\n"


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype="text/plain; version=0.0.4"):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/metrics":
            self.reply(200, metrics())
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/run":
            self.send_error(404)
            return
        with lock:
            busy = state["running"]
        if not busy:
            run_now.set()
        self.reply(202, "already running\n" if busy else "started\n", "text/plain")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    state["last"] = load_last()
    threading.Thread(target=worker, daemon=True).start()
    print(f"speedtest exporter: every {INTERVAL}s -> http://{BIND}:{PORT}/metrics", flush=True)
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
