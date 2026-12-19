#!/usr/bin/env python3
"""The Mac mini's weekly update: the Homebrew tools that run the services
(Colima, Lima, the Docker CLIs, node_exporter) and Colima's Linux VM (Ubuntu +
the Docker engine, which Colima holds at its supported version and upgrades
with `colima update`). Runs on the Mac itself, as the admin user (Homebrew
refuses root); the restart uses a sudo rule that allows only
`shutdown -r now` (make mac-admin).

  homenet-mac-update check        what would be upgraded (changes nothing)
  homenet-mac-update announce     evening before: ntfy notice (Accept / Postpone 24 hours)
  homenet-mac-update run          the weekly run (launchd starts it daily; it runs
                                  on RUN_DAYS or the day it was postponed to):
                                  pre-checks, 15-min warning (Accept / Postpone
                                  24 hours), upgrade, restart if anything changed
  homenet-mac-update run --now    same, by hand: no waiting, asks y/N first
  homenet-mac-update postboot     after a restart it caused: checks, then
                                  "back after N min" on ntfy

Not covered: macOS itself, and Homebrew packages not in BREW_FORMULAE.
Settings come from the environment (settings.env, read by the wrapper).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from homenet_ntfy import ACCEPT_POSTPONE, Deferral, Ntfy, next_at  # noqa: E402

E = os.environ.get
STATE_DIR = Path(E("STATE_DIR", str(Path.home() / "homenet/mac-update/state")))
ANNOUNCE = STATE_DIR / "announce.json"
MARKER = STATE_DIR / "restart.json"
LOG = STATE_DIR / "updates.log"
FORMULAE = E("BREW_FORMULAE", "colima lima docker docker-compose node_exporter").split()
MIN_FREE_GB = float(E("MIN_FREE_GB", "10"))
WARN_MIN = int(E("WARN_MINUTES", "15"))
RUN_AT = E("RUN_AT_TEXT", "03:45")
RUN_TIME = E("RUN_TIME", "03:30")   # the warning; the upgrade starts WARN_MIN later
RUN_DAYS = E("RUN_DAYS", "Sun")
CONTAINERS = E("CONTAINERS", "prometheus grafana caddy ntfy").split()
CHECK_URLS = [u for u in E("CHECK_URLS", "").split() if u]   # name=url pairs
RESTART_CMD = ["sudo", "-n", "/sbin/shutdown", "-r", "now"]
APT_OPTS = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]


def ntfy():
    return Ntfy(E("NTFY_URL"), E("ALERT_TOPIC"), E("CONTROL_TOPIC"), E("NTFY_USER", "mac"),
                E("NTFY_PASSWORD_FILE"), E("BUTTONS_AUTH_FILE"), E("INFO_TOPIC", ""))


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def sh(cmd, check=True, env=None, timeout=3600):
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, env={**os.environ, **(env or {})}, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} exited {p.returncode}:\n" + "\n".join(p.stdout.splitlines()[-10:]))
    return p.returncode, p.stdout


def vm(*cmd, check=True, timeout=3600):
    """A command inside Colima's Linux VM."""
    return sh(["colima", "ssh", "--", *cmd], check=check, timeout=timeout)


# ---------- what's waiting ----------
def pending():
    """{'brew': [(name, installed, new)], 'vm': [(pkg, new_version, is_security)],
    'engine': (installed, candidate) or None}"""
    sh(["brew", "update", "--quiet"])
    _, out = sh(["brew", "outdated", "--json=v2", "--formula", *FORMULAE],
                env={"HOMEBREW_NO_AUTO_UPDATE": "1"}, check=False)
    brew = []
    try:
        for f in json.loads(out[out.index("{"):]).get("formulae", []):
            if not f.get("pinned"):
                brew.append((f["name"], (f.get("installed_versions") or ["?"])[-1], f["current_version"]))
    except ValueError:
        raise RuntimeError("brew outdated gave no JSON:\n" + out[-500:])
    vm("sudo", "apt-get", "update", "-q")
    _, out = vm("apt-get", "-s", "-o", "Debug::NoLocking=1", "full-upgrade")
    pkgs = []
    for line in out.splitlines():
        m = re.match(r"^Inst (\S+) (?:\[[^\]]*\] )?\((\S+) ([^)]*)\)", line)
        if m:
            pkgs.append((m.group(1), m.group(2), "security" in m.group(3).lower()))
    # The Docker engine is held by Colima (kept back above); `colima update` upgrades it.
    _, out = vm("apt-cache", "policy", "docker-ce", check=False)
    ver = dict(re.findall(r"^\s*(Installed|Candidate):\s*(\S+)", out, re.M))
    engine = None
    if ver.get("Installed") not in (None, "(none)") and ver.get("Candidate") not in (None, ver.get("Installed")):
        engine = (ver["Installed"], ver["Candidate"])
    return {"brew": brew, "vm": pkgs, "engine": engine}


