"""Limit the pilot order to the reviewed VPS and its public key."""

from http.client import HTTPSConnection
import json
import os
import sys
from urllib.parse import urlencode
from uuid import uuid4


NODE = "contabo_instance.node_a"
KEY = "contabo_secret.admin_ssh"
EXPECTED = {
    "display_name": "panixida-k0s-a",
    "product_id": "V154",
    "period": 1,
    "region": "EU",
    "image_id": "f5193fe6-d547-4726-9271-cdb2819833fd",
    "default_user": "admin",
}


def request(host, method, path, headers, body=None):
    connection = HTTPSConnection(host, timeout=20)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise SystemExit(f"Contabo preflight failed (HTTP {response.status}).")
        return json.load(response)
    finally:
        connection.close()


def ensure_instance_absent():
    # A previous order can reach Contabo before OpenTofu persists the instance ID.
    form = urlencode({
        "grant_type": "password",
        "client_id": os.environ["CNTB_OAUTH2_CLIENT_ID"],
        "client_secret": os.environ["CNTB_OAUTH2_CLIENT_SECRET"],
        "username": os.environ["CNTB_OAUTH2_USER"],
        "password": os.environ["CNTB_OAUTH2_PASS"],
    })
    token = request("auth.contabo.com", "POST", "/auth/realms/contabo/protocol/openid-connect/token",
                    {"Content-Type": "application/x-www-form-urlencoded"}, form)["access_token"]
    query = urlencode({"displayName": EXPECTED["display_name"], "size": 1})
    result = request("api.contabo.com", "GET", "/v1/compute/instances?" + query,
                     {"Authorization": "Bearer " + token, "x-request-id": str(uuid4())})
    if result["data"] != [] or result["_pagination"]["totalElements"] != 0:
        raise SystemExit("A matching Contabo instance exists. Check orders and reconcile state before retrying.")


def verify(plan):
    if plan.get("resource_drift"):
        raise SystemExit("Pilot state has drifted. Review it before ordering.")
    managed = [item for item in plan["resource_changes"] if item["mode"] == "managed"]
    changes = {item["address"]: item["change"] for item in managed}
    if len(managed) != 2 or set(changes) != {NODE, KEY}:
        raise SystemExit("Expected only the pilot VPS and SSH key.")
    if all(change["actions"] == ["no-op"] for change in changes.values()):
        return
    if changes[NODE]["actions"] != ["create"] or changes[KEY]["actions"] not in (["create"], ["no-op"]):
        raise SystemExit("Updates, replacements and deletions require separate review.")
    instance = changes[NODE]["after"]
    if any(instance.get(key) != value for key, value in EXPECTED.items()):
        raise SystemExit("The VPS configuration differs from the approved pilot.")
    if changes[KEY]["after"]["type"] != "ssh":
        raise SystemExit("The pilot only accepts an SSH key.")
    # Optional computed attributes may still be unknown in the first plan.
    resources = plan["configuration"]["root_module"]["resources"]
    config = next(item["expressions"] for item in resources if item["address"] == NODE)
    if KEY + ".id" not in config.get("ssh_keys", {}).get("references", []):
        raise SystemExit("Expected the pilot administrator SSH key.")
    if {"add_ons", "license", "root_password", "existing_instance_id", "user_data"} & config.keys():
        raise SystemExit("Unexpected VPS options. Review the configuration.")
    ensure_instance_absent()


if __name__ == "__main__":
    verify(json.load(sys.stdin))
