#!/usr/bin/env python3
"""Grafana dashboards as code: writes the JSON files that roles/mac_services
installs (ansible/roles/mac_services/files/dashboards). Edit here, run
`python3 tools/grafana-dashboards/build.py`, then `make mac`.

Colours are fixed per thing (each ping target, download/upload) so a colour
means the same in every panel; status colours (green/yellow/red) are only
used for "is this OK" stats, which also say it in words.
"""
import json, sys
from pathlib import Path
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "ansible/roles/mac_services/files/dashboards"
DS = {"type": "prometheus", "uid": "prometheus"}
# Colours (dark theme): fixed per entity, same in every panel.
TARGET = {"modem": "#338ced", "comcast-hop": "#e76624", "cloudflare": "#00a888", "google": "#d28e05"}
DOWN, UP = "#338ced", "#9887ef"
GOOD, WARN, SERIOUS, CRIT, GRAY = "#0aac23", "#fbb315", "#f18a59", "#dc3c3d", "#9c9c9c"
BLUE_DARK, BLUE, BLUE_LIGHT = "#1b64be", "#338ced", "#84b9f3"
SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05"]

pid = [0]
def panel(kind, title, x, y, w, h, targets, desc="", defaults=None, overrides=(), options=None, **extra):
    pid[0] += 1
    p = {"id": pid[0], "type": kind, "title": title, "description": desc, "datasource": DS,
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "targets": [{"datasource": DS, "refId": chr(65 + i), **t} for i, t in enumerate(targets)],
         "fieldConfig": {"defaults": defaults or {}, "overrides": list(overrides)},
         "options": options or {}}
    p.update(extra)
    return p

def color(c):
    return {"matcher": {"id": "byName", "options": c[0]}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c[1]}}]}

def ts(title, x, y, w, h, targets, unit, desc="", colors=(), fixed=None, lines=None, step=False, bars=False, stack=False, minv=None, maxv=None, decimals=None):
    custom = {"lineWidth": 2, "fillOpacity": 0, "showPoints": "never", "spanNulls": True,
              "lineInterpolation": "stepAfter" if step else "linear", "axisSoftMin": minv, "axisSoftMax": maxv}
    if bars:
        custom.update({"drawStyle": "bars", "fillOpacity": 90, "lineWidth": 1})
    if stack:
        custom["stacking"] = {"mode": "normal", "group": "A"}
    d = {"unit": unit, "custom": {k: v for k, v in custom.items() if v is not None},
         "color": {"mode": "fixed", "fixedColor": fixed or BLUE}}
    if decimals is not None:
        d["decimals"] = decimals
    if lines:  # reference lines, drawn dashed
        d["thresholds"] = {"mode": "absolute", "steps": [{"color": "transparent", "value": None}] + [{"color": GRAY, "value": v} for v in lines]}
        d["custom"]["thresholdsStyle"] = {"mode": "dashed"}
    return panel("timeseries", title, x, y, w, h, targets, desc, d, [color(c) for c in colors],
                 {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                  "tooltip": {"mode": "multi", "sort": "desc"}})

def stat(title, x, y, w, h, expr, desc="", unit="none", steps=None, mappings=None, decimals=None):
    d = {"unit": unit, "mappings": mappings or []}
    if decimals is not None:
        d["decimals"] = decimals
    if steps:
        d["thresholds"] = {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in steps]}
        d["color"] = {"mode": "thresholds"}
    else:
        d["color"] = {"mode": "fixed", "fixedColor": "text"}
    return panel("stat", title, x, y, w, h, [{"expr": expr, "instant": True}], desc, d, (),
                 {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                  "colorMode": "value", "graphMode": "none", "textMode": "value", "justifyMode": "center",
                  "showPercentChange": False})

def bars_by_freq(title, x, y, w, h, metric, unit, desc, lines):
    d = {"unit": unit, "color": {"mode": "fixed", "fixedColor": BLUE},
         "custom": {"fillOpacity": 90, "lineWidth": 0, "thresholdsStyle": {"mode": "dashed"}},
         "thresholds": {"mode": "absolute", "steps": [{"color": "transparent", "value": None}] + [{"color": GRAY, "value": v} for v in lines]}}
    return panel("barchart", title, x, y, w, h, [{"expr": metric, "instant": True, "format": "table"}], desc, d, (),
                 {"xField": "freq_mhz", "orientation": "vertical", "barWidth": 0.8, "groupWidth": 0.7,
                  "showValue": "never", "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"},
                  "tooltip": {"mode": "single"}, "xTickLabelSpacing": 100},
                 transformations=[{"id": "organize", "options": {"includeByName": {"freq_mhz": True, "Value": True},
                                                                  "renameByName": {"Value": title.split(" now")[0]}}},
                                  {"id": "convertFieldType", "options": {"conversions": [{"targetField": "freq_mhz", "destinationType": "number"}]}},
                                  {"id": "sortBy", "options": {"sort": [{"field": "freq_mhz"}]}},
                                  {"id": "convertFieldType", "options": {"conversions": [{"targetField": "freq_mhz", "destinationType": "string"}]}}])

def dashboard(uid, title, desc, panels):
    return {"uid": uid, "title": title, "description": desc, "tags": ["homenet"], "editable": False,
            "time": {"from": "now-24h", "to": "now"}, "refresh": "1m", "schemaVersion": 39, "timezone": "",
            "graphTooltip": 1, "links": [{"type": "dashboards", "tags": ["homenet"], "title": "Home network", "asDropdown": False}],
            "panels": panels}

