"""Publish repository WireGuard profiles using the existing Portal and GitHub App."""

import ipaddress
import json
import os
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from reconcile import INTERFACE, NETWORK, members, portal


INTERFACE_ID = INTERFACE["Identifier"]
SECRET = "WIREGUARD_CONFIG"
DNS_IP = str(ipaddress.IPv4Interface(INTERFACE["Addresses"][0]).ip)
SONAR_HOST = "sonar.contabo.panixida.ru"
ENDPOINT = "wg.contabo.panixida.ru:51821"


def secret_timestamp(repository):
    request = Request(f"https://api.github.com/repos/{repository}/actions/secrets/{SECRET}", headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)["updated_at"]
    except HTTPError as error:
        if error.code == 404:
            return None
        raise RuntimeError(f"GitHub secret lookup returned HTTP {error.code}") from None


def ci_owner():
    allowed = members()
    candidates = [user["Identifier"] for user in portal("user/all")
                  if allowed.get(user["Identifier"]) == "ci"
                  and "oauth" in user["AuthSources"]
                  and not (user["IsAdmin"] or user["Disabled"] or user["Locked"])]
    if len(candidates) != 1:
        raise RuntimeError("Expected one active non-admin Portal user in /vpn-ci only")
    return candidates[0]


def config(peer, server_key, owner):
    address, = peer["Addresses"]
    ip = ipaddress.IPv4Interface(address).ip
    if (peer["UserIdentifier"] != owner or peer["InterfaceIdentifier"] != INTERFACE_ID
            or peer["Mode"] != "client" or peer["Disabled"] or peer.get("ExpiresAt")
            or peer["ExtraAllowedIPs"] or ip not in NETWORK
            or ip in (NETWORK.network_address, NETWORK.broadcast_address, ipaddress.IPv4Address(DNS_IP))):
        raise RuntimeError("The WireGuard peer is outside the SonarQube VPN policy")

    private_key = peer["PrivateKey"]
    preshared_key = peer["PresharedKey"]
    keys = (private_key, server_key, preshared_key) if preshared_key else (private_key, server_key)
    if not all(re.fullmatch(r"[A-Za-z0-9+/]{43}=", key) for key in keys):
        raise RuntimeError("The WireGuard peer has invalid key fields")
    lines = [
        "[Interface]",
        f"PrivateKey = {private_key}",
        f"Address = {ip}/32",
        f"MTU = {INTERFACE['PeerDefMtu']}",
        f"PostUp = resolvectl dns %i {DNS_IP}; resolvectl domain %i ~{SONAR_HOST}",
        "",
        "[Peer]",
        f"PublicKey = {server_key}",
        f"Endpoint = {ENDPOINT}",
        f"AllowedIPs = {DNS_IP}/32",
        f"PersistentKeepalive = {INTERFACE['PeerDefPersistentKeepalive']}",
    ]
    if preshared_key:
        lines.append(f"PresharedKey = {preshared_key}")
    return "\n".join(lines) + "\n"


def publish(repository, profile):
    result = subprocess.run(["gh", "secret", "set", SECRET, "--repo", repository],
                            input=profile, text=True, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=False)
    if result.returncode != 0:
        raise RuntimeError("GitHub rejected the WireGuard secret update")


def retry_lookup(lookup, *args):
    for attempt in range(1, 4):
        try:
            return lookup(*args)
        except (TimeoutError, URLError) as error:
            cause = error.reason if isinstance(error, URLError) else error
            if attempt == 3 or not isinstance(cause, TimeoutError):
                raise
            print("Retrying WireGuard profile lookup after a timeout", file=sys.stderr)
            time.sleep(attempt)


def reconcile(repository, repository_id):
    owner = retry_lookup(ci_owner)
    marker = f"sonarqube-repository:{repository_id}"
    peers = retry_lookup(portal, f"peer/by-interface/{INTERFACE_ID}")
    matches = [peer for peer in peers if peer.get("Notes", "").split(" ", 1)[0] == marker]
    if len(matches) > 1:
        raise RuntimeError("Multiple WireGuard peers claim the same repository")
    peer = matches[0] if matches else None
    timestamp = retry_lookup(secret_timestamp, repository)

    if timestamp is not None:
        if peer and peer["Notes"] == f"{marker} {timestamp}":
            server_key = retry_lookup(portal, f"interface/by-id/{INTERFACE_ID}")["PublicKey"]
            config(peer, server_key, owner)
            print(f"Kept existing WireGuard profile for {repository}")
        else:
            print(f"::warning::Kept repository WireGuard secret without a matching Portal record for {repository}")
        return

    if peer is None:
        prepared = portal(f"peer/prepare/{INTERFACE_ID}") | {
            "Notes": marker,
            "DisplayName": repository[:64],
            "UserIdentifier": owner,
        }
        peer = portal("peer/new", "POST", prepared)

    server_key = retry_lookup(portal, f"interface/by-id/{INTERFACE_ID}")["PublicKey"]
    profile = config(peer, server_key, owner)
    if retry_lookup(secret_timestamp, repository) is not None:
        raise RuntimeError("The repository WireGuard secret appeared during provisioning")
    publish(repository, profile)
    timestamp = retry_lookup(secret_timestamp, repository)
    if not timestamp:
        raise RuntimeError("The new repository WireGuard secret is not visible on GitHub")
    portal("peer/by-id/" + quote(peer["Identifier"], safe=""), "PUT", peer | {"Notes": f"{marker} {timestamp}"})
    print(f"Published repository WireGuard profile for {repository}")


if __name__ == "__main__":
    repository, repository_id = sys.argv[1:]
    try:
        reconcile(repository, repository_id)
    except RuntimeError as error:
        sys.exit(f"::error::{error}")
    except Exception as error:
        sys.exit(f"::error::WireGuard provisioning failed ({type(error).__name__})")
