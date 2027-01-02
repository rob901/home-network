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

# Results from before the test server was recorded. The servers themselves are private
# (private.yml, speedtest_servers), so Grafana picks their colours, by name.
NO_SERVER = ("Before 2027-01-01 (server not recorded)", GRAY)
def speed_by_server(way):
    return [{"expr": f"speedtest_server_{way}_mbps", "legendFormat": "{{server}}"},
            {"expr": f"speedtest_{way}_mbps unless on() speedtest_server_{way}_mbps", "legendFormat": NO_SERVER[0]}]
def by_server(p):
    """Each server's line only while its result is the latest: no joining across the others' turns."""
    p["fieldConfig"]["defaults"]["custom"]["spanNulls"] = False
    p["fieldConfig"]["defaults"]["color"] = {"mode": "palette-classic-by-name"}
    return p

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

# Modem restarts, marked on every graph of a dashboard: the modem's uptime is
# under 15 min (the modem is read every 5 min). Any restart: the watchdog's,
# by hand, or by itself - the ntfy messages say which.
RESTARTS = {"datasource": DS, "enable": True, "name": "Modem restarts", "iconColor": "#e24d8b",
            "expr": "modem_uptime_seconds < 900", "step": "60s",
            "titleFormat": "Modem restarted", "textFormat": "watchdog, by hand or by itself (see ntfy)"}

def with_restarts(d):
    d["annotations"] = {"list": [RESTARTS]}
    return d

def link(p, uid, name):
    """Clicking the panel (or the link in its corner) opens another dashboard, same time range."""
    url = f"/d/{uid}?${{__url_time_range}}"
    p["links"] = [{"title": f"Open {name}", "url": url}]
    p["fieldConfig"]["defaults"]["links"] = [{"title": f"Open {name}", "url": url}]
    return p

# ------------------------------------------------------------ Internet line
pid[0] = 0
loss = lambda sel, r: f'100 * (1 - sum by (name) (rate(smokeping_response_duration_seconds_count{sel}[{r}])) / sum by (name) (rate(smokeping_requests_total{sel}[{r}])))'
line = with_restarts(dashboard("homenet-line", "Internet line", "Is the internet OK right now, and how has it been? Speeds, pings, modem state, WAN traffic.", [
    link(stat("Modem", 0, 0, 3, 4, "modem_operational", "Netgear CM1200 status page: Operational = registered with Comcast.",
         steps=[(None, CRIT), (1, GOOD)],
         mappings=[{"type": "value", "options": {"1": {"text": "✓ Operational"}, "0": {"text": "✗ Not operational"}}},
                   {"type": "special", "options": {"match": "null", "result": {"text": "? No reading"}}}]), "homenet-modem", "Cable modem signal"),
    link(stat("Downstream channels (of 32)", 3, 0, 3, 4, "modem_ds_channels_locked", "SC-QAM channels locked. The modem normally locks 32.", steps=[(None, CRIT), (32, GOOD)]), "homenet-modem", "Cable modem signal"),
    link(stat("Upstream channels (of 4)", 6, 0, 3, 4, "modem_us_channels_locked", "Upstream channels locked. Normally 4.", steps=[(None, CRIT), (4, GOOD)]), "homenet-modem", "Cable modem signal"),
    link(stat("OFDM channels", 9, 0, 3, 4, "count(modem_ofdm_mer_db) or vector(0)", "DOCSIS 3.1 downstream channels locked (690 MHz; sometimes also 957 MHz)."), "homenet-modem", "Cable modem signal"),
    stat("Last download", 12, 0, 3, 4, "speedtest_download_mbps", "Latest Ookla speed test from server-services. Below 400 counts as slow for the watchdog.",
         unit="Mbits", steps=[(None, CRIT), (400, WARN), (600, GOOD)], decimals=0),
    stat("Last upload", 15, 0, 3, 4, "speedtest_upload_mbps", "Latest Ookla speed test.", unit="Mbits", decimals=0),
    stat("Ping loss to ISP (1 h)", 18, 0, 3, 4, loss('{name="comcast-hop"}', "1h"),
         "Lost pings to Comcast's first router over the last hour.", unit="percent", steps=[(None, GOOD), (1, WARN), (5, CRIT)], decimals=1),
    stat("Modem uptime", 21, 0, 3, 4, "modem_uptime_seconds", "Time since the modem last restarted.", unit="dtdurations"),
    by_server(ts("Download speed (speed tests)", 0, 4, 12, 8, speed_by_server("download"), "Mbits",
       "Ookla speed test every 4 h, coloured by test server (they take turns), plus confirmation tests the watchdog asks for. "
       "Slow on one server only: that server. Slow on all: the line. Dashed line: 400 Mbit/s, the watchdog's 'slow' limit.",
       colors=[NO_SERVER], lines=[400], step=True, minv=0)),
    by_server(ts("Upload speed (speed tests)", 12, 4, 12, 8, speed_by_server("upload"), "Mbits",
       "Ookla speed test every 4 h, coloured by test server (they take turns).", colors=[NO_SERVER], step=True, minv=0)),
    ts("Ping latency (average)", 0, 12, 12, 8,
       [{"expr": "1000 * sum by (name) (rate(smokeping_response_duration_seconds_sum[5m])) / sum by (name) (rate(smokeping_response_duration_seconds_count[5m]))", "legendFormat": "{{name}}"}],
       "ms", "Pings every second from server-services. A jump at the modem points at the house side; a jump starting at the ISP hop points at the line or Comcast.",
       colors=TARGET.items(), minv=0),
    ts("Ping loss", 12, 12, 12, 8, [{"expr": loss("", "5m"), "legendFormat": "{{name}}"}], "percent",
       "Share of pings lost (5 min windows).", colors=TARGET.items(), minv=0, maxv=5),
    ts("Ping jitter", 0, 20, 12, 8,
       [{"expr": "1000 * (histogram_quantile(0.9, sum by (name, le) (rate(smokeping_response_duration_seconds_bucket[5m])))"
                  " - histogram_quantile(0.1, sum by (name, le) (rate(smokeping_response_duration_seconds_bucket[5m]))))",
         "legendFormat": "{{name}}"}],
       "ms", "How much the ping time varies (spread between the fastest and slowest pings, 10th to 90th percentile, 5 min). "
       "Calls and games stutter from jitter even when the average looks fine; a few ms is normal, 20+ ms is felt. "
       "A rise at the modem too points at the house side; starting at the ISP hop, at the line or Comcast.",
       colors=TARGET.items(), minv=0),
    ts("WAN traffic (whole house)", 12, 20, 12, 8,
       [{"expr": "rate(node_network_receive_bytes_total{job=\"router\"}[2m]) * 8 / 1e6", "legendFormat": "Download"},
        {"expr": "rate(node_network_transmit_bytes_total{job=\"router\"}[2m]) * 8 / 1e6", "legendFormat": "Upload"}],
       "Mbits", "What the router's WAN port carried - check a slow speed test against what the rest of the house was doing.",
       colors=[("Download", DOWN), ("Upload", UP)], minv=0),
]))

# ------------------------------------------------------------ Cable modem signal
pid[0] = 0
ofdm_unc = ('100 * sum by (freq_mhz) (rate(modem_ofdm_codewords_total{result="uncorrectable"}[15m]))'
            ' / sum by (freq_mhz) (rate(modem_ofdm_codewords_total[15m]))')
modem = with_restarts(dashboard("homenet-modem", "Cable modem signal", "Netgear CM1200 signal levels, read every 5 min. Dashed lines are the usual DOCSIS ranges.", [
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
]))

