#!/usr/bin/env python3
"""2.4 GHz channel check: how busy channels 1, 6 and 11 are at each AP, and
the best channel per AP.   Usage: make wifi-channels [ROUNDS=10] [GAP=20]

Each AP scans channels 1, 6 and 11 ROUNDS times, GAP seconds apart, and
reports how much of the time each one was busy (the radio's survey counters:
any Wi-Fi or noise counts). Its own channel is measured over the whole run.
The scans also show how loud our other APs are to it (loudest of all rounds). Two APs that hear
each other loudly must not share a channel; with more APs than channels, the
pair that hears each other least shares one.

Each scan leaves the channel for about 0.3 s, so 2.4 GHz devices may see a
short lag spike. 5 GHz is not scanned (the mesh lives there).
Nothing is changed. To act on the result, set wifi_channel_2g for the AP in
ansible/inventory/hosts.yml and run make aps LIMIT=<ap>.
"""
import itertools
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

CHANNELS = {2412: 1, 2437: 6, 2462: 11}
TOO_LOUD = -65   # two APs louder than this to each other never share a channel
SHARE_FLOOR = -95  # sharing cost = dBm above this (e.g. -80 dBm -> 15 points)
KEEP_MARGIN = 10   # suggest a change only if it gains at least this many points

ROUNDS = int(os.environ.get("ROUNDS") or 10)
GAP = int(os.environ.get("GAP") or 20)

# Runs on the AP (busybox sh): prints CUR, OWN, START/END (own channel
# counters), S (off-channel samples) and B (BSS heard, every round).
REMOTE = r'''
N=$1; GAP=$2; IF=
sleep "$3"   # staggered start: an AP that is scanning is off its channel, so the others can't hear it
for i in $(iw dev | awk '/Interface phy/{print $2}'); do
  case "$i" in *-ap*) ;; *) continue ;; esac
  c=$(iw dev "$i" info | awk '/channel/{print $2; exit}')
  [ -n "$c" ] && [ "$c" -le 14 ] && { IF=$i; break; }
done
[ -z "$IF" ] && { echo "ERR no 2.4 GHz interface"; exit 1; }
echo "CUR $c"
for i in $(iw dev | awk '/Interface phy/{print $2}'); do echo "OWN $(cat /sys/class/net/$i/address)"; done
cur() { iw dev "$IF" survey dump | awk '/frequency/{iu=($0~/in use/)} /active time/{a=$4} /busy time/{if(iu) print a, $4}'; }
echo "START $(cur)"
r=1
while [ $r -le $N ]; do
  date +%s > /tmp/homenet-scan.last   # keeps the dashboard's scan from overlapping
  out=$(iw dev "$IF" scan ap-force freq 2412 2437 2462 2>&1)
  iw dev "$IF" survey dump | awk '/frequency/{f=$2; iu=($0~/in use/)} /active time/{a=$4}
    /busy time/{if(!iu && (f==2412||f==2437||f==2462)) print "S", f, a, $4}'
  echo "$out" | awk '/^BSS /{m=substr($2,1,17)} /freq:/{f=$2} /signal:/{print "B", m, int(f), $2}'
  r=$((r+1)); [ $r -le $N ] && sleep $GAP
done
echo "END $(cur)"
'''


def aps():
    if os.environ.get("APS"):
        return [tuple(e.split("=", 1)) for e in os.environ["APS"].split()]
    hosts = Path(__file__).resolve().parent.parent / "ansible/inventory/hosts.yml"
    return re.findall(r"^\s+(ap\d+):\s*\{\s*ansible_host:\s*([\d.]+)", hosts.read_text(), re.M)


def run(name, ip, out, delay=0):
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    if os.environ.get("SSH_KEY"):
        cmd += ["-i", os.environ["SSH_KEY"], "-o", "IdentitiesOnly=yes"]
    p = subprocess.run(cmd + [f"root@{ip}", f"sh -s {ROUNDS} {GAP} {delay}"], input=REMOTE,
                       capture_output=True, text=True, timeout=ROUNDS * (GAP + 15) + delay + 60)
    out[name] = p.stdout if p.returncode == 0 else None


def parse(text):
    d = {"own": set(), "busy": {}, "heard": []}
    off = {f: [0, 0] for f in CHANNELS}
    for line in text.splitlines():
        p = line.split()
        if not p:
            continue
        if p[0] == "CUR":
            d["cur"] = int(p[1])
        elif p[0] == "OWN":
            d["own"].add(p[1].lower()[3:])   # first byte differs per SSID
        elif p[0] in ("START", "END") and len(p) == 3:
            d[p[0]] = (int(p[1]), int(p[2]))
        elif p[0] == "S":
            off[int(p[1])][0] += int(p[2]); off[int(p[1])][1] += int(p[3])
        elif p[0] == "B" and len(p) == 4:
            d["heard"].append((p[1].lower(), int(p[2]), float(p[3])))
    for f, (a, b) in off.items():
        if a:
            d["busy"][CHANNELS[f]] = 100 * b / a
    if "START" in d and "END" in d:
        a, b = d["END"][0] - d["START"][0], d["END"][1] - d["START"][1]
        if a > 0:
            d["busy"][d["cur"]] = 100 * b / a
    return d