# ------------------------------------------------------------ Internet line
pid[0] = 0
loss = lambda sel, r: f'100 * (1 - sum by (name) (rate(smokeping_response_duration_seconds_count{sel}[{r}])) / sum by (name) (rate(smokeping_requests_total{sel}[{r}])))'
line = dashboard("homenet-line", "Internet line", "Is the internet OK right now, and how has it been? Speeds, pings, modem state, WAN traffic.", [
    stat("Modem", 0, 0, 3, 4, "modem_operational", "Netgear CM1200 status page: Operational = registered with Comcast.",
         steps=[(None, CRIT), (1, GOOD)],
         mappings=[{"type": "value", "options": {"1": {"text": "✓ Operational"}, "0": {"text": "✗ Not operational"}}},
                   {"type": "special", "options": {"match": "null", "result": {"text": "? No reading"}}}]),
    stat("Downstream channels (of 32)", 3, 0, 3, 4, "modem_ds_channels_locked", "SC-QAM channels locked. The modem normally locks 32.", steps=[(None, CRIT), (32, GOOD)]),
    stat("Upstream channels (of 4)", 6, 0, 3, 4, "modem_us_channels_locked", "Upstream channels locked. Normally 4.", steps=[(None, CRIT), (4, GOOD)]),
    stat("OFDM channels", 9, 0, 3, 4, "count(modem_ofdm_mer_db) or vector(0)", "DOCSIS 3.1 downstream channels locked (690 MHz; sometimes also 957 MHz)."),
    stat("Last download", 12, 0, 3, 4, "speedtest_download_mbps", "Latest Ookla speed test from server-services. Below 400 counts as slow for the watchdog.",
         unit="Mbits", steps=[(None, CRIT), (400, WARN), (600, GOOD)], decimals=0),
    stat("Last upload", 15, 0, 3, 4, "speedtest_upload_mbps", "Latest Ookla speed test.", unit="Mbits", decimals=0),
    stat("Ping loss to ISP (1 h)", 18, 0, 3, 4, loss('{name="comcast-hop"}', "1h"),
         "Lost pings to Comcast's first router over the last hour.", unit="percent", steps=[(None, GOOD), (1, WARN), (5, CRIT)], decimals=1),
    stat("Modem uptime", 21, 0, 3, 4, "modem_uptime_seconds", "Time since the modem last restarted.", unit="dtdurations"),
    ts("Download speed (speed tests)", 0, 4, 12, 8, [{"expr": "speedtest_download_mbps", "legendFormat": "Download"}], "Mbits",
       "Ookla speed test every 4 h (plus confirmation tests the watchdog asks for). Dashed line: 400 Mbit/s, the watchdog's 'slow' limit.",
       fixed=DOWN, lines=[400], step=True, minv=0),
    ts("Upload speed (speed tests)", 12, 4, 12, 8, [{"expr": "speedtest_upload_mbps", "legendFormat": "Upload"}], "Mbits",
       "Ookla speed test every 4 h.", fixed=UP, step=True, minv=0),
    ts("Ping latency (average)", 0, 12, 12, 8,
       [{"expr": "1000 * sum by (name) (rate(smokeping_response_duration_seconds_sum[5m])) / sum by (name) (rate(smokeping_response_duration_seconds_count[5m]))", "legendFormat": "{{name}}"}],
       "ms", "Pings every second from server-services. A jump at the modem points at the house side; a jump starting at the ISP hop points at the line or Comcast.",
       colors=TARGET.items(), minv=0),
    ts("Ping loss", 12, 12, 12, 8, [{"expr": loss("", "5m"), "legendFormat": "{{name}}"}], "percent",
       "Share of pings lost (5 min windows).", colors=TARGET.items(), minv=0, maxv=5),
    ts("WAN traffic (whole house)", 0, 20, 24, 8,
       [{"expr": "rate(node_network_receive_bytes_total{job=\"router\"}[2m]) * 8 / 1e6", "legendFormat": "Download"},
        {"expr": "rate(node_network_transmit_bytes_total{job=\"router\"}[2m]) * 8 / 1e6", "legendFormat": "Upload"}],
       "Mbits", "What the router's WAN port carried - check a slow speed test against what the rest of the house was doing.",
       colors=[("Download", DOWN), ("Upload", UP)], minv=0),
])

# ------------------------------------------------------------ Cable modem signal
pid[0] = 0
ofdm_unc = ('100 * sum by (freq_mhz) (rate(modem_ofdm_codewords_total{result="uncorrectable"}[15m]))'
            ' / sum by (freq_mhz) (rate(modem_ofdm_codewords_total[15m]))')
