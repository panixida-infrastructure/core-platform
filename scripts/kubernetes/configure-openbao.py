"""Connect the migrated Contabo OpenBao to Keycloak and the local Kubernetes API."""

import argparse
import base64
from getpass import getpass
import json
import re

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


GATEWAY = "telegram-alert-gateway"
GATEWAY_ROLES = {
    "contabo-telegram-gateway": ("observability", "core-platform/telegram-alert-gateway"),
    "contabo-telegram-kargo": (GATEWAY, "core-platform/github"),
}
SONAR_REPOSITORIES = "contabo-sonarqube-repositories"
APPLICATIONS = (
    ("tactical-heroes-api", "tactical_heroes", "tactical-heroes"),
    ("tactical-heroes-admin", "tactical_heroes", "tactical-heroes-admin"),
    ("dotnet-template", "dotnet_template", "dotnet-template"),
)
DATABASE_SUFFIX = {"development": "dev", "production": "prod"}
APPLICATION_ROLES = {
    f"contabo-{project}-{environment}"
    for environment in DATABASE_SUFFIX for _, _, project in APPLICATIONS
} | {f"contabo-{environment}-applications" for environment in DATABASE_SUFFIX}


def publish_ca(namespaces=("secrets", "observability"), *, source="secrets", secret="openbao-tls",
               name="openbao-trust"):
    kubectl("get", "node", "panixida-k0s-a")
    encoded = kubectl("-n", source, "get", "secret", secret, "-o", "jsonpath={.data.ca\\.crt}")
    ca = base64.b64decode(encoded, validate=True).decode()
    if not ca.startswith("-----BEGIN CERTIFICATE-----") or "PRIVATE KEY" in ca:
        raise SystemExit("Expected a CA certificate.")
    for namespace in namespaces:
        kubectl("apply", "--server-side", "--field-manager=openbao-setup", "-f", "-", data=json.dumps({
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": namespace},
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


def verify_timeweb_stopped(context):
    def get(namespace, kind, *args):
        return json.loads(kubectl("--context", context, "-n", namespace, "get", kind, *args, "-o", "json"))

    if get("argocd", "applications.argoproj.io", "core-platform")["metadata"]["name"] != "core-platform":
        raise SystemExit("Expected the Timeweb Argo CD root.")
    deployment = get("observability", "deployment", GATEWAY)
    status = deployment["status"]
    if (deployment["spec"].get("replicas") != 0 or status.get("replicas", 0) != 0
            or status.get("observedGeneration") != deployment["metadata"]["generation"]):
        raise SystemExit("Wait for the Timeweb gateway to scale to zero.")
    selector = ",".join(f"{k}={v}" for k, v in deployment["spec"]["selector"]["matchLabels"].items())
    if not selector or get("observability", "pods", "-l", selector)["items"]:
        raise SystemExit("Wait for the last Timeweb gateway pod to terminate.")
    config = get(GATEWAY, "projectconfig.kargo.akuity.io", GATEWAY)
    if any(p.get("autoPromotionEnabled") for p in config["spec"]["promotionPolicies"]):
        raise SystemExit("Disable Timeweb auto-promotion first.")
    for promotion in get(GATEWAY, "promotions.kargo.akuity.io")["items"]:
        if promotion.get("status", {}).get("phase") not in {"Succeeded", "Aborted", "Failed", "Errored"}:
            raise SystemExit("Wait for the active Timeweb promotion to finish.")


def verify_gateway_database():
    postgres = kubectl("-n", "postgresql", "get", "cluster.postgresql.cnpg.io", "postgres",
                       "-o", "jsonpath={.status.currentPrimary}")
    result = kubectl("-n", "postgresql", "exec", postgres, "-c", "postgres", "--",
                     "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", "telegram_alert_gateway", "-c",
                     "SELECT pg_get_userbyid(datdba) = 'telegram_alert_gateway' AND NOT EXISTS "
                     "(SELECT FROM public.notifications WHERE delivery_status IN ('Pending', 'Processing')) "
                     "FROM pg_database WHERE datname = current_database()")
    if result.strip() != "t":
        raise SystemExit("Check the restored gateway database owner and pending deliveries.")


def configure_gateway(write):
    for role, (namespace, path) in GATEWAY_ROLES.items():
        write(f"sys/policies/acl/{role}", {
            "policy": "\n".join('path "secret/data/' + key + '" { capabilities = ["read"] }'
                                for key in (path, "applications/dotnet-template/registry")),
        })
        write(f"auth/kubernetes/role/{role}", {
            "bound_service_account_names": [GATEWAY + "-external-secrets"],
            "bound_service_account_namespaces": [namespace],
            "audience": "openbao", "token_policies": [role],
            "token_ttl": "10m", "token_max_ttl": "10m",
        })


def configure_sonar_repositories(write):
    paths = ("core-platform/github-provisioner", "core-platform/sonarqube")
    write(f"sys/policies/acl/{SONAR_REPOSITORIES}", {
        "policy": "\n".join(f'path "secret/data/{path}" {{ capabilities = ["read"] }}' for path in paths),
    })
    write(f"auth/kubernetes/role/{SONAR_REPOSITORIES}", {
        "bound_service_account_names": ["sonarqube-repository-sync"],
        "bound_service_account_namespaces": ["wireguard-portal"],
        "audience": "openbao", "token_policies": [SONAR_REPOSITORIES],
        "token_ttl": "10m", "token_max_ttl": "10m",
    })


def verify_application_stop(context, environment):
    def get(namespace, kind, *args):
        return json.loads(kubectl("--context", context, "-n", namespace, "get", kind, *args, "-o", "json"))

    get("argocd", "applications.argoproj.io", "core-platform")
    for release, _, project in APPLICATIONS:
        namespace = f"{project}-{environment}"
        app = get("argocd", "applications.argoproj.io", namespace)
        if app["spec"]["syncPolicy"].get("automated", {}).get("enabled") is not False:
            raise SystemExit(f"Disable Timeweb auto-sync for {namespace}.")
        phase = app.get("status", {}).get("operationState", {}).get("phase")
        if app.get("operation") or phase in {"Running", "Terminating"}:
            raise SystemExit(f"Wait for the Timeweb sync in {namespace} to finish.")
        deployment = get(namespace, "deployment", f"{release}-{environment}-application")
        status = deployment.get("status", {})
        if (deployment["spec"]["replicas"] or status.get("replicas", 0)
                or status.get("observedGeneration") != deployment["metadata"]["generation"]):
            raise SystemExit(f"Wait for the Timeweb pods in {namespace} to terminate.")
        selector = f"app.kubernetes.io/instance={release}-{environment}"
        pods = get(namespace, "pods", "-l", selector)["items"]
        if any(pod.get("status", {}).get("phase") not in {"Succeeded", "Failed"} for pod in pods):
            raise SystemExit(f"Wait for Timeweb application and migration pods in {namespace} to terminate.")
        config = get(project, "projectconfig.kargo.akuity.io", project)
        policies = config["spec"]["promotionPolicies"]
        if not any(p["stageSelector"].get("name") == environment and not p.get("autoPromotionEnabled")
                   for p in policies):
            raise SystemExit(f"Disable Timeweb {environment} auto-promotion for {project}.")
        for promotion in get(project, "promotions.kargo.akuity.io")["items"]:
            if (promotion["spec"].get("stage") == environment
                    and promotion.get("status", {}).get("phase") not in {"Succeeded", "Aborted", "Failed", "Errored"}):
                raise SystemExit(f"Wait for the Timeweb {environment} promotion in {project}.")


def verify_application_configuration(operator, environment):
    for app, database, project in APPLICATIONS:
        namespace = f"{project}-{environment}"
        database = f"{database}_{DATABASE_SUFFIX[environment]}"
        path = f"applications/{app}/contabo-{environment}"
        settings = json.loads(operator("kv", "get", "-format=json", f"secret/{path}"))["data"]["data"]
        connection = settings.get("ConnectionStrings__PostgreSqlConnectionString", "")
        host = r"postgres-rw\.postgresql\.svc(?:\.cluster\.local)?"
        if (not re.search(rf"(?:^|;)\s*Host\s*=\s*{host}\s*(?:;|$)", connection, re.IGNORECASE)
                or not re.search(rf"(?:^|;)\s*Database\s*=\s*{database}\s*(?:;|$)", connection, re.IGNORECASE)):
            raise SystemExit(f"Check the Contabo PostgreSQL destination for {namespace}.")
        if app == "tactical-heroes-api":
            if settings.get("FileManager__AWS__ServiceURL", "").rstrip("/") != "https://s3.panixida.ru":
                raise SystemExit("Check the Tactical Heroes RustFS endpoint.")
            required = (
                "FileManager__S3Storage__AccessKey",
                "FileManager__S3Storage__SecretKey",
                "Identity__Provider__SigningCertificates__0__PfxBase64",
                "Identity__Provider__EncryptionCertificates__0__PfxBase64",
            )
            if any(not settings.get(key) for key in required):
                raise SystemExit("Check the Tactical Heroes RustFS and OAuth settings.")


def configure_application_valkey(operator, environment):
    namespace = f"tactical-heroes-{environment}"
    encoded = kubectl("-n", "valkey", "get", "secret", "valkey-credentials", "-o",
                      f"jsonpath={{.data.{namespace}}}")
    password = base64.b64decode(encoded, validate=True).decode()
    if not re.fullmatch(r"[a-f0-9]{64}", password):
        raise SystemExit(f"Wait for the {environment} Valkey ACL credentials.")
    publish_ca((namespace,), source="valkey", secret="valkey-cluster-tls", name="valkey-trust")
    operator("kv", "put", f"secret/applications/tactical-heroes-api/contabo-{environment}-valkey", "-",
             body={"password": password})


def configure_applications(write, environment):
    paths = {
        f"{project}-{environment}": (f"applications/{app}/contabo-{environment}", f"applications/{app}/registry")
        for app, _, project in APPLICATIONS
    }
    paths[f"{environment}-applications"] = ("core-platform/github", *(keys[1] for keys in paths.values()))
    paths[f"tactical-heroes-{environment}"] += (f"applications/tactical-heroes-api/contabo-{environment}-valkey",)
    for namespace, keys in paths.items():
        role = "contabo-" + namespace
        write(f"sys/policies/acl/{role}", {
            "policy": "\n".join(f'path "secret/data/{key}" {{ capabilities = ["read"] }}' for key in keys),
        })
        write(f"auth/kubernetes/role/{role}", {
            "bound_service_account_names": ["openbao-reader"],
            "bound_service_account_namespaces": [namespace],
            "audience": "openbao", "token_policies": [role],
            "token_ttl": "10m", "token_max_ttl": "10m",
        })


def check_roles(roles):
    allowed = {"contabo-observability", SONAR_REPOSITORIES, *GATEWAY_ROLES, *APPLICATION_ROLES}
    if "contabo-observability" not in roles or set(roles) - allowed:
        raise SystemExit("Review restored Kubernetes auth roles before granting TokenReview.")


def enable_token_review(roles):
    check_roles(roles)
    kubectl("apply", "--server-side", "--field-manager=openbao-setup", "-f", "-", data=json.dumps({
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRoleBinding",
        "metadata": {"name": "openbao-token-review"},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole",
                    "name": "openbao-token-review"},
        "subjects": [{"kind": "ServiceAccount", "name": "openbao", "namespace": "secrets"}],
    }))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    migration = parser.add_mutually_exclusive_group()
    migration.add_argument("--telegram-from-timeweb", metavar="CONTEXT")
    migration.add_argument("--sonar-repositories", action="store_true")
    migration.add_argument("--development-from-timeweb", metavar="CONTEXT")
    migration.add_argument("--production-from-timeweb", metavar="CONTEXT")
    args = parser.parse_args()
    application_timeweb = args.production_from_timeweb or args.development_from_timeweb
    environment = "production" if args.production_from_timeweb else "development"
    if args.telegram_from_timeweb:
        verify_timeweb_stopped(args.telegram_from_timeweb)
        verify_gateway_database()
        publish_ca(("observability", GATEWAY))
    elif args.sonar_repositories:
        publish_ca(("wireguard-portal",))
    elif application_timeweb:
        verify_application_stop(application_timeweb, environment)
        kubectl("get", "node", "panixida-k0s-a")
    else:
        publish_ca()
        with admin_session("secrets") as (_, api):
            secret = configure(api)
    token = getpass("OpenBao operator token: ")

    def operator(*args, body=None):
        return kubectl("-n", "secrets", "exec", "-i", "openbao-0", "--", "sh", "-ec",
                       'IFS= read -r BAO_TOKEN; export BAO_TOKEN; exec bao "$@"', "sh", *args,
                       data=token + "\n" + (json.dumps(body) if body is not None else ""))

    def write(path, body):
        operator("write", path, "-", body=body)

    if args.telegram_from_timeweb:
        check_roles(json.loads(operator("list", "-format=json", "auth/kubernetes/role")))
        verify_timeweb_stopped(args.telegram_from_timeweb)
        configure_gateway(write)
        print("Telegram gateway and Kargo access configured.")
    elif args.sonar_repositories:
        configure_sonar_repositories(write)
        print("SonarQube repository sync access configured.")
    elif application_timeweb:
        check_roles(json.loads(operator("list", "-format=json", "auth/kubernetes/role")))
        verify_application_configuration(operator, environment)
        verify_application_stop(application_timeweb, environment)
        namespaces = tuple(f"{project}-{environment}" for _, _, project in APPLICATIONS)
        publish_ca((*namespaces, f"{environment}-applications"))
        configure_application_valkey(operator, environment)
        configure_applications(write, environment)
        print(f"{environment.capitalize()} application and Kargo access configured.")
    else:
        configure_auth(write, secret)
        enable_token_review(json.loads(operator("list", "-format=json", "auth/kubernetes/role")))
        print("OpenBao authentication ready. Remove the temporary master service client.")
