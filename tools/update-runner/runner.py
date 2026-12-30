#!/usr/bin/env python3
"""Update runner (admin-services): deploys what Renovate merged, in time slots.

  runner.py slot <slot>       run the jobs of one slot (systemd timer per slot)
  runner.py announce <slot>   evening-before notice for a slot's pending jobs
  runner.py check <slot>      run only the health jobs of a slot now (testing)
  runner.py status            what each job would do now
  runner.py supervised <x>    upgrade one device now (ap1..ap4, router), armed or
                              not; "images" builds the images ahead of time;
                              "ap3 reflash" / "router reflash" also when it is on
                              that version already
  runner.py init              record the starting point of jobs that have none

Each night a slot's timer runs it. The runner pulls the public repo, and for
each job in the slot compares the files the job watches between the commit
it last deployed and now. If any changed, it runs the job: `make <target>`
(the same playbooks as by hand), image builds, or the OpenWrt firmware
rollouts. Then health checks, and the result goes to ntfy. A failed job keeps
its last good commit, so it is tried again in its next slot.

A job's first run only records where the repo is (nothing deployed).
Firmware jobs (APs, router) can be switched off (runner_firmware_armed): then
they report, but flash nothing. `supervised` works either way.

Health jobs (kind "health", e.g. the 05:45 morning check) watch no files and
run on every slot run: their checks must pass, else one ntfy alert lists what
failed and which machines restarted overnight. Silent when all is well.

Settings: /etc/homenet-runner/runner.json (written by Ansible, roles/update_runner).
"""
import fcntl
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from homenet_ntfy import ACCEPT_POSTPONE, Deferral, Ntfy, next_at  # noqa: E402

CFG = json.loads(Path(os.environ.get("RUNNER_CONFIG", "/etc/homenet-runner/runner.json")).read_text())
REPO = Path(CFG["repo_dir"])
STATE_FILE = Path(CFG["state_file"])
LOG_DIR = Path(CFG["log_dir"])
ENV = {**os.environ, **CFG["env"]}
SSH = ["ssh", "-i", CFG["env"]["SSH_KEY"], "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
       "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=yes"]
ntfy = Ntfy(**CFG["ntfy"])
log_file = None


# ---------- basics ----------
def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    if log_file:
        with open(log_file, "a") as f:
            f.write(line + "\n")


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {"jobs": {}, "majors_notified": []}


def save_state(st):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(STATE_FILE)


def run(cmd, cwd=REPO, timeout=3600, check=True, stdin=None, quiet=False):
    """Run a command; its output goes to the job's log. Returns (rc, output)."""
    log(("$ " + " ".join(shlex.quote(c) for c in cmd)) if not quiet else "$ (command)")
    p = subprocess.run(cmd, cwd=cwd, env=ENV, stdin=stdin, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, timeout=timeout)
    if log_file:
        with open(log_file, "a") as f:
            f.write(p.stdout)
    if check and p.returncode != 0:
        raise JobFailed(f"{cmd[0]} {cmd[1] if len(cmd) > 1 else ''} exited {p.returncode}", p.stdout)
    return p.returncode, p.stdout


def ssh(host, command, timeout=600, check=True, stdin=None):
    return run(SSH + [host, command], timeout=timeout, check=check, stdin=stdin)


class JobFailed(Exception):
    def __init__(self, msg, output=""):
        super().__init__(msg)
        self.output = output


def tail(text, n=12):
    if isinstance(text, bytes):  # a timed-out command's partial output is bytes
        text = text.decode(errors="replace")
    return "\n".join([line for line in (text or "").splitlines() if line.strip()][-n:])


# ---------- repo ----------
def sync_repo():
    if not (REPO / ".git").exists():
        run(["git", "clone", "--quiet", "--branch", CFG["branch"], CFG["repo_url"], str(REPO)], cwd="/")
    run(["git", "fetch", "--quiet", "origin", CFG["branch"]])
    run(["git", "reset", "--quiet", "--hard", f"origin/{CFG['branch']}"])
    return run(["git", "rev-parse", "HEAD"])[1].strip()


