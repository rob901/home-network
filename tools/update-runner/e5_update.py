#!/usr/bin/env python3
"""The E5's own weekly update (Proxmox OS). Runs on the E5 itself: a runner
in a VM would be switched off by the E5's own restart.

  homenet-e5-update check        what would be installed (installs nothing)
  homenet-e5-update announce     evening before: ntfy notice (Accept / Postpone 24 hours)
  homenet-e5-update run          the weekly run (its timer fires daily; it runs on
                                 RUN_DAYS or the day it was postponed to):
                                 pre-checks, 15-min warning (Accept / Postpone
                                 24 hours), install, restart only if needed
  homenet-e5-update run --now    same, by hand: no waiting, asks y/N first
  homenet-e5-update postboot     after a restart it caused: self-check, then
                                 "back after N min" on ntfy

Settings come from the environment (/etc/default/homenet-e5-update).
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from homenet_ntfy import ACCEPT_POSTPONE, Deferral, Ntfy, next_at  # noqa: E402

E = os.environ.get
STATE_DIR = Path(E("STATE_DIR", "/var/lib/homenet-e5-update"))
ANNOUNCE = STATE_DIR / "announce.json"
MARKER = STATE_DIR / "restart.json"
LOG = STATE_DIR / "updates.log"
MIN_FREE_GB = float(E("MIN_FREE_GB", "3"))
WARN_MIN = int(E("WARN_MINUTES", "15"))
RUN_TIME = E("RUN_TIME", "03:45")   # the warning; the install starts WARN_MIN later
RUN_DAYS = E("RUN_DAYS", "Sat")
ROUTER_IP = E("ROUTER_IP", "192.168.109.1")
INTERNET_IP = E("INTERNET_IP", "1.1.1.1")
AGENT_UNIT = E("AGENT_UNIT", "prometheus-agent")
# A host restart is needed for these (new kernel, C library, init, firmware/microcode)
RESTART_PKGS = re.compile(r"^(proxmox-kernel-|pve-kernel-|linux-image-|libc6$|systemd$|libsystemd0$|dbus$|"
                          r"intel-microcode$|amd64-microcode$|pve-firmware$)")
APT_ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}


def ntfy():
    return Ntfy(E("NTFY_URL"), E("ALERT_TOPIC"), E("CONTROL_TOPIC"), E("NTFY_USER", "e5"),
                E("NTFY_PASSWORD_FILE"), E("BUTTONS_AUTH_FILE"), E("INFO_TOPIC", ""))


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def sh(cmd, check=True):
    p = subprocess.run(cmd, env=APT_ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} exited {p.returncode}:\n" + "\n".join(p.stdout.splitlines()[-10:]))
    return p.returncode, p.stdout


# ---------- what's waiting ----------
def pending():
    """apt-get update, then simulate the full upgrade: [(pkg, new_version, is_security)]."""
    sh(["apt-get", "update", "-q"])
    _, out = sh(["apt-get", "-s", "-o", "Debug::NoLocking=1", "dist-upgrade"])
    pkgs = []
    for line in out.splitlines():
        m = re.match(r"^Inst (\S+) (?:\[[^\]]*\] )?\((\S+) ([^)]*)\)", line)
        if m:
            pkgs.append((m.group(1), m.group(2), "-security" in m.group(3) or "security" in m.group(3).lower()))
    return pkgs


def restart_likely(pkgs):
    return [p for p, _, _ in pkgs if RESTART_PKGS.match(p)]


def summary(pkgs):
    sec = sum(1 for p in pkgs if p[2])
    restart = restart_likely(pkgs)
    text = f"{len(pkgs)} package(s) ({sec} security)."
    text += (" Restart likely (" + ", ".join(restart[:4]) + ("…" if len(restart) > 4 else "") +
             "): the whole house is offline ~3-4 min." if restart else " Probably no restart needed.")
    return text


# ---------- pre-checks ----------
def prechecks():
    problems = []
    free = shutil.disk_usage("/").free / 1e9
    if free < MIN_FREE_GB:
        problems.append(f"only {free:.1f} GB free on /")
    if subprocess.run(["pgrep", "-x", "vzdump"], stdout=subprocess.DEVNULL).returncode == 0:
        problems.append("a backup (vzdump) is running")
    rc, out = sh(["dpkg", "--audit"], check=False)
    if out.strip():
        problems.append("dpkg reports half-installed packages")
    return problems


# ---------- restart decision ----------
def restart_needed(installed):
    running = os.uname().release
    _, out = sh(["sh", "-c", "ls /lib/modules | sort -V | tail -1"], check=False)
    newest = out.strip() or running
    reasons = []
    if newest != running:
        reasons.append(f"new kernel {newest} (running {running})")
    if Path("/run/reboot-required").exists():
        reasons.append("a package asked for a restart")
    reasons += [p for p in installed if RESTART_PKGS.match(p) and not p.startswith(("proxmox-kernel", "pve-kernel",
                                                                                   "linux-image"))]
    return reasons


# ---------- commands ----------
def cmd_check():
    pkgs = pending()
    if not pkgs:
        print("Nothing to install.")
        return
    for p, v, s in pkgs:
        print(f"  {p:<40} {v}{'  (security)' if s else ''}")
    print(summary(pkgs))
    problems = prechecks()
    print("Pre-checks: " + ("OK" if not problems else "; ".join(problems)))


def install_at():
    """hh:mm the install starts (RUN_TIME + the warning)."""
    return datetime.fromtimestamp(next_at(RUN_TIME) + WARN_MIN * 60).strftime("%H:%M")


def cmd_announce():
    pkgs = pending()
    if not pkgs:
        ANNOUNCE.unlink(missing_ok=True)
        return
    since = time.time()
    code = ntfy().publish(f"E5 updates tonight at {install_at()}",
                          summary(pkgs) + " Postpone moves them to the same time tomorrow.",
                          priority=3, tags=["calendar"], buttons=ACCEPT_POSTPONE, until=next_at(RUN_TIME))
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    ANNOUNCE.write_text(json.dumps({"code": code, "at": since}))


def cmd_run(now=False):
    days = Deferral(STATE_DIR, RUN_DAYS)
    if not now and not days.due():
        return   # the daily timer on a day without a run
    days.clear()
    n = ntfy()
    pkgs = pending()
    if not pkgs:
        log("nothing to install")
        ANNOUNCE.unlink(missing_ok=True)
        if now:
            print("Nothing to install.")
        return
    problems = prechecks()
    if problems:
        log("pre-checks failed: " + "; ".join(problems))
        n.publish("E5 updates skipped", "Pre-checks failed: " + "; ".join(problems) + ". Nothing was installed.",
                  priority=4, tags=["x"])
        sys.exit(1)

    if now:
        for p, v, s in pkgs:
            print(f"  {p:<40} {v}{'  (security)' if s else ''}")
        print(summary(pkgs))
        if input("Install these now, restarting the E5 if needed? [y/N] ").strip().lower() != "y":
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
            n.publish("E5 updates postponed", f"Moved to {day} at {install_at()}, as you asked.", priority=2,
                      tags=["calendar"])
            return
        since = time.time()
        code = n.publish(f"E5 updates in {WARN_MIN} min", summary(pkgs), priority=4, tags=["warning"],
                         buttons=ACCEPT_POSTPONE, until=since + WARN_MIN * 60)
        if n.wait_for(code, since, "postpone", minutes=WARN_MIN):
            day = days.postpone()
            log(f"postponed from the 15-minute warning to {day}")
            ANNOUNCE.unlink(missing_ok=True)
            n.publish("E5 updates postponed", f"Nothing was installed; moved to {day} at {install_at()}.",
                      priority=2, tags=["calendar"])
            return
    ANNOUNCE.unlink(missing_ok=True)

    log(f"installing {len(pkgs)} package(s)")
    rc, out = sh(["apt-get", "-y", "-q", "-o", "Dpkg::Options::=--force-confdef", "-o",
                  "Dpkg::Options::=--force-confold", "dist-upgrade"], check=False)
    with open(LOG, "a") as f:
        f.write(out)
    if rc != 0:
        tail = "\n".join(out.splitlines()[-8:])
        log(f"apt-get failed ({rc})")
        n.publish("E5 update FAILED", f"apt-get exited {rc}; no restart was done.\n{tail}", priority=5, tags=["x"])
        sys.exit(1)
    installed = [p for p, _, _ in pkgs]
    reasons = restart_needed(installed)
    if not reasons:
        log("installed; no restart needed")
        n.publish("E5 updated", f"Installed {len(pkgs)} package(s); no restart needed.", priority=2,
                  tags=["white_check_mark"])
        return
    log("restart needed: " + "; ".join(reasons))
    MARKER.write_text(json.dumps({"at": time.time(), "count": len(pkgs), "reasons": reasons}))
    n.publish("E5 restarting now", f"Installed {len(pkgs)} package(s). Restart needed: {'; '.join(reasons)}. "
              "The house is offline for a few minutes; a message follows when everything is back.",
              priority=4, tags=["arrows_counterclockwise"], tries=2)
    if now:
        print("Restarting the E5 now.")
    os.sync()
    subprocess.run(["systemctl", "reboot"])


def onboot_vms():
    _, out = sh(["qm", "list"], check=False)
    vms = {}
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3:
            vmid, name, status = parts[0], parts[1], parts[2]
            _, conf = sh(["qm", "config", vmid], check=False)
            if re.search(r"^onboot:\s*1", conf, re.M):
                vms[name] = status
    return vms


def checks():
    fails = []
    stopped = [n for n, s in onboot_vms().items() if s != "running"]
    if stopped:
        fails.append("VMs not running: " + ", ".join(stopped))
    for name, ip in (("router", ROUTER_IP), ("internet", INTERNET_IP)):
        if subprocess.run(["ping", "-c", "2", "-W", "2", ip], stdout=subprocess.DEVNULL).returncode != 0:
            fails.append(f"no ping to the {name} ({ip})")
    try:
        socket.getaddrinfo("example.com", 443)
    except OSError:
        fails.append("DNS lookups fail")
    if subprocess.run(["systemctl", "is-active", "--quiet", AGENT_UNIT]).returncode != 0:
        fails.append(f"{AGENT_UNIT} (stats) not running")
    return fails


def cmd_postboot():
    try:
        m = json.loads(MARKER.read_text())
    except (OSError, ValueError):
        return
    end = time.time() + 15 * 60
    fails = checks()
    while fails and time.time() < end:
        time.sleep(20)
        fails = checks()
    mins = (time.time() - m["at"]) / 60
    MARKER.unlink(missing_ok=True)
    log(f"back after {mins:.0f} min; " + ("all checks OK" if not fails else "; ".join(fails)))
    if fails:
        ntfy().publish("E5 back, but checks FAILED", f"Up {mins:.0f} min after the restart. " + "; ".join(fails),
                       priority=5, tags=["x"])
    else:
        ntfy().publish("E5 back after update", f"Everything was back {mins:.0f} min after the restart "
                       f"({m['count']} package(s) installed): VMs running, router, internet, DNS and stats OK.",
                       priority=2, tags=["white_check_mark"])


def main():
    args = sys.argv[1:]
    if os.geteuid() != 0:
        sys.exit("run as root")
    if not args or args[0] not in ("check", "announce", "run", "postboot"):
        sys.exit(__doc__)
    {"check": cmd_check, "announce": cmd_announce, "postboot": cmd_postboot,
     "run": lambda: cmd_run(now="--now" in args)}[args[0]]()


if __name__ == "__main__":
    main()