def main():
    targets = aps()
    if not targets:
        sys.exit("no APs found in ansible/inventory/hosts.yml (or APS=)")
    secs = (ROUNDS - 1) * GAP + ROUNDS * 2
    took = f"{secs // 60} min {secs % 60} s" if secs >= 60 else f"{secs} s"
    print(f"Sampling 2.4 GHz channels 1/6/11 on {', '.join(n for n, _ in targets)}: "
          f"{ROUNDS} rounds, {GAP} s apart (about {took})...", flush=True)
    raw = {}
    step = max(3, GAP // len(targets))   # spread the APs' scans across the gap
    threads = [threading.Thread(target=run, args=(n, ip, raw, i * step)) for i, (n, ip) in enumerate(targets)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    data = {}
    for n, _ in targets:
        if raw.get(n) and "CUR" in raw[n]:
            data[n] = parse(raw[n])
        else:
            print(f"  {n}: unreachable or failed, left out")
    names = [n for n, _ in targets if n in data]
    if not names:
        sys.exit(1)

    # Which of our APs each AP hears, and how loud (any of our SSIDs on 2.4 GHz)
    owner = {mac: n for n in names for mac in data[n]["own"]}
    hears = {n: {} for n in names}
    neigh = {n: {c: set() for c in CHANNELS.values()} for n in names}
    for n in names:
        for mac, f, sig in data[n]["heard"]:
            o = owner.get(mac[3:])
            if o and o != n:
                hears[n][o] = max(hears[n].get(o, -200), sig)
            elif not o and f in CHANNELS:
                neigh[n][CHANNELS[f]].add(mac)

    def loud(a, b):
        return max(hears[a].get(b, -200), hears[b].get(a, -200))

    print("\nBusy share of each channel (neighbours' Wi-Fi + ours + noise); * = channel now")
    print(f"  {'':5} {'ch1':>8} {'ch6':>8} {'ch11':>8}   our APs heard")
    for n in names:
        cells = []
        for c in (1, 6, 11):
            b = data[n]["busy"].get(c)
            cells.append(("-" if b is None else f"{b:.0f}%") + ("*" if c == data[n]["cur"] else " "))
        heard = ", ".join(f"{o} {s:.0f}" for o, s in sorted(hears[n].items())) or "none"
        print(f"  {n:5} {cells[0]:>8} {cells[1]:>8} {cells[2]:>8}   {heard}")
    print("  neighbour networks per channel: " + "; ".join(
        f"{n} " + "/".join(str(len(neigh[n][c])) for c in (1, 6, 11)) for n in names))

    def score(plan):
        total = 0
        for n, c in zip(names, plan):
            total += data[n]["busy"].get(c, 100)
        for (a, ca), (b, cb) in itertools.combinations(zip(names, plan), 2):
            if ca == cb:
                s = loud(a, b)
                if s >= TOO_LOUD:
                    return None
                total += 2 * max(0, s - SHARE_FLOOR)   # both APs lose airtime
        return total

    plans = []
    for plan in itertools.product((1, 6, 11), repeat=len(names)):
        s = score(plan)
        if s is not None:
            plans.append((s, plan))
    if not plans:
        print("\nNo plan fits: every pairing of APs is too loud to share a channel.")
        return
    plans.sort()
    current = tuple(data[n]["cur"] for n in names)
    cur_score = score(current)

    print("\nBest plans (busy % added up, plus a cost when two of our APs share a channel; lower is better)")
    for s, plan in plans[:3]:
        mark = "   <- now" if plan == current else ""
        print(f"  {s:5.0f}  " + "  ".join(f"{n}={c}" for n, c in zip(names, plan)) + mark)
    if current not in [p for _, p in plans[:3]]:
        print(f"  {cur_score:5.0f}  now: " + "  ".join(f"{n}={c}" for n, c in zip(names, current))
              if cur_score is not None else "  now: two loud APs share a channel")

    best_s, best = plans[0]
    if cur_score is not None and cur_score - best_s < KEEP_MARGIN:
        print(f"\nKeep the current channels (the best plan gains {cur_score - best_s:.0f} points, under {KEEP_MARGIN}).")
    else:
        moves = [f"{n} {c0}->{c1}" for n, c0, c1 in zip(names, current, best) if c0 != c1]
        print(f"\nSuggested: {', '.join(moves)}. Set wifi_channel_2g in ansible/inventory/hosts.yml, "
              "then make aps LIMIT=<ap>. Re-run this afterwards to compare.")
    print("One run is a snapshot; neighbours' traffic changes through the day.")


if __name__ == "__main__":
    main()