def changed_files(old, new, patterns):
    rc, out = run(["git", "diff", "--name-only", old, new], check=False)
    if rc != 0:        # old commit gone (history rewritten): treat everything as changed
        out = run(["git", "ls-files"])[1]
    return [f for f in out.split() if any(fnmatch.fnmatch(f, p) for p in patterns)]


def subjects(old, new, patterns):
    out = run(["git", "log", "--format=%s", f"{old}..{new}", "--"] + patterns, check=False)[1]
    return [s for s in out.splitlines() if s.strip()][:8]


def openwrt_conf(image):
    text = (REPO / "image" / image / "image.conf").read_text()
    return {k: re.search(rf"^{k}=(\S+)", text, re.M).group(1) for k in ("OPENWRT_VERSION", "PROFILE")}


# ---------- checks ----------
def check_all(checks, minutes=5):
    """Each check must pass within `minutes`; returns a list of failures."""
    failures = []
    for c in checks:
        end, ok, why = time.time() + minutes * 60, False, ""
        while not ok and time.time() < end:
            ok, why = one_check(c)
            if not ok:
                time.sleep(15)
        log(f"check {c}: {'ok' if ok else 'FAILED ' + why}")
        if not ok:
            failures.append(f"{c.get('name', c)}: {why}")
    return failures


def one_check(c):
    try:
        if "url" in c:
            with urllib.request.urlopen(c["url"], timeout=10) as r:
                return r.status == 200, f"HTTP {r.status}"
        if "dns" in c:
            rc, out = run(["dig", "+short", "+time=3", "+tries=1", f"@{c['dns']}", c.get("name_to_resolve", "example.com")],
                          check=False)
            return rc == 0 and bool(out.strip()), "no answer"
        if "cmd" in c:   # over SSH when "ssh" is set, else on this machine
            if "ssh" in c:
                rc, out = ssh(c["ssh"], c["cmd"], timeout=60, check=False)
            else:
                rc, out = run(["sh", "-c", c["cmd"]], timeout=60, check=False, quiet=True)
            want = c.get("expect", [])
            missing = [w for w in want if w not in out]
            why = f"not found: {', '.join(missing)}" if missing else f"exit code {rc}"
            if c.get("show_output") and out.strip():
                why = " ".join(out.split())[:300]
            return rc == 0 and not missing, why
        if "ping" in c:
            rc, _ = run(["ping", "-c", "3", "-W", "2", c["ping"]], check=False)
            return rc == 0, "no reply"
    except Exception as e:  # noqa: BLE001 - a check must never crash the run
        return False, str(e)
    return False, "unknown check"


# ---------- health jobs ----------
def recent_boots(hosts, hours=12):
    """Machines (from `hosts`) that started within `hours`, e.g. "server-services 03:00".
    A host's own `cmd` prints its start time in seconds instead of `uptime -s`."""
    out = []
    for h in hosts:
        cmd = h.get("cmd", "uptime -s")
        try:
            rc, up = (ssh(h["ssh"], cmd, timeout=30, check=False) if "ssh" in h
                      else run(["sh", "-c", cmd], timeout=30, check=False, quiet=True))
            last = up.strip().splitlines()[-1]
            since = (datetime.fromtimestamp(int(last)) if last.isdigit()
                     else datetime.strptime(last, "%Y-%m-%d %H:%M:%S"))
        except Exception:  # noqa: BLE001 - unreachable is reported by the checks
            continue
        if (datetime.now() - since).total_seconds() < hours * 3600:
            out.append(f"{h['name']} {since:%H:%M}")
    return out


