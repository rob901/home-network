"""ntfy helpers shared by the update runner (admin-services) and the E5's own
updater. Stdlib only.

Messages go to the alert topic; plain FYI messages (priority 2 or lower, no
buttons) go to the info topic when one is set, so the phone can keep those
quiet. Priorities: 5 urgent (failed / internet about to drop), 4 heads-up or
problem, 3 waiting for you, 2 FYI. Buttons (e.g. Postpone) post "<command> <code>"
to the control topic as the `buttons` account; the code is random per alert,
so only a tap on that alert counts - the modem watchdog works the same way.

An alert with buttons carries an "until-<unix time>" tag: when its question
stops mattering (the update started). The Homenet app then drops it from
"Needs you" and clears the notification.
"""
import base64
import json
import secrets
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

# The buttons on update notices. Accept only answers the question (the update
# goes ahead as planned); Postpone moves it to the same time tomorrow.
ACCEPT_POSTPONE = [("Accept", "accept"), ("Postpone 24 hours", "postpone")]
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def next_at(hhmm, after=None):
    """Unix time of the next hh:mm (local time) after `after` (default now)."""
    after = after or datetime.now()
    h, m = (int(x) for x in hhmm.split(":"))
    t = after.replace(hour=h, minute=m, second=0, microsecond=0)
    return (t if t > after else t + timedelta(days=1)).timestamp()


class Deferral:
    """A weekly run that can be postponed a day at a time. The run's timer
    fires every day; due() says whether today is a run day: the regular
    weekday (run_days, e.g. "Sat") unless it was postponed, or the day it was
    postponed to."""

    def __init__(self, state_dir, run_days, name="deferred.json"):
        self.path = Path(state_dir) / name
        self.days = {DAY_NAMES.index(d) for d in run_days.replace(",", " ").split()}

    def _to(self):
        try:
            return date.fromisoformat(json.loads(self.path.read_text())["to"])
        except (OSError, ValueError, KeyError):
            return None

    def due(self, today=None):
        today = today or date.today()
        to = self._to()
        if to is not None and to < today:   # missed (the host was off): forget it
            self.clear()
            to = None
        if to is not None:
            return to == today
        return today.weekday() in self.days

    def postpone(self, today=None):
        """Move today's run to tomorrow. Returns tomorrow's weekday name."""
        to = (today or date.today()) + timedelta(days=1)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"to": to.isoformat()}))
        return DAY_NAMES[to.weekday()]

    def clear(self):
        self.path.unlink(missing_ok=True)


def _basic(user_pw):
    return "Basic " + base64.b64encode(user_pw.encode()).decode()


def _read(path):
    with open(path) as f:
        return f.read().strip()


class Ntfy:
    def __init__(self, url, alert_topic, control_topic, user, password_file, buttons_auth_file,
                 info_topic=None):
        self.url = url.rstrip("/")
        self.alert, self.control = alert_topic, control_topic
        self.info = info_topic or alert_topic
        self.auth = _basic(f"{user}:{_read(password_file)}")
        self.buttons_auth = _basic(_read(buttons_auth_file))

    def publish(self, title, message, priority=3, tags=(), buttons=(), click=None, tries=6, until=None):
        """Send an alert. buttons: (label, command) pairs. until: unix time
        after which the buttons no longer matter. Returns the alert's code
        (for commands()), or None without buttons. Retries for ~1 min: right
        after a restart the network may still be coming up."""
        topic = self.info if priority <= 2 and not buttons else self.alert
        tags = list(tags) + ([f"until-{int(until)}"] if until else [])
        body = {"topic": topic, "title": title, "message": message,
                "priority": priority, "tags": tags}
        if click:
            body["click"] = click
        code = None
        if buttons:
            code = secrets.token_hex(6)
            body["actions"] = [{"action": "http", "label": label, "url": f"{self.url}/{self.control}",
                                "method": "POST", "headers": {"Authorization": self.buttons_auth},
                                "body": f"{cmd} {code}", "clear": True} for label, cmd in buttons]
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": self.auth, "Content-Type": "application/json"})
        for attempt in range(tries):
            try:
                urllib.request.urlopen(req, timeout=15).read()
                return code
            except OSError as e:
                print(f"ntfy publish failed ({e}); retrying" if attempt + 1 < tries else f"ntfy publish failed: {e}",
                      flush=True)
                time.sleep(10)
        return code

    def commands(self, code, since):
        """Commands posted with this alert's code since `since` (unix time)."""
        if not code:
            return []
        url = f"{self.url}/{self.control}/json?poll=1&since={int(since)}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": self.auth}),
                                        timeout=15) as r:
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
            parts = (m.get("message") or "").split()
            if m.get("event") == "message" and len(parts) == 2 and parts[1] == code:
                out.append(parts[0])
        return out

    def wait_for(self, code, since, command, minutes, every=20):
        """Poll for `minutes`; True as soon as `command` arrives for this code."""
        end = time.time() + minutes * 60
        while True:
            if command in self.commands(code, since):
                return True
            if time.time() >= end:
                return False
            time.sleep(min(every, max(1, end - time.time())))
