"""Provision the VPN clients on the existing Contabo realm from a private admin context."""

import json
from urllib.parse import urlencode

from keycloak_admin import REALM, admin_session, kubectl, request


NAMESPACE = "wireguard-portal"
CALLBACK = "https://vpn.contabo.panixida.ru/api/v0/auth/login/keycloak/callback"


def configure(api):
    for name in ("vpn-users", "vpn-admins", "vpn-ci"):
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
    group = request(port, f"{REALM}/group-by-path/vpn-ci", token["access_token"], "GET", None)
    path = f"{REALM}/groups/{group['id']}/members?max=1&briefRepresentation=false"
    request(port, path, token["access_token"], "GET", None)


def main():
    with admin_session(NAMESPACE) as (port, api):
        values = configure(api)
        verify_reader(port, values)

    kubectl("apply", "--server-side", "--field-manager=vpn-setup", "-f", "-", data=json.dumps({
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"namespace": NAMESPACE, "name": "wireguard-keycloak"},
        "stringData": values,
    }))
    print("VPN clients ready. Remove the temporary master service client.")


if __name__ == "__main__":
    main()
