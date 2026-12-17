"""ntfy helpers shared by the update runner (admin-services) and the E5's own
updater. Stdlib only.

Messages go to the alert topic; plain FYI messages (priority 2 or lower, no
buttons) go to the info topic when one is set, so the phone can keep those
quiet. Priorities: 5 urgent (failed / internet about to drop), 4 heads-up or
problem, 3 waiting for you, 2 FYI. Buttons (e.g. Postpone) post "<command> <code>"
to the control topic as the `buttons` account; the code is random per alert,
so only a tap on that alert counts - the modem watchdog works the same way.
"""
import base64
import json
import secrets
import time
import urllib.parse
import urllib.request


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

    def publish(self, title, message, priority=3, tags=(), buttons=(), click=None, tries=6):
        """Send an alert. buttons: (label, command) pairs. Returns the alert's
        code (for commands()), or None without buttons. Retries for ~1 min:
        right after a restart the network may still be coming up."""
        topic = self.info if priority <= 2 and not buttons else self.alert
        body = {"topic": topic, "title": title, "message": message,
                "priority": priority, "tags": list(tags)}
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
