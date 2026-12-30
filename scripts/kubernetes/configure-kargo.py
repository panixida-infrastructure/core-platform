"""Register the private Kargo UI in the existing Contabo realm."""

from keycloak_admin import admin_session


ORIGIN = "https://kargo.contabo.panixida.ru"
CLIENT = {
    "clientId": "kargo",
    "protocol": "openid-connect",
    "enabled": True,
    "publicClient": True,
    "standardFlowEnabled": True,
    "directAccessGrantsEnabled": False,
    "implicitFlowEnabled": False,
    "serviceAccountsEnabled": False,
    "fullScopeAllowed": False,
    "redirectUris": [ORIGIN + "/login"],
    "webOrigins": [ORIGIN],
    "attributes": {"core-platform": "kargo", "pkce.code.challenge.method": "S256"},
    "protocolMappers": [{
        "name": "groups",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-group-membership-mapper",
        "config": {"claim.name": "groups", "full.path": "true", "id.token.claim": "true",
                   "access.token.claim": "false", "userinfo.token.claim": "false"},
    }],
}


def configure(api):
    query = "clients?clientId=kargo"
    clients = api(query)
    if not clients:
        api("clients", "POST", CLIENT)
        clients = api(query)
    client, = clients
    current = api("clients/" + client["id"])
    if not CLIENT["attributes"].items() <= current.get("attributes", {}).items():
        raise SystemExit("Review Kargo ownership and PKCE settings.")
    for key, value in CLIENT.items():
        if key not in ("attributes", "protocolMappers") and current.get(key) != value:
            raise SystemExit(f"Review Kargo client setting {key}.")
    mapper, = CLIENT["protocolMappers"]
    matches = [m for m in current.get("protocolMappers", []) if m["name"] == mapper["name"]]
    if (len(matches) != 1 or matches[0]["protocolMapper"] != mapper["protocolMapper"]
            or not mapper["config"].items() <= matches[0]["config"].items()):
        raise SystemExit("Review the Kargo group mapper.")

    for name in ("kargo-admins", "kargo-viewers"):
        query = f"groups?search={name}&exact=true"
        if not api(query):
            api("groups", "POST", {"name": name})
        group, = api(query)
        if group["path"] != "/" + name:
            raise SystemExit(f"Expected a top-level {name} group.")


if __name__ == "__main__":
    with admin_session("kargo") as (_, api):
        configure(api)
    print("Kargo client and groups ready. Remove the temporary master service client.")
