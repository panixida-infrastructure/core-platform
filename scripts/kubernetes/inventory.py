import json
import os
from ipaddress import IPv4Address
from pathlib import Path
import re
import sys


def verified_addresses(entries, bootstrap=False):
    addresses = []
    keys = set()
    for line in entries.strip().splitlines():
        match = re.fullmatch(r"([0-9.]+) ssh-ed25519 ([A-Za-z0-9+/=]+)", line)
        if not match:
            raise SystemExit("Expected IPv4 ssh-ed25519 BASE64 for each node.")
        try:
            address = str(IPv4Address(match[1]))
        except ValueError:
            raise SystemExit("Invalid SSH host address.") from None
        addresses.append(address)
        keys.add(match[2])
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::add-mask::{address}")
            print(f"::add-mask::{match[2]}")

    if len(set(addresses)) != len(addresses) or len(keys) != len(addresses):
        raise SystemExit("Duplicate SSH address or host key.")
    if len(addresses) != 3 and not (bootstrap and len(addresses) == 1):
        raise SystemExit("Expected verified SSH host keys in node order a, b, c.")
    return addresses


def write_inventory(directory, entries, bootstrap):
    addresses = verified_addresses(entries, bootstrap)
    (directory / "addresses").write_text("\n".join(addresses) + "\n")
    (directory / "known_hosts").write_text(entries.strip() + "\n")
    if bootstrap:
        return

    import yaml

    cluster = yaml.safe_load(Path("kubernetes/k0s/contabo.yaml").read_text())
    hosts = {}
    for node, address, suffix in zip(cluster["spec"]["hosts"], addresses, "abc", strict=True):
        if node["hostname"] != f"panixida-k0s-{suffix}":
            raise SystemExit("Invalid k0s node order.")
        hosts[node["hostname"]] = {"ansible_host": address, "private_address": node["privateAddress"]}
        node["openSSH"]["address"] = address
    (directory / "inventory.yml").write_text(json.dumps({"all": {"hosts": hosts}}))
    (directory / "cluster.yaml").write_text(yaml.safe_dump(cluster))
    cluster["spec"]["hosts"] = cluster["spec"]["hosts"][:1]
    (directory / "first.yaml").write_text(yaml.safe_dump(cluster))


if __name__ == "__main__":
    write_inventory(Path(os.environ["NODE_SSH_DIR"]), os.environ["SSH_KNOWN_HOSTS"], sys.argv[1] == "bootstrap")
