"""Register the private RustFS console in the Contabo realm."""

import json

from keycloak_admin import admin_session, kubectl


ORIGIN = "https://rustfs.contabo.panixida.ru"
POLICIES = {"rustfs-admins": "consoleAdmin", "rustfs-viewers": "readonly"}
MAPPER = {
    "name": "rustfs-policies",
    "protocol": "openid-connect",
    "protocolMapper": "oidc-usermodel-client-role-mapper",
    "config": {
        "usermodel.clientRoleMapping.clientId": "rustfs",
        "claim.name": "rustfs_policies",
        "jsonType.label": "String",
        "multivalued": "true",
        "id.token.claim": "true",
        "access.token.claim": "false",
        "userinfo.token.claim": "false",
    },
}
CLIENT = {
    "clientId": "rustfs",
    "protocol": "openid-connect",
    "enabled": True,
    "publicClient": False,
    "clientAuthenticatorType": "client-secret",
    "standardFlowEnabled": True,
    "directAccessGrantsEnabled": False,
    "implicitFlowEnabled": False,
    "serviceAccountsEnabled": False,
    "fullScopeAllowed": False,
    "redirectUris": [ORIGIN + "/rustfs/admin/v3/oidc/callback/default"],
    "webOrigins": [ORIGIN],
    "attributes": {"core-platform": "rustfs", "pkce.code.challenge.method": "S256"},
    "protocolMappers": [MAPPER],
}


def configure(api):
    query = "clients?clientId=rustfs"
    if not api(query):
        api("clients", "POST", CLIENT)
    client, = api(query)
    path = "clients/" + client["id"]
    current = api(path)
    if not CLIENT["attributes"].items() <= current.get("attributes", {}).items():
        raise SystemExit("Review RustFS ownership and PKCE settings.")
    for key, value in CLIENT.items():
        if key not in ("attributes", "protocolMappers") and current.get(key) != value:
            raise SystemExit(f"Review RustFS client setting {key}.")
    mappers = current.get("protocolMappers", [])
    if (len(mappers) != 1 or mappers[0]["protocolMapper"] != MAPPER["protocolMapper"]
            or not MAPPER["config"].items() <= mappers[0]["config"].items()):
        raise SystemExit("Review the RustFS policy mapper.")

    roles = {role["name"]: role for role in api(path + "/roles")}
    if roles.keys() - set(POLICIES.values()) or any(role.get("composite") for role in roles.values()):
        raise SystemExit("Review unexpected RustFS client roles.")
    for name, policy in POLICIES.items():
        if policy not in roles:
            api(path + "/roles", "POST", {"name": policy})
            roles[policy] = api(path + "/roles/" + policy)
        query = f"groups?search={name}&exact=true"
        if not api(query):
            api("groups", "POST", {"name": name, "attributes": {"core-platform": ["rustfs"]}})
        group, = api(query)
        group_path = "groups/" + group["id"]
        current = api(group_path)
        if current["path"] != "/" + name or current.get("attributes", {}).get("core-platform") != ["rustfs"]:
            raise SystemExit(f"Review ownership of {name}.")
        mapping = group_path + "/role-mappings/" + path
        if not api(mapping):
            api(mapping, "POST", [roles[policy]])
        if [role["id"] for role in api(mapping)] != [roles[policy]["id"]]:
            raise SystemExit(f"Review RustFS roles for {name}.")

    return api(path + "/client-secret")["value"]


if __name__ == "__main__":
    with admin_session("rustfs") as (_, api):
        secret = configure(api)
    kubectl("apply", "--server-side", "--field-manager=rustfs-setup", "-f", "-", data=json.dumps({
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"namespace": "rustfs", "name": "rustfs-keycloak"},
        "stringData": {"client-secret": secret},
    }))
    print("RustFS client and groups ready. Remove the temporary master service client.")
