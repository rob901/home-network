#!/usr/bin/env python3
"""Daily version check: is a newer release out for each pinned piece of software?

Reads VERSIONS_FILE (JSON list of {component, runs_on, kind, current, source},
written by Ansible from the pins in the repo) and writes Prometheus metrics to
OUT_FILE for node_exporter's textfile collector:

  software_version_info{component, runs_on, kind, current, latest, source, level, status} 1
  software_update_available{component, runs_on} 1 newer release / 0 up to date / -1 not checked
  software_version_check_timestamp_seconds

source: github:<owner/repo> (latest release, no pre-releases), openwrt (latest
stable), none. level: major (first number differs), minor, or "".
Check only - nothing is installed. Stdlib only.
"""
import json
import os
import re
import time
import urllib.request

CONF = os.environ.get("VERSIONS_FILE", "/etc/update-checks/versions.json")
OUT = os.environ.get("OUT_FILE", "/var/lib/prometheus/node-exporter/versions.prom")
UA = {"User-Agent": "homenet-update-check", "Accept": "application/json"}


def get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
        return json.load(r)


def latest(source):
    if source.startswith("github:"):
        return get_json(f"https://api.github.com/repos/{source[7:]}/releases/latest")["tag_name"]
    if source == "openwrt":
        return get_json("https://downloads.openwrt.org/.versions.json")["stable_version"]
    return None


def nums(v):
    m = re.match(r"v?(\d+(?:\.\d+)*)", v or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def main():
    items = json.load(open(CONF))
    info, avail = [], []
    for it in items:
        cur, src = str(it["current"]), it.get("source", "none")
        new, status, level = "", -1, ""
        try:
            new = latest(src) or ""
        except Exception as e:  # noqa: BLE001 - one failed lookup shouldn't stop the rest
            print(f"{it['component']}: lookup failed: {e}", flush=True)
        a, b = nums(cur), nums(new)
        if a and b:
            status = 1 if b > a else 0
            level = ("major" if b[0] != a[0] else "minor") if status else ""
        lab = {"component": it["component"], "runs_on": it["runs_on"], "kind": it.get("kind", ""),
               "current": cur, "latest": new.lstrip("v"), "source": src, "level": level,
               "status": {1: "update available", 0: "up to date", -1: "not checked"}[status]}
        info.append("software_version_info{%s} 1" % ",".join(f'{k}="{esc(v)}"' for k, v in lab.items()))
        avail.append('software_update_available{component="%s",runs_on="%s"} %d'
                     % (esc(it["component"]), esc(it["runs_on"]), status))
        print(f"{it['component']}: {cur} -> {new or '?'} ({ {1: 'update', 0: 'current', -1: 'not checked'}[status] })", flush=True)
    text = "\n".join([
        "# HELP software_version_info Pinned version and newest release of a tracked component",
        "# TYPE software_version_info gauge", *info,
        "# HELP software_update_available 1 newer release out, 0 up to date, -1 not checked",
        "# TYPE software_update_available gauge", *avail,
        "# HELP software_version_check_timestamp_seconds When the version check last ran",
        "# TYPE software_version_check_timestamp_seconds gauge",
        f"software_version_check_timestamp_seconds {int(time.time())}", ""])
    tmp = OUT + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, OUT)


if __name__ == "__main__":
    main()