# "Signal now": one tile per reading, green inside the usual DOCSIS range.
# The rest of the dashboard moves down to make room.
for p_ in modem["panels"]:
    p_["gridPos"]["y"] += 4
modem["panels"][:0] = [
    stat("Downstream power, lowest", 0, 0, 4, 4, "min(modem_ds_power_dbmv)",
         "Weakest of the 32 downstream channels. Usual range -7..+7 dBmV.", "dBmV",
         steps=[(None, CRIT), (-10, WARN), (-7, GOOD)], decimals=1),
    stat("Downstream power, highest", 4, 0, 4, 4, "max(modem_ds_power_dbmv)",
         "Strongest downstream channel. Usual range -7..+7 dBmV.", "dBmV",
         steps=[(None, GOOD), (7, WARN), (10, CRIT)], decimals=1),
    stat("Downstream SNR, lowest", 8, 0, 4, 4, "min(modem_ds_snr_db)",
         "Worst channel's signal-to-noise. 33 dB or more is healthy.", "dB",
         steps=[(None, CRIT), (30, WARN), (33, GOOD)], decimals=1),
    stat("Upstream power, highest", 12, 0, 4, 4, "max(modem_us_power_dbmv)",
         "How loud the modem has to send. Up to 51 dBmV is normal with 4 channels.", "dBmV",
         steps=[(None, GOOD), (51, WARN), (54, CRIT)], decimals=1),
    stat("DOCSIS 3.1 channel", 16, 0, 4, 4, "count(modem_ofdm_mer_db) or vector(0)",
         "DOCSIS 3.1 downstream channels locked (needed for full speed).", steps=[(None, CRIT), (1, GOOD)],
         mappings=[{"type": "value", "options": {"0": {"text": "✗ Not locked"}, "1": {"text": "✓ Locked"},
                                                  "2": {"text": "✓ 2 locked"}}}]),
    link(stat("Internet now", 20, 0, 4, 4, 'max(modem_operational)',
              "Modem registered with Comcast. Click for the Internet line dashboard (speeds, pings).",
              steps=[(None, CRIT), (1, GOOD)],
              mappings=[{"type": "value", "options": {"1": {"text": "✓ Online"}, "0": {"text": "✗ Down"}}}]),
         "homenet-line", "Internet line"),
]

# ------------------------------------------------------------ Hosts
# Built on the host:* stats (Prometheus rules: the same for every OS), so a new
# host appears here by itself. Give it a colour in HOST_COLORS.
pid[0] = 0
HOST_COLORS = {"mac-mini": "#338ced", "e5": "#e76624", "windows-pc": "#00a888", "server-services": "#d28e05",
               "ap1": "#9887ef", "ap2": "#e24d8b", "ap3": "#7d9a2f", "ap4": "#117555",
               "admin-services": "#7b2cbf", "pihole": "#c1121f", "suricata": "#588157"}