def run_health(job):
    log(f"== {job['name']}: health checks")
    failures = check_all(job.get("checks", []), minutes=job.get("retry_minutes", 2))
    boots = recent_boots(job.get("boot_hosts", []))
    if not failures:
        log(f"{job['name']}: all checks passed")
        if boots:   # FYI (info topic): restarts went fine
            ntfy.publish(f"Restarted overnight: {', '.join(b.rsplit(' ', 1)[0] for b in boots)}",
                         f"{', '.join(boots)}. All {len(job.get('checks', []))} checks OK.",
                         priority=2, tags=["arrows_counterclockwise"])
        return
    ntfy.publish(f"{job['title']}: {len(failures)} problem(s)",
                 "\n".join(failures) +
                 (f"\nRestarted overnight: {', '.join(boots)}" if boots else "\nNothing restarted overnight.") +
                 f"\nLog: {log_file}", priority=4, tags=["warning"])


# ---------- job kinds ----------
BUILDER_REPO = "ghcr.io/openwrt/imagebuilder"


def do_deploy(job, ctx):
    run(["make", job["target"]], timeout=job.get("timeout", 3600))


def do_images(job, ctx):
    """Build the router + AP images so the firmware slots find them ready."""
    build_image(["router"])
    for ap in CFG["aps"]:
        build_image(["ap", ap["name"]])
    remove_old_builders({openwrt_conf(i)["OPENWRT_VERSION"] for i in ("router", "ap")})


def remove_old_builders(versions):
    """Each OpenWrt version brings its own Image Builder (~4 GB for both), and
    old ones filled the disk (2026-12-27). Only that repository is touched; the
    finished images in build/ stay. Never fails the job."""
    try:
        out = run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}", BUILDER_REPO], check=False)[1]
        old = [i for i in out.split() if i.startswith(BUILDER_REPO + ":") and not i.endswith(":<none>")
               and not any(i.endswith(f"-v{v}") for v in versions)]
        if old:
            run(["docker", "image", "rm", *old], check=False)
    except Exception as e:  # noqa: BLE001
        log(f"old image builders not removed: {e}")


def build_image(args, tries=3):
    """A build fetches ~250 packages; one dropped download fails it, so retry."""
    for n in range(1, tries + 1):
        try:
            return run(["image/build.sh", *args], timeout=1800)
        except JobFailed:
            if n == tries:
                raise
            log(f"image build {' '.join(args)} failed (try {n}/{tries}); retrying")


def boot_id(host):
    """Changes at every start."""
    rc, out = ssh(host, "cat /proc/sys/kernel/random/boot_id", timeout=30, check=False)
    return out.strip() if rc == 0 else None


def wait_for_version(host, version, minutes=12, old_boot=None):
    """Up on `version`, and (with old_boot) really restarted since."""
    end = time.time() + minutes * 60
    time.sleep(60)
    while time.time() < end:
        try:
            rc, out = ssh(host, "cat /etc/openwrt_release", timeout=30, check=False)
        except subprocess.TimeoutExpired:   # a login that hangs while it restarts
            rc, out = 1, ""
        if rc == 0:
            m = re.search(r"DISTRIB_RELEASE='([^']+)'", out)
            if m and m.group(1) == version:
                if not old_boot or boot_id(host) not in (None, old_boot):
                    return True
                log(f"{host} answers, but has not restarted yet")
            elif m:
                log(f"{host} is up but on {m.group(1)}")
        time.sleep(20)
    return False


def flash(host, image, version):
    """Upload, verify, test and start a sysupgrade that keeps settings."""
    if not image.exists():
        raise JobFailed(f"image missing: {image.name} (did the image build run?)")
    with open(image, "rb") as f:
        ssh(host, "cat > /tmp/homenet-upgrade.img", stdin=f, timeout=600)
    want = run(["sha256sum", str(image)])[1].split()[0]
    got = ssh(host, "sha256sum /tmp/homenet-upgrade.img")[1].split()[0]
    if want != got:
        raise JobFailed(f"{host}: upload corrupted (checksum differs)")
    ssh(host, "sysupgrade -T /tmp/homenet-upgrade.img")
    log(f"{host}: starting sysupgrade to {version} (settings kept)")
    ssh(host, "(sleep 2; sysupgrade /tmp/homenet-upgrade.img >/dev/null 2>&1 &) </dev/null", check=False)


