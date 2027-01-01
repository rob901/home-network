#!/usr/bin/env python3
"""Suricata's findings as numbers for Grafana and as a recap on the phone.

  homenet-ids metrics   write the textfile for node_exporter (every minute)
  homenet-ids recap     send the recap since the previous one (timer)
  homenet-ids show [h]  print the recap of the last h hours (default 6); sends nothing

Settings: /etc/homenet-ids.json. Stdlib only.
"""
import base64
import glob
import gzip
import ipaddress
import json
import os
import socket
import sys
import tempfile
import time
import urllib.request
from collections import Counter
from datetime import datetime

CFG = json.load(open(os.environ.get("IDS_CONFIG", "/etc/homenet-ids.json")))
LOG = CFG["log_dir"]
MAX_ROWS = 200                 # rows (label sets) handed to Prometheus
MAX_LINES = 8                  # findings listed in a recap
SEVERITY = {1: "serious", 2: "medium", 3: "low"}
LEVELS = [*SEVERITY.values(), "expected"]
# Known traffic that sets off a rule by mistake (suricata_expected): only this
# rule, from this sender, to this destination. Counted apart, never as a finding.
EXPECTED = {(str(x["rule"]), x["from"], x["to"]) for x in CFG.get("expected", [])}


def lines(since):
    """findings.json and its rotated copies that can hold anything after `since`."""
    for path in sorted(glob.glob(f"{LOG}/findings.json*")):
        try:
            if os.path.getmtime(path) < since:
                continue
            with (gzip.open if path.endswith(".gz") else open)(path, "rt", errors="replace") as f:
                yield from f
        except OSError:        # rotated away while reading
            continue


def network(ip):
    """Our network's name, or None for an address outside the house."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    for net, name in CFG["networks"].items():
        if a in ipaddress.ip_network(net):
            return name
    return "inside" if a.is_private and not a.is_multicast else None


def findings(since):
    """One dict per finding: the device in our house, and who it was with."""
    out = []
    for line in lines(since):
        try:
            e = json.loads(line)
            when = datetime.fromisoformat(e["timestamp"]).timestamp()
            if e.get("event_type") != "alert" or when < since:
                continue
            a, src, dst = e["alert"], e["src_ip"], e["dest_ip"]
        except (ValueError, KeyError, TypeError):
            continue           # a line still being written
        ours, other = (src, dst) if network(src) else (dst, src)
        site = ((e.get("tls") or {}).get("sni") or (e.get("http") or {}).get("hostname") or lookup_name(e))
        rule = str(a.get("signature_id", ""))
        known = (rule, src, dst) in EXPECTED
        out.append({"when": when, "severity": "expected" if known else SEVERITY.get(a.get("severity"), "low"),
                    "rule": rule, "what": str(a.get("signature", "")),
                    "device": ours, "network": network(ours) or "", "other": other, "site": "" if network(other) else str(site or "")})
    return out


def lookup_name(e):
    q = (e.get("dns") or {}).get("query")
    return q[0].get("rrname") if isinstance(q, list) and q and isinstance(q[0], dict) else None


NAMES = {}
def name(ip):
    """The router's name for a device in the house (else the address)."""
    if ip not in NAMES:
        NAMES[ip] = ip
        if network(ip) and len(NAMES) < 60:
            try:
                NAMES[ip] = socket.gethostbyaddr(ip)[0].split(".")[0]
            except OSError:
                pass
    return NAMES[ip]