# checked: adjacent pairs + the 4 APs together (ap4 also against every non-AP
# host colour); admin-services and pihole
# against every other colour (normal-vision ΔE >= 15, colour-blind >= 8)
hcolors = [{"matcher": {"id": "byRegexp", "options": f"^{h}( .*)?$"},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]} for h, c in HOST_COLORS.items()]
# PCs that are off at times (always_on: false in monitored_hosts): off is
# normal, so it is grey, not red, and never counts as a problem.
OCCASIONAL = "windows-pc"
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
# Tall enough for every host without scrolling: 36 px per row plus the title and
# header, in grid steps of 38 px. Everything below moves down by the same.
TABLE_H = -(-(36 * len(HOST_COLORS) + 104) // 38)
overview = panel("table", "All hosts", 0, 0, 24, TABLE_H, [
    tbl_q(f'time() - max by ({LBL}) (max_over_time(host:last_report:timestamp{{host!~"{OCCASIONAL}"}}[1d])) '
          f'or time() - max by ({LBL}) (max_over_time(host:last_report:timestamp{{host=~"{OCCASIONAL}"}}[30d])) <= 180 '
          f'or max by ({LBL}) (max_over_time(host:last_report:timestamp{{host=~"{OCCASIONAL}"}}[30d])) * 0 - 1', "Status"),
    tbl_q(f"100 * host:cpu_used:ratio", "CPU"),
    tbl_q(f"100 * host:memory_used:ratio", "Memory"),
    tbl_q(f"100 * max by ({LBL}) (host:filesystem_used:ratio)", "Fullest disk"),
    tbl_q(f"100 * max by ({LBL}) (node_lvm_thin_data_used_ratio)", "VM disk pool"),
    tbl_q("host:uptime:seconds", "Uptime"),
], "One row per monitored host. Click a host to show only that one in the graphs below; "
   "the link in this panel's corner brings them all back. Status: when it last reported (a host that stops reporting stays listed for a day). Off: a PC that isn't always on. "
   "Percentages turn yellow at 80% and red at 90%. VM disk pool: Proxmox's thin pool (if it fills, VMs stop).",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [{"matcher": {"id": "byName", "options": n}, "properties": [
        {"id": "unit", "value": "percent"}, {"id": "decimals", "value": 0}, {"id": "thresholds", "value": pct_steps},
        {"id": "custom.cellOptions", "value": pct_cell}, {"id": "color", "value": {"mode": "thresholds"}}]}
     for n in ("CPU", "Memory", "Fullest disk", "VM disk pool")] +
    [{"matcher": {"id": "byName", "options": "Uptime"}, "properties": [{"id": "unit", "value": "dtdurations"}]},
     {"matcher": {"id": "byName", "options": "Host"}, "properties": [{"id": "links", "value": [
        {"title": "Show only ${__value.raw}", "url": "/d/homenet-hosts?var-host=${__value.raw}&${__url_time_range}"}]}]},
     {"matcher": {"id": "byName", "options": "Status"}, "properties": [
        {"id": "mappings", "value": [
            {"type": "value", "options": {"-1": {"text": "○ Off", "color": GRAY}}},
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

overview["links"] = [{"title": "Show all hosts", "url": "/d/homenet-hosts?var-host=$__all&${__url_time_range}"}]

temps = ts("Temperatures", 12, 22, 12, 8,
           [{"expr": f'node_hwmon_temp_celsius{{host="e5", {H}}} * on (host, chip) group_left (chip_name) node_hwmon_chip_names{{host="e5"}}',
             "legendFormat": "{{chip_name}}"},
            {"expr": f'ap:temperature:celsius{{{H}}}', "legendFormat": "{{host}}"},
            {"expr": f'max by (host) (nvidia_smi_temperature_gpu{{{H}}})', "legendFormat": "{{host}} graphics card"}], "celsius",
           "Dashed: the E5's CPU, NVMe drive, integrated GPU and two network chips. Solid: each access point's CPU and the Windows PC's graphics card. "
           "The Mac mini and the VMs don't report any.",
           colors=[("E5 CPU", SERIES[0]), ("E5 NVMe drive", SERIES[1]), ("E5 GPU", SERIES[2]), ("E5 network chip 1", SERIES[3]), ("E5 network chip 2", "#e24d8b")])
temps["fieldConfig"]["overrides"] += hcolors
temps["fieldConfig"]["defaults"]["noValue"] = "This host reports no temperatures"
for raw, nice in (("k10temp", "E5 CPU"), ("nvme", "E5 NVMe drive"), ("amdgpu", "E5 GPU"), ("r8169_0_100:00", "E5 network chip 1"), ("r8169_0_200:00", "E5 network chip 2")):
    temps["fieldConfig"]["overrides"].append({"matcher": {"id": "byName", "options": raw}, "properties": [
        {"id": "displayName", "value": nice}, {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 6]}}]})

hosts = dashboard("homenet-hosts", "Hosts", "CPU, memory and storage for every monitored host (server-network: read directly; management: pushed by the host's own agent, which also reads the APs).", [
    overview,
    host_ts("CPU used", 0, 6, 12, 8, f'100 * host:cpu_used:ratio{{{H}}}', "percent", "All cores together, 5 min average.", maxv=100),
    host_ts("Memory used", 12, 6, 12, 8, f'100 * host:memory_used:ratio{{{H}}}', "percent",
            "Linux: everything not available (dropped cache counts as free). macOS: as Activity Monitor's Memory Used. Windows: everything not available.", maxv=100),
    host_ts("Storage used", 0, 14, 12, 8, f'100 * host:filesystem_used:ratio{{{H}}}', "percent",
            "Each real filesystem. Dashed: 90%.", legend="{{host}} {{mountpoint}}", lines=[90], maxv=100),
    host_ts("Storage free", 12, 14, 12, 8,
            f'host:filesystem_size:bytes{{{H}}} * (1 - host:filesystem_used:ratio{{{H}}})', "bytes",
            "Space left on each filesystem.", legend="{{host}} {{mountpoint}}"),
    ts("E5 VM disk pool (LVM-thin)", 0, 22, 12, 8,
       [{"expr": f'100 * node_lvm_thin_data_used_ratio{{{H}}}', "legendFormat": "Data"},
        {"expr": f'100 * node_lvm_thin_metadata_used_ratio{{{H}}}', "legendFormat": "Metadata"}], "percent",
       "Proxmox keeps the VMs' disks in this pool; disks only take space as they fill, so the pool can run out even though each VM disk looks fine. If data or metadata reaches 100%, VMs stop. Dashed: 80%.",
       colors=[("Data", BLUE), ("Metadata", BLUE_LIGHT)], lines=[80], minv=0, maxv=100),
    temps,
])
for p_ in hosts["panels"][1:]:
    p_["gridPos"]["y"] += TABLE_H - 6
hosts["panels"][5]["fieldConfig"]["defaults"]["noValue"] = "Only the E5 has one"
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
# adds the device's name and IP (router's fixed names + DHCP leases, rule
# device:name:info); a device the router has no name for gets its MAC as name
def named(expr):
    return (f'(({expr}) * on (mac) group_left (name, ip) device:name:info'
            f' or on (mac) label_replace({expr}, "name", "$1", "mac", "(.*)"))')
# one per-device reading for the client tables, with network, channel, name and IP
def dev_q(expr):
    return tq(f"max by (host, mac, name, ip, ssid, channel) ({named(expr)} * on (host, ifname) group_left (ssid, channel) {ap_info})")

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

# Channel busy: under ~50% is fine; from 50% devices wait for airtime, from 70% it's crowded.
busy_steps = {"mode": "absolute", "steps": [{"color": "text", "value": None}, {"color": WARN, "value": 50}, {"color": CRIT, "value": 70}]}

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
    tq('100 * max by (host) (ap:channel_busy:ratio{band="2.4 GHz"})'),
    tq('100 * max by (host) (ap:channel_busy:ratio{band="5 GHz"})'),
], "One row per AP. Status: when it last reported. Temperature: the AP's CPU. Channels: what each radio uses now "
   "(5 GHz is fixed: the mesh backhaul shares it). Busy: share of the time that channel was in use (5 min average; "
   "yellow from 50%, red from 70%).",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
    [by_name(n, {"id": "unit", "value": "percent"}, {"id": "decimals", "value": 0}, {"id": "thresholds", "value": pct_steps},
             {"id": "custom.cellOptions", "value": pct_cell}, {"id": "color", "value": {"mode": "thresholds"}})
     for n in ("CPU", "Memory")] +
    [by_name(n, {"id": "unit", "value": "percent"}, {"id": "decimals", "value": 0}, {"id": "thresholds", "value": busy_steps},
             {"id": "custom.cellOptions", "value": pct_cell}, {"id": "color", "value": {"mode": "thresholds"}})
     for n in ("2.4 GHz busy", "5 GHz busy")] +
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
                            "Value #F": 6, "Value #G": 7, "release": 8, "ch_2g": 9, "Value #K": 10, "ch_5g": 11, "Value #L": 12},
            "renameByName": {"host": "AP", "Value #A": "Status", "Value #B": "Clients 2.4 GHz", "Value #C": "Clients 5 GHz",
                             "Value #D": "CPU", "Value #E": "Memory", "Value #F": "Temperature", "Value #G": "Uptime",
                             "release": "OpenWrt", "ch_2g": "2.4 GHz channel", "ch_5g": "5 GHz channel",
                             "Value #K": "2.4 GHz busy", "Value #L": "5 GHz busy"}}}])

clients_now = panel("table", "Wi-Fi clients now", 12, 13, 12, 9,
    [dev_q(f'wifi_station_signal_dbm{{{AP}, {CLIENT}}}'),
     dev_q(f'wifi_station_expected_throughput_kilobits_per_second{{{AP}, {CLIENT}}} / 1000'),
     dev_q(f'wifi_station_inactive_milliseconds{{{AP}, {CLIENT}}} / 1000')],
    "Every device on Wi-Fi now, weakest signal first. Device: its name from the router (fixed name, or the name it "
    "gave when it got its address); just the MAC if it gave none. "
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
            "indexByName": {"name": 0, "host": 1, "ssid": 2, "channel": 3, "Value #A": 4, "Value #B": 5, "Value #C": 6,
                            "ip": 7, "mac": 8},
            "renameByName": {"name": "Device", "host": "AP", "ssid": "Network", "channel": "Channel", "ip": "IP", "mac": "MAC",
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
# Wired devices on server-network and admin-network are added below the Wi-Fi
# ones (router nft table homenet_wired, rules wired:*): AP = "wired", Network =
# the network, name from the router's fixed names, else its DNS name, else MAC.
def wired_dev(metric):
    joined = f"({metric} * on (mac, network) group_left (ip, dns) wired:device:info)"
    return ("max by (host, mac, name, ip, ssid, channel) (label_replace(label_replace("
            f"({joined} * on (mac) group_left (name) group by (mac, name) (device:name:info)"
            f' or label_replace(label_replace({joined} unless on (mac) device:name:info, "name", "$1", "mac", "(.*)"),'
            ' "name", "$1", "dns", "(.+)")),'
            ' "host", "wired", "mac", ".*"), "ssid", "$1", "network", "(.*)"))')
def per_dev(expr, wired_metric):
    q = dev_q(expr)
    q["expr"] += " or " + wired_dev(wired_metric)
    return q
DL, UL = f"hostapd_station_transmit_bytes_total{{{AP}}}", f"hostapd_station_receive_bytes_total{{{AP}}}"
rate_cell = {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}
connections = panel("table", "Active connections", 0, 22, 24, 9,
    [per_dev(f"8 * rate({DL}[5m])", "wired:device_transmit_bits:rate5m"),
     per_dev(f"8 * rate({UL}[5m])", "wired:device_receive_bits:rate5m"),
     per_dev(DL, "wired:device_transmit_bytes:total"), per_dev(UL, "wired:device_receive_bytes:total")],
    "Every device connected now, busiest first: Wi-Fi clients (AP = the AP they are on) and wired devices on "
    "server-network and admin-network (AP = wired). Download / Upload: speed now (5 min average). "
    "Downloaded / Uploaded: for Wi-Fi, total since the device connected to this AP (starts again when it roams or "
    "reconnects); for wired, total counted by the router so far (an address unused for a day is dropped). "
    "Wired numbers are only traffic through the router (internet and other networks), not between two devices on "
    "the same network. Device: its name from the router, or just the MAC if it gave none.",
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
            "indexByName": {"name": 0, "host": 1, "ssid": 2, "channel": 3, "Value #A": 4, "Value #B": 5, "Value #C": 6,
                            "Value #D": 7, "ip": 8, "mac": 9},
            "renameByName": {"name": "Device", "host": "AP", "ssid": "Network", "channel": "Channel", "ip": "IP", "mac": "MAC",
                             "Value #A": "Download", "Value #B": "Upload", "Value #C": "Downloaded", "Value #D": "Uploaded"}}}])

