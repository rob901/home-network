#!/usr/bin/env python3
"""Keep the admin VPN's public name pointed at home (Cloudflare DNS).

Runs on admin-services from a systemd timer (roles/admin_services). Each run:
  1. asks Cloudflare's trace page which public IPv4 address home has now;
  2. reads the A record for DDNS_NAME in zone DDNS_ZONE;
  3. creates or updates it if it differs (DNS only - not proxied, since the
     VPN isn't web traffic - with a short TTL so changes spread fast).

Settings (environment): DDNS_NAME, DDNS_ZONE, DDNS_TTL (default 120).
The API token (Zone -> DNS -> Edit, that one zone) comes as the systemd
credential "cloudflare-token"; it is never logged.
Exit 0 = record correct (changed or not); non-zero = something failed.
"""
import ipaddress
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.cloudflare.com/client/v4"
NAME = os.environ.get("DDNS_NAME", "")
ZONE = os.environ.get("DDNS_ZONE", "")
TTL = int(os.environ.get("DDNS_TTL", "120"))


def token():
    cred = os.environ.get("CREDENTIALS_DIRECTORY")
    path = os.path.join(cred, "cloudflare-token") if cred else os.environ.get("DDNS_TOKEN_FILE", "")
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        sys.exit("No Cloudflare token (systemd credential cloudflare-token).")


def public_ipv4():
    """Home's public IPv4, as seen by Cloudflare (1.1.1.1/cdn-cgi/trace)."""
    with urllib.request.urlopen("https://1.1.1.1/cdn-cgi/trace", timeout=10) as r:
        for line in r.read().decode().splitlines():
            if line.startswith("ip="):
                ip = ipaddress.ip_address(line[3:].strip())
                if ip.version == 4 and ip.is_global:
                    return str(ip)
    sys.exit("Couldn't read a public IPv4 address from Cloudflare's trace page.")


def call(tok, method, path, body=None):
    req = urllib.request.Request(API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"Cloudflare API {method} {path.split('?')[0]}: HTTP {e.code}")
    if not d.get("success"):
        sys.exit(f"Cloudflare API {method}: {[x.get('message') for x in d.get('errors', [])]}")
    return d["result"]


def main():
    if not NAME or not ZONE or not NAME.endswith("." + ZONE):
        sys.exit("DDNS_NAME must be a name inside DDNS_ZONE.")
    tok = token()
    ip = public_ipv4()
    zones = call(tok, "GET", f"/zones?name={ZONE}")
    if not zones:
        sys.exit(f"The token can't see zone {ZONE}.")
    zid = zones[0]["id"]
    recs = call(tok, "GET", f"/zones/{zid}/dns_records?type=A&name={NAME}")
    want = {"type": "A", "name": NAME, "content": ip, "ttl": TTL, "proxied": False,
            "comment": "home admin VPN (updated by admin-services)"}
    if not recs:
        call(tok, "POST", f"/zones/{zid}/dns_records", want)
        print("Created the VPN record (DNS only).")
    elif recs[0]["content"] != ip or recs[0].get("proxied") or recs[0].get("ttl") != TTL:
        call(tok, "PUT", f"/zones/{zid}/dns_records/{recs[0]['id']}", want)
        print("Updated the VPN record: home's public address changed.")
    else:
        print("VPN record already correct.")


if __name__ == "__main__":
    main()
