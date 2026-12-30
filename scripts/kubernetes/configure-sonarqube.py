"""Register Contabo SonarQube and configure SAML on the restored instance."""

import argparse
import base64
from getpass import getpass
import http.client
import json
import subprocess
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree

from keycloak_admin import admin_session, kubectl


ORIGIN = "https://sonar.contabo.panixida.ru"
ISSUER = "https://identity.contabo.panixida.ru/realms/panixida"
GROUP = "sonar-administrators"


def mapper(name, field=None):
    config = {"friendly.name": name, "attribute.name": name, "attribute.nameformat": "Basic"}
    if field:
        config["user.attribute"] = field
    else:
        config.update({"full.path": "false", "single": "true"})
    return {
        "name": name,
        "protocol": "saml",
        "protocolMapper": "saml-user-property-mapper" if field else "saml-group-membership-mapper",
        "config": config,
    }


CLIENT = {
    "clientId": "sonarqube",
    "name": "SonarQube",
    "protocol": "saml",
    "enabled": True,
    "publicClient": False,
    "baseUrl": ORIGIN,
    "redirectUris": [ORIGIN + "/oauth2/callback/saml"],
    "attributes": {
        "core-platform": "sonarqube",
        "saml.assertion.signature": "true",
        "saml.server.signature": "true",
        "saml.authnstatement": "true",
        "saml.client.signature": "false",
        "saml.force.post.binding": "true",
        "saml_name_id_format": "username",
    },
    "protocolMappers": [
        mapper("login", "username"), mapper("name", "username"), mapper("email", "email"), mapper("groups"),
    ],
}


def configure(api):
    query = "clients?clientId=sonarqube"
    if not api(query):
        api("clients", "POST", CLIENT)
    client, = api(query)
    current = api("clients/" + client["id"])
    for key, value in CLIENT.items():
        if key not in ("protocolMappers", "attributes") and current.get(key) != value:
            raise SystemExit(f"Check SonarQube client setting {key}.")
    if not CLIENT["attributes"].items() <= current.get("attributes", {}).items():
        raise SystemExit("Check ownership and signing settings of the SonarQube client.")
    mappers = current.get("protocolMappers", [])
    if len(mappers) != len(CLIENT["protocolMappers"]):
        raise SystemExit("Review the SonarQube SAML mappers.")
    for expected in CLIENT["protocolMappers"]:
        actual, = [m for m in mappers if m["name"] == expected["name"]]
        if (actual["protocolMapper"] != expected["protocolMapper"]
                or not expected["config"].items() <= actual["config"].items()):
            raise SystemExit("Review the SonarQube SAML attributes.")

    query = f"groups?search={GROUP}&exact=true"
    if not api(query):
        api("groups", "POST", {"name": GROUP, "attributes": {"core-platform": ["sonarqube"]}})
    group, = api(query)
    current = api("groups/" + group["id"])
    if current["path"] != "/" + GROUP or current.get("attributes", {}).get("core-platform") != ["sonarqube"]:
        raise SystemExit("Check ownership of the SonarQube administrator group.")


def signing_certificate():
    with urlopen(ISSUER + "/protocol/saml/descriptor", timeout=10) as response:
        metadata = ElementTree.fromstring(response.read())
    if metadata.get("entityID") != ISSUER:
        raise SystemExit("Unexpected SAML issuer.")
    path = ".//{*}IDPSSODescriptor/{*}KeyDescriptor[@use='signing']//{*}X509Certificate"
    certificate, = {"".join(n.text.split()) for n in metadata.findall(path)}
    base64.b64decode(certificate, validate=True)
    return certificate


def configure_server(post, certificate):
    settings = {
        "sonar.forceAuthentication": "true",
        "sonar.core.serverBaseURL": ORIGIN,
        "sonar.plugins.risk.consent": "ACCEPTED",
        "sonar.auth.saml.applicationId": CLIENT["clientId"],
        "sonar.auth.saml.providerName": "Keycloak",
        "sonar.auth.saml.providerId": ISSUER,
        "sonar.auth.saml.loginUrl": ISSUER + "/protocol/saml",
        "sonar.auth.saml.certificate.secured": certificate,
        "sonar.auth.saml.user.login": "login",
        "sonar.auth.saml.user.name": "name",
        "sonar.auth.saml.user.email": "email",
        "sonar.auth.saml.group.name": "groups",
        "sonar.auth.saml.signature.enabled": "false",
        "sonar.auth.saml.enabled": "true",
    }
    for key, value in settings.items():
        post("/api/settings/set", {"key": key, "value": value})


def setup_server():
    kubectl("get", "node", "panixida-k0s-a")
    deployment = json.loads(kubectl("-n", "quality", "get", "deployment", "sonarqube", "-o", "json"))
    container, = deployment["spec"]["template"]["spec"]["containers"]
    if {"name": "SONAR_CORE_SERVERBASEURL", "value": ORIGIN} not in container["env"]:
        raise SystemExit("Expected the private Contabo deployment.")
    certificate = signing_certificate()
    password = getpass("Restored SonarQube administrator password: ")
    headers = {
        "Authorization": "Basic " + base64.b64encode(("admin:" + password).encode()).decode(),
        "Content-Type": "application/x-www-form-urlencoded",
    }
    with subprocess.Popen(
        ["kubectl", "-n", "quality", "port-forward", "--address=127.0.0.1", "service/sonarqube", ":9000"],
        stdout=subprocess.PIPE, text=True,
    ) as process:
        try:
            port = int(process.stdout.readline().split("127.0.0.1:")[1].split()[0])

            def post(path, form):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                try:
                    conn.request("POST", path, urlencode(form), headers)
                    status = conn.getresponse().status
                    if status not in (200, 204):
                        raise SystemExit(f"SonarQube rejected {form['key']} (HTTP {status}).")
                finally:
                    conn.close()

            configure_server(post, certificate)
        finally:
            process.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", action="store_true")
    if parser.parse_args().server:
        setup_server()
    else:
        with admin_session("quality") as (_, client_api):
            configure(client_api)