traffic = lambda dev: f'8 * sum by (host) (rate(node_network_receive_bytes_total{{{AP}, device=~"{dev}"}}[5m]) + rate(node_network_transmit_bytes_total{{{AP}, device=~"{dev}"}}[5m]))'

aps_dash = dashboard("homenet-aps", "Access points", "The OpenWrt APs: clients, signal, mesh links, radio and health. Read by the E5's agent and pushed to the Mac mini.", [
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
          "Data carried between APs over the mesh (AP2, AP3 and AP4 reach the router this way).", minv=0),
    ap_ts("Radio noise floor", 0, 38, 12, 8,
          [{"expr": "max by (host, band) (" + band_of(f'max by (host, frequency) (wifi_network_noise_dbm{{{AP}, mode="Master"}})') + ")",
            "legendFormat": "{{host}} {{band}}"}], "dBm",
          "Background radio noise each AP hears. Lower is better; around -90 to -95 dBm is normal. "
          "A rise means interference on that channel. 2.4 GHz dashed.", dashed_band=True),
    ap_ts("Temperature", 12, 38, 12, 8, [{"expr": "ap:temperature:celsius", "legendFormat": "{{host}}"}], "celsius",
          "Each AP's CPU temperature."),
])

# Channel use: how busy each AP's channels are, and why.
use_q = lambda kind: tq(f"100 * ap:channel_{kind}:ratio")
aps_dash["panels"] += [
    ap_ts("Channel busy", 0, 46, 12, 8,
          [{"expr": "100 * ap:channel_busy:ratio", "legendFormat": "{{host}} {{band}}"}], "percent",
          "Share of the time each AP's channel was in use (by anything: your Wi-Fi, the neighbours', noise), 5 min average. "
          "Same AP = same colour; 2.4 GHz dashed. Dashed lines: 50% (devices start waiting for airtime) and 70% (crowded).",
          dashed_band=True, lines=[50, 70], minv=0, maxv=100),
    panel("table", "Channel use now", 12, 46, 12, 8,
          [use_q("busy"), use_q("transmit"), use_q("receive"),
           tq("100 * clamp_min(ap:channel_busy:ratio - ap:channel_transmit:ratio - ap:channel_receive:ratio, 0)")],
          "Why each channel is busy (5 min average). Sending: this AP sending to its devices and over the mesh. "
          "Receiving: Wi-Fi it hears - its own devices, the mesh and the neighbours' networks. "
          "Other: radio noise or Wi-Fi too weak to decode (often distant neighbours). "
          "High busy with little sending = the air is crowded by others: a channel change can help (2.4 GHz).",
          {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}, "unit": "percent", "decimals": 0},
          [by_name("Busy", {"id": "thresholds", "value": busy_steps}, {"id": "custom.cellOptions", "value": pct_cell},
                   {"id": "color", "value": {"mode": "thresholds"}})],
          {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "AP", "desc": False}]},
          transformations=[
              {"id": "merge", "options": {}},
              {"id": "organize", "options": {
                  "excludeByName": {"Time": True, "zone": True, "os": True, "role": True},
                  "indexByName": {"host": 0, "band": 1, "Value #A": 2, "Value #B": 3, "Value #C": 4, "Value #D": 5},
                  "renameByName": {"host": "AP", "band": "Band", "Value #A": "Busy", "Value #B": "Sending",
                                   "Value #C": "Receiving", "Value #D": "Other"}}}]),
]

# Active connections goes full width under the client panels; the rest moves down.
for p_ in aps_dash["panels"]:
    if p_["gridPos"]["y"] >= 22:
        p_["gridPos"]["y"] += 9
aps_dash["panels"].insert(5, connections)

# ------------------------------------------------------------ Home
# One screen: is everything OK? Every tile opens its detail dashboard (click it).
pid[0] = 0
DETAIL = {"line": ("homenet-line", "Internet line"), "modem": ("homenet-modem", "Cable modem signal"),
          "hosts": ("homenet-hosts", "Hosts"), "aps": ("homenet-aps", "Access points"), "updates": ("homenet-updates", "Updates")}

def to(p, key):
    """Clicking the tile (or the link in its corner) opens that dashboard, same time range."""
    uid, name = DETAIL[key]
    url = f"/d/{uid}?${{__url_time_range}}"
    p["links"] = [{"title": f"Open {name}", "url": url}]
    p["fieldConfig"]["defaults"]["links"] = [{"title": f"Open {name}", "url": url}]
    return p

def ok_stat(title, x, y, expr, key, desc, ok_text, bad_text, warn_at=1, crit_at=None):
    """A count of problems: 0 = green with ok_text, otherwise the number in amber/red with bad_text."""
    steps = [(None, GOOD)] + ([(warn_at, WARN)] if warn_at != crit_at else []) + ([(crit_at, CRIT)] if crit_at else [])
    p = stat(title, x, y, 4, 4, expr, desc, f"suffix: {bad_text}", steps=steps,
             mappings=[{"type": "value", "options": {"0": {"text": ok_text}}}], decimals=0)
    return to(p, key) if key else p

NOT_AP = f'role!="ap", host!~"{OCCASIONAL}"'
# A PC going off or on is news, not a problem (alerts HostOffline / HostOnline).
PROBLEM = 'kind!="heartbeat", alertname!~"HostOffline|HostOnline"'
since = lambda sel: f"(time() - max by (host) (max_over_time(host:last_report:timestamp{{{sel}}}[1d])))"
# Modem signal checks, one bit each, so the tile can name what is wrong
# (a plain count said "2 out of range" without saying which).
SIGNAL_CHECKS = [  # (bit, short name, PromQL that is 1 when the check fails)
    (1, "Low power", "(min(modem_ds_power_dbmv) < bool -7)"),
    (2, "High power", "(max(modem_ds_power_dbmv) > bool 7)"),
    (4, "Low SNR", "(min(modem_ds_snr_db) < bool 33)"),
    (8, "High upload power", "(max(modem_us_power_dbmv) > bool 51)"),
    (16, "No 3.1 channel", "((count(modem_ofdm_mer_db) or vector(0)) == bool 0)"),
    (32, "Low 3.1 MER", "((min(modem_ofdm_mer_db) < bool 30) or vector(0))"),
]
signal_bad = " + ".join(f"{bit} * {expr}" for bit, _, expr in SIGNAL_CHECKS)

