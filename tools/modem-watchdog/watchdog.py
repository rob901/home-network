#!/usr/bin/env python3
"""Cable modem watchdog (Netgear CM1200): notices when the line is really
broken for the people using it, and reboots the modem - or, in observe mode,
only says it would have.

Every POLL seconds it reads the modem's status page and pings the modem and a
few internet targets; it also watches the internet speed test results
(speedtest-exporter on server-services). Everything it sees is kept here, longer
than the modem's own ~50-entry log: STATE_DIR/readings/YYYY-MM-DD.jsonl, the
modem's events in events.jsonl and its own notes + decisions in journal.jsonl,
plus a full snapshot per incident in incidents/.

A problem counts only when users would feel it:
  modem   modem page unreachable, not Operational, or fewer than MIN_DS
          downstream / MIN_US upstream channels locked      - for SUSTAIN_MIN
  loss    every internet target (ISP hop + public DNS) averages >= LOSS_PCT
          ping loss over the last SUSTAIN_MIN (an average over all samples,
          so one lucky 10-ping sample doesn't reset it). Loss to the modem
          alone doesn't count: it answers pings poorly when busy.
  slow    SLOW_RUNS speed tests in a row below SLOW_MBPS (after one slow
          result it asks for a confirmation test right away)
Losing an OFDM channel alone (e.g. 957 MHz) is only written to the journal.

Line-loss evidence (for the ISP, separate from the reboot rules above): when
every internet target averages >= EVIDENCE_LOSS_PCT loss over the last
EVIDENCE_WINDOW_MIN (an average, so short clean gaps don't reset it), it opens
an evidence bundle in STATE_DIR/evidence/<start>/: the readings + pings during
the event, the modem's event log, an mtr to each internet target at the start
and every EVIDENCE_MTR_MIN, and a speed test at the start; at the end a
summary.json + summary.md. Readings go on while a reboot is being handled, with
an mtr just before it and one after; the ones taken while the modem restarts are
marked and left out of the loss averages. One notification when it starts (priority 4, no
action needed) and one when it ends (FYI). `watchdog.py --backfill START END`
builds a bundle afterwards from the readings files (no mtr then).

When a problem lasts: snapshot (reading + modem log), a fresh speed test (not
for loss: it can't finish then, and waiting for it only makes the outage longer), then
  MODE=observe  a "would reboot now" notification, with a Reboot now button
  MODE=act      "rebooting in GRACE_SEC" with Cancel / Reboot now buttons
After a reboot it waits for the line and sends a before/after summary. At most
one reboot (and one "would reboot") per COOLDOWN_H hours.

Notifications go out to ntfy (NTFY_URL, topic ALERT_TOPIC). The buttons post
"cancel <code>" / "reboot-now <code>" to CONTROL_TOPIC, which this polls - so
nothing ever connects in to the admin network. The code is new for each
alert and only sent with it; anything else on the control topic is ignored.

Config (environment, defaults in brackets):
  MODEM_URL / MODEM_USER / MODEM_PASSWORD_FILE   (as the modem exporter)
  NTFY_URL, NTFY_USER, NTFY_PASSWORD_FILE, ALERT_TOPIC, CONTROL_TOPIC
  BUTTONS_AUTH_FILE   "user:password" the phone's buttons send with commands
  SPEEDTEST_URL       speedtest-exporter, e.g. http://server-services:9106
  PING_TARGETS        "modem=192.168.100.1 cloudflare=1.1.1.1 ..." (modem first)
  MODE [observe] POLL [120] MIN_DS [32] MIN_US [4] SUSTAIN_MIN [10]
  LOSS_PCT [20] SLOW_MBPS [400] SLOW_RUNS [2] COOLDOWN_H [6] GRACE_SEC [180]
  KEEP_DAYS [30] STATE_DIR [$STATE_DIRECTORY]
  EVIDENCE_LOSS_PCT [10] EVIDENCE_WINDOW_MIN [10] EVIDENCE_MTR_MIN [5]
  EVIDENCE_KEEP_DAYS [120] EVIDENCE_HOP [first internet target] - the ISP's
  first hop (by target name), named in the summaries

Stdlib only; uses the modem exporter's page parsing (exporter.py alongside).
"""
import base64
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exporter as modem  # noqa: E402  (opener, fetch, parse_status, parse_events)