def last_stats():
    """Suricata's own counters: packets read, packets it had no time for."""
    try:
        with open(f"{LOG}/stats.json", "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 200_000))
            for line in reversed(f.read().decode(errors="replace").splitlines()):
                try:
                    c = json.loads(line)["stats"]["capture"]
                    return c["kernel_packets"], c["kernel_drops"]
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return None


def esc(s):
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def metrics():
    now = time.time()
    day = findings(now - 86400)
    out = ["# HELP homenet_ids_findings_1h Findings in the last hour.", "# TYPE homenet_ids_findings_1h gauge"]
    hour = Counter(f["severity"] for f in day if f["when"] >= now - 3600)
    out += [f'homenet_ids_findings_1h{{severity="{s}"}} {hour[s]}' for s in LEVELS]
    out += ["# HELP homenet_ids_findings_24h Findings in the last 24 hours, per rule and device.",
            "# TYPE homenet_ids_findings_24h gauge"]
    rows = Counter((f["severity"], f["rule"], f["what"], f["device"], f["network"], f["site"] or f["other"]) for f in day)
    ranked = sorted(rows.items(), key=lambda r: (LEVELS.index(r[0][0]), -r[1]))
    for (sev, rule, what, dev, net, other), n in ranked[:MAX_ROWS]:
        out.append(f'homenet_ids_findings_24h{{severity="{sev}",rule="{esc(rule)}",what="{esc(what)}",'
                   f'device="{esc(name(dev))}",network="{esc(net)}",other="{esc(other)}"}} {n}')
    out += ["# TYPE homenet_ids_finding_rows gauge", f"homenet_ids_finding_rows {len(rows)}"]
    try:
        rx = int(open(f"/sys/class/net/{CFG['interface']}/statistics/rx_packets").read())
        out += ["# HELP homenet_ids_copied_packets_total Packets the E5 copied to this VM.",
                "# TYPE homenet_ids_copied_packets_total counter", f"homenet_ids_copied_packets_total {rx}"]
    except (OSError, ValueError):
        pass
    s = last_stats()
    if s:
        out += ["# HELP homenet_ids_packets_total Packets Suricata was offered (missed: it had no time for them).",
                "# TYPE homenet_ids_packets_total counter", f"homenet_ids_packets_total {s[0]}",
                "# TYPE homenet_ids_missed_packets_total counter", f"homenet_ids_missed_packets_total {s[1]}"]
    try:
        out += ["# TYPE homenet_ids_rules_updated_timestamp_seconds gauge",
                f"homenet_ids_rules_updated_timestamp_seconds {int(os.path.getmtime(CFG['rules_stamp']))}"]
    except OSError:
        pass
    path = f"{CFG['textfile_dir']}/ids.prom"
    with tempfile.NamedTemporaryFile("w", dir=CFG["textfile_dir"], prefix="ids.prom.", delete=False) as f:
        f.write("\n".join(out) + "\n")
    os.chmod(f.name, 0o644)
    os.replace(f.name, path)


def recap(hours):
    """(title, text) of what was found in the last `hours`."""
    everything = findings(time.time() - hours * 3600)
    found = [f for f in everything if f["severity"] != "expected"]
    n = Counter(f["severity"] for f in found)
    span = f"last {hours:g} h"
    if found:
        title = f"Intrusion detection: {n['serious']} serious, {n['medium'] + n['low']} other ({span})"
    else:
        title = f"Intrusion detection: nothing found ({span})"
    rows = {}
    for f in found:
        r = rows.setdefault((f["severity"], f["rule"], f["device"]), {**f, "n": 0, "others": set()})
        r["n"] += 1
        r["others"].add(f["site"] or f["other"])
    ranked = sorted(rows.values(), key=lambda r: (LEVELS.index(r["severity"]), -r["n"]))
    text = []
    for r in ranked[:MAX_LINES]:
        other = sorted(r["others"])
        more = f" and {len(other) - 1} more" if len(other) > 1 else ""
        where = f" ({r['network']})" if r["network"] else ""
        text.append(f"{'🔴' if r['severity'] == 'serious' else '🟡' if r['severity'] == 'medium' else '⚪'} "
                    f"{name(r['device'])}{where} ↔ {name(other[0])}{more}: {r['what']} [{r['rule']}] ×{r['n']}")
    if len(ranked) > MAX_LINES:
        text.append(f"... and {len(ranked) - MAX_LINES} more kinds: see the Intrusion detection dashboard.")
    if len(everything) > len(found):
        text.append(f"Expected: {len(everything) - len(found):,} from known traffic, not counted above.")
    s = last_stats()
    text.append("Not watching: Suricata reports no traffic." if not s or not s[0] else
                f"Watching: {100 * s[1] / s[0]:.1f}% of the traffic missed since the last restart.")
    return title, "\n".join(text)


def send(title, text):
    with open(CFG["ntfy"]["password_file"].replace("$CREDENTIALS_DIRECTORY", os.environ.get("CREDENTIALS_DIRECTORY", ""))) as f:
        login = f"{CFG['ntfy']['user']}:{f.read().strip()}"
    body = {"topic": CFG["ntfy"]["topic"], "title": title, "message": text, "priority": 3, "tags": ["mag"],
            "click": CFG["dashboard"]}
    req = urllib.request.Request(CFG["ntfy"]["url"], data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": "Basic " + base64.b64encode(login.encode()).decode(), "Content-Type": "application/json"})
    for attempt in range(6):   # the Mac mini may be restarting
        try:
            urllib.request.urlopen(req, timeout=15).read()
            return
        except OSError as e:
            print(f"ntfy: {e}", flush=True)
            time.sleep(20)
    sys.exit("the recap could not be sent")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "metrics":
        metrics()
    elif cmd == "recap":
        send(*recap(CFG["recap_hours"]))
    elif cmd == "show":
        print("\n".join(recap(float(sys.argv[2]) if len(sys.argv) > 2 else 6)))
    else:
        sys.exit(__doc__)