def signal_stat(x, y):
    """Modem signal tile: green "✓ In range", or amber with the failing checks named."""
    names = {}
    for mask in range(1, 2 ** len(SIGNAL_CHECKS)):
        names[str(mask)] = {"text": ", ".join(n for bit, n, _ in SIGNAL_CHECKS if mask & bit), "color": WARN}
    names["0"] = {"text": "✓ In range", "color": GOOD}
    p = stat("Modem signal", x, y, 4, 4, signal_bad,
             "Readings outside the usual DOCSIS ranges: downstream power -7..+7 dBmV (Low/High power), "
             "SNR 33 dB or more (Low SNR), upstream power up to 51 dBmV (High upload power), "
             "DOCSIS 3.1 channel locked (No 3.1 channel) with MER 30 dB or more (Low 3.1 MER). "
             "Per-channel values: Cable modem signal.",
             steps=[(None, GOOD), (1, WARN)], mappings=[{"type": "value", "options": names}], decimals=0)
    return to(p, "modem")

problems = ok_stat("Problems now", 0, 0, f'count(ALERTS{{alertstate="firing", {PROBLEM}}}) or vector(0)', None,
    "Alerts firing now (the same ones that go to your phone). The list is below.",
    "✓ All clear", "firing", warn_at=1, crit_at=1)
alerts_tbl = panel("table", "Alerts firing now", 0, 8, 8, 9,
    [tq(f'max by (alertname, host, priority) (ALERTS_FOR_STATE{{{PROBLEM}}}) * 1000 and on (alertname, host) '
        f'max by (alertname, host) (ALERTS{{alertstate="firing", {PROBLEM}}})')],
    "Every alert firing now, newest first. Empty = nothing wrong. They also go to your phone (ntfy).",
    {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}, "noValue": "✓ Nothing wrong right now"},
    [by_name("Since", {"id": "unit", "value": "dateTimeFromNow"})],
    {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "Since", "desc": True}]},
    transformations=[{"id": "organize", "options": {
        "excludeByName": {"Time": True},
        "indexByName": {"host": 0, "alertname": 1, "priority": 2, "Value": 3},
        "renameByName": {"host": "Host", "alertname": "Alert", "priority": "Priority", "Value": "Since"}}}])

# Speed tests: download on the left scale, upload on the right (dashed); both
# scales fit the time range shown (not from 0), so the swings are visible.
speed_tests = ts("Speed tests", 16, 8, 8, 9,
    [{"expr": "speedtest_download_mbps", "legendFormat": "Download (left)"},
     {"expr": "speedtest_upload_mbps", "legendFormat": "Upload (right)"}],
    "Mbits", "Ookla speed test every 4 h. Download on the left scale, upload on the right (dashed). "
    "Each scale fits the time range shown, so changes between tests are easy to see - check the numbers, not the height.",
    colors=[("Download (left)", DOWN), ("Upload (right)", UP)], step=True)
speed_tests["fieldConfig"]["overrides"].append(by_name("Upload (right)",
    {"id": "custom.axisPlacement", "value": "right"},
    {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 6]}}))
speed_tests["options"]["legend"].update({"displayMode": "table", "calcs": ["lastNotNull", "min", "max"]})

home = dashboard("homenet-home", "Home", "Is everything OK? One tile per area; click a tile for its detail dashboard.", [
    # row 1: internet
    problems,
    to(stat("Internet (modem)", 4, 0, 4, 4, "modem_operational", "Modem registered with Comcast.",
            steps=[(None, CRIT), (1, GOOD)],
            mappings=[{"type": "value", "options": {"1": {"text": "✓ Online"}, "0": {"text": "✗ Down"}}},
                      {"type": "special", "options": {"match": "null", "result": {"text": "? No reading"}}}]), "line"),
    to(stat("Last download", 8, 0, 4, 4, "speedtest_download_mbps",
            "Latest speed test (every 4 h). Below 400 counts as slow for the watchdog.",
            unit="Mbits", steps=[(None, CRIT), (400, WARN), (600, GOOD)], decimals=0), "line"),
    to(stat("Ping loss to ISP (1 h)", 12, 0, 4, 4, loss('{name="comcast-hop"}', "1h"),
            "Lost pings to Comcast's first router over the last hour.",
            unit="percent", steps=[(None, GOOD), (1, WARN), (5, CRIT)], decimals=1), "line"),
    to(stat("Latency to internet", 16, 0, 4, 4,
            '1000 * sum(rate(smokeping_response_duration_seconds_sum{name="cloudflare"}[5m])) / sum(rate(smokeping_response_duration_seconds_count{name="cloudflare"}[5m]))',
            "Average ping to Cloudflare over the last 5 min.", unit="ms",
            steps=[(None, GOOD), (40, WARN), (100, CRIT)], decimals=0), "line"),
    signal_stat(20, 0),
    # row 2: the house
    ok_stat("Hosts", 0, 4, f"count({since(NOT_AP)} > 300) or vector(0)", "hosts",
            "Servers and VMs that stopped reporting (5 min or more). PCs that aren't always on don't count.", "✓ All reporting", "not reporting", crit_at=1),
    to(stat("Fullest disk", 4, 4, 4, 4, "100 * max(host:filesystem_used:ratio)",
            "The fullest disk on any host. Yellow at 80%, red at 90%.",
            unit="percent", steps=[(None, GOOD), (80, WARN), (90, CRIT)], decimals=0), "hosts"),
    ok_stat("Access points", 8, 4, f'count({since(AP)} > 300) or vector(0)', "aps",
            "APs that stopped reporting (5 min or more).", "✓ All reporting", "not reporting", crit_at=1),
    to(stat("Wi-Fi devices", 12, 4, 4, 4, "sum(ap:clients:count)", "Devices on Wi-Fi now, all APs and networks."), "aps"),
    to(stat("Weakest mesh link", 16, 4, 4, 4, f"min(wifi_station_signal_dbm{{{AP}, {MESH}}})",
            "The weakest signal between two APs. Below -80 dBm the link gets slow and drops packets.",
            unit="dBm", steps=[(None, CRIT), (-80, WARN), (-72, GOOD)], decimals=0), "aps"),
    ok_stat("Security fixes waiting", 20, 4, 'count(apt_upgrade_pending_info{security="yes"}) or vector(0)', "updates",
            "Security updates not installed yet on any host (the nightly updates normally clear them).",
            "✓ None", "waiting"),
    # row 3: details at a glance
    alerts_tbl,
    to(ts("Ping latency (average)", 8, 8, 8, 9,
          [{"expr": "1000 * sum by (name) (rate(smokeping_response_duration_seconds_sum[5m])) / sum by (name) (rate(smokeping_response_duration_seconds_count[5m]))", "legendFormat": "{{name}}"}],
          "ms", "Pings from server-services every second.", colors=TARGET.items(), minv=0), "line"),
    to(speed_tests, "line"),
])
home["tags"] = ["homenet"]
with_restarts(home)

# Internet use (whole house) at the top: the router's WAN port. Download on the
# left scale, upload on the right - they differ ~20x, so each gets its own.
for p_ in home["panels"]:
    p_["gridPos"]["y"] += 8
wan_use = ts("Internet use (whole house)", 0, 0, 24, 8,
             [{"expr": 'rate(node_network_receive_bytes_total{job="router"}[2m]) * 8 / 1e6', "legendFormat": "Download (left scale)"},
              {"expr": 'rate(node_network_transmit_bytes_total{job="router"}[2m]) * 8 / 1e6', "legendFormat": "Upload (right scale)"}],
             "Mbits", "Everything the house sends and receives over the internet (the router's WAN port, 2 min average). "
             "Download uses the left scale, upload the right one (dashed). Click for the Internet line dashboard (speed tests, pings).",
             colors=[("Download (left scale)", DOWN), ("Upload (right scale)", UP)], minv=0)
