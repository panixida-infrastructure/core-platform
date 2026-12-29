from http.client import HTTPSConnection
import json
import os
import sys
from urllib.parse import urlencode
from uuid import uuid4


NODE = "contabo_instance.node"
NODES = {f'{NODE}["{suffix}"]': f"panixida-k0s-{suffix}" for suffix in "abc"}
KEY = "contabo_secret.admin_ssh"
EXPECTED = {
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


def ensure_instance_absent(name):
    form = urlencode({
        "grant_type": "password",
        "client_id": os.environ["CNTB_OAUTH2_CLIENT_ID"],
        "client_secret": os.environ["CNTB_OAUTH2_CLIENT_SECRET"],
        "username": os.environ["CNTB_OAUTH2_USER"],
        "password": os.environ["CNTB_OAUTH2_PASS"],
    })
    token = request("auth.contabo.com", "POST", "/auth/realms/contabo/protocol/openid-connect/token",
                    {"Content-Type": "application/x-www-form-urlencoded"}, form)["access_token"]
    query = urlencode({"displayName": name, "size": 1})
    result = request("api.contabo.com", "GET", "/v1/compute/instances?" + query,
                     {"Authorization": "Bearer " + token, "x-request-id": str(uuid4())})
    if result["data"] != [] or result["_pagination"]["totalElements"] != 0:
        raise SystemExit("A matching Contabo instance exists. Check orders and reconcile state before retrying.")


def check_refresh(item):
    address = item.get("address")
    change = item.get("change", {})
    before = change.get("before") or {}
    after = change.get("after") or {}
    fields = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    moved = address == 'contabo_instance.node["a"]' and item.get("previous_address") == "contabo_instance.node_a"
    if moved and change.get("actions") == ["no-op"] and not fields:
        print("OpenTofu moved node a without modifying the instance.")
        return
    allowed = {"status", "created_date"}
    if not before.get("add_ons") and after.get("add_ons") == [{"id": "1501", "quantity": 1}]:
        allowed.add("add_ons")
    if (address in {*NODES, "contabo_instance.node_a"} and change.get("actions") == ["update"]
            and before.get("id") and before["id"] == after.get("id") and after.get("status") == "running"
            and set(fields) <= allowed):
        print("Refreshed provider metadata:", ", ".join(fields))
        return
    raise SystemExit(f"Unexpected drift ({change.get('actions')}): " + ", ".join(fields))


def verify(plan):
    for item in plan.get("resource_drift", []):
        check_refresh(item)
    managed = [item for item in plan["resource_changes"] if item["mode"] == "managed"]
    changes = {item["address"]: item["change"] for item in managed}
    if len(managed) != len(NODES) + 1 or set(changes) != {*NODES, KEY}:
        raise SystemExit("Expected exactly three VPS instances and the SSH key.")
    if changes[KEY]["actions"] != ["no-op"] or changes[KEY]["after"]["type"] != "ssh":
        raise SystemExit("The existing SSH key must remain unchanged.")
    resources = plan["configuration"]["root_module"]["resources"]
    config = next(item["expressions"] for item in resources if item["address"] == NODE)
    if KEY + ".id" not in config.get("ssh_keys", {}).get("references", []):
        raise SystemExit("Expected the cluster administrator SSH key.")
    if {"add_ons", "license", "root_password", "existing_instance_id", "user_data"} & config.keys():
        raise SystemExit("Unexpected VPS options. Review the configuration.")
    orders = []
    for address, name in NODES.items():
        change = changes[address]
        if change["actions"] == ["no-op"]:
            if change["after"]["display_name"] != name:
                raise SystemExit("Unexpected node identity.")
            continue
        if change["actions"] != ["create"] or name == "panixida-k0s-a":
            raise SystemExit("Only creation of nodes b and c is allowed.")
        expected = dict(EXPECTED, display_name=name, ssh_keys=[int(changes[KEY]["after"]["id"])])
        different = [k for k, v in expected.items() if change["after"].get(k) != v]
        if different:
            raise SystemExit("Unexpected VPS configuration: " + ", ".join(different))
        orders.append(name)

    for name in orders:
        ensure_instance_absent(name)
        print(f"Create {name}: Cloud VPS 6, EU, Ubuntu 26.04, monthly.")
    print(f"Plan: {len(orders)} to add, 0 to change, 0 to destroy. Node a and SSH key unchanged.")


if __name__ == "__main__":
    verify(json.load(sys.stdin))
