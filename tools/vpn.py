#!/usr/bin/env python3
"""Admin VPN (WireGuard) keys and device configs. Run through make:

  make vpn-init                  the router's key (once)
  make vpn-client NAME=<peer>    a device's key + its config file (+ QR code)

Where things go (all outside the repo):
  secrets.sops.yaml     vpn_router_private_key, vpn_peer_<name>_public_key,
                        vpn_peer_<name>_psk  (the router needs these; the
                        update runner has a copy of this file)
  vpn-clients.sops.yaml vpn_client_<name>_private_key  (devices only; encrypted
                        to your age key alone, never copied to the runner)
  vpn/<name>.conf       the device's WireGuard config (contains its key)

Peers, addresses, port and endpoint come from private.yml `private_vpn`.
Nothing secret is printed, except the QR code you ask for with QR=1.
Needs Ansible's Python (YAML + cryptography); the Makefile picks it.
"""
import base64
import ipaddress
import json
import os
import subprocess
import sys
import tempfile

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRETS = os.environ.get("HOMENET_SECRETS", os.path.expanduser("~/.config/home-network/secrets.sops.yaml"))
PRIVATE = os.environ.get("HOMENET_PRIVATE", os.path.expanduser("~/.config/home-network/private.yml"))
AGE_KEY = os.environ.get("SOPS_AGE_KEY_FILE", os.path.expanduser("~/.config/sops/age/keys.txt"))
CONF_DIR = os.path.dirname(SECRETS)
CLIENTS = os.path.join(CONF_DIR, "vpn-clients.sops.yaml")
OUT_DIR = os.path.join(CONF_DIR, "vpn")
INVENTORY = os.path.join(REPO, "ansible", "inventory", "group_vars")

os.environ["SOPS_AGE_KEY_FILE"] = AGE_KEY  # macOS sops otherwise looks in ~/Library