wan_use["fieldConfig"]["overrides"].append(by_name("Upload (right scale)",
    {"id": "custom.axisPlacement", "value": "right"},
    {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 6]}}))
wan_use["options"]["legend"]["calcs"] = ["lastNotNull", "max"]
wan_use["options"]["legend"]["displayMode"] = "table"
wan_use["options"]["legend"]["placement"] = "right"
home["panels"].insert(0, link(wan_use, "homenet-line", "Internet line"))

# ------------------------------------------------------------ Internet security
# The router's homenet_traffic counters (homenet_traffic.lua): what knocks from
# outside, whether anything got in, and where the servers connect to.
pid[0] = 0
SEC = "homenet_security_"
PORTS = {"22": "SSH", "23": "Telnet", "25": "Mail", "53": "DNS", "80": "Web", "123": "Time", "443": "Web (HTTPS)", "445": "Windows sharing",
         "853": "Encrypted DNS", "1433": "SQL Server", "3306": "MySQL", "3389": "Remote Desktop", "5060": "Internet phone (SIP)", "5432": "PostgreSQL",
         "5900": "Screen sharing (VNC)", "6379": "Redis", "8006": "Proxmox", "8080": "Web (8080)", "8443": "Web (8443)"}
port_names = by_name("Port", {"id": "mappings", "value": [
    {"type": "value", "options": {k: {"text": f"{k}  {v}"} for k, v in PORTS.items()}}]})

def sec_table(title, x, y, w, h, targets, desc, order, names, overrides, sort, empty):
    return panel("table", title, x, y, w, h, [tq(t) for t in targets], desc,
        {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}, "noValue": empty}, overrides,
        {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": sort, "desc": True}]},
        transformations=[{"id": "merge", "options": {}}, {"id": "organize", "options": {
            "excludeByName": {"Time": True}, "indexByName": {k: i for i, k in enumerate(order)}, "renameByName": names}}])

out_by = "name, network, dest, proto, port"
# Entries expire on the router after a quiet day, so a total is "since it was
# last quiet for a day". The down query is limited to the rows of the up one.
out_up = f'topk(200, sum by ({out_by}) (max_over_time({SEC}out_bytes_total{{dir="up"}}[$__range])))'
out_down = f'sum by ({out_by}) (max_over_time({SEC}out_bytes_total{{dir="down"}}[$__range])) and on ({out_by}) {out_up}'
seen = f'max by (name, dest) (max_over_time({SEC}out_bytes_total{{dir="up"}}[1d]))'

security = dashboard("homenet-security", "Internet security", "What the internet tries, whether anything got in, and where the servers connect to.", [
    stat("Let in from the internet (24 h)", 0, 0, 6, 4, f"round(sum(increase({SEC}wan_let_in_packets_total[24h])))",
         "New connections from outside that got past the firewall, other than the VPN port, DHCP and ping. Nothing is open, so this should always be 0; "
         "anything else also sends an urgent alert.", unit="none", steps=[(None, GOOD), (1, CRIT)], decimals=0,
         mappings=[{"type": "value", "options": {"0": {"text": "✓ None"}}},
                   {"type": "special", "options": {"match": "null", "result": {"text": "? No reading"}}}]),
    stat("Refused (24 h)", 6, 0, 6, 4, f"round(increase({SEC}wan_refused_packets_total[24h]))",
         "Connection attempts from the internet that the router refused. Mostly bots that scan every address on the internet: normal, not aimed at you.", decimals=0),
    stat("Senders in the last hour", 12, 0, 6, 4, f"{SEC}wan_refused_sources", "Different internet addresses that were refused in the last hour.", decimals=0),
    stat("Addresses the servers use (24 h)", 18, 0, 6, 4, f'count(count by (dest) (max_over_time({SEC}out_bytes_total{{dir="up"}}[1d]))) or vector(0)',
         "Different internet addresses that management, server-network and admin-network devices connected to.", decimals=0),
    ts("Refused attempts per minute", 0, 4, 24, 7, [{"expr": f"rate({SEC}wan_refused_packets_total[5m]) * 60", "legendFormat": "Refused"}],
       "none", "5 min average. A steady trickle is normal; a tall spike is somebody scanning this address.", colors=[("Refused", BLUE)], minv=0, decimals=1),
    sec_table("Ports they try", 0, 11, 12, 10, [f"topk(20, max by (proto, port) (max_over_time({SEC}wan_refused_port_packets_total[$__range])))"],
              "What the bots look for, in the time range shown (the 40 busiest ports are recorded; each counts until nobody has tried it for a day). All refused.",
              ["port", "proto", "Value"], {"port": "Port", "proto": "Type", "Value": "Attempts"}, [port_names], "Attempts", "Nothing yet"),
    sec_table("Busiest senders", 12, 11, 12, 10, [f"topk(20, max by (addr) (max_over_time({SEC}wan_refused_source_packets_total[$__range])))"],
              "Internet addresses with the most refused attempts in one go (counted until quiet for an hour).",
              ["addr", "Value"], {"addr": "Address", "Value": "Attempts"}, [], "Attempts", "Nothing yet"),
    ts("Addresses used per device (24 h)", 0, 21, 12, 8, [{"expr": f"count by (name) ({seen})", "legendFormat": "{{name}}"}], "none",
       "How many different internet addresses each device connected to in the past day. A sudden jump is worth a look.", minv=0, decimals=0),
    ts("Recording space used", 12, 21, 12, 8, [{"expr": f"max by (network) ({SEC}out_entries)", "legendFormat": "{{network}}"}], "none",
       "The router keeps up to 4096 connections per network and direction. At the dashed line it is full and new ones are not recorded.", lines=[4096], minv=0, decimals=0),
    sec_table("Where the servers connect to", 0, 29, 24, 16, [out_up, out_down],
              "Which device talked to which internet address, and how much, in the time range shown (top 200 by data sent). Addresses only: "
              "Pi-hole's query log has the site names. Phones, laptops on Wi-Fi and guests are not recorded.",
              ["name", "network", "dest", "port", "proto", "Value #A", "Value #B"],
              {"name": "Device", "network": "Network", "dest": "Internet address", "port": "Port", "proto": "Type", "Value #A": "Sent", "Value #B": "Received"},
              [port_names, by_name("Sent", {"id": "unit", "value": "bytes"}), by_name("Received", {"id": "unit", "value": "bytes"})], "Sent", "Nothing recorded yet"),
])
for p_ in security["panels"]:  # one colour per line, whatever devices show up
    if p_["title"] in ("Addresses used per device (24 h)", "Recording space used"):
        p_["fieldConfig"]["defaults"]["color"] = {"mode": "palette-classic"}

