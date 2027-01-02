"""Reconcile the single user tunnel against the Keycloak membership snapshot."""

from base64 import b64encode
from collections import Counter
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Interface, IPv4Network
import json
import os
from pathlib import Path
from threading import Lock, Thread
import time
from urllib.parse import quote, urlencode


KEYCLOAK = "keycloak.identity.svc:8080"
REALM = "/admin/realms/panixida"
ADMIN = "sync@wgportal.local"
NETWORK = IPv4Network("10.78.0.0/24")
REFRESH_INTERVAL = 20
RETRY_INTERVAL = 2
CYCLE_TIMEOUT = 20
REQUEST_TIMEOUT = 5
PORTAL_TIMEOUT = 8
ATTEMPT_DEADLINE = ContextVar("attempt_deadline", default=None)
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


def request(host, path, auth, method="GET", body=None, content_type="application/json", *,
            allow_missing=False, timeout=REQUEST_TIMEOUT):
    deadline = ATTEMPT_DEADLINE.get()
    if deadline is not None:
        timeout = min(timeout, remaining_time(deadline))
    conn = HTTPConnection(host, timeout=timeout)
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
    timeout = PORTAL_TIMEOUT if ATTEMPT_DEADLINE.get() is not None else REQUEST_TIMEOUT
    return request(host, "/api/v1/" + path, "Basic " + basic, method,
                   json.dumps(body) if body is not None else None, timeout=timeout)


def ensure_interface():
    interfaces = portal("interface/all")
    if interfaces == []:
        prepared = portal("interface/prepare")
        interface = portal("interface/new", "POST", prepared | INTERFACE)
    else:
        interface, = interfaces
    if interface["Disabled"] or any(interface[k] != v for k, v in INTERFACE.items()):
        raise ValueError("Unexpected WireGuard interface configuration")


def reconcile(metrics=None):
    track = metrics.stage if metrics is not None else nullcontext
    with track("portal_interface"):
        ensure_interface()
    with track("portal_users"):
        users = portal("user/all")
    with track("keycloak_membership"):
        allowed = members()
    active = {}
    with track("revoke_users"):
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

    with track("portal_peers"):
        peers = portal("peer/by-interface/wg-users")
    bindings = []
    addresses = set()
    with track("reconcile_peers"):
        for peer in peers:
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


def remaining_time(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


class Metrics:
    def __init__(self):
        self.lock = Lock()
        self.attempts = Counter(success=0, failure=0)
        self.stage_failures = Counter()
        self.stage_seconds = {}

    @contextmanager
    def stage(self, name):
        started = time.monotonic()
        failed = False
        try:
            yield
        except Exception:
            failed = True
            raise
        finally:
            with self.lock:
                self.stage_seconds[name] = time.monotonic() - started
                self.stage_failures[name] += int(failed)

    def attempt(self, outcome):
        with self.lock:
            self.attempts[outcome] += 1

    def render(self, state):
        lines = ["# TYPE wireguard_reconcile_attempts_total counter"]
        with self.lock:
            lines.extend(f'wireguard_reconcile_attempts_total{{outcome="{key}"}} {value}'
                         for key, value in self.attempts.items())
            lines.append("# TYPE wireguard_reconcile_stage_failures_total counter")
            lines.extend(f'wireguard_reconcile_stage_failures_total{{stage="{key}"}} {value}'
                         for key, value in self.stage_failures.items())
            lines.append("# TYPE wireguard_reconcile_stage_duration_seconds gauge")
            lines.extend(f'wireguard_reconcile_stage_duration_seconds{{stage="{key}"}} {value:.6f}'
                         for key, value in self.stage_seconds.items())
        lines.append("# TYPE wireguard_reconcile_snapshot_present gauge")
        try:
            modified = state.stat().st_mtime
        except FileNotFoundError:
            lines.append("wireguard_reconcile_snapshot_present 0")
        else:
            lines.extend((
                "wireguard_reconcile_snapshot_present 1",
                "# TYPE wireguard_reconcile_snapshot_age_seconds gauge",
                f"wireguard_reconcile_snapshot_age_seconds {time.time() - modified:.6f}",
            ))
        return ("\n".join(lines) + "\n").encode()


def refresh(state, metrics):
    deadline = time.monotonic() + CYCLE_TIMEOUT
    token = ATTEMPT_DEADLINE.set(deadline)
    try:
        with metrics.stage("cycle"):
            bindings = reconcile(metrics)
            with metrics.stage("publish"):
                remaining_time(deadline)
                pending = state.with_suffix(".tmp")
                try:
                    pending.write_text("".join(line + "\n" for line in bindings), encoding="utf-8")
                    remaining_time(deadline)
                    pending.replace(state)
                finally:
                    pending.unlink(missing_ok=True)
    except Exception as error:
        metrics.attempt("failure")
        print("VPN reconciliation failed:", error if type(error) is RuntimeError else type(error).__name__)
        return RETRY_INTERVAL
    finally:
        ATTEMPT_DEADLINE.reset(token)
    metrics.attempt("success")
    return REFRESH_INTERVAL


def start_metrics_server(metrics, state):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            payload = metrics.render(state)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", 9090), Handler)
    Thread(target=server.serve_forever, daemon=True).start()


def main():
    state = Path("/access/peers")
    metrics = Metrics()
    start_metrics_server(metrics, state)
    while True:
        time.sleep(refresh(state, metrics))


if __name__ == "__main__":
    main()
