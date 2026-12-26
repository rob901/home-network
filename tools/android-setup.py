#!/usr/bin/env python3
"""Set up the Homenet Android app on a phone plugged in over USB.

  make android-setup [SERIAL=<adb serial>]

1. Makes sure Grafana has a read-only service account "android-app" (Viewer).
2. Gives this phone its own token on it, replacing the phone's old one
   (tokens are named after the phone, so each phone can be revoked alone).
3. Sends the ntfy login (user "phone") and the token to the app over adb.
4. Sends the home subnets (the admin Wi-Fi from private.yml, plus any in
   android_home_nets there, e.g. the VPN's later). Off these the app shows
   "Away" and stops connecting. They stay out of the repo and this output.
5. Sends the public relay's private topic (ntfy_relay_topic in the secrets),
   if there is one: away and off the VPN, the app listens there for short
   "connect the VPN" notes and home's heartbeat.

Nothing secret is printed. The app keeps the logins encrypted with a key
that never leaves the phone.
"""
import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

APP = "io.github.rob901.homenet"
SECRETS = os.environ.get("HOMENET_SECRETS", os.path.expanduser("~/.config/home-network/secrets.sops.yaml"))
GRAFANA = os.environ.get("GRAFANA_URL", "http://grafana.home.arpa").rstrip("/")
NTFY = os.environ.get("NTFY_URL", "http://ntfy.home.arpa").rstrip("/")
PRIVATE = os.environ.get("HOMENET_PRIVATE", os.path.expanduser("~/.config/home-network/private.yml"))
ACCOUNT = "android-app"


def secret(key):
    r = subprocess.run(["sops", "-d", "--extract", f'["{key}"]', SECRETS], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"Can't read {key} from the secrets file (sops failed).")
    return r.stdout.strip()


def optional_secret(key):
    r = subprocess.run(["sops", "-d", "--extract", f'["{key}"]', SECRETS], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def home_nets():
    """Admin Wi-Fi subnets (private_networks with an SSID) + android_home_nets, from private.yml."""
    # The Mac's python3 has no YAML module; Ansible's python does.
    try:
        import yaml
        data = yaml.safe_load(open(PRIVATE))
    except ImportError:
        import shutil
        ansible = shutil.which("ansible") or sys.exit("Need Ansible (for its YAML reader): brew install ansible")
        py = open(ansible).readline()[2:].strip()
        r = subprocess.run([py, "-I", "-c", "import json,sys,yaml; print(json.dumps(yaml.safe_load(open(sys.argv[1]))))",
                            PRIVATE], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"Can't read {PRIVATE}")
        data = json.loads(r.stdout)
    nets = [f"{n['subnet']}.0/24" for n in data.get("private_networks") or []
            if n.get("ssid") and n.get("subnet")]
    nets += [str(n) for n in data.get("android_home_nets") or []]
    if not nets:
        sys.exit(f"No home Wi-Fi subnet in {PRIVATE} (private_networks with ssid: true)")
    return ",".join(nets)


def adb(serial, *args, stdin=None):
    cmd = ["adb"] + (["-s", serial] if serial else []) + list(args)
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True)


def pick_phone():
    serial = os.environ.get("SERIAL", "").strip()
    if serial:
        return serial
    lines = adb("", "devices").stdout.splitlines()[1:]
    phones = [l.split()[0] for l in lines if l.strip().endswith("device")]
    if len(phones) != 1:
        sys.exit(f"{len(phones)} phones connected over adb; plug in one, or give SERIAL=...")
    return phones[0]


class Grafana:
    def __init__(self, password):
        self.auth = "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()

    def call(self, method, path, body=None):
        req = urllib.request.Request(
            GRAFANA + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": self.auth, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            sys.exit(f"Grafana {method} {path}: HTTP {e.code}")
        except OSError as e:
            sys.exit(f"Can't reach Grafana at {GRAFANA}: {e}")

    def viewer_account(self):
        found = self.call("GET", f"/api/serviceaccounts/search?query={ACCOUNT}")
        for sa in found.get("serviceAccounts", []):
            if sa.get("name") == ACCOUNT:
                if sa.get("role") != "Viewer":
                    sys.exit(f"Grafana account {ACCOUNT} exists with role {sa.get('role')}, expected Viewer.")
                return sa["id"]
        sa = self.call("POST", "/api/serviceaccounts", {"name": ACCOUNT, "role": "Viewer", "isDisabled": False})
        print(f"Grafana: made the read-only service account {ACCOUNT}")
        return sa["id"]

    def new_token(self, sa_id, name):
        for t in self.call("GET", f"/api/serviceaccounts/{sa_id}/tokens"):
            if t.get("name") == name:
                self.call("DELETE", f"/api/serviceaccounts/{sa_id}/tokens/{t['id']}")
                print(f"Grafana: replaced this phone's old token ({name})")
        return self.call("POST", f"/api/serviceaccounts/{sa_id}/tokens", {"name": name})["key"]


def main():
    serial = pick_phone()
    if APP not in adb(serial, "shell", "pm", "list", "packages", APP).stdout:
        sys.exit("The Homenet app isn't installed on this phone yet: run make android-install first.")
    model = adb(serial, "shell", "getprop", "ro.product.model").stdout.strip() or "phone"
    token_name = f"{model}-{serial[-4:]}"

    nets = home_nets()
    grafana = Grafana(secret("grafana_admin_password"))
    token = grafana.new_token(grafana.viewer_account(), token_name)

    config = {
        "ntfyUrl": NTFY, "ntfyUser": "phone", "ntfyPassword": secret("ntfy_phone_password"),
        "grafanaUrl": GRAFANA, "grafanaToken": token,
        "homeNets": nets,
    }
    relay = optional_secret("ntfy_relay_topic")
    if relay:
        config["relayTopic"] = relay
    config = json.dumps(config)
    # The config goes in on stdin, so it is never on this Mac's command line.
    r = adb(serial, "shell",
            f"am broadcast --include-stopped-packages -a {APP}.SETUP -n {APP}/.SetupReceiver "
            '--es config "$(cat)"', stdin=config)
    result = [l for l in r.stdout.splitlines() if "Broadcast completed" in l]
    print(f"Phone {token_name}: " + (result[0].split("data=", 1)[-1] if result else (r.stdout + r.stderr).strip()))
    print(f"Home networks sent: {len(nets.split(','))} (off these the app shows Away)")
    print("Relay for away from home: " + ("sent" if relay else "none (no ntfy_relay_topic in the secrets)"))


if __name__ == "__main__":
    main()