# ------------------------------------------------------------ Intrusion detection
# Suricata's findings (homenet-ids on the suricata VM). Gauges, so the graph is
# "findings in the last hour" at each moment and the table the busiest 24 h.
pid[0] = 0
IDS = "homenet_ids_"
SEV = [("serious", CRIT), ("medium", WARN), ("low", GRAY)]
none_text = [{"type": "value", "options": {"0": {"text": "✓ None"}}}, {"type": "special", "options": {"match": "null", "result": {"text": "? No reading"}}}]
found_24h = lambda s: f'sum({IDS}findings_24h{{severity="{s}"}}) or 0 * sum({IDS}findings_1h)'
ids_dash = dashboard("homenet-ids", "Intrusion detection", "What Suricata found in a copy of the traffic passing through the router. It only reports; it blocks nothing.", [
    stat("Serious (24 h)", 0, 0, 5, 4, found_24h("serious"), "Findings that usually mean something bad, such as contact with a known malware server. Look at each one.",
         steps=[(None, GOOD), (1, CRIT)], decimals=0, mappings=none_text),
    stat("Medium (24 h)", 5, 0, 5, 4, found_24h("medium"), "Possibly bad. Many are false alarms until the rules are tuned.", decimals=0, mappings=none_text),
    stat("Low (24 h)", 10, 0, 5, 4, found_24h("low"), "Unusual, rarely a problem.", decimals=0, mappings=none_text),
    stat("Traffic missed (1 h)", 15, 0, 4, 4, f"100 * increase({IDS}missed_packets_total[1h]) / increase({IDS}packets_total[1h])",
         "Part of the copied traffic Suricata had no time for. It can't find anything in what it missed.", unit="percent",
         steps=[(None, GOOD), (1, WARN), (5, CRIT)], decimals=1),
    stat("Rules updated", 19, 0, 5, 4, f"time() - {IDS}rules_updated_timestamp_seconds", "Time since the last new rules (every night).", unit="dtdurations",
         steps=[(None, GOOD), (2 * 86400, WARN), (3 * 86400, CRIT)]),
    ts("Findings per hour", 0, 4, 24, 7, [{"expr": f'sum by (severity) ({IDS}findings_1h{{severity!="expected"}})', "legendFormat": "{{severity}}"}], "none",
       "Findings in the hour before each point, without the expected ones.", colors=SEV, minv=0, decimals=0),
    sec_table("What was found", 0, 11, 24, 16, [f"max by (severity, rule, what, device, network, other) (max_over_time({IDS}findings_24h[$__range]))"],
              "Each kind of finding per device, in the time range shown (the count is its busiest 24 hours). Expected: known traffic that sets off a rule by mistake (suricata_expected).",
              ["severity", "device", "network", "other", "what", "rule", "Value"],
              {"severity": "How bad", "device": "Device", "network": "Network", "other": "With", "what": "What", "rule": "Rule", "Value": "Times"},
              [by_name("What", {"id": "custom.width", "value": 620})], "Times", "Nothing found"),
    ts("Traffic watched", 0, 27, 24, 7, [{"expr": f"rate({IDS}copied_packets_total[5m])", "legendFormat": "Packets per second"}], "pps",
       "Packets the E5 copies to Suricata. At 0 it is blind (there is an alert for that).", minv=0, decimals=0),
])

# ------------------------------------------------------------ Local AI
# The Windows PC while it runs AI models: the graphics card (nvidia_gpu_exporter)
# next to the PC's CPU and memory, and which model was loaded at the time. The
# model stats are written by the home-ai project as a text file that
# windows_exporter reads. What it has to write, one line per model it knows:
#   localai_model_loaded{model="..."}                    1 loaded, 0 not
#   localai_tokens_generated_total{model="..."}          counters: tokens and
#   localai_generate_seconds_total{model="..."}          seconds spent on them,
#   localai_prompt_tokens_total{model="..."}             for the answer and for
#   localai_prompt_seconds_total{model="..."}            reading the question
pid[0] = 0
PC = 'host="windows-pc"'
G = "nvidia_smi_"
hot = [(None, GOOD), (80, WARN), (88, CRIT)]

# One model is loaded at a time, so a reading of the PC belongs to that model.
# LOADED: 1 per loaded model. WORKING: the same, only while the card was busy
# in the last minute (it stays loaded for 10 min after the last question).
LOADED = f"(max by (host, model) (localai_model_loaded{{{PC}}}) == 1)"
BUSY = f"max by (host) (max_over_time({G}utilization_gpu_ratio{{{PC}}}[1m]))"
WORKING = f"({LOADED} and on (host) ({BUSY} > 0.1))"
CARD_LOAD = f"100 * {G}utilization_gpu_ratio{{{PC}}}"
CARD_MEM = f"{G}memory_used_bytes{{{PC}}}"
CARD_POWER = f"{G}power_draw_watts{{{PC}}}"
CARD_TEMP = f"{G}temperature_gpu{{{PC}}}"
PC_MEM = f"windows_memory_physical_total_bytes{{{PC}}} - windows_memory_available_bytes{{{PC}}}"
CPU = (f'100 * (1 - sum by (host) (rate(windows_cpu_time_seconds_total{{{PC}, mode="idle"}}[1m]))'
       f' / sum by (host) (rate(windows_cpu_time_seconds_total{{{PC}, mode=~"idle|user|privileged"}}[1m])))')

def of_model(expr, during=LOADED):
    return f"(max by (host) ({expr}) * on (host) group_right () {during})"

# Colours go by the model's name (Grafana picks them): the same model has the
# same colour in every panel, and a new model needs no change here.
BY_NAME = {"mode": "palette-classic-by-name"}
NONE = "No model, or loading one"

def model_ts(title, x, y, expr, unit, desc, limit=None, idle=True, **kw):
    """A reading over time, coloured by the model that was loaded."""
    # averaged over each step, so a long time range doesn't skip short runs
    t = [{"expr": f"avg_over_time({of_model(expr)}[$__interval:15s])" if idle else expr, "legendFormat": "{{model}}"}]
    if idle:
        t.append({"expr": f"avg_over_time((max by (host) ({expr}) unless on (host) {LOADED})[$__interval:15s])", "legendFormat": NONE})
    if limit:
        t.append({"expr": f"max({limit[1]})", "legendFormat": limit[0]})
    p = ts(title, x, y, 12, 8, t, unit, desc, minv=0, **kw)
    d = p["fieldConfig"]["defaults"]
    d.update({"color": BY_NAME, "noValue": "No model worked in this time range"})
    d["custom"].update({"fillOpacity": 25, "spanNulls": 60000})   # another model, or off = a gap
    p["fieldConfig"]["overrides"] = [by_name(NONE, {"id": "color", "value": {"mode": "fixed", "fixedColor": GRAY}}, {"id": "custom.fillOpacity", "value": 0}, {"id": "custom.lineWidth", "value": 1})]
    if limit:
        p["fieldConfig"]["overrides"].append(by_name(limit[0], {"id": "color", "value": {"mode": "fixed", "fixedColor": GRAY}}, {"id": "custom.fillOpacity", "value": 0},
                                                     {"id": "custom.lineWidth", "value": 1}, {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 6]}}))
    return p

def speed(what, secs, window):
    return f"sum by (model) (increase(localai_{what}_total{{{PC}}}[{window}])) / (sum by (model) (increase(localai_{secs}_total{{{PC}}}[{window}])) > 0)"

def model_bars(title, x, y, expr, unit, desc, decimals=0):
    """One bar per model for the whole time range, longest first."""
    return panel("bargauge", title, x, y, 6, 7, [{"expr": f"sort_desc(max by (model) ({expr}))", "format": "table", "instant": True}], desc,
        {"unit": unit, "decimals": decimals, "min": 0, "color": BY_NAME, "noValue": "No model worked in this time range"}, (),
        {"orientation": "horizontal", "displayMode": "basic", "valueMode": "text", "showUnfilled": False, "namePlacement": "top", "sizing": "auto",
         "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}, "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"}},
        # a field named after each model: only then the colour is the model's
        transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True}}},
                         {"id": "rowsToFields", "options": {"mappings": [{"fieldName": "model", "handlerKey": "field.name"}, {"fieldName": "Value", "handlerKey": "field.value"}]}}])

def while_working(expr):
    return f"avg_over_time({of_model(expr, WORKING)}[$__range:15s])"