modem = dashboard("homenet-modem", "Cable modem signal", "Netgear CM1200 signal levels, read every 5 min. Dashed lines are the usual DOCSIS ranges.", [
    bars_by_freq("Downstream power now, by frequency", 0, 0, 12, 9, "modem_ds_power_dbmv", "dBmV",
                 "Power per SC-QAM channel, low to high frequency. Should be flat-ish and within -7..+7 dBmV (dashed). A slope down to the right is 'tilt' (often cable/splitter loss).", [-7, 7]),
    bars_by_freq("Downstream SNR now, by frequency", 12, 0, 12, 9, "modem_ds_snr_db", "dB",
                 "SNR/MER per SC-QAM channel. 33 dB or more is healthy (dashed) for 256-QAM.", [33]),
    ts("Downstream power over time", 0, 9, 12, 8,
       [{"expr": "min(modem_ds_power_dbmv)", "legendFormat": "Lowest channel"},
        {"expr": "avg(modem_ds_power_dbmv)", "legendFormat": "Average"},
        {"expr": "max(modem_ds_power_dbmv)", "legendFormat": "Highest channel"}], "dBmV",
       "Spread across the 32 downstream channels. Dashed: -7 and +7 dBmV.",
       colors=[("Lowest channel", BLUE_DARK), ("Average", BLUE), ("Highest channel", BLUE_LIGHT)], lines=[-7, 7]),
    ts("Downstream SNR over time", 12, 9, 12, 8,
       [{"expr": "min(modem_ds_snr_db)", "legendFormat": "Lowest channel"},
        {"expr": "avg(modem_ds_snr_db)", "legendFormat": "Average"}], "dB",
       "Dashed: 33 dB.", colors=[("Lowest channel", BLUE_DARK), ("Average", BLUE)], lines=[33]),
    ts("Upstream transmit power", 0, 17, 12, 8,
       [{"expr": "modem_us_power_dbmv", "legendFormat": "ch {{channel}} ({{freq_mhz}} MHz)"}], "dBmV",
       "How loud the modem has to shout to reach Comcast. Dashed: 51 dBmV, about the top of the normal range with 4 channels; near or above it the line has too much loss.",
       lines=[51]),
    ts("OFDM (DOCSIS 3.1) MER", 12, 17, 12, 8,
       [{"expr": "modem_ofdm_mer_db", "legendFormat": "{{freq_mhz}} MHz"}], "dB",
       "Signal quality of the DOCSIS 3.1 downstream channel(s). A gap = channel lost."),
    ts("OFDM (DOCSIS 3.1) power", 0, 25, 12, 8,
       [{"expr": "modem_ofdm_power_dbmv", "legendFormat": "{{freq_mhz}} MHz"}], "dBmV", "Dashed: -7 dBmV.", lines=[-7]),
    ts("OFDM uncorrectable codewords", 12, 25, 12, 8, [{"expr": ofdm_unc, "legendFormat": "{{freq_mhz}} MHz"}], "percent",
       "Share of DOCSIS 3.1 data blocks that arrived too damaged to fix (15 min windows). Should be near 0%.", minv=0),
    ts("SC-QAM uncorrectable codewords per minute", 0, 33, 12, 8,
       [{"expr": "60 * sum(rate(modem_ds_uncorrectable_total[15m]))", "legendFormat": "All 32 channels"}], "short",
       "Data blocks on the regular downstream channels that could not be repaired.", minv=0),
    ts("Modem log events per hour", 12, 33, 12, 8,
       [{"expr": "sum by (level) (increase(modem_events_total[1h]))", "legendFormat": "{{level}}", "interval": "1h"}], "short",
       "New entries in the modem's event log, by level (counted by the exporter; the modem only keeps ~50).",
       colors=[("critical", CRIT), ("error", SERIOUS), ("warning", WARN), ("notice", GRAY)], bars=True, stack=True, decimals=0),
    ts("Modem uptime", 0, 41, 24, 6, [{"expr": "modem_uptime_seconds", "legendFormat": "Uptime"}], "dtdurations",
       "Drops to zero = the modem restarted (by the watchdog, by hand, or by itself).", minv=0),
])

# ------------------------------------------------------------ Hosts
# Built on the host:* stats (Prometheus rules: the same for every OS), so a new
# host appears here by itself. Give it a colour in HOST_COLORS.
pid[0] = 0
HOST_COLORS = {"mac-mini": "#338ced", "e5": "#e76624", "windows-pc": "#00a888", "server-services": "#d28e05",
               "ap1": "#9887ef", "ap2": "#e24d8b", "ap3": "#7d9a2f",
               "admin-services": "#7b2cbf", "pihole": "#c1121f"}
# checked: adjacent pairs + the 3 APs together; admin-services and pihole
# against every other colour (normal-vision ΔE >= 15, colour-blind >= 8)
hcolors = [{"matcher": {"id": "byRegexp", "options": f"^{h}( .*)?$"},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]} for h, c in HOST_COLORS.items()]
H = 'host=~"$host"'
LBL = "host, zone, os, role"

def host_ts(title, x, y, w, h, expr, unit, desc, legend="{{host}}", lines=None, minv=0, maxv=None):
    p = ts(title, x, y, w, h, [{"expr": expr, "legendFormat": legend}], unit, desc, lines=lines, minv=minv, maxv=maxv)
    p["fieldConfig"]["overrides"] = hcolors
    return p

def tbl_q(expr, name):
    return {"expr": expr, "instant": True, "format": "table", "legendFormat": name}

