"""Reconcile the single user tunnel against the Keycloak membership snapshot."""

from base64 import b64encode
from http.client import HTTPConnection
from ipaddress import IPv4Interface, IPv4Network
import json
import os
from pathlib import Path
import time
from urllib.parse import quote, urlencode


KEYCLOAK = "keycloak.identity.svc:8080"
REALM = "/admin/realms/panixida"
ADMIN = "sync@wgportal.local"
NETWORK = IPv4Network("10.78.0.0/24")
INTERFACE = {
    "Identifier": "wg-users",
    "Mode": "server",
    "ListenPort": 51821,
    "Addresses": ["10.78.0.1/24"],
    "PeerDefNetwork": [str(NETWORK)],
    "PeerDefAllowedIPs": ["10.78.0.1/32"],
    "PeerDefEndpoint": "vpn.contabo.panixida.ru:51821",
    "PeerDefMtu": 1380,
    "PeerDefPersistentKeepalive": 25,
    "CreateDefaultPeer": False,
}


def request(host, path, auth, method="GET", body=None, content_type="application/json", *, allow_missing=False):
    conn = HTTPConnection(host, timeout=5)
    try:
        conn.request(method, path, body, {"Authorization": auth, "Content-Type": content_type})
        response = conn.getresponse()
        if response.status == 204 or (allow_missing and response.status == 404):
            return None
        if response.status != 200:
            raise RuntimeError(f"{host} returned HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def group_members(group_id, auth):
    group = quote(group_id, safe="")
    path = f"{REALM}/groups/{group}/members?briefRepresentation=false"
    users = {}
    while True:
        page = request(KEYCLOAK, f"{path}&first={len(users)}&max=100", auth)
        if not isinstance(page, list):
            raise ValueError("Invalid group page")
        if not page:
            return users
        for user in page:
            if user["id"] in users or type(user["enabled"]) is not bool:
                raise ValueError("Inconsistent group page")
            users[user["id"]] = user["enabled"]


def members():
    form = urlencode({"grant_type": "client_credentials", "client_id": "wireguard-reader",
                      "client_secret": os.environ["READER_SECRET"]})
    token = request(KEYCLOAK, "/realms/panixida/protocol/openid-connect/token", "",
                    "POST", form, "application/x-www-form-urlencoded")["access_token"]
    auth = f"Bearer {token}"
    allowed = {subject: "user" for subject, enabled in group_members(os.environ["GROUP_ID"], auth).items()
               if enabled}
    ci_group = request(KEYCLOAK, f"{REALM}/group-by-path/vpn-ci", auth, allow_missing=True)
    if ci_group is not None:
        for subject, enabled in group_members(ci_group["id"], auth).items():
            if enabled:
                allowed.setdefault(subject, "ci")
            else:
                allowed.pop(subject, None)
    return allowed


def portal(path, method="GET", body=None):
    basic = b64encode(f"{ADMIN}:{os.environ['PORTAL_TOKEN']}".encode()).decode()
    host = os.environ.get("PORTAL_ADDR", "127.0.0.1:8888")
    return request(host, "/api/v1/" + path, "Basic " + basic, method,
                   json.dumps(body) if body is not None else None)


def ensure_interface():
    interfaces = portal("interface/all")
    if interfaces == []:
        prepared = portal("interface/prepare")
        interface = portal("interface/new", "POST", prepared | INTERFACE)
    else:
        interface, = interfaces
    if interface["Disabled"] or any(interface[k] != v for k, v in INTERFACE.items()):
        raise ValueError("Unexpected WireGuard interface configuration")


def reconcile():
    ensure_interface()
    users = portal("user/all")
    allowed = members()
    active = {}
    for user in users:
        subject = user["Identifier"]
        if subject == ADMIN:
            continue
        if "oauth" not in user["AuthSources"]:
            raise ValueError("Unexpected local account")
        if user["Disabled"] or user["Locked"]:
            continue
        access = allowed.get(subject)
        if access and not (access == "ci" and user["IsAdmin"]):
            active[subject] = access
        else:
            portal("user/by-id/" + quote(subject, safe=""), "PUT",
                   user | {"Disabled": True, "DisabledReason": "Keycloak access revoked"})
            print("Disabled a VPN account")

    bindings = []
    addresses = set()
    for peer in portal("peer/by-interface/wg-users"):
        key = peer["Identifier"]
        access = active.get(peer["UserIdentifier"])
        if access is None:
            portal("peer/by-id/" + quote(key, safe=""), "DELETE")
            print("Revoked a VPN key")
        elif not peer["Disabled"]:
            address, = peer["Addresses"]
            ip = IPv4Interface(address).ip
            if ip not in NETWORK or ip in addresses or peer["ExtraAllowedIPs"]:
                raise ValueError("Unexpected peer routes")
            addresses.add(ip)
            bindings.append(f"{key} {ip}/32 {access}")
    return bindings


def main():
    state = Path("/access/peers")
    while True:
        try:
            started = time.monotonic()
            bindings = reconcile()
            if time.monotonic() - started > 20:
                raise TimeoutError
            pending = state.with_suffix(".tmp")
            pending.write_text("".join(line + "\n" for line in bindings))
            pending.replace(state)
        except Exception as error:
            print("VPN reconciliation failed:", error if type(error) is RuntimeError else type(error).__name__)
        time.sleep(20)


if __name__ == "__main__":
    main()