env = os.environ.get
MODE = env("MODE", "observe")
POLL = int(env("POLL", "120"))
MIN_DS, MIN_US = int(env("MIN_DS", "32")), int(env("MIN_US", "4"))
SUSTAIN = int(env("SUSTAIN_MIN", "10")) * 60
LOSS_PCT = float(env("LOSS_PCT", "20"))
SLOW_MBPS, SLOW_RUNS = float(env("SLOW_MBPS", "400")), int(env("SLOW_RUNS", "2"))
COOLDOWN = float(env("COOLDOWN_H", "6")) * 3600
GRACE = int(env("GRACE_SEC", "180"))
KEEP_DAYS = int(env("KEEP_DAYS", "30"))
STATE = Path(env("STATE_DIR") or env("STATE_DIRECTORY") or "/var/lib/modem-watchdog")
NTFY = env("NTFY_URL", "http://ntfy.home.arpa").rstrip("/")
ALERTS, CONTROL = env("ALERT_TOPIC", "homenet-alerts"), env("CONTROL_TOPIC", "homenet-control")
INFO = env("INFO_TOPIC", "") or ALERTS   # FYI messages (priority 2 or lower, no buttons)
SPEEDTEST = env("SPEEDTEST_URL", "").rstrip("/")
TARGETS = [t.split("=", 1) for t in env("PING_TARGETS", "modem=192.168.100.1 cloudflare=1.1.1.1").split()]
EV_PCT = float(env("EVIDENCE_LOSS_PCT", "10"))
EV_WINDOW = int(env("EVIDENCE_WINDOW_MIN", "10")) * 60
EV_MTR = int(env("EVIDENCE_MTR_MIN", "5")) * 60
EV_KEEP_DAYS = int(env("EVIDENCE_KEEP_DAYS", "120"))
EVIDENCE = STATE / "evidence"

# The modem's RouterStatus form: buttonSelect 2 = reboot. 3 is FACTORY RESET -
# never sent; the value is fixed here and not configurable on purpose.
REBOOT_BUTTON = "2"

st = {}            # persisted: last_reboot, last_alert, slow_streak, last_speed_ts, ...
since = {}         # problem name -> when it started (this run)
prev = None        # previous reading (for change notes)
last_kept = 0.0    # when the last reading was written down
ctl_since = None   # ntfy control topic position
codes = {}         # alert code -> (expires, allowed commands)


def now():
    return datetime.now().isoformat(timespec="seconds")


def secret(var):
    p = env(var, "")
    return Path(p).read_text().strip() if p else ""


# ---------- files ----------
def load_state():
    global st
    try:
        st = json.loads((STATE / "state.json").read_text())
    except (OSError, ValueError):
        st = {}


def save_state():
    tmp = STATE / "state.tmp"
    tmp.write_text(json.dumps(st))
    tmp.replace(STATE / "state.json")


def append(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(obj) + "\n")


def journal(kind, text, **extra):
    print(f"{kind}: {text}", flush=True)
    append(STATE / "journal.jsonl", {"time": now(), "kind": kind, "text": text, **extra})


def prune():
    """Daily reading files and incident snapshots older than KEEP_DAYS go; the
    journal and event log are trimmed by line date."""
    cutoff = datetime.now() - timedelta(days=KEEP_DAYS)
    for d in ("readings", "incidents"):
        for f in (STATE / d).glob("*.json*"):
            if datetime.fromtimestamp(f.stat().st_mtime) < cutoff:
                f.unlink()
    ev_cutoff = (datetime.now() - timedelta(days=EV_KEEP_DAYS)).timestamp()
    for d in EVIDENCE.glob("*"):
        if d.is_dir() and d.stat().st_mtime < ev_cutoff:
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
    for name, key in (("journal.jsonl", "time"), ("events.jsonl", "recorded")):
        p = STATE / name
        if not p.exists():
            continue
        keep = []
        for line in p.read_text().splitlines():
            try:
                if datetime.fromisoformat(json.loads(line)[key]) >= cutoff:
                    keep.append(line)
            except (ValueError, KeyError):
                pass
        p.with_suffix(".tmp").write_text("".join(l + "\n" for l in keep))
        p.with_suffix(".tmp").replace(p)


