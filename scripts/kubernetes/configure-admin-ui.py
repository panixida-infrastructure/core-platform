"""Register the two private UIs in the existing Contabo Keycloak realm."""

from keycloak_admin import admin_session


DOMAIN = "contabo.panixida.ru"


def mapper(name, kind, config):
    return {"name": name, "protocol": "openid-connect", "protocolMapper": kind, "config": config}


def client(name, subdomain, callback, groups_full_path):
    origin = f"https://{subdomain}.{DOMAIN}"
    return {
        "clientId": name,
        "protocol": "openid-connect",
        "enabled": True,
        "publicClient": True,
        "standardFlowEnabled": True,
        "directAccessGrantsEnabled": False,
        "implicitFlowEnabled": False,
        "serviceAccountsEnabled": False,
        "fullScopeAllowed": False,
        "redirectUris": [origin + callback],
        "webOrigins": [origin],
        "attributes": {"core-platform": name, "pkce.code.challenge.method": "S256"},
        "protocolMappers": [mapper("groups", "oidc-group-membership-mapper", {
            "claim.name": "groups", "full.path": groups_full_path, "id.token.claim": "true",
            "access.token.claim": "false", "userinfo.token.claim": "false",
        })],
    }


def ensure_client(api, desired):
    name = desired["clientId"]
    query = "clients?clientId=" + name
    entries = api(query)
    if not entries:
        api("clients", "POST", desired)
        entries = api(query)
    entry, = entries
    current = api("clients/" + entry["id"])
    for key, value in desired.items():
        if key not in ("attributes", "protocolMappers") and current.get(key) != value:
            raise SystemExit(f"Review Keycloak client {name} setting {key}.")
    if not desired["attributes"].items() <= current.get("attributes", {}).items():
        raise SystemExit(f"Review Keycloak client {name} ownership and PKCE.")
    for expected in desired["protocolMappers"]:
        matches = [m for m in current["protocolMappers"] if m["name"] == expected["name"]]
        if (len(matches) != 1 or matches[0]["protocolMapper"] != expected["protocolMapper"]
                or not expected["config"].items() <= matches[0]["config"].items()):
            raise SystemExit(f"Review Keycloak client {name} mapper {expected['name']}.")


def ensure_group(api, name, owner):
    query = f"groups?search={name}&exact=true"
    groups = api(query)
    if not groups:
        api("groups", "POST", {"name": name, "attributes": {"core-platform": [owner]}})
        groups = api(query)
    group, = groups
    current = api("groups/" + group["id"])
    if current.get("path") != "/" + name or current.get("attributes", {}).get("core-platform") != [owner]:
        raise SystemExit(f"Review ownership of Keycloak group {name}.")
    return group["id"]


def ensure_realm_admin_role(api, group_id):
    client, = api("clients?clientId=realm-management")
    role = api(f"clients/{client['id']}/roles/realm-admin")
    mappings = f"groups/{group_id}/role-mappings/clients/{client['id']}"
    if not any(current["id"] == role["id"] for current in api(mappings)):
        api(mappings, "POST", [{"id": role["id"], "name": role["name"]}])
    if not any(current["id"] == role["id"] for current in api(mappings)):
        raise SystemExit("Keycloak realm administrator group role is missing.")


def configure(api):
    argocd = client("argocd", "argocd", "/auth/callback", "true")
    argocd["redirectUris"].append(f"https://argocd.{DOMAIN}/pkce/verify")
    ensure_client(api, argocd)
    headlamp = client("headlamp", "k8s", "/oidc-callback", "false")
    headlamp["protocolMappers"].append(mapper("kubernetes", "oidc-audience-mapper", {
        "included.client.audience": "kubernetes",
        "id.token.claim": "true", "access.token.claim": "false",
    }))
    ensure_client(api, headlamp)
    for name, owner in (
        ("argocd-admins", "argocd"),
        ("argocd-viewers", "argocd"),
        ("headlamp-admins", "headlamp"),
        ("headlamp-viewers", "headlamp"),
    ):
        ensure_group(api, name, owner)
    group_id = ensure_group(api, "keycloak-admins", "keycloak")
    ensure_realm_admin_role(api, group_id)
    print("Argo CD and Headlamp clients and Contabo administrator groups verified in Keycloak.")


if __name__ == "__main__":
    with admin_session("argocd") as (_, api):
        configure(api)