def sops_get(path, key):
    if not os.path.exists(path):
        return None
    r = subprocess.run(["sops", "-d", "--extract", f'["{key}"]', path], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def sops_set(path, key, value):
    r = subprocess.run(["sops", "set", path, f'["{key}"]', json.dumps(value)], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"Couldn't write {key} to {os.path.basename(path)} (sops failed).")


def new_private_key():
    raw = X25519PrivateKey.generate().private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return base64.b64encode(raw).decode()


def public_key(private_b64):
    k = X25519PrivateKey.from_private_bytes(base64.b64decode(private_b64))
    raw = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def load_yaml(path):
    with open(path) as f:
        return yaml.safe_load(f) or {}


def ensure_clients_file():
    """Create vpn-clients.sops.yaml encrypted to your age key only."""
    if os.path.exists(CLIENTS):
        return
    r = subprocess.run(["age-keygen", "-y", AGE_KEY], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("Couldn't read your age key (age-keygen -y).")
    recipient = r.stdout.strip()
    old = os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory() as tmp:  # no .sops.yaml here, so only --age applies
            plain = os.path.join(tmp, "vpn-clients.yaml")
            with open(plain, "w") as f:
                f.write("placeholder: x\n")
            r = subprocess.run(["sops", "--encrypt", "--age", recipient, plain],
                               capture_output=True, text=True, cwd=tmp)
            if r.returncode != 0:
                sys.exit("Couldn't create vpn-clients.sops.yaml (sops failed).")
            with open(CLIENTS, "w") as f:
                f.write(r.stdout)
        subprocess.run(["sops", "unset", CLIENTS, '["placeholder"]'], capture_output=True)
    finally:
        os.umask(old)
    print(f"Created {CLIENTS} (encrypted to your age key only; included in make backup).")


def vpn_settings():
    private = load_yaml(PRIVATE)
    vpn = private.get("private_vpn")
    if not vpn:
        sys.exit("private.yml has no private_vpn block (see ansible/private.example.yml).")
    return private, vpn


def cmd_init():
    vpn_settings()
    if sops_get(SECRETS, "vpn_router_private_key"):
        print("Router key already exists (vpn_router_private_key).")
        return
    sops_set(SECRETS, "vpn_router_private_key", new_private_key())
    print("Router key created (vpn_router_private_key in the secrets). Next: make vpn-client NAME=<peer>")


def client_networks(private):
    """The split-tunnel ranges: vpn_client_networks resolved to subnets, plus the VPN."""
    net = load_yaml(os.path.join(INVENTORY, "all", "network.yml"))
    routers = load_yaml(os.path.join(INVENTORY, "routers.yml"))
    mgmt = net["mgmt"]
    subnets = {mgmt["name"]: str(ipaddress.ip_network(f'{mgmt["ipaddr"]}/{mgmt["netmask"]}', strict=False))}
    for n in net.get("networks", []) + private.get("private_networks", []):
        subnets[n["name"]] = f'{n["subnet"]}.0/24'
    out = []
    for name in routers.get("vpn_client_networks", []):
        if name not in subnets:
            sys.exit(f"vpn_client_networks lists '{name}', which isn't a defined network.")
        out.append(subnets[name])
    out.append(f'{private["private_vpn"]["subnet"]}.0/24')
    return out


def cmd_client(name, qr):
    private, vpn = vpn_settings()
    peer = next((p for p in vpn.get("peers", []) if p["name"] == name), None)
    if not peer:
        sys.exit(f"No peer '{name}' in private.yml private_vpn.peers - add it there first.")
    router_key = sops_get(SECRETS, "vpn_router_private_key")
    if not router_key:
        sys.exit("No router key yet: make vpn-init")

    ensure_clients_file()
    key_name = f"vpn_client_{name}_private_key"
    client_key = sops_get(CLIENTS, key_name)
    if not client_key:
        client_key = new_private_key()
        sops_set(CLIENTS, key_name, client_key)
        print(f"{name}: new device key (in vpn-clients.sops.yaml).")
    pub = public_key(client_key)
    if sops_get(SECRETS, f"vpn_peer_{name}_public_key") != pub:
        sops_set(SECRETS, f"vpn_peer_{name}_public_key", pub)
        print(f"{name}: public key stored for the router - run make router to add the device.")
    psk = sops_get(SECRETS, f"vpn_peer_{name}_psk")
    if not psk:
        psk = base64.b64encode(os.urandom(32)).decode()
        sops_set(SECRETS, f"vpn_peer_{name}_psk", psk)

    conf = (
        "[Interface]\n"
        f"# {name} - home admin VPN (generated by make vpn-client)\n"
        f"PrivateKey = {client_key}\n"
        f'Address = {vpn["subnet"]}.{peer["ip"]}/32\n'
        f'DNS = {vpn["subnet"]}.1\n'
        "\n[Peer]\n"
        f"PublicKey = {public_key(router_key)}\n"
        f"PresharedKey = {psk}\n"
        f'Endpoint = {vpn["endpoint"]}:{vpn["port"]}\n'
        f"AllowedIPs = {', '.join(client_networks(private))}\n"
        + (f'PersistentKeepalive = {int(peer["keepalive"])}\n' if peer.get("keepalive") else "")
    )
    os.makedirs(OUT_DIR, mode=0o700, exist_ok=True)
    path = os.path.join(OUT_DIR, f"home-{name}.conf")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(conf)
    print(f"{name}: config written to {path}")

    if qr:
        print("Scan this in the WireGuard app (+ -> Scan from QR code). It contains the device key:")
        r = subprocess.run(
            ["docker", "run", "--rm", "-i", "alpine:3",
             "sh", "-c", "apk add -q --no-progress libqrencode-tools >/dev/null && qrencode -t ansiutf8"],
            input=conf, text=True)
        if r.returncode != 0:
            sys.exit("QR code failed (needs Docker). Copy the .conf file to the device instead.")


def main():
    args = sys.argv[1:]
    if args[:1] == ["init"]:
        cmd_init()
    elif args[:1] == ["client"] and len(args) >= 2 and args[1]:
        cmd_client(args[1], qr="--qr" in args)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
