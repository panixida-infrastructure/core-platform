"""Provision the VPN clients on the existing Contabo realm from a private admin context."""

from getpass import getpass
from http.client import HTTPConnection
import json
import subprocess
from urllib.parse import urlencode


NAMESPACE = "wireguard-portal"
REALM = "/admin/realms/panixida"
CALLBACK = "https://vpn.contabo.panixida.ru/api/v0/auth/login/keycloak/callback"


def kubectl(*args, data=None):
    result = subprocess.run(["kubectl", *args], input=data, text=True, capture_output=True)
    if result.returncode:
        raise SystemExit(f"kubectl {args[0]} failed. Check the private Contabo admin context.")
    return result.stdout


def request(port, path, token, method, body):
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        headers = {"X-Forwarded-Proto": "https"}
        if token:
            headers["Authorization"] = "Bearer " + token
            headers["Content-Type"] = "application/json"
            body = json.dumps(body) if body is not None else None
        else:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body, headers)
        response = conn.getresponse()
        if response.status not in (200, 201, 204):
            raise SystemExit(f"Keycloak {method} failed (HTTP {response.status}).")
        return json.loads(response.read() or b"null")
    finally:
        conn.close()


def configure(api):
    for name in ("vpn-users", "vpn-admins"):
        if not api(f"groups?search={name}&exact=true"):
            api("groups", "POST", {"name": name})
    group, = api("groups?search=vpn-users&exact=true")
    if group["path"] != "/vpn-users":
        raise SystemExit("Expected a top-level vpn-users group.")

    def client(name, settings):
        existing = api("clients?clientId=" + name)
        if not existing:
            api("clients", "POST", {
                "clientId": name, "protocol": "openid-connect", "publicClient": False,
                "enabled": True, "directAccessGrantsEnabled": False, "implicitFlowEnabled": False,
                "fullScopeAllowed": False, "attributes": {"core-platform": "vpn"} | settings.pop("attributes", {}),
                **settings,
            })
            existing = api("clients?clientId=" + name)
        item, = existing
        if item["clientId"] != name or item.get("attributes", {}).get("core-platform") != "vpn":
            raise SystemExit("Refusing to reuse an unrelated Keycloak client.")
        return "clients/" + item["id"]

    portal = client("wireguard-portal", {
        "standardFlowEnabled": True, "serviceAccountsEnabled": False,
        "redirectUris": [CALLBACK],
        "attributes": {"pkce.code.challenge.method": "S256",
                       "post.logout.redirect.uris": "https://vpn.contabo.panixida.ru/"},
        "protocolMappers": [{
            "name": "groups", "protocol": "openid-connect",
            "protocolMapper": "oidc-group-membership-mapper",
            "config": {"claim.name": "groups", "full.path": "true",
                       "id.token.claim": "true", "userinfo.token.claim": "true"},
        }],
    })
    reader = client("wireguard-reader", {"standardFlowEnabled": False, "serviceAccountsEnabled": True})
    scope, = [scope for scope in api("client-scopes") if scope["name"] == "kc-admin-api"]
    api(f"{reader}/default-client-scopes/{scope['id']}", "PUT")
    manager, = api("clients?clientId=realm-management")
    role = api(f"clients/{manager['id']}/roles/view-users")
    account = api(reader + "/service-account-user")
    for source in (reader + "/scope-mappings", f"users/{account['id']}/role-mappings"):
        api(f"{source}/clients/{manager['id']}", "POST", [role])

    return {"group-id": group["id"], "portal": api(portal + "/client-secret")["value"],
            "reader": api(reader + "/client-secret")["value"]}


def verify_reader(port, values):
    form = urlencode({"grant_type": "client_credentials", "client_id": "wireguard-reader",
                      "client_secret": values["reader"]})
    token = request(port, "/realms/panixida/protocol/openid-connect/token", None, "POST", form)
    path = f"{REALM}/groups/{values['group-id']}/members?max=1&briefRepresentation=false"
    request(port, path, token["access_token"], "GET", None)


def main():
    kubectl("get", "node", "panixida-k0s-a")
    kubectl("get", "namespace", NAMESPACE)
    name = input("Temporary master service client ID: ").strip()
    secret = getpass("Temporary service client secret: ")
    with subprocess.Popen(
        ["kubectl", "-n", "identity", "port-forward", "--address=127.0.0.1", "service/keycloak", ":8080"],
        stdout=subprocess.PIPE, text=True,
    ) as forward:
        try:
            port = int(forward.stdout.readline().split("127.0.0.1:")[1].split()[0])
            form = urlencode({"grant_type": "client_credentials", "client_id": name, "client_secret": secret})
            token = request(port, "/realms/master/protocol/openid-connect/token", None, "POST", form)["access_token"]
            values = configure(lambda path, method="GET", body=None:
                               request(port, REALM + "/" + path, token, method, body))
            verify_reader(port, values)
        finally:
            forward.terminate()

    kubectl("apply", "--server-side", "--field-manager=vpn-setup", "-f", "-", data=json.dumps({
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"namespace": NAMESPACE, "name": "wireguard-keycloak"},
        "stringData": values,
    }))
    print("VPN clients ready. Remove the temporary master service client.")


if __name__ == "__main__":
    main()