# ---------- measurements ----------
def ping_all():
    procs = {name: subprocess.Popen(["ping", "-n", "-q", "-c", "10", "-i", "0.5", "-W", "1", ip],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
             for name, ip in TARGETS}
    out = {}
    for name, p in procs.items():
        try:
            text = p.communicate(timeout=30)[0]
        except subprocess.TimeoutExpired:
            p.kill()
            text = ""
        loss = re.search(r"([\d.]+)% packet loss", text)
        rtt = re.search(r"= [\d.]+/([\d.]+)/", text)
        out[name] = {"loss": float(loss.group(1)) if loss else 100.0,
                     "avg_ms": float(rtt.group(1)) if rtt else None}
    return out


def read_modem():
    r = {"time": now(), "ok": False}
    try:
        op = modem.opener()
        r.update(modem.parse_status(modem.fetch(op, "/DocsisStatus.htm")), ok=True)
        try:
            r["events"] = modem.parse_events(modem.fetch(op, "/eventLog.htm"))
        except Exception as e:  # noqa: BLE001 - the event log is best effort
            r["events_error"] = str(e)[:200]
    except Exception as e:  # noqa: BLE001
        r["error"] = str(e)[:200]
    return r


def record_events(events):
    """Modem log entries not seen before -> events.jsonl (oldest first)."""
    p = STATE / "events.jsonl"
    seen = set()
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                e = json.loads(line)
                seen.add((e["time"], e["text"]))
            except (ValueError, KeyError):
                pass
    for e in reversed(events):
        if (e["time"], e["text"]) not in seen:
            append(p, {**e, "recorded": now()})


def speed_last():
    """Latest result from the speedtest exporter: (timestamp, down, up) or None."""
    if not SPEEDTEST:
        return None
    try:
        with urllib.request.urlopen(SPEEDTEST + "/metrics", timeout=10) as r:
            text = r.read().decode()
    except OSError:
        return None
    vals = dict(re.findall(r"^(speedtest_\w+) ([\d.e+-]+)$", text, re.M))
    if "speedtest_last_timestamp_seconds" not in vals:
        return None
    return (float(vals["speedtest_last_timestamp_seconds"]),
            float(vals.get("speedtest_download_mbps", 0)), float(vals.get("speedtest_upload_mbps", 0)))


def speed_run():
    if SPEEDTEST:
        try:
            urllib.request.urlopen(urllib.request.Request(SPEEDTEST + "/run", method="POST"), timeout=10).read()
            st["speed_requested"] = time.time()
            return True
        except OSError as e:
            print("speed test request failed:", e, flush=True)
    return False


def speed_fresh(wait=300, while_waiting=None):
    """Ask for a test and wait for its result: (down, up) or None.
    while_waiting() is called between looks (the main loop keeps its readings going)."""
    before = speed_last()
    if not speed_run():
        return None
    end = time.time() + wait
    while time.time() < end:
        time.sleep(15)
        if while_waiting:
            while_waiting()
        s = speed_last()
        if s and (not before or s[0] > before[0]):
            return s[1], s[2]
    return None


def summary(r):
    if not r.get("ok"):
        return "modem page unreachable"
    ofdm = ", ".join(f"{c['freq']} MHz" for c in r["ofdm"]) or "none"
    return (f"{'Operational' if r['operational'] else 'NOT operational'}, "
            f"{len(r['ds'])} down / {len(r['us'])} up channels, OFDM: {ofdm}")


def compact(r):
    """What goes in the daily readings file (no event log - that has its own)."""
    return {k: v for k, v in r.items() if k != "events"}


# ---------- ntfy ----------
def basic(user_pw):
    return "Basic " + base64.b64encode(user_pw.encode()).decode()


def notify(title, message, priority=3, tags=(), buttons=(), until=None):
    """buttons: (label, command) pairs -> ntfy http actions posting
    '<command> <code>' to the control topic as the buttons account. The
    buttons work until `until` (default 1 h); the Homenet app reads it from the
    "until-<time>" tag and drops the alert from "Needs you" after it."""
    topic = INFO if priority <= 2 and not buttons else ALERTS
    body = {"topic": topic, "title": title, "message": message, "priority": priority, "tags": list(tags)}
    if buttons:
        code = secrets.token_hex(6)
        until = until or time.time() + 3600
        codes[code] = (until, {c for _, c in buttons})
        body["tags"].append(f"until-{int(until)}")
        auth = basic(secret("BUTTONS_AUTH_FILE"))
        body["actions"] = [{"action": "http", "label": label, "url": f"{NTFY}/{CONTROL}", "method": "POST",
                            "headers": {"Authorization": auth}, "body": f"{cmd} {code}", "clear": True}
                           for label, cmd in buttons]
    req = urllib.request.Request(NTFY, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": basic(f"{env('NTFY_USER', 'watchdog')}:{secret('NTFY_PASSWORD_FILE')}"),
                                          "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except OSError as e:
        print("ntfy publish failed:", e, flush=True)


def commands():
    """New valid commands from the control topic: list of command names."""
    global ctl_since
    auth = basic(f"{env('NTFY_USER', 'watchdog')}:{secret('NTFY_PASSWORD_FILE')}")
    url = f"{NTFY}/{CONTROL}/json?poll=1&since={urllib.parse.quote(ctl_since or str(int(time.time())))}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": auth}), timeout=15) as r:
            lines = r.read().decode().splitlines()
    except OSError as e:
        print("ntfy poll failed:", e, flush=True)
        return []
    out = []
    for line in lines:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("event") != "message":
            continue
        ctl_since = m["id"]
        if m["id"] in st.setdefault("used_ids", []):
            continue
        st["used_ids"] = (st["used_ids"] + [m["id"]])[-50:]
        parts = (m.get("message") or "").split()
        if len(parts) == 2 and parts[1] in codes and codes[parts[1]][0] >= m.get("time", time.time()) and parts[0] in codes[parts[1]][1]:
            journal("command", f"{parts[0]} from the phone")
            out.append(parts[0])
        else:
            journal("ignored", "control message without a valid code")
    if ctl_since is None:
        ctl_since = str(int(time.time()))
    for c in [c for c, (exp, _) in codes.items() if exp < time.time()]:
        del codes[c]
    return out


# ---------- rules ----------
def loss_problem(samples):
    """Text if every internet target averages >= LOSS_PCT loss over samples, else None."""
    names = internet()
    if not names or not samples:
        return None
    avgs = {n: window_avg(samples, n) for n in names}
    if all(a >= LOSS_PCT for a in avgs.values()):
        return "ping loss to every internet target: " + ", ".join(f"{n} {a:.0f}%" for n, a in avgs.items())
    return None


def loss_window():
    """This run's readings from the last SUSTAIN_MIN, or [] until they cover it."""
    if not recent:
        return []
    t = datetime.fromisoformat(recent[-1]["time"])
    win = [x for x in recent if (t - datetime.fromisoformat(x["time"])).total_seconds() <= SUSTAIN + 30]
    span = (t - datetime.fromisoformat(win[0]["time"])).total_seconds()
    return win if span >= SUSTAIN - POLL / 2 else []


