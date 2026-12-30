"""Access the Contabo realm through a private kubectl context."""

from contextlib import contextmanager
from getpass import getpass
from http.client import HTTPConnection
import json
import subprocess
from urllib.parse import urlencode


REALM = "/admin/realms/panixida"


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


@contextmanager
def admin_session(namespace):
    kubectl("get", "node", "panixida-k0s-a")
    kubectl("get", "namespace", namespace)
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

            def api(path, method="GET", body=None):
                return request(port, REALM + "/" + path, token, method, body)

            yield port, api
        finally:
            forward.terminate()
