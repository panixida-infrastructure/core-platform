"""Connect the migrated Contabo OpenBao to Keycloak and the local Kubernetes API."""

import base64
from getpass import getpass
import json

from keycloak_admin import admin_session, kubectl


ORIGIN = "https://secrets.contabo.panixida.ru"
ISSUER = "https://identity.contabo.panixida.ru/realms/panixida"
GROUP = "openbao-admins"
REDIRECTS = [ORIGIN + "/ui/vault/auth/oidc/oidc/callback", "http://localhost:8250/oidc/callback"]
MAPPER = {
    "name": "groups",
    "protocol": "openid-connect",
    "protocolMapper": "oidc-group-membership-mapper",
    "config": {"claim.name": "groups", "full.path": "true", "id.token.claim": "true",
               "access.token.claim": "false", "userinfo.token.claim": "false"},
}
CLIENT = {
    "clientId": "openbao",
    "protocol": "openid-connect",
    "enabled": True,
    "publicClient": False,
    "clientAuthenticatorType": "client-secret",
    "standardFlowEnabled": True,
    "directAccessGrantsEnabled": False,
    "implicitFlowEnabled": False,
    "serviceAccountsEnabled": False,
    "fullScopeAllowed": False,
    "redirectUris": REDIRECTS,
    "webOrigins": [ORIGIN],
    "attributes": {"core-platform": "openbao"},
    "protocolMappers": [MAPPER],
}


def configure(api):
    query = "clients?clientId=openbao"
    if not api(query):
        api("clients", "POST", CLIENT)
    client, = api(query)
    path = "clients/" + client["id"]
    current = api(path)
    if current.get("attributes", {}).get("core-platform") != "openbao":
        raise SystemExit("Review ownership of the OpenBao client.")
    for key, value in CLIENT.items():
        if key not in ("attributes", "protocolMappers", "redirectUris") and current.get(key) != value:
            raise SystemExit(f"Review OpenBao client setting {key}.")
    if set(current.get("redirectUris", [])) != set(REDIRECTS):
        raise SystemExit("Review OpenBao redirect URIs.")
    mappers = current.get("protocolMappers", [])
    if (len(mappers) != 1 or mappers[0]["protocolMapper"] != MAPPER["protocolMapper"]
            or not MAPPER["config"].items() <= mappers[0]["config"].items()):
        raise SystemExit("Review the OpenBao group mapper.")

    query = f"groups?search={GROUP}&exact=true"
    if not api(query):
        api("groups", "POST", {"name": GROUP, "attributes": {"core-platform": ["openbao"]}})
    group, = api(query)
    current = api("groups/" + group["id"])
    if current["path"] != "/" + GROUP or current.get("attributes", {}).get("core-platform") != ["openbao"]:
        raise SystemExit("Review ownership of the OpenBao admin group.")
    return api(path + "/client-secret")["value"]


def publish_ca():
    kubectl("get", "node", "panixida-k0s-a")
    encoded = kubectl("-n", "secrets", "get", "secret", "openbao-tls", "-o", "jsonpath={.data.ca\\.crt}")
    ca = base64.b64decode(encoded, validate=True).decode()
    if not ca.startswith("-----BEGIN CERTIFICATE-----") or "PRIVATE KEY" in ca:
        raise SystemExit("Expected the OpenBao CA certificate.")
    for namespace in ("secrets", "observability"):
        kubectl("apply", "--server-side", "--field-manager=openbao-setup", "-f", "-", data=json.dumps({
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": "openbao-trust", "namespace": namespace},
            "data": {"ca.crt": ca},
        }))


def configure_auth(write, client_secret):
    write("auth/oidc/role/platform-admin", {
        "role_type": "oidc", "user_claim": "sub", "groups_claim": "groups",
        "bound_claims": {"groups": ["/" + GROUP]},
        "token_policies": ["platform-admin"], "token_ttl": "1h", "token_max_ttl": "1h",
        "oidc_scopes": ["profile", "email"], "allowed_redirect_uris": REDIRECTS,
    })
    write("auth/oidc/config", {
        "oidc_discovery_url": ISSUER, "oidc_client_id": CLIENT["clientId"],
        "oidc_client_secret": client_secret, "default_role": "platform-admin",
    })
    write("auth/kubernetes/config", {
        "kubernetes_host": "https://kubernetes.default.svc:443", "disable_local_ca_jwt": False,
    })
    write("sys/policies/acl/contabo-observability", {
        "policy": 'path "secret/data/core-platform/observability" { capabilities = ["read"] }',
    })
    write("auth/kubernetes/role/contabo-observability", {
        "bound_service_account_names": ["observability-external-secrets"],
        "bound_service_account_namespaces": ["observability"],
        "audience": "openbao", "token_policies": ["contabo-observability"],
        "token_ttl": "10m", "token_max_ttl": "10m",
    })


def enable_token_review(roles):
    if roles != ["contabo-observability"]:
        raise SystemExit("Review restored Kubernetes auth roles before granting TokenReview.")
    kubectl("apply", "--server-side", "--field-manager=openbao-setup", "-f", "-", data=json.dumps({
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRoleBinding",
        "metadata": {"name": "openbao-token-review"},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole",
                    "name": "openbao-token-review"},
        "subjects": [{"kind": "ServiceAccount", "name": "openbao", "namespace": "secrets"}],
    }))


if __name__ == "__main__":
    publish_ca()
    with admin_session("secrets") as (_, api):
        secret = configure(api)
    token = getpass("OpenBao operator token: ")

    def operator(*args, body=None):
        return kubectl("-n", "secrets", "exec", "-i", "openbao-0", "--", "sh", "-ec",
                       'IFS= read -r BAO_TOKEN; export BAO_TOKEN; exec bao "$@"', "sh", *args,
                       data=token + "\n" + (json.dumps(body) if body is not None else ""))

    configure_auth(lambda path, body: operator("write", path, "-", body=body), secret)
    enable_token_review(json.loads(operator("list", "-format=json", "auth/kubernetes/role")))
    print("OpenBao authentication ready. Remove the temporary master service client.")