def problems(r, pings, win=None):
    """win: readings to average loss over (the watchdog's rule); None judges
    this one sample (the after-reboot check)."""
    p = {}
    if not r["ok"]:
        p["modem"] = "modem status page unreachable"
    elif not r["operational"]:
        p["modem"] = "modem not Operational"
    elif len(r["ds"]) < MIN_DS or len(r["us"]) < MIN_US:
        p["modem"] = f"only {len(r['ds'])}/{MIN_DS} down, {len(r['us'])}/{MIN_US} up channels locked"
    loss = loss_problem(win if win is not None else [{"ping": pings}])
    if loss:
        p["loss"] = loss
    if st.get("slow_streak", 0) >= SLOW_RUNS:
        p["slow"] = f"{st['slow_streak']} speed tests in a row below {SLOW_MBPS:.0f} Mbit/s (last {st.get('last_down')})"
    return p


def check_speed():
    s = speed_last()
    if not s or s[0] <= st.get("last_speed_ts", 0):
        return
    st["last_speed_ts"], st["last_down"] = s[0], s[1]
    if s[1] < SLOW_MBPS:
        st["slow_streak"] = st.get("slow_streak", 0) + 1
        journal("slow", f"speed test {s[1]:.0f} down / {s[2]:.0f} up Mbit/s (#{st['slow_streak']} in a row)")
        if st["slow_streak"] < SLOW_RUNS and time.time() - st.get("speed_requested", 0) > 1800:
            speed_run()  # confirm now instead of waiting hours for the next scheduled test
    else:
        st["slow_streak"] = 0


def notes(r):
    """Changes worth keeping (journal only, no notification)."""
    if not (prev and prev.get("ok") and r.get("ok")):
        if prev and prev.get("ok") != r.get("ok"):
            journal("note", "modem page " + ("reachable again" if r.get("ok") else "unreachable"))
        return
    if (r.get("uptime") or 0) < (prev.get("uptime") or 0):
        journal("note", "modem restarted (uptime went down)")
    a, b = {c["freq"] for c in prev["ofdm"]}, {c["freq"] for c in r["ofdm"]}
    for f in sorted(a - b):
        journal("note", f"OFDM channel {f} MHz lost")
    for f in sorted(b - a):
        journal("note", f"OFDM channel {f} MHz locked")
    if (len(prev["ds"]), len(prev["us"])) != (len(r["ds"]), len(r["us"])):
        journal("note", f"channels locked: {len(prev['ds'])}/{len(prev['us'])} -> {len(r['ds'])}/{len(r['us'])} (down/up)")


# ---------- line-loss evidence (for the ISP) ----------
recent = []        # this run's last readings: {**compact reading, "ping": ...}
captures = []      # running capture threads (mtr, speed test)


def internet():
    return [n for n, _ in TARGETS[1:]]


def hop_name():
    return env("EVIDENCE_HOP", "") or (internet() or [""])[0]


def window_avg(samples, name):
    vals = [x["ping"][name]["loss"] for x in samples if name in x.get("ping", {})]
    return sum(vals) / len(vals) if vals else 0.0


def lossy(x):
    return not x.get("restarting") and any(x["ping"].get(n, {}).get("loss", 0) > 0 for n in internet())