def row(title, y, panels=None):
    pid[0] += 1
    return {"id": pid[0], "type": "row", "title": title, "collapsed": panels is not None, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": panels or []}

model_line = panel("state-timeline", "Models", 0, 4, 24, 6,
    [{"expr": f"max_over_time((max by (host, model) (localai_model_loaded{{{PC}}}) * on (host) group_left () (1 + ({BUSY} > bool 0.1)))[$__interval:15s])", "legendFormat": "{{model}}"}],
    "Which model was in memory, and when it was working, on the same time axis as the graphs below. The PC unloads a model after 10 minutes without a question.",
    {"custom": {"fillOpacity": 90, "lineWidth": 0, "spanNulls": False}, "color": {"mode": "fixed", "fixedColor": BLUE},
     "mappings": [{"type": "value", "options": {"0": {"text": "Not loaded", "color": "transparent", "index": 2}, "1": {"text": "Loaded, waiting", "color": "#2f4a6b", "index": 1}, "2": {"text": "Working", "color": BLUE, "index": 0}}}]}, (),
    {"showValue": "never", "mergeValues": True, "rowHeight": 0.8, "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "single"}})

def ai_stat(title, x, expr, desc, unit, steps=None):
    p = stat(title, x, 0, 4, 4, expr, desc, unit=unit, steps=steps, decimals=0)
    p["fieldConfig"]["defaults"]["noValue"] = "Off"
    return p

def ai_ts(title, x, y, w, h, series, unit, desc, colors, **kw):
    p = ts(title, x, y, w, h, [{"expr": e, "legendFormat": n} for n, e in series], unit, desc, colors=list(zip([n for n, _ in series], colors)), **kw)
    p["fieldConfig"]["defaults"]["custom"]["spanNulls"] = 120000   # off = a gap, not a line
    return p

local_ai = dashboard("homenet-local-ai", "Local AI", "What each AI model uses on the Windows PC: graphics card, memory, power and speed, over time and compared.", [
    ai_stat("Card load", 0, CARD_LOAD, "How busy the graphics card is now.", "percent"),
    ai_stat("Card memory", 4, f"100 * {G}memory_used_bytes{{{PC}}} / {G}memory_total_bytes{{{PC}}}",
            "How full the card's own memory is. Nearly full is normal with a model loaded: what doesn't fit runs from the PC's memory, which is slower.", "percent"),
    ai_stat("Card temperature", 8, CARD_TEMP, "The card slows itself down at 95 °C. Yellow from 80, red from 88.", "celsius", hot),
    ai_stat("Card power", 12, CARD_POWER, "Its limit is the dashed line in the Card power graph.", "watt"),
    ai_stat("CPU", 16, CPU, "All cores together, over the last minute.", "percent"),
    ai_stat("PC memory", 20, f"100 * host:memory_used:ratio{{{PC}}}", "The PC's own memory in use.", "percent"),
    model_line,
    row("Usage over time, coloured by model", 10),
    model_ts("Card load", 0, 11, CARD_LOAD, "percent", "Share of the time the graphics card was working. A half-busy card can mean part of the model runs from the PC's memory.", maxv=100, decimals=0),
    model_ts("Card power", 12, 11, CARD_POWER, "watt", "What the graphics card draws. Dashed: the most it is allowed to.", limit=("Limit", f"{G}enforced_power_limit_watts{{{PC}}}"), decimals=0),
    model_ts("Card memory", 0, 19, CARD_MEM, "bytes", "In use on the graphics card. Dashed: all it has. A model bigger than that also takes PC memory.", limit=("Card total", f"{G}memory_total_bytes{{{PC}}}")),
    model_ts("PC memory", 12, 19, PC_MEM, "bytes", "In use in the PC, Windows and other programs included. Dashed: all it has.", limit=("PC total", f"windows_memory_physical_total_bytes{{{PC}}}")),
    model_ts("Card temperature", 0, 27, CARD_TEMP, "celsius", "The card slows itself down at 95 °C.", decimals=0),
    model_ts("CPU", 12, 27, CPU, "percent", "All cores together, other programs included.", maxv=100, decimals=0),
    model_ts("Answering speed (tokens per second)", 0, 35, speed("tokens_generated", "generate_seconds", "$__rate_interval"), "none", "How fast each model writes its answer.", idle=False, decimals=0),
    model_ts("Reading speed (tokens per second)", 12, 35, speed("prompt_tokens", "prompt_seconds", "$__rate_interval"), "none", "How fast each model reads the question first; usually much faster than answering.", idle=False, decimals=0),
    row("Compare models (time range shown)", 43),
    model_bars("Time working", 0, 44, f"count_over_time({WORKING}[$__range:15s]) * 15", "s", "How long the card was busy with each model. Loaded but waiting doesn't count.", decimals=1),
    model_bars("Card load", 6, 44, while_working(CARD_LOAD), "percent", "Average while the model was working."),
    model_bars("Card power", 12, 44, while_working(CARD_POWER), "watt", "Average while the model was working."),
    model_bars("Card energy", 18, 44, f"sum_over_time({of_model(CARD_POWER)}[$__range:15s]) * 15 / 3600", "watth", "What the graphics card used in total with each model loaded, waiting included. The rest of the PC isn't measured."),
    model_bars("Answering speed (tokens per second)", 0, 51, speed("tokens_generated", "generate_seconds", "$__range"), "none", "Average over all answers."),
    model_bars("Reading speed (tokens per second)", 6, 51, speed("prompt_tokens", "prompt_seconds", "$__range"), "none", "Average over all questions."),
    model_bars("Card memory", 12, 51, while_working(CARD_MEM), "bytes", "Average while the model was working.", decimals=1),
    model_bars("PC memory", 18, 51, while_working(PC_MEM), "bytes", "Average while the model was working, Windows and other programs included.", decimals=1),
    row("Clock speed, fan and drives", 58, [
        ai_ts("Card clock speed", 0, 59, 8, 7, [("Core", f"{G}clocks_current_graphics_clock_hz{{{PC}}}"), ("Memory", f"{G}clocks_current_memory_clock_hz{{{PC}}}")], "hertz",
              "It drops when the card is idle. A drop under load means it is held back by heat or its power limit.", SERIES, minv=0),
        ai_ts("Card fan", 8, 59, 8, 7, [("Fan", f"100 * {G}fan_speed_ratio{{{PC}}}")], "percent", "Share of full speed.", SERIES, minv=0, maxv=100, decimals=0),
        ai_ts("Drives (space used)", 16, 59, 8, 7, [(d, f'100 * host:filesystem_used:ratio{{{PC}, mountpoint="{d}"}}') for d in ("C:", "D:", "E:")], "percent",
              "The models are on E:. Dashed: 90%.", SERIES, minv=0, maxv=100, lines=[90], decimals=0),
    ]),
])
for p_ in local_ai["panels"] + local_ai["panels"][-1]["panels"]:
    if p_["type"] != "row":
        p_["interval"] = "15s"   # the PC is read every 15 s (the others every minute)
        for t_ in p_["targets"]:
            t_["interval"] = "15s"   # $__rate_interval goes by the query's own setting
local_ai["time"] = {"from": "now-3h", "to": "now"}
local_ai["refresh"] = "30s"

OUT.mkdir(parents=True, exist_ok=True)
for name, d in (("home.json", home), ("internet-line.json", line), ("cable-modem.json", modem), ("hosts.json", hosts), ("updates.json", updates), ("access-points.json", aps_dash), ("local-ai.json", local_ai), ("internet-security.json", security), ("intrusion-detection.json", ids_dash)):
    (OUT / name).write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n")
    print(name, len(d["panels"]), "panels")