pct_cell = {"type": "color-text"}
pct_steps = {"mode": "absolute", "steps": [{"color": "text", "value": None}, {"color": WARN, "value": 80}, {"color": CRIT, "value": 90}]}
overview = panel("table", "All hosts", 0, 0, 24, 6, [
    tbl_q(f"time() - max by ({LBL}) (max_over_time(host:last_report:timestamp[1d]))", "Status"),
    tbl_q(f"100 * host:cpu_used:ratio", "CPU"),
    tbl_q(f"100 * host:memory_used:ratio", "Memory"),
    tbl_q(f"100 * max by ({LBL}) (host:filesystem_used:ratio)", "Fullest disk"),
    tbl_q(f"100 * max by ({LBL}) (node_lvm_thin_data_used_ratio)", "VM disk pool"),
    tbl_q("host:uptime:seconds", "Uptime"),
], "One row per monitored host. Status: when it last reported (a host that stops reporting stays listed for a day). "
   "Percentages turn yellow at 80% and red at 90%. VM disk pool: Proxmox's thin pool (if it fills, VMs stop).",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [{"matcher": {"id": "byName", "options": n}, "properties": [
        {"id": "unit", "value": "percent"}, {"id": "decimals", "value": 0}, {"id": "thresholds", "value": pct_steps},
        {"id": "custom.cellOptions", "value": pct_cell}, {"id": "color", "value": {"mode": "thresholds"}}]}
     for n in ("CPU", "Memory", "Fullest disk", "VM disk pool")] +
    [{"matcher": {"id": "byName", "options": "Uptime"}, "properties": [{"id": "unit", "value": "dtdurations"}]},
     {"matcher": {"id": "byName", "options": "Status"}, "properties": [
        {"id": "mappings", "value": [
            {"type": "range", "options": {"from": 0, "to": 180, "result": {"text": "✓ Reporting", "color": GOOD}}},
            {"type": "range", "options": {"from": 180, "to": 1e12, "result": {"text": "✗ No data", "color": CRIT}}}]},
        {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}],
    {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "host", "desc": False}]},
    transformations=[
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {
            "excludeByName": {"Time": True},
            "indexByName": {"host": 0, "Value #A": 1, "zone": 2, "os": 3, "role": 4, "Value #B": 5, "Value #C": 6,
                            "Value #D": 7, "Value #E": 8, "Value #F": 9},
            "renameByName": {"host": "Host", "zone": "Network", "os": "OS", "role": "Role", "Value #A": "Status",
                             "Value #B": "CPU", "Value #C": "Memory", "Value #D": "Fullest disk",
                             "Value #E": "VM disk pool", "Value #F": "Uptime"}}}])

temps = ts("E5 temperatures", 12, 22, 12, 8,
           [{"expr": 'node_hwmon_temp_celsius{host="e5"} * on (host, chip) group_left (chip_name) node_hwmon_chip_names{host="e5"}',
             "legendFormat": "{{chip_name}}"}], "celsius",
           "CPU (k10temp), NVMe drive, integrated GPU and the two network chips.",
           colors=[("CPU", SERIES[0]), ("NVMe drive", SERIES[1]), ("GPU", SERIES[2]), ("Network chip 1", SERIES[3]), ("Network chip 2", "#e24d8b")])
for raw, nice in (("k10temp", "CPU"), ("nvme", "NVMe drive"), ("amdgpu", "GPU"), ("r8169_0_100:00", "Network chip 1"), ("r8169_0_200:00", "Network chip 2")):
    temps["fieldConfig"]["overrides"].append({"matcher": {"id": "byName", "options": raw}, "properties": [{"id": "displayName", "value": nice}]})

hosts = dashboard("homenet-hosts", "Hosts", "CPU, memory and storage for every monitored host (servers network: read directly; management: pushed by the host's own agent, which also reads the APs).", [
    overview,
    host_ts("CPU used", 0, 6, 12, 8, f'100 * host:cpu_used:ratio{{{H}}}', "percent", "All cores together, 5 min average.", maxv=100),
    host_ts("Memory used", 12, 6, 12, 8, f'100 * host:memory_used:ratio{{{H}}}', "percent",
            "Linux: everything not available (dropped cache counts as free). macOS: as Activity Monitor's Memory Used.", maxv=100),
    host_ts("Storage used", 0, 14, 12, 8, f'100 * host:filesystem_used:ratio{{{H}}}', "percent",
            "Each real filesystem. Dashed: 90%.", legend="{{host}} {{mountpoint}}", lines=[90], maxv=100),
    host_ts("Storage free", 12, 14, 12, 8,
            f'host:filesystem_size:bytes{{{H}}} * (1 - host:filesystem_used:ratio{{{H}}})', "bytes",
            "Space left on each filesystem.", legend="{{host}} {{mountpoint}}"),
    ts("E5 VM disk pool (LVM-thin)", 0, 22, 12, 8,
       [{"expr": '100 * node_lvm_thin_data_used_ratio{host="e5"}', "legendFormat": "Data"},
        {"expr": '100 * node_lvm_thin_metadata_used_ratio{host="e5"}', "legendFormat": "Metadata"}], "percent",
       "Proxmox keeps the VMs' disks in this pool; disks only take space as they fill, so the pool can run out even though each VM disk looks fine. If data or metadata reaches 100%, VMs stop. Dashed: 80%.",
       colors=[("Data", BLUE), ("Metadata", BLUE_LIGHT)], lines=[80], minv=0, maxv=100),
    temps,
])
hosts["templating"] = {"list": [{
    "name": "host", "label": "Host", "type": "query", "datasource": DS,
    "query": {"query": "label_values(host:uptime:seconds, host)", "refId": "host"},
    "definition": "label_values(host:uptime:seconds, host)", "refresh": 2,
    "multi": True, "includeAll": True, "current": {"text": "All", "value": "$__all"}, "sort": 1}]}

# ------------------------------------------------------------ Updates
# What is out of date, everywhere. Each Debian host checks itself every 6 h
# (roles/host_agent: apt.prom); server-services checks the repo's pinned
# versions daily (roles/update_checks: versions.prom). Check only.
pid[0] = 0
by = "host"
def tq(expr, ref=None):
    return {"expr": expr, "instant": True, "format": "table"}