def finish_openwrt(target, name):
    """After a flash: our settings, then the app's commands (an upgrade wipes
    them). The commands come last, so a device without them is unfinished."""
    run(["make", target] + ([f"LIMIT={name}"] if target == "aps" else []), timeout=1800)
    run(["make", "openwrt-status", f"LIMIT={name}"], timeout=600)


def do_aps(job, ctx):
    conf = openwrt_conf("ap")
    ver, profile = conf["OPENWRT_VERSION"], conf["PROFILE"]
    done = []
    for ap in CFG["aps"]:     # in runner_ap_order: a failure stops the rollout
        if ctx.get("only") and ap["name"] != ctx["only"]:
            continue
        rc, cur = ssh(ap["host"], "cat /etc/openwrt_release", check=False, timeout=30)
        if f"DISTRIB_RELEASE='{ver}'" in cur and not ctx.get("reflash"):
            if ssh(ap["host"], "test -x /usr/bin/homenet-status", check=False, timeout=30)[0] == 0:
                log(f"{ap['name']} already on {ver}")
                continue
            log(f"{ap['name']} is on {ver}, but an earlier run didn't finish setting it up")
            finish_openwrt("aps", ap["name"])
            done.append(ap["name"])
            ctx["notes"].append(f"{ap['name']} on {ver} (setup finished)")
            continue
        image = REPO / "build/openwrt-ap" / f"openwrt-{ver}-homenet-{ap['name']}-mediatek-filogic-{profile}-squashfs-sysupgrade.bin"
        before = boot_id(ap["host"])
        flash(ap["host"], image, ver)
        if not wait_for_version(ap["host"], ver, old_boot=before):
            raise JobFailed(f"{ap['name']} did not come back on {ver} within 12 min - rollout stopped"
                            + (f" ({', '.join(done)} already upgraded)" if done else ""))
        finish_openwrt("aps", ap["name"])
        done.append(ap["name"])
        ctx["notes"].append(f"{ap['name']} on {ver}")


CONFIRM_SECONDS = 900   # the E5 goes back to the old router unless we confirm the new one in time


def green(*args, timeout=900, check=True):
    return run(["tools/router-green.sh", *args], timeout=timeout, check=check)


def flip_result(prefixes, minutes):
    """The E5's own account of the swap. We reach the E5 through the router, so
    not getting an answer is normal for a while."""
    end = time.time() + minutes * 60
    while time.time() < end:
        try:
            rc, out = green("result", timeout=30, check=False)
        except subprocess.TimeoutExpired:
            rc, out = 1, ""
        last = out.strip().splitlines()[-1] if rc == 0 and out.strip() else ""
        if last.startswith(prefixes):
            return last
        time.sleep(5)
    return ""


def tell_e5(word):
    try:
        return green(word, timeout=30, check=False)[0] == 0
    except subprocess.TimeoutExpired:
        return False


def do_router(job, ctx):
    """Blue/green (tools/router-green.sh): upgrade and test a copy off to the
    side, then swap it in. The live router is only touched by the swap, which
    the E5 does alone: back to the old router if the house isn't back in 3 min,
    or if we don't confirm the new one in time."""
    ver = openwrt_conf("router")["OPENWRT_VERSION"]
    host = CFG["router_host"]
    release = "cat /etc/openwrt_release"
    if f"DISTRIB_RELEASE='{ver}'" in ssh(host, release, check=False, timeout=30)[1] and not ctx.get("reflash"):
        log(f"router already on {ver}")
        return
    try:
        green("clean")                    # the fallback of the previous upgrade
        green("create")
        green("upgrade")
        run(["make", "router-green"], timeout=1800)
        note = re.search(r"^NOTE: .*$", green("compare")[1], re.M)
        if note:
            ctx["notes"].append(note.group(0)[6:])
    except Exception:
        ctx["notes"].append("The live router was not touched; the new one failed its tests off to the side.")
        raise

    green("flip", str(CONFIRM_SECONDS))
    state = flip_result(("WAITING", "RESULT"), minutes=10)
    if not state.startswith("WAITING"):
        raise JobFailed(f"swap failed: {state or 'no word from the E5 - check the router VMs on its console'}")
    failures = []
    if f"DISTRIB_RELEASE='{ver}'" not in ssh(host, release, check=False, timeout=30)[1]:
        failures.append(f"the live router is not on {ver}")
    failures += check_all(CFG["router_checks"], minutes=2)
    told = tell_e5("reject" if failures else "confirm")
    log(f"told the E5: {'reject' if failures else 'confirm'} ({'ok' if told else 'no answer'})")
    state = flip_result(("RESULT",), minutes=25)   # longer than the E5 waits for us
    if failures or state != "RESULT: green is live":
        ctx["notes"].append(state or "No word from the E5 - check the router VMs on its console")
        raise JobFailed("after the swap: " + ("; ".join(failures) or "not confirmed in time"))
    ctx["notes"].append(f"router on {ver}; the old one is kept, switched off, until the next upgrade")