def mtr(d, tag):
    """One mtr report per internet target (60 probes a second apart, in parallel)."""
    procs = {n: subprocess.Popen(["mtr", "-n", "-r", "-w", "-b", "-c", "60", "-i", "1", ip],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
             for n, ip in TARGETS[1:]}
    out = []
    for n, p in procs.items():
        try:
            text = p.communicate(timeout=120)[0]
        except subprocess.TimeoutExpired:
            p.kill()
            text = "(mtr timed out)"
        out.append(f"=== {n} ({dict(TARGETS)[n]})  {now()}\n{text}")
    (d / f"mtr-{tag}.txt").write_text("\n".join(out))


def background(fn, *args):
    def run():
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - evidence is best effort
            print("evidence capture failed:", repr(e), flush=True)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    captures.append(t)


def speed_evidence(d):
    t0 = time.time()
    s = speed_fresh()
    if st.get("last_reboot", 0) > t0:   # measured after the reboot, not during the loss
        s = None
    (d / "speedtest.json").write_text(json.dumps(
        {"time": now(), "down_mbps": s[0], "up_mbps": s[1]} if s else {"time": now(), "result": None}))


def evidence_cycle(rec, r):
    t = datetime.fromisoformat(rec["time"])
    win = [x for x in recent if (t - datetime.fromisoformat(x["time"])).total_seconds() <= EV_WINDOW + 30]
    names = internet()
    ev = st.get("evidence")
    if not names or (not ev and (len(win) < 3 or rec.get("restarting"))):   # a restart alone opens no bundle
        return
    avgs = {n: window_avg(win, n) for n in names}
    if not ev:
        if all(a >= EV_PCT for a in avgs.values()):
            first = next((x for x in win if lossy(x)), win[0])
            start = datetime.fromisoformat(first["time"])
            ev = st["evidence"] = {"dir": start.strftime("%Y-%m-%d_%H%M"), "start": first["time"],
                                   "last_loss": rec["time"], "last_mtr": time.time()}
            d = EVIDENCE / ev["dir"]
            d.mkdir(parents=True, exist_ok=True)
            with open(d / "readings.jsonl", "w") as f:
                f.writelines(json.dumps(x) + "\n" for x in win if x["time"] >= first["time"])
            (d / "modem-eventlog-start.json").write_text(json.dumps(r.get("events", []), indent=1))
            save_state()
            background(mtr, d, "start")
            background(speed_evidence, d)
            text = ", ".join(f"{n} {a:.0f}%" for n, a in avgs.items())
            m = window_avg(win, TARGETS[0][0])
            journal("evidence", f"line loss started {first['time'][11:16]}: {text}; modem {m:.0f}%",
                    bundle=f"evidence/{ev['dir']}")
            notify("Internet loss - recording evidence",
                   f"Since {first['time'][11:16]}, average loss over {EV_WINDOW // 60} min: {text}. "
                   f"To the modem: {m:.0f}%.\nRecording readings, modem log, traceroutes and a speed test "
                   f"for the ISP. Nothing to do.", priority=4, tags=["satellite"])
        return
    d = EVIDENCE / ev["dir"]
    with open(d / "readings.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")
    if lossy(rec):
        ev["last_loss"] = rec["time"]
    if rec.get("restarting"):
        return
    if len(win) >= 3 and all(a < EV_PCT / 2 for a in avgs.values()):
        (d / "modem-eventlog-end.json").write_text(json.dumps(r.get("events", []), indent=1))
        summ = summarize(d, ev["start"], ev["last_loss"], note="", reboots=ev.get("reboots", ()))
        st.pop("evidence")
        save_state()
        journal("evidence", f"line loss ended after {summ['duration_min']:.0f} min", bundle=f"evidence/{ev['dir']}")
        notify("Internet loss ended",
               f"{summ['headline']}\nEvidence saved ({ev['dir']}); `make line-evidence` copies it to the Mac.",
               priority=2)
    elif time.time() - ev["last_mtr"] >= EV_MTR and not any(c.is_alive() for c in captures):
        ev["last_mtr"] = time.time()
        background(mtr, d, datetime.now().strftime("%H%M"))
    captures[:] = [c for c in captures if c.is_alive()]


def evidence_mtr(tag):
    """An extra traceroute for the open bundle, if there is one."""
    ev = st.get("evidence")
    if ev:
        ev["last_mtr"] = time.time()
        background(mtr, EVIDENCE / ev["dir"], tag)


# CM-STATUS event type codes (DOCSIS 3.1 MULPI spec, CM-STATUS message).
CM_STATUS = {1: "secondary channel MDD timeout", 2: "QAM/FEC lock failure", 3: "sequence out of range",
             4: "secondary channel MDD recovery", 5: "QAM/FEC lock recovery", 6: "T4 timeout",
             7: "T3 retries exceeded", 8: "ranging OK after T3 retries exceeded",
             16: "downstream OFDM profile failure", 17: "primary downstream change",
             18: "DPD mismatch", 20: "NCP profile failure", 21: "PLC failure",
             22: "NCP profile recovery", 23: "PLC recovery", 24: "OFDM profile recovery",
             25: "OFDMA profile failure"}


def event_kind(text):
    m = re.search(r"Event Type Code: (\d+)", text)
    if m:
        c = int(m.group(1))
        return f"CM-STATUS {c}: {CM_STATUS.get(c, 'see DOCSIS 3.1 MULPI')}"
    return re.split(r"[.;]", text)[0].strip()


def modem_time(text):
    try:
        return datetime.strptime(text, "%a %b %d %H:%M:%S %Y")
    except ValueError:
        return None


def summarize(d, start, end, note, reboots=()):
    """summary.json + summary.md for the bundle in d, over start..end (ISO).
    reboots: when the watchdog rebooted the modem during it (ISO)."""
    recs = [json.loads(l) for l in (d / "readings.jsonl").read_text().splitlines() if l.strip()]
    during = [x for x in recs if start <= x["time"] <= end and not x.get("restarting")] or recs
    up = [x for x in recs if x.get("ok") and x["time"] >= start]   # to the end of the bundle: past a restart
    t0, t1 = datetime.fromisoformat(start), datetime.fromisoformat(end)
    names = [n for n, _ in TARGETS]
    loss = {}
    for n in names:
        vals = [x["ping"][n] for x in during if n in x.get("ping", {})]
        if vals:
            rtt = [v["avg_ms"] for v in vals if v.get("avg_ms") is not None]
            loss[n] = {"avg_pct": round(sum(v["loss"] for v in vals) / len(vals), 1),
                       "max_pct": max(v["loss"] for v in vals),
                       "lossy_samples": sum(1 for v in vals if v["loss"] > 0), "samples": len(vals),
                       "avg_rtt_ms": round(sum(rtt) / len(rtt), 1) if rtt else None}
    ok = [x for x in during if x.get("ok")]
    modem_info = {}
    if ok:
        modem_info = {
            "page_reachable": f"{len(ok)}/{len(during)} readings",
            "operational": all(x.get("operational") for x in ok),
            "restarted": bool(reboots) or any((b.get("uptime") or 0) < (a.get("uptime") or 0) for a, b in zip(up, up[1:])),
            "uptime_days_at_start": round((ok[0].get("uptime") or 0) / 86400, 1),
            "ds_channels": sorted({len(x["ds"]) for x in ok}), "us_channels": sorted({len(x["us"]) for x in ok}),
            "us_power_dbmv": [min(u["power"] for x in ok for u in x["us"]), max(u["power"] for x in ok for u in x["us"])]
            if any(x["us"] for x in ok) else None,
            "ds_power_dbmv": [min(c["power"] for x in ok for c in x["ds"]), max(c["power"] for x in ok for c in x["ds"])]
            if any(x["ds"] for x in ok) else None,
            "ds_snr_db_min": min((c["snr"] for x in ok for c in x["ds"]), default=None),
            "ds_codeword_errors_during": {
                "corrected": sum(c["corr"] for c in ok[-1]["ds"]) - sum(c["corr"] for c in ok[0]["ds"]),
                "uncorrectable": sum(c["unc"] for c in ok[-1]["ds"]) - sum(c["unc"] for c in ok[0]["ds"])},
            "ofdm_locked": sorted({c["freq"] for x in ok for c in x.get("ofdm", [])}),
        }
    events = []
    p = STATE / "events.jsonl"
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            et = modem_time(e.get("time", ""))
            if et and t0 - timedelta(minutes=15) <= et <= t1 + timedelta(minutes=15):
                events.append({k: e[k] for k in ("time", "level", "text")})
    speed = None
    if (d / "speedtest.json").exists():
        speed = json.loads((d / "speedtest.json").read_text())
    dur = (t1 - t0).total_seconds() / 60 + POLL / 60
    hop, first = hop_name(), names[0]
    m = loss.get(first, {}).get("avg_pct", 0)
    beyond = m < 2 and all(loss.get(n, {}).get("avg_pct", 0) >= EV_PCT for n in names[1:])
    headline = (f"{t0:%Y-%m-%d %H:%M}-{t1:%H:%M} ({dur:.0f} min): "
                + ", ".join(f"{n} {loss[n]['avg_pct']:.0f}% avg / {loss[n]['max_pct']:.0f}% max"
                            for n in names if n in loss)
                + (". Loss starts beyond the modem (modem itself clean)." if beyond else ".")
                + (f" Modem rebooted by the watchdog at {', '.join(t[11:16] for t in reboots)}." if reboots else ""))
    summ = {"start": start, "end": end, "duration_min": round(dur), "sample_every_s": POLL,
            "pings_per_sample": 10, "isp_first_hop": hop, "reboots": list(reboots),
            "loss_beyond_modem": beyond, "loss": loss,
            "modem": modem_info, "modem_events": events, "speed_test": speed,
            "mtr_files": sorted(f.name for f in d.glob("mtr-*.txt")), "note": note, "headline": headline}
    groups = {}
    for e in events:
        g = groups.setdefault(event_kind(e["text"]), {"count": 0, "level": e["level"], "first": e["time"]})
        g["count"] += 1
        g["last"] = e["time"]
    summ["modem_event_counts"] = groups
    (d / "modem-events.json").write_text(json.dumps(events, indent=1))
    summ.pop("modem_events")
    (d / "summary.json").write_text(json.dumps(summ, indent=1))
    rows = "\n".join(f"| {n}{' (ISP first hop)' if n == hop else ''} | {v['avg_pct']:.0f}% | {v['max_pct']:.0f}% | "
                     f"{v['lossy_samples']}/{v['samples']} | {v['avg_rtt_ms'] if v['avg_rtt_ms'] is not None else '-'} |"
                     for n, v in loss.items())
    md = [f"# Line loss {t0:%Y-%m-%d %H:%M} - {t1:%H:%M} ({dur:.0f} min)", "", headline, ""]
    if note:
        md += [f"_{note}_", ""]
    md += ["## Packet loss", "", f"{POLL // 60}-minute samples, 10 pings each, from inside the home network.", "",
           "| Target | Avg loss | Max loss | Samples with loss | Avg RTT ms |", "|---|---|---|---|---|", rows, ""]
    if modem_info:
        md += ["## Modem during the event", ""] + [f"- {k.replace('_', ' ')}: {v}" for k, v in modem_info.items()] + [""]
    md += ["## Modem event log (event window +/- 15 min)", "",
           f"{len(events)} entries (all of them in modem-events.json), by type:", "",
           "| Count | Event | Level | First | Last |", "|---|---|---|---|---|"]
    md += [f"| {g['count']} | {k} | {g['level']} | {g['first']} | {g['last']} |"
           for k, g in sorted(groups.items(), key=lambda kv: -kv[1]["count"])] or ["| 0 | - | - | - | - |"]
    md += ["", "## Speed test", "",
           (f"{speed.get('down_mbps') or 0:.0f} Mbit/s down / {speed.get('up_mbps') or 0:.0f} Mbit/s up at {speed['time']}"
            if speed and speed.get("down_mbps") is not None else "None run.") ,
           "", "## Traceroutes (mtr)", ""]
    md += [f"- {f}" for f in summ["mtr_files"]] or ["- None (bundle built afterwards from the readings)."]
    (d / "summary.md").write_text("\n".join(md) + "\n")
    return summ


def backfill(start, end):
    t0, t1 = datetime.fromisoformat(start), datetime.fromisoformat(end)
    d = EVIDENCE / t0.strftime("%Y-%m-%d_%H%M")
    d.mkdir(parents=True, exist_ok=True)
    recs, day = [], t0.date()
    while day <= t1.date():
        f = STATE / "readings" / f"{day}.jsonl"
        if f.exists():
            for line in f.read_text().splitlines():
                x = json.loads(line)
                if t0 - timedelta(minutes=10) <= datetime.fromisoformat(x["time"]) <= t1 + timedelta(minutes=10):
                    recs.append(x)
        day += timedelta(days=1)
    (d / "readings.jsonl").write_text("".join(json.dumps(x) + "\n" for x in recs))
    lossy_recs = [x for x in recs if start <= x["time"] <= end and lossy(x)]
    s = summarize(d, lossy_recs[0]["time"] if lossy_recs else start, lossy_recs[-1]["time"] if lossy_recs else end,
                  note="Built afterwards from the watchdog's readings; no traceroute or speed test was taken live.")
    print(s["headline"])
    print(d)


# ---------- actions ----------
def reboot_modem():
    op = modem.opener()
    page = modem.fetch(op, "/RouterStatus.htm")
    m = re.search(r"action='(/goform/RouterStatus\?id=\d+)'", page)
    if not m:
        raise RuntimeError("reboot form not found on RouterStatus.htm")
    # The form's own fields, as the page's Reboot button sends them.
    data = {"buttonSelect": REBOOT_BUTTON, "wantype": "dhcp", "enable_apmode": "0", "curlang": "English"}
    for k in ("wantype", "enable_apmode", "curlang"):
        f = re.search(rf'name="{k}" value="([^"]*)"', page)
        if f:
            data[k] = f.group(1)
    assert data["buttonSelect"] == "2"
    try:
        op.open(urllib.request.Request(modem.URL + m.group(1), data=urllib.parse.urlencode(data).encode()),
                timeout=20).read()
    except (OSError, urllib.error.HTTPError) as e:  # the modem may drop the connection as it goes down
        print("reboot post:", e, flush=True)


def reboot(reason, before):
    st["last_reboot"] = time.time()
    if st.get("evidence"):
        st["evidence"].setdefault("reboots", []).append(now())
        if recent and lossy(recent[-1]):
            st["evidence"]["last_loss"] = now()   # still losing when it was rebooted
    save_state()
    journal("reboot", f"rebooting the modem: {reason}")
    t0 = time.time()
    try:
        reboot_modem()
    except Exception as e:  # noqa: BLE001
        journal("error", f"reboot failed: {e}")
        notify("Modem reboot failed", f"{e}\nReason: {reason}", priority=4, tags=["warning"])
        return
    time.sleep(90)
    after, pings, loss, up_since = None, {}, None, None
    while time.time() - t0 < 20 * 60:
        after, pings = read_modem(), ping_all()
        up = after["ok"] and after["operational"]
        loss = problems(after, pings).get("loss") if up else None
        if up and not loss:
            recent.clear()   # judge the line afresh, not on the loss from before the reboot
            keep(after, pings)
            evidence_mtr("after-reboot")
            break
        # still loss with the modem up = the reboot didn't help: that counts as line loss
        keep(after, pings, restarting=not up)
        up_since = (up_since or time.time()) if up else None
        if up and time.time() - up_since >= 5 * 60:
            break
        time.sleep(20)
    down_min = (time.time() - t0) / 60
    if loss:   # the modem is up, the line is not: say so, and no speed test (it can't finish)
        msg = (f"The modem is up again, but {loss}.\nProbably Comcast's line. The watchdog won't restart the modem "
               f"again for {COOLDOWN / 3600:.0f} hours.\nModem: {summary(after)}")
        journal("still-loss", msg.replace("\n", " | "), after=summary(after))
        notify("Modem restart didn't fix the internet", msg, priority=5, tags=["warning"])
        return
    speed = speed_fresh(while_waiting=sample_if_due)
    msg = (f"Back after {down_min:.0f} min.\nBefore: {summary(before)}\nAfter: {summary(after or {})}\n"
           f"Speed after: {f'{speed[0]:.0f} down / {speed[1]:.0f} up Mbit/s' if speed else 'no result'}")
    journal("back", msg.replace("\n", " | "), after=summary(after or {}), speed=speed)
    notify("Modem back online" if after and after.get("operational") else "Modem still not right after reboot",
           msg, priority=2 if after and after.get("operational") else 5, tags=["white_check_mark"])


def incident(probs, r, pings):
    reason = "; ".join(probs.values())
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    if "slow" in probs:
        speed = (st.get("last_down"), None)
    elif "loss" in probs:
        speed = None   # can't finish with this much loss; waiting 5 min for it only delays the reboot
    else:
        speed = speed_fresh(while_waiting=sample_if_due)
    snap = {"time": now(), "mode": MODE, "problems": probs, "reading": r, "pings": pings, "speed": speed}
    append(STATE / "incidents" / f"{ts}.json", snap)
    journal("incident", reason, mode=MODE, speed=speed, snapshot=f"incidents/{ts}.json")
    sp = f"{speed[0]:.0f} Mbit/s down" if speed and speed[0] else "speed test: no result"
    body = f"{reason}\n{summary(r)}" + ("" if "loss" in probs and "slow" not in probs else f"\n{sp}")
    st["last_alert"] = time.time()
    save_state()
    if MODE != "act":
        notify("Watchdog would reboot the modem now", body + "\n(observe mode: not rebooting)",
               priority=4, tags=["eyes"], buttons=[("Reboot now", "reboot-now")])
        return
    evidence_mtr("before-reboot")
    end = time.time() + GRACE
    notify(f"Rebooting the modem in {GRACE // 60} min", body, priority=5, tags=["warning"],
           buttons=[("Cancel", "cancel"), ("Reboot now", "reboot-now")], until=end)
    while True:
        over = time.time() >= end   # before the look, so a tap in the last seconds still counts
        cmds = commands()
        if "cancel" in cmds:
            journal("cancelled", "reboot cancelled from the phone")
            notify("Modem reboot cancelled", reason, priority=2)
            return
        if "reboot-now" in cmds or over:
            break
        sample_if_due()
        time.sleep(max(1, min(10, end - time.time())))
    reboot(reason, r)


def keep(r, pings, restarting=False):
    """Write a reading down and hand it to the evidence. restarting: taken while
    the modem comes back from a reboot, so not counted as line loss. Never raises:
    a full disk must not stop a reboot halfway or its "back online" message."""
    global last_kept
    last_kept = time.time()
    rec = {**compact(r), "ping": pings}
    if restarting:
        rec["restarting"] = True
    try:
        if r.get("events"):
            record_events(r["events"])
        append(STATE / "readings" / f"{datetime.now():%Y-%m-%d}.jsonl", rec)
    except OSError as e:
        print("reading not saved:", e, flush=True)
    recent.append(rec)
    del recent[:-max(3, max(EV_WINDOW, SUSTAIN) // POLL + 2)]
    try:
        evidence_cycle(rec, r)
    except Exception as e:  # noqa: BLE001 - never let evidence stop the watchdog
        print("evidence failed:", repr(e), flush=True)


def sample_if_due():
    """A reading every POLL seconds while the main loop waits inside an incident or reboot."""
    if time.time() - last_kept < POLL:
        return
    try:
        r, pings = read_modem(), ping_all()
    except OSError as e:
        print("reading failed:", e, flush=True)
        return
    keep(r, pings)


def cycle():
    global prev
    r, pings = read_modem(), ping_all()
    keep(r, pings)
    notes(r)
    check_speed()
    probs = problems(r, pings, loss_window())
    t = time.time()
    for name in list(since):
        if name not in probs:
            journal("cleared", f"{name} problem cleared after {(t - since.pop(name)) / 60:.0f} min")
    for name, text in probs.items():
        if name not in since:
            since[name] = t
            journal("problem", text)
    # slow and loss are already sustained (2 slow tests; a SUSTAIN_MIN average)
    lasting = {n: probs[n] for n in probs if n in ("slow", "loss") or t - since[n] >= SUSTAIN}
    quiet = t - max(st.get("last_reboot", 0), st.get("last_alert", 0)) < COOLDOWN
    if lasting and not quiet:
        incident(lasting, r, pings)
        if "slow" in lasting:
            st["slow_streak"] = 0
    if "reboot-now" in commands():
        if t - st.get("last_reboot", 0) < 600:
            journal("ignored", "reboot-now: the modem was rebooted less than 10 min ago")
        else:
            reboot("Reboot now pressed on the phone", r)
    prev = r
    save_state()


def main():
    STATE.mkdir(parents=True, exist_ok=True)
    load_state()
    if sys.argv[1:2] == ["--backfill"] and len(sys.argv) == 4:
        backfill(sys.argv[2], sys.argv[3])
        return
    journal("start", f"watchdog started, mode={MODE}")
    # Only when the mode changed (e.g. observe -> act), not on every restart.
    if st.get("mode") != MODE:
        notify(f"Modem watchdog: {MODE} mode", f"Was: {st.get('mode') or 'new'}. Checks every {POLL // 60} min."
               + (" It reboots the modem itself (with a Cancel button first)." if MODE == "act" else
                  " It only says when it would reboot the modem."), priority=3)
        st["mode"] = MODE
        save_state()
    last_prune = 0
    while True:
        t0 = time.time()
        try:
            cycle()
        except Exception as e:  # noqa: BLE001 - keep watching
            print("cycle failed:", repr(e), flush=True)
        if t0 - last_prune > 86400:
            prune()
            last_prune = t0
        time.sleep(max(10, POLL - (time.time() - t0)))


if __name__ == "__main__":
    main()