ok_steps = lambda warn_at=1: [(None, GOOD), (warn_at, WARN)]
upd_tiles = [
    stat("OS updates waiting", 0, 0, 6, 4, 'count(apt_upgrade_pending_info) or vector(0)',
         "Packages with a newer version waiting, all monitored Debian hosts together."),
    stat("Security fixes waiting", 6, 0, 6, 4, 'count(apt_upgrade_pending_info{security="yes"}) or vector(0)',
         "Of those, how many are security fixes.", steps=ok_steps()),
    stat("Hosts needing a reboot", 12, 0, 6, 4, 'sum(node_reboot_required) or vector(0)',
         "Installed updates that only take effect after a restart (new kernel, or Debian's reboot-required flag).", steps=ok_steps()),
    stat("Newer releases out", 18, 0, 6, 4, 'count(software_update_available == 1) or vector(0)',
         "Pinned software (containers, agent, OpenWrt) with a newer release than the repo uses.", steps=ok_steps()),
]

zero_if_checked = f"(0 * max by ({by}) (apt_last_check_timestamp_seconds))"
machines = panel("table", "Machines: OS updates", 0, 4, 24, 6, [
    tq(f"count by ({by}) (apt_upgrade_pending_info) or {zero_if_checked}"),
    tq(f'count by ({by}) (apt_upgrade_pending_info{{security="yes"}}) or {zero_if_checked}'),
    tq(f'count by ({by}) (apt_upgrade_pending_info{{kernel="yes"}}) or {zero_if_checked}'),
    tq(f"max by ({by}) (node_reboot_required)"),
    tq(f"time() - max by ({by}) (apt_last_check_timestamp_seconds)"),
    tq(f"1000 * max by ({by}) (apt_last_change_timestamp_seconds)"),
    tq(f"max by ({by}) (host:uptime:seconds)"),
], "One row per Debian host. 'New kernel waiting': installing will need a restart. 'Restart needed now': already installed, "
   "waiting for a restart. Last check turns red after 2 days (the check runs every 6 h).",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [{"matcher": {"id": "byName", "options": "Security fixes"}, "properties": [
        {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": "text", "value": None}, {"color": WARN, "value": 1}]}},
        {"id": "color", "value": {"mode": "thresholds"}}, {"id": "custom.cellOptions", "value": {"type": "color-text"}}]},
     {"matcher": {"id": "byName", "options": "New kernel waiting"}, "properties": [
        {"id": "mappings", "value": [{"type": "value", "options": {"0": {"text": "no"}}},
                                     {"type": "range", "options": {"from": 1, "to": 1e9, "result": {"text": "yes - restart after install"}}}]}]},
     {"matcher": {"id": "byName", "options": "Restart needed now"}, "properties": [
        {"id": "mappings", "value": [{"type": "value", "options": {"0": {"text": "no", "color": "text"},
                                                                    "1": {"text": "⚠ yes", "color": WARN}}}]},
        {"id": "custom.cellOptions", "value": {"type": "color-text"}}]},
     {"matcher": {"id": "byName", "options": "Last check"}, "properties": [
        {"id": "unit", "value": "dtdurations"},
        {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": "text", "value": None}, {"color": CRIT, "value": 172800}]}},
        {"id": "color", "value": {"mode": "thresholds"}}, {"id": "custom.cellOptions", "value": {"type": "color-text"}}]},
     {"matcher": {"id": "byName", "options": "Last install"}, "properties": [{"id": "unit", "value": "dateTimeFromNow"}]},
     {"matcher": {"id": "byName", "options": "Up for"}, "properties": [{"id": "unit", "value": "dtdurations"}]}],
    {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "Host", "desc": False}]},
    transformations=[
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {
            "excludeByName": {"Time": True},
            "indexByName": {"host": 0, "Value #A": 1, "Value #B": 2, "Value #C": 3, "Value #D": 4, "Value #E": 5, "Value #F": 6, "Value #G": 7},
            "renameByName": {"host": "Host", "Value #A": "Updates waiting", "Value #B": "Security fixes", "Value #C": "New kernel waiting",
                             "Value #D": "Restart needed now", "Value #E": "Last check", "Value #F": "Last install", "Value #G": "Up for"}}}])