KINDS = {"deploy": do_deploy, "images": do_images, "aps": do_aps, "router": do_router}


# ---------- slots ----------
def slot_deferral(slot):
    """Slots with a weekday and an evening notice can be postponed a day at a
    time; their timer fires daily (roles/update_runner)."""
    days = CFG.get("slot_days", {}).get(slot)
    return Deferral(STATE_FILE.parent, days, name=f"deferred-{slot}.json") if days else None


def slot_hhmm(slot):
    return CFG["slot_times"].get(slot, "").split(" ")[-1]


def postponed(st, slot):
    a = st.get("announce", {}).get(slot)
    if not a:
        return False
    return "postpone" in ntfy.commands(a["code"], a["at"] - 5)


def moved(days, slot):
    """Postpone: the slot runs again tomorrow (a daily slot does anyway)."""
    day = days.postpone() if days else "tomorrow"
    return f"Moved to {day} at {slot_hhmm(slot)}, as you asked."


def pending_jobs(st, slot, head):
    out = []
    for job in [j for j in CFG["jobs"] if j["slot"] == slot and j["kind"] != "health"]:
        last = st["jobs"].get(job["name"], {}).get("deployed")
        if last and last != head and changed_files(last, head, job["paths"]):
            out.append(job)
    return out


def run_slot(slot):
    global log_file
    days = slot_deferral(slot)
    if days and not days.due():
        return   # the daily timer on a day without this slot
    if days:
        days.clear()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"{datetime.now():%Y-%m-%d}-{slot}.log"
    st = load_state()
    head = sync_repo()
    log(f"slot {slot}: repo at {head[:10]}")

    for job in [j for j in CFG["jobs"] if j["slot"] == slot and j["kind"] != "health"]:
        js = st["jobs"].setdefault(job["name"], {})
        if not js.get("deployed"):
            js["deployed"] = head
            log(f"{job['name']}: first run - starting point recorded, nothing deployed")
    save_state(st)

    jobs = pending_jobs(st, slot, head)
    if jobs and any(j.get("announce") for j in jobs):
        if postponed(st, slot):
            ntfy.publish(f"Postponed: {', '.join(j['title'] for j in jobs)}", moved(days, slot),
                         priority=2, tags=["calendar"])
            jobs = []
        else:
            warn = [j for j in jobs if j.get("announce") and j.get("armed", True)]
            if warn:
                since = time.time()
                code = ntfy.publish(f"In 15 min: {', '.join(j['title'] for j in warn)}",
                                    " ".join(j["impact"] for j in warn), priority=4, tags=["warning"],
                                    buttons=ACCEPT_POSTPONE, until=since + 15 * 60)
                if ntfy.wait_for(code, since, "postpone", minutes=15):
                    ntfy.publish("Postponed", "Nothing was changed. " + moved(days, slot), priority=2,
                                 tags=["calendar"])
                    jobs = []
    st.get("announce", {}).pop(slot, None)
    save_state(st)

    updated = []   # one "Updated" message for the whole slot, at the end
    for job in jobs:
        js = st["jobs"][job["name"]]
        last = js["deployed"]
        files = changed_files(last, head, job["paths"])
        what = subjects(last, head, job["paths"]) or files[:5]
        if not job.get("armed", True):
            if js.get("unarmed_notified") != head:
                ntfy.publish(f"Ready, not armed: {job['title']}",
                             "Changes waiting: " + "; ".join(what) +
                             "\nThis upgrade is not armed yet (its first run is done together), so nothing was flashed.",
                             priority=3, tags=["package"])
                js["unarmed_notified"] = head
                save_state(st)
            continue
        ctx = {"notes": []}
        log(f"== {job['name']}: {len(files)} changed file(s)")
        try:
            KINDS[job["kind"]](job, ctx)
            failures = check_all(job.get("checks", []))
            if failures:
                raise JobFailed("health check failed: " + "; ".join(failures))
        except Exception as e:  # noqa: BLE001
            out = getattr(e, "output", "")
            log(f"{job['name']} FAILED: {e}")
            ntfy.publish(f"Update failed: {job['title']}",
                         f"{e}\n" + ("\n".join(ctx["notes"]) + "\n" if ctx["notes"] else "") +
                         (f"\nLast lines:\n{tail(out)}" if out else "") +
                         f"\nNothing else in this slot is skipped; log: {log_file}", priority=4, tags=["x"])
            continue
        js["deployed"] = head
        js.pop("unarmed_notified", None)
        save_state(st)
        updated.append((job["title"], "; ".join(what + ctx["notes"])))

    if updated:
        ntfy.publish("Updated: " + ", ".join(t for t, _ in updated),
                     "\n".join(f"{t}: {w}" for t, w in updated), priority=2, tags=["white_check_mark"])

    # Health jobs last, so they also see what this slot just deployed.
    for job in [j for j in CFG["jobs"] if j["slot"] == slot and j["kind"] == "health"]:
        run_health(job)

    if slot == CFG.get("majors_slot"):
        check_majors(st)
    prune_logs()


