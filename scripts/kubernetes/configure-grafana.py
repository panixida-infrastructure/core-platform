"""Register the private Grafana client and access groups in Keycloak."""

import base64
import json
import secrets

from keycloak_admin import admin_session, kubectl


ORIGIN = "https://grafana.contabo.panixida.ru"
GROUPS = ("grafana-admins", "grafana-viewers")
CLIENT = {
    "clientId": "grafana",
    "protocol": "openid-connect",
    "enabled": True,
    "publicClient": False,
    "clientAuthenticatorType": "client-secret",
    "standardFlowEnabled": True,
    "directAccessGrantsEnabled": False,
    "implicitFlowEnabled": False,
    "serviceAccountsEnabled": False,
    "fullScopeAllowed": False,
    "redirectUris": [ORIGIN + "/login/generic_oauth"],
    "webOrigins": [ORIGIN],
    "attributes": {"core-platform": "grafana", "pkce.code.challenge.method": "S256"},
    "protocolMappers": [{
        "name": "groups",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-group-membership-mapper",
        "config": {"claim.name": "groups", "full.path": "true", "id.token.claim": "true",
                   "access.token.claim": "false", "userinfo.token.claim": "true"},
    }],
}


def configure(api, secret):
    if not secret:
        raise SystemExit("Missing Grafana client secret.")
    query = "clients?clientId=grafana"
    clients = api(query)
    if not clients:
        api("clients", "POST", {**CLIENT, "secret": secret})
        clients = api(query)
    client, = clients
    path = "clients/" + client["id"]
    current = api(path)
    if not CLIENT["attributes"].items() <= current.get("attributes", {}).items():
        raise SystemExit("Review Grafana ownership and PKCE settings.")
    for key, value in CLIENT.items():
        if key not in ("attributes", "protocolMappers") and current.get(key) != value:
            raise SystemExit(f"Review Grafana client setting {key}.")
    expected, = CLIENT["protocolMappers"]
    actual, = current.get("protocolMappers", [])
    if (actual["protocolMapper"] != expected["protocolMapper"]
            or not expected["config"].items() <= actual["config"].items()):
        raise SystemExit("Review the Grafana group mapper.")
    if not secrets.compare_digest(api(path + "/client-secret")["value"], secret):
        raise SystemExit("Grafana client secret mismatch.")

    for name in GROUPS:
        query = f"groups?search={name}&exact=true"
        groups = api(query)
        if not groups:
            api("groups", "POST", {"name": name, "attributes": {"core-platform": ["grafana"]}})
            groups = api(query)
        group, = groups
        current = api("groups/" + group["id"])
        if current["path"] != "/" + name or current.get("attributes", {}).get("core-platform") != ["grafana"]:
            raise SystemExit(f"Check ownership of {name}.")


if __name__ == "__main__":
    with admin_session("observability") as (_, client_api):
        data = json.loads(kubectl("-n", "observability", "get", "secret", "grafana-credentials", "-o", "json"))
        configure(client_api, base64.b64decode(data["data"]["oidc"], validate=True).decode())