packages = panel("table", "Waiting packages", 0, 22, 24, 10,
    [tq('max by (host, package, current, candidate, security, kernel) (apt_upgrade_pending_info{host=~"$host"})')],
    "Every package with an upgrade waiting: installed version and the new one. Security fixes first.",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [{"matcher": {"id": "byName", "options": "Security fix"}, "properties": [
        {"id": "mappings", "value": [{"type": "value", "options": {"yes": {"text": "⚠ yes", "color": WARN}, "no": {"text": "no", "color": "text"}}}]},
        {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}],
    {"showHeader": True, "cellHeight": "sm",
     "sortBy": [{"displayName": "Security fix", "desc": True}]},
    transformations=[{"id": "organize", "options": {
        "excludeByName": {"Time": True, "Value": True},
        "indexByName": {"host": 0, "package": 1, "current": 2, "candidate": 3, "security": 4, "kernel": 5},
        "renameByName": {"host": "Host", "package": "Package", "current": "Installed", "candidate": "New version",
                         "security": "Security fix", "kernel": "Kernel"}}}])

software = panel("table", "Pinned software (repo versions vs newest release)", 0, 10, 24, 12,
    [tq("max by (component, runs_on, kind, current, latest, level, status, source) (software_version_info)")],
    "Versions pinned in the repo (containers, agent, OpenWrt images) against the newest release, checked daily at 06:15 "
    "from server-services. Updating one = change the pin in the repo, deploy, test. 'not checked': no release feed for it.",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [{"matcher": {"id": "byName", "options": "Status"}, "properties": [
        {"id": "mappings", "value": [{"type": "value", "options": {
            "update available": {"text": "⬆ update available", "color": WARN},
            "up to date": {"text": "✓ up to date", "color": GOOD},
            "not checked": {"text": "? not checked", "color": GRAY}}}]},
        {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}],
    {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "Status", "desc": False}]},
    transformations=[{"id": "organize", "options": {
        "excludeByName": {"Time": True, "Value": True},
        "indexByName": {"component": 0, "runs_on": 1, "kind": 2, "current": 3, "latest": 4, "status": 5, "level": 6, "source": 7},
        "renameByName": {"component": "Software", "runs_on": "Runs on", "kind": "Kind", "current": "Pinned",
                         "latest": "Newest", "status": "Status", "level": "Change", "source": "Checked against"}}}])

coverage = panel("text", "Not covered yet", 0, 32, 24, 4, [], "",
    options={"mode": "markdown", "content":
        "- **Mac mini** - Homebrew tools and the Colima VM update themselves weekly (not shown here); macOS itself is out of scope for now.\n"
        "- **admin-services, Pi-hole** - waiting on the decision to let admin VMs' host stats leave the admin network.\n"
        "- **Windows PC** - not monitored yet.\n"
        "- **Router + access points** - covered by the OpenWrt rows above (they run the image version pinned in the repo)."})

updates = dashboard("homenet-updates", "Updates", "What is out of date everywhere: OS packages per host and pinned software versions. Check only - nothing installs from here.",
                    upd_tiles + [machines, software, packages, coverage])
updates["templating"] = {"list": [{
    "name": "host", "label": "Host", "type": "query", "datasource": DS,
    "query": {"query": "label_values(apt_last_check_timestamp_seconds, host)", "refId": "host"},
    "definition": "label_values(apt_last_check_timestamp_seconds, host)", "refresh": 2,
    "multi": True, "includeAll": True, "current": {"text": "All", "value": "$__all"}, "sort": 1}]}

# ------------------------------------------------------------ Access points
# OpenWrt's own stats (prometheus-node-exporter-lua), read by the E5's agent
# (monitored_hosts `via: e5`) and pushed with its own. ap:* rules: clients per
# band, which AP is at the other end of a mesh link, temperature.
pid[0] = 0
AP = 'role="ap"'
MESH = 'ifname=~".*mesh.*"'
CLIENT = 'ifname!~".*mesh.*"'
by_peer = "* on (mac) group_left (peer) ap:mesh_peer:info"
# adds ssid + channel to a per-interface reading (value 1, so it only adds labels)
ap_info = f'(max by (host, ifname, ssid, channel) (wifi_network_quality{{{AP}, mode="Master"}}) * 0 + 1)'

def ap_ts(title, x, y, w, h, targets, unit, desc, dashed_band=False, **kw):
    p = ts(title, x, y, w, h, targets, unit, desc, **kw)
    p["fieldConfig"]["overrides"] = list(hcolors)
    if dashed_band:   # same AP = same colour; 2.4 GHz dashed, 5 GHz solid
        p["fieldConfig"]["overrides"].append({"matcher": {"id": "byRegexp", "options": ".* 2\\.4 GHz$"},
            "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 6]}}]})
    return p

def by_name(name, *props):
    return {"matcher": {"id": "byName", "options": name}, "properties": list(props)}

band_of = lambda expr: f'label_replace(label_replace({expr}, "band", "2.4 GHz", "frequency", "2.*"), "band", "5 GHz", "frequency", "5.*")'
# the channel per band, as its own label (ch_2g / ch_5g) so the table shows it
chan = lambda f, lbl: f'max by (host, {lbl}) (label_replace(wifi_network_quality{{{AP}, mode="Master", frequency=~"{f}"}}, "{lbl}", "$1", "channel", "(.*)"))'

ap_overview = panel("table", "All access points", 0, 0, 24, 5, [
    tq(f"time() - max by (host) (max_over_time(host:last_report:timestamp{{{AP}}}[1d]))"),
    tq('sum by (host) (ap:clients:count{band="2.4 GHz"})'),
    tq('sum by (host) (ap:clients:count{band="5 GHz"})'),
    tq(f"100 * max by (host) (host:cpu_used:ratio{{{AP}}})"),
    tq(f"100 * max by (host) (host:memory_used:ratio{{{AP}}})"),
    tq("max by (host) (ap:temperature:celsius)"),
    tq(f"max by (host) (host:uptime:seconds{{{AP}}})"),
    tq(f"max by (host, release) (node_openwrt_info{{{AP}}})"),
    tq(chan("2.*", "ch_2g")),
    tq(chan("5.*", "ch_5g")),
], "One row per AP. Status: when it last reported. Temperature: the AP's CPU. Channels: what each radio uses now "
   "(5 GHz is fixed: the mesh backhaul shares it).",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [by_name(n, {"id": "unit", "value": "percent"}, {"id": "decimals", "value": 0}, {"id": "thresholds", "value": pct_steps},
             {"id": "custom.cellOptions", "value": pct_cell}, {"id": "color", "value": {"mode": "thresholds"}})
     for n in ("CPU", "Memory")] +
    [by_name("Temperature", {"id": "unit", "value": "celsius"}, {"id": "decimals", "value": 0},
             {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": "text", "value": None}, {"color": WARN, "value": 85}, {"color": CRIT, "value": 95}]}},
             {"id": "custom.cellOptions", "value": pct_cell}, {"id": "color", "value": {"mode": "thresholds"}}),
     by_name("Uptime", {"id": "unit", "value": "dtdurations"}),
     by_name("Status", {"id": "mappings", "value": [
         {"type": "range", "options": {"from": 0, "to": 180, "result": {"text": "✓ Reporting", "color": GOOD}}},
         {"type": "range", "options": {"from": 180, "to": 1e12, "result": {"text": "✗ No data", "color": CRIT}}}]},
         {"id": "custom.cellOptions", "value": {"type": "color-text"}})],
    {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "AP", "desc": False}]},
    transformations=[
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {
            "excludeByName": {"Time": True, "Value #H": True, "Value #I": True, "Value #J": True},
            "indexByName": {"host": 0, "Value #A": 1, "Value #B": 2, "Value #C": 3, "Value #D": 4, "Value #E": 5,
                            "Value #F": 6, "Value #G": 7, "release": 8, "ch_2g": 9, "ch_5g": 10},
            "renameByName": {"host": "AP", "Value #A": "Status", "Value #B": "Clients 2.4 GHz", "Value #C": "Clients 5 GHz",
                             "Value #D": "CPU", "Value #E": "Memory", "Value #F": "Temperature", "Value #G": "Uptime",
                             "release": "OpenWrt", "ch_2g": "2.4 GHz channel", "ch_5g": "5 GHz channel"}}}])

clients_now = panel("table", "Wi-Fi clients now", 12, 13, 12, 9,
    [tq(f'max by (host, mac, ssid, channel) (wifi_station_signal_dbm{{{AP}, {CLIENT}}} * on (host, ifname) group_left (ssid, channel) {ap_info})'),
     tq(f'max by (host, mac, ssid, channel) (wifi_station_expected_throughput_kilobits_per_second{{{AP}, {CLIENT}}} * on (host, ifname) group_left (ssid, channel) {ap_info}) / 1000'),
     tq(f'max by (host, mac, ssid, channel) (wifi_station_inactive_milliseconds{{{AP}, {CLIENT}}} * on (host, ifname) group_left (ssid, channel) {ap_info}) / 1000')],
    "Every device on Wi-Fi now, weakest signal first. Device names: the Wi-Fi dashboard (admin-services). "
    "Usable speed: what the AP expects it can send to the device. Below -70 dBm the AP starts steering a device to a closer AP.",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [by_name("Signal", {"id": "unit", "value": "dBm"},
             {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": CRIT, "value": None}, {"color": WARN, "value": -75}, {"color": "text", "value": -65}]}},
             {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "color", "value": {"mode": "thresholds"}}),
     by_name("Usable speed", {"id": "unit", "value": "Mbits"}, {"id": "decimals", "value": 0}),
     by_name("Idle", {"id": "unit", "value": "s"}, {"id": "decimals", "value": 1})],
    {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "Signal", "desc": False}]},
    transformations=[
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {
            "excludeByName": {"Time": True},
            "indexByName": {"host": 0, "ssid": 1, "channel": 2, "mac": 3, "Value #A": 4, "Value #B": 5, "Value #C": 6},
            "renameByName": {"host": "AP", "ssid": "Network", "channel": "Channel", "mac": "Device (MAC)",
                             "Value #A": "Signal", "Value #B": "Usable speed", "Value #C": "Idle"}}}])