def check_slot(slot):
    """Only the health jobs of a slot, now (for testing; no repo sync)."""
    global log_file
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"{datetime.now():%Y-%m-%d}-{slot}-check.log"
    for job in [j for j in CFG["jobs"] if j["slot"] == slot and j["kind"] == "health"]:
        run_health(job)


def supervised(device, reflash=False):
    """One device now, with someone watching: works while unarmed and on any
    day. The job's own starting point is left alone; its next slot sees the
    device is already on the new version. No Postpone notices."""
    global log_file
    kind = {"router": "router", "images": "images"}.get(device, "aps")
    if kind == "aps" and device not in [ap["name"] for ap in CFG["aps"]]:
        sys.exit(f"unknown device '{device}' (images, router, {', '.join(ap['name'] for ap in CFG['aps'])})")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"{datetime.now():%Y-%m-%d}-supervised-{device}.log"
    head = sync_repo()
    log(f"supervised run: {device}, repo at {head[:10]}")
    job = next(j for j in CFG["jobs"] if j["kind"] == kind)
    if reflash and kind == "images":
        sys.exit("reflash is for the router and the access points")
    ctx = {"notes": [], "only": device, "reflash": reflash}
    try:
        KINDS[kind](job, ctx)
    except Exception as e:  # noqa: BLE001
        log(f"{device} FAILED: {e}")
        for n in ctx["notes"]:
            log(n)
        ntfy.publish(f"Supervised upgrade failed: {device}", "\n".join([str(e)] + ctx["notes"]),
                     priority=4, tags=["x"])
        sys.exit(1)
    log(f"{device} DONE: " + ("; ".join(ctx["notes"]) or "nothing to flash"))


def announce(slot):
    """Evening before: say what will happen, with a Postpone button."""
    st = load_state()
    head = sync_repo()
    jobs = [j for j in pending_jobs(st, slot, head) if j.get("armed", True)]
    if not jobs:
        return
    since = time.time()
    code = ntfy.publish(f"Tonight {slot_hhmm(slot)}: {', '.join(j['title'] for j in jobs)}",
                        " ".join(j["impact"] for j in jobs) + " Postpone moves it to the same time tomorrow.",
                        priority=3, tags=["calendar"], buttons=ACCEPT_POSTPONE, until=next_at(slot_hhmm(slot)))
    st.setdefault("announce", {})[slot] = {"code": code, "at": since}
    save_state(st)


