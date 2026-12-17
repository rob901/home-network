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
  loss    >= LOSS_PCT ping loss to the modem, or to every internet target
          (ISP hop + public DNS)                            - for SUSTAIN_MIN
  slow    SLOW_RUNS speed tests in a row below SLOW_MBPS (after one slow
          result it asks for a confirmation test right away)
Losing an OFDM channel alone (e.g. 957 MHz) is only written to the journal.

When a problem lasts: snapshot (reading + modem log), a fresh speed test, then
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

Stdlib only; uses the modem exporter's page parsing (exporter.py alongside).
"""
import base64
import json
import os
import re
import secrets
import subprocess
import sys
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

# The modem's RouterStatus form: buttonSelect 2 = reboot. 3 is FACTORY RESET -
# never sent; the value is fixed here and not configurable on purpose.
REBOOT_BUTTON = "2"

st = {}            # persisted: last_reboot, last_alert, slow_streak, last_speed_ts, ...
since = {}         # problem name -> when it started (this run)
prev = None        # previous reading (for change notes)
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


def speed_fresh(wait=300):
    """Ask for a test and wait for its result: (down, up) or None."""
    before = speed_last()
    if not speed_run():
        return None
    end = time.time() + wait
    while time.time() < end:
        time.sleep(15)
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


def notify(title, message, priority=3, tags=(), buttons=()):
    """buttons: (label, command) pairs -> ntfy http actions posting
    '<command> <code>' to the control topic as the buttons account."""
    topic = INFO if priority <= 2 and not buttons else ALERTS
    body = {"topic": topic, "title": title, "message": message, "priority": priority, "tags": list(tags)}
    if buttons:
        code = secrets.token_hex(6)
        codes[code] = (time.time() + 3600, {c for _, c in buttons})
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
        if len(parts) == 2 and parts[1] in codes and codes[parts[1]][0] > time.time() and parts[0] in codes[parts[1]][1]:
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
def problems(r, pings):
    p = {}
    if not r["ok"]:
        p["modem"] = "modem status page unreachable"
    elif not r["operational"]:
        p["modem"] = "modem not Operational"
    elif len(r["ds"]) < MIN_DS or len(r["us"]) < MIN_US:
        p["modem"] = f"only {len(r['ds'])}/{MIN_DS} down, {len(r['us'])}/{MIN_US} up channels locked"
    names = [n for n, _ in TARGETS]
    if names and pings[names[0]]["loss"] >= LOSS_PCT:
        p["loss"] = f"{pings[names[0]]['loss']:.0f}% ping loss to the {names[0]}"
    elif len(names) > 1 and all(pings[n]["loss"] >= LOSS_PCT for n in names[1:]):
        p["loss"] = "ping loss to every internet target: " + ", ".join(f"{n} {pings[n]['loss']:.0f}%" for n in names[1:])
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
    after, pings = None, {}
    while time.time() - t0 < 20 * 60:
        after, pings = read_modem(), ping_all()
        if after["ok"] and after["operational"] and not problems(after, pings).get("loss"):
            break
        time.sleep(20)
    down_min = (time.time() - t0) / 60
    speed = speed_fresh()
    msg = (f"Back after {down_min:.0f} min.\nBefore: {summary(before)}\nAfter: {summary(after or {})}\n"
           f"Speed after: {f'{speed[0]:.0f} down / {speed[1]:.0f} up Mbit/s' if speed else 'no result'}")
    journal("back", msg.replace("\n", " | "), after=summary(after or {}), speed=speed)
    notify("Modem back online" if after and after.get("operational") else "Modem still not right after reboot",
           msg, priority=2 if after and after.get("operational") else 5, tags=["white_check_mark"])


def incident(probs, r, pings):
    reason = "; ".join(probs.values())
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    speed = speed_fresh() if "slow" not in probs else (st.get("last_down"), None)
    snap = {"time": now(), "mode": MODE, "problems": probs, "reading": r, "pings": pings, "speed": speed}
    append(STATE / "incidents" / f"{ts}.json", snap)
    journal("incident", reason, mode=MODE, speed=speed, snapshot=f"incidents/{ts}.json")
    sp = f"{speed[0]:.0f} Mbit/s down" if speed and speed[0] else "speed test: no result"
    body = f"{reason}\n{summary(r)}\n{sp}"
    st["last_alert"] = time.time()
    save_state()
    if MODE != "act":
        notify("Watchdog would reboot the modem now", body + "\n(observe mode: not rebooting)",
               priority=4, tags=["eyes"], buttons=[("Reboot now", "reboot-now")])
        return
    notify(f"Rebooting the modem in {GRACE // 60} min", body, priority=5, tags=["warning"],
           buttons=[("Cancel", "cancel"), ("Reboot now", "reboot-now")])
    end = time.time() + GRACE
    while time.time() < end:
        cmds = commands()
        if "cancel" in cmds:
            journal("cancelled", "reboot cancelled from the phone")
            notify("Modem reboot cancelled", reason, priority=2)
            return
        if "reboot-now" in cmds:
            break
        time.sleep(10)
    reboot(reason, r)


def cycle():
    global prev
    r, pings = read_modem(), ping_all()
    if r.get("events"):
        record_events(r["events"])
    append(STATE / "readings" / f"{datetime.now():%Y-%m-%d}.jsonl", {**compact(r), "ping": pings})
    notes(r)
    check_speed()
    probs = problems(r, pings)
    t = time.time()
    for name in list(since):
        if name not in probs:
            journal("cleared", f"{name} problem cleared after {(t - since.pop(name)) / 60:.0f} min")
    for name, text in probs.items():
        if name not in since:
            since[name] = t
            journal("problem", text)
    lasting = {n: probs[n] for n in probs if n == "slow" or t - since[n] >= SUSTAIN}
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