mesh_now = panel("table", "Mesh links now", 12, 22, 12, 8,
    [tq(f"max by (host, peer) (wifi_station_signal_dbm{{{AP}, {MESH}}} {by_peer})"),
     tq(f"max by (host, peer) (wifi_station_expected_throughput_kilobits_per_second{{{AP}, {MESH}}} {by_peer}) / 1000"),
     tq(f"max by (host, peer) (wifi_station_transmit_kilobits_per_second{{{AP}, {MESH}}} {by_peer}) / 1000"),
     tq(f"max by (host, peer) (wifi_station_receive_kilobits_per_second{{{AP}, {MESH}}} {by_peer}) / 1000")],
    "Each AP's view of the others over the 5 GHz mesh (each link appears twice, once from each end). "
    "Usable speed: what the AP expects to get through; link rates: the current radio rates.",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [by_name("Signal", {"id": "unit", "value": "dBm"},
             {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": CRIT, "value": None}, {"color": WARN, "value": -80}, {"color": "text", "value": -72}]}},
             {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "color", "value": {"mode": "thresholds"}})] +
    [by_name(n, {"id": "unit", "value": "Mbits"}, {"id": "decimals", "value": 0}) for n in ("Usable speed", "Send rate", "Receive rate")],
    {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "AP", "desc": False}]},
    transformations=[
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {
            "excludeByName": {"Time": True},
            "indexByName": {"host": 0, "peer": 1, "Value #A": 2, "Value #B": 3, "Value #C": 4, "Value #D": 5},
            "renameByName": {"host": "AP", "peer": "Hears", "Value #A": "Signal", "Value #B": "Usable speed",
                             "Value #C": "Send rate", "Value #D": "Receive rate"}}}])

# Active connections: upload/download per Wi-Fi device (homenet_wifi_bytes
# collector on the APs: hostapd's per-device byte counters). From the AP's
# side transmit = the device's download, receive = its upload.
def per_dev(expr):
    return tq(f"max by (host, mac, ssid, channel) ({expr} * on (host, ifname) group_left (ssid, channel) {ap_info})")