# Renovate label -> how to install it: updates the runner can't deploy itself
BY_HAND = {
    "android-app": "run make android-install with the phone plugged in",
    "windows-pc": "run make windows",
}


def check_majors(st):
    """One ntfy alert per open Renovate pull request waiting for you (public
    API, no login). pr_alerts "all": every Renovate PR (while auto-merge is
    off); "major": only those labelled 'major' or with a BY_HAND label."""
    url = f"https://api.github.com/repos/{CFG['github_repo']}/pulls?state=open&per_page=100"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"}),
                                    timeout=20) as r:
            prs = json.load(r)
    except (OSError, ValueError) as e:
        log(f"GitHub check failed: {e}")
        return
    def labels(p):
        return {lb["name"] for lb in p.get("labels", [])}
    def wanted(p):
        renovate = p.get("user", {}).get("login", "").startswith("renovate")
        return "major" in labels(p) or labels(p) & BY_HAND.keys() or (CFG.get("pr_alerts", "major") == "all" and renovate)
    waiting = {p["number"]: p for p in prs if wanted(p)}
    seen = set(st.get("majors_notified", []))
    for num, p in waiting.items():
        if num not in seen:
            by_hand = [how for lb, how in BY_HAND.items() if lb in labels(p)]
            after = f"then {by_hand[0]}." if by_hand else "it is deployed in its slot after that."
            ntfy.publish("Major update waiting for you" if "major" in labels(p) else "Update waiting for you",
                         f"{p['title']}\nReview and merge it on GitHub when ready; {after}",
                         priority=3, tags=["arrow_up"], click=p["html_url"])
    st["majors_notified"] = sorted(waiting)   # forget closed ones
    save_state(st)


def prune_logs():
    cutoff = time.time() - CFG.get("keep_days", 30) * 86400
    for f in LOG_DIR.glob("*.log"):
        if f.stat().st_mtime < cutoff:
            f.unlink()


def status():
    st = load_state()
    head = sync_repo()
    for job in CFG["jobs"]:
        if job["kind"] == "health":
            print(f"{job['name']:<10} slot {job['slot']:<8} {'':<10} health checks, every run")
            continue
        last = st["jobs"].get(job["name"], {}).get("deployed")
        files = changed_files(last, head, job["paths"]) if last and last != head else []
        state = "no starting point yet" if not last else (f"{len(files)} changed file(s) waiting" if files else "up to date")
        print(f"{job['name']:<10} slot {job['slot']:<8} {'armed' if job.get('armed', True) else 'NOT ARMED':<10} {state}")


def init():
    st = load_state()
    head = sync_repo()
    for job in [j for j in CFG["jobs"] if j["kind"] != "health"]:
        js = st["jobs"].setdefault(job["name"], {})
        if not js.get("deployed"):
            js["deployed"] = head
            print(f"{job['name']}: starting point {head[:10]}")
    save_state(st)


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("slot", "check", "announce", "supervised", "status", "init"):
        sys.exit(__doc__)
    with open("/run/lock/homenet-runner.lock" if os.access("/run/lock", os.W_OK) else "/tmp/homenet-runner.lock",
              "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)   # one slot at a time
        if sys.argv[1] == "slot":
            run_slot(sys.argv[2])
        elif sys.argv[1] == "check":
            check_slot(sys.argv[2])
        elif sys.argv[1] == "announce":
            announce(sys.argv[2])
        elif sys.argv[1] == "supervised":
            supervised(sys.argv[2] if len(sys.argv) > 2 else "", reflash="reflash" in sys.argv[3:])
        elif sys.argv[1] == "init":
            init()
        else:
            status()


if __name__ == "__main__":
    main()