def anything(p):
    return bool(p["brew"] or p["vm"] or p["engine"])


def summary(p):
    parts = []
    if p["brew"]:
        parts.append("Homebrew: " + ", ".join(f"{n} {old} → {new}" for n, old, new in p["brew"]) + ".")
    if p["vm"]:
        sec = sum(1 for x in p["vm"] if x[2])
        docker = [x[0] for x in p["vm"] if x[0].startswith(("docker-ce", "containerd"))]
        parts.append(f"Colima VM: {len(p['vm'])} package(s) ({sec} security"
                     + (", Docker parts included" if docker else "") + ").")
    if p["engine"]:
        parts.append(f"Docker engine {short(p['engine'][0])} → {short(p['engine'][1])} (colima update).")
    parts.append("Then the Mac restarts: Grafana, ntfy and Prometheus are off ~3 min; the network is not affected.")
    return " ".join(parts)


def short(v):
    """5:29.10.2-1~ubuntu.24.04~noble -> 29.10.2"""
    return re.sub(r"^\d+:|-\d.*$", "", v)


def show(p):
    for n, old, new in p["brew"]:
        print(f"  brew  {n:<34} {old} -> {new}")
    for n, v, s in p["vm"]:
        print(f"  vm    {n:<34} {v}{'  (security)' if s else ''}")
    if p["engine"]:
        print(f"  colima docker engine                     {short(p['engine'][0])} -> {short(p['engine'][1])}")
    print(summary(p))


# ---------- pre-checks ----------
def prechecks():
    problems = []
    free = shutil.disk_usage("/").free / 1e9
    if free < MIN_FREE_GB:
        problems.append(f"only {free:.1f} GB free on the Mac")
    if sh(["colima", "status"], check=False)[0] != 0:
        problems.append("Colima is not running")
    else:
        _, out = vm("sudo", "dpkg", "--audit", check=False)
        if out.strip():
            problems.append("half-installed packages in the Colima VM")
    if sh(["sudo", "-n", "-l", "/sbin/shutdown", "-r", "now"], check=False)[0] != 0:
        problems.append("the restart rule is missing (make mac-admin)")
    return problems


# ---------- commands ----------
def cmd_check():
    p = pending()
    if not anything(p):
        print("Nothing to upgrade.")
        return
    show(p)
    problems = prechecks()
    print("Pre-checks: " + ("OK" if not problems else "; ".join(problems)))


def cmd_announce():
    p = pending()
    if not anything(p):
        ANNOUNCE.unlink(missing_ok=True)
        return
    since = time.time()
    code = ntfy().publish(f"Mac mini updates tonight at {RUN_AT}",
                          summary(p) + " Postpone moves them to the same time tomorrow.",
                          priority=3, tags=["calendar"], buttons=ACCEPT_POSTPONE, until=next_at(RUN_TIME))
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    ANNOUNCE.write_text(json.dumps({"code": code, "at": since}))


def failed(n, what, out):
    tail = "\n".join(out.splitlines()[-8:])
    log(f"{what} failed")
    n.publish("Mac mini update FAILED", f"{what} failed; the Mac was not restarted.\n{tail}", priority=5, tags=["x"])
    sys.exit(1)