DL, UL = f"hostapd_station_transmit_bytes_total{{{AP}}}", f"hostapd_station_receive_bytes_total{{{AP}}}"
rate_cell = {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}
connections = panel("table", "Active connections", 0, 22, 24, 9,
    [per_dev(f"8 * rate({DL}[5m])"), per_dev(f"8 * rate({UL}[5m])"), per_dev(DL), per_dev(UL)],
    "Every device connected to Wi-Fi now, busiest first. Download / Upload: speed now (5 min average). "
    "Downloaded / Uploaded: total since the device connected to this AP (starts again when it roams or reconnects). "
    "Device names: the Wi-Fi dashboard (admin-services).",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [by_name(n, {"id": "unit", "value": "bps"}, {"id": "decimals", "value": 1},
             {"id": "custom.cellOptions", "value": rate_cell}, {"id": "min", "value": 0},
             {"id": "color", "value": {"mode": "fixed", "fixedColor": c}})
     for n, c in (("Download", DOWN), ("Upload", UP))] +
    [by_name(n, {"id": "unit", "value": "decbytes"}, {"id": "decimals", "value": 1}) for n in ("Downloaded", "Uploaded")],
    {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "Download", "desc": True}]},
    transformations=[
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {
            "excludeByName": {"Time": True},
            "indexByName": {"host": 0, "ssid": 1, "channel": 2, "mac": 3, "Value #A": 4, "Value #B": 5, "Value #C": 6, "Value #D": 7},
            "renameByName": {"host": "AP", "ssid": "Network", "channel": "Channel", "mac": "Device (MAC)",
                             "Value #A": "Download", "Value #B": "Upload", "Value #C": "Downloaded", "Value #D": "Uploaded"}}}])

traffic = lambda dev: f'8 * sum by (host) (rate(node_network_receive_bytes_total{{{AP}, device=~"{dev}"}}[5m]) + rate(node_network_transmit_bytes_total{{{AP}, device=~"{dev}"}}[5m]))'

aps_dash = dashboard("homenet-aps", "Access points", "The three OpenWrt APs: clients, signal, mesh links, radio and health. Read by the E5's agent and pushed to the Mac mini.", [
    ap_overview,
    ap_ts("Wi-Fi clients per AP", 0, 5, 12, 8, [{"expr": "sum by (host) (ap:clients:count)", "legendFormat": "{{host}}"}], "none",
          "Devices connected to each AP (all networks, both bands).", minv=0, decimals=0),
    ap_ts("Clients by band", 12, 5, 12, 8, [{"expr": "sum by (host, band) (ap:clients:count)", "legendFormat": "{{host}} {{band}}"}], "none",
          "Same AP = same colour; 2.4 GHz dashed, 5 GHz solid. Most devices should sit on 5 GHz when close to an AP.",
          dashed_band=True, minv=0, decimals=0),
    ap_ts("Weakest client signal per AP", 0, 13, 12, 9,
          [{"expr": f"min by (host) (wifi_station_signal_dbm{{{AP}, {CLIENT}}})", "legendFormat": "{{host}}"}], "dBm",
          "The worst-connected device on each AP. Dashed: -65 dBm, where the AP starts steering a device to a better AP. "
          "Long stretches below it = a device stuck far away (or a spot with no good AP).", lines=[-65]),
    clients_now,
    ap_ts("Mesh link signal", 0, 22, 12, 8,
          [{"expr": f"max by (host, peer) (wifi_station_signal_dbm{{{AP}, {MESH}}} {by_peer})", "legendFormat": "{{host}} hears {{peer}}"}], "dBm",
          "Signal between the APs on the 5 GHz mesh, as each AP hears the others (colour = the AP that hears). "
          "Dashed: -80 dBm; below it the link gets slow and drops packets.", lines=[-80]),
    mesh_now,
    ap_ts("Wi-Fi client traffic", 0, 30, 12, 8, [{"expr": traffic("phy.-ap.*"), "legendFormat": "{{host}}"}], "bps",
          "Data to and from Wi-Fi devices on each AP (both directions together).", minv=0),
    ap_ts("Mesh backhaul traffic", 12, 30, 12, 8, [{"expr": traffic("phy.-mesh.*"), "legendFormat": "{{host}}"}], "bps",
          "Data carried between APs over the mesh (AP2 and AP3 reach the router this way).", minv=0),
    ap_ts("Radio noise floor", 0, 38, 12, 8,
          [{"expr": "max by (host, band) (" + band_of(f'max by (host, frequency) (wifi_network_noise_dbm{{{AP}, mode="Master"}})') + ")",
            "legendFormat": "{{host}} {{band}}"}], "dBm",
          "Background radio noise each AP hears. Lower is better; around -90 to -95 dBm is normal. "
          "A rise means interference on that channel. 2.4 GHz dashed.", dashed_band=True),
    ap_ts("Temperature", 12, 38, 12, 8, [{"expr": "ap:temperature:celsius", "legendFormat": "{{host}}"}], "celsius",
          "Each AP's CPU temperature."),
])

# Active connections goes full width under the client panels; the rest moves down.
for p_ in aps_dash["panels"]:
    if p_["gridPos"]["y"] >= 22:
        p_["gridPos"]["y"] += 9
aps_dash["panels"].insert(5, connections)

OUT.mkdir(parents=True, exist_ok=True)
for name, d in (("internet-line.json", line), ("cable-modem.json", modem), ("hosts.json", hosts), ("updates.json", updates), ("access-points.json", aps_dash)):
    (OUT / name).write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n")
    print(name, len(d["panels"]), "panels")