def cmd_run(now=False):
    days = Deferral(STATE_DIR, RUN_DAYS)
    if not now and not days.due():
        return   # the daily start on a day without a run
    days.clear()
    n = ntfy()
    p = pending()
    if not anything(p):
        log("nothing to upgrade")
        ANNOUNCE.unlink(missing_ok=True)
        if now:
            print("Nothing to upgrade.")
        return
    problems = prechecks()
    if problems:
        log("pre-checks failed: " + "; ".join(problems))
        n.publish("Mac mini updates skipped", "Pre-checks failed: " + "; ".join(problems) +
                  ". Nothing was upgraded.", priority=4, tags=["x"])
        if now:
            print("Pre-checks failed: " + "; ".join(problems))
        sys.exit(1)

    if now:
        show(p)
        if input("Upgrade these now and restart the Mac? [y/N] ").strip().lower() != "y":
            print("Nothing done.")
            return
    else:
        try:
            a = json.loads(ANNOUNCE.read_text())
        except (OSError, ValueError):
            a = None
        if a and "postpone" in n.commands(a["code"], a["at"] - 5):
            day = days.postpone()
            log(f"postponed from the evening notice to {day}")
            ANNOUNCE.unlink(missing_ok=True)
            n.publish("Mac mini updates postponed", f"Moved to {day} at {RUN_AT}, as you asked.", priority=2,
                      tags=["calendar"])
            return
        since = time.time()
        code = n.publish(f"Mac mini updates in {WARN_MIN} min", summary(p), priority=4, tags=["warning"],
                         buttons=ACCEPT_POSTPONE, until=since + WARN_MIN * 60)
        if n.wait_for(code, since, "postpone", minutes=WARN_MIN):
            day = days.postpone()
            log(f"postponed from the 15-minute warning to {day}")
            ANNOUNCE.unlink(missing_ok=True)
            n.publish("Mac mini updates postponed", f"Nothing was upgraded; moved to {day} at {RUN_AT}.",
                      priority=2, tags=["calendar"])
            return
    ANNOUNCE.unlink(missing_ok=True)

    # The VM first, while the current Colima/Lima binaries run it; Homebrew next.
    if p["vm"]:
        log(f"Colima VM: upgrading {len(p['vm'])} package(s)")
        rc, out = vm("sudo", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-y", "-q", *APT_OPTS,
                     "full-upgrade", check=False)
        with open(LOG, "a") as f:
            f.write(out)
        if rc != 0:
            failed(n, f"Colima VM apt-get (exit {rc})", out)
    if p["brew"]:
        names = [x[0] for x in p["brew"]]
        log("Homebrew: upgrading " + ", ".join(names))
        rc, out = sh(["brew", "upgrade", "--formula", *names], check=False, env={"HOMEBREW_NO_AUTO_UPDATE": "1"})
        with open(LOG, "a") as f:
            f.write(out)
        if rc != 0:
            failed(n, f"brew upgrade (exit {rc})", out)
    # The engine last, with the (new) Colima: it knows which version it supports.
    if p["engine"] or p["brew"]:
        log("colima update (Docker engine)")
        rc, out = sh(["colima", "update"], check=False)
        with open(LOG, "a") as f:
            f.write(out)
        if rc != 0:
            failed(n, f"colima update (exit {rc})", out)

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    MARKER.write_text(json.dumps({"at": time.time(), "summary": summary(p).rsplit(" Then", 1)[0]}))
    log("upgraded; restarting the Mac")
    n.publish("Mac mini restarting now", summary(p).rsplit(" Then", 1)[0] +
              " Grafana and ntfy are back in a few minutes; a message follows.",
              priority=2, tags=["arrows_counterclockwise"], tries=2)
    if now:
        print("Restarting the Mac now.")
    rc, out = sh(RESTART_CMD, check=False)
    if rc != 0:
        MARKER.unlink(missing_ok=True)
        failed(n, "the restart (sudo rule missing? make mac-admin)", out)


def checks():
    fails = []
    if sh(["colima", "status"], check=False)[0] != 0:
        return ["Colima not running"]
    _, out = sh(["docker", "ps", "--filter", "status=running", "--format", "{{.Names}}"], check=False)
    missing = [c for c in CONTAINERS if c not in out]
    if missing:
        fails.append("containers not running: " + ", ".join(missing))
    for pair in CHECK_URLS:
        name, url = pair.split("=", 1)
        try:
            urllib.request.urlopen(url, timeout=10).read()
        except OSError:
            fails.append(f"{name} not answering")
    return fails


def cmd_postboot():
    try:
        m = json.loads(MARKER.read_text())
    except (OSError, ValueError):
        return
    end = time.time() + 20 * 60
    fails = checks()
    while fails and time.time() < end:
        time.sleep(20)
        fails = checks()
    mins = (time.time() - m["at"]) / 60
    MARKER.unlink(missing_ok=True)
    log(f"back after {mins:.0f} min; " + ("all checks OK" if not fails else "; ".join(fails)))
    if fails:
        ntfy().publish("Mac mini back, but checks FAILED", f"Up {mins:.0f} min after the restart. " +
                       "; ".join(fails), priority=5, tags=["x"])
    else:
        ntfy().publish("Mac mini back after update", f"Everything was back {mins:.0f} min after the restart: "
                       f"Colima, containers, Grafana, ntfy and host stats OK. {m['summary']}",
                       priority=2, tags=["white_check_mark"])


def main():
    args = sys.argv[1:]
    if os.geteuid() == 0:
        sys.exit("run as the admin user, not root (Homebrew refuses root)")
    if not args or args[0] not in ("check", "announce", "run", "postboot"):
        sys.exit(__doc__)
    {"check": cmd_check, "announce": cmd_announce, "postboot": cmd_postboot,
     "run": lambda: cmd_run(now="--now" in args)}[args[0]]()


if __name__ == "__main__":
    main()
