"""Plan DNS independently and hand off the existing Timeweb records without recreating them."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
DNS = ROOT / "opentofu/envs/dns"
PRODUCTION = DNS.parent / "production"
sys.path.insert(0, str(ROOT / "scripts/kubernetes"))
from inventory import verified_addresses


def tofu(directory, *args):
    result = subprocess.run(["tofu", *args], cwd=directory, capture_output=True)
    if result.returncode:
        raise SystemExit(f"OpenTofu {args[0]} failed in {directory.name}. Raw output withheld to protect credentials.")
    return result.stdout


def pull(directory):
    return json.loads(tofu(directory, "state", "pull").strip() or "{}")


def other_state(directory, work):
    backend = work / directory.name
    backend.mkdir()
    for file in ("backend.tf", ".terraform.lock.hcl"):
        shutil.copy(directory / file, backend)
    tofu(backend, "init", "-input=false")
    return pull(backend)


def records(state):
    return [r for r in state.get("resources", []) if r["mode"] == "managed" and r["type"] == "twc_dns_rr"]


def adopted_ids(state):
    return {i["index_key"]: i["attributes"]["id"]
            for r in records(state) if r["name"] == "timeweb" for i in r["instances"]}


def verify_release(changes, work):
    old = {}
    for r in changes:
        if r["mode"] != "managed" or r["type"] != "twc_dns_rr":
            continue
        if r["change"]["actions"] != ["forget"]:
            raise SystemExit("Production can only forget migrated DNS records.")
        old[r["name"]] = r["change"]["before"]["id"]
    if old:
        dns = other_state(DNS, work)
        if "timeweb_gateway_ipv4" not in dns.get("outputs", {}) or adopted_ids(dns) != old:
            raise SystemExit("Apply dns first. Production still owns DNS records missing from the DNS state.")
        print(f"Verified all {len(old)} DNS record IDs before releasing production ownership.")


def prepare_snapshot(work, source, target):
    legacy = records(source)
    if len(legacy) != 14 or any(r.get("module") or len(r["instances"]) != 1 for r in legacy):
        raise SystemExit("Expected the 14 production DNS records. Check state before moving any records.")
    attrs = {r["name"]: r["instances"][0]["attributes"] for r in legacy}
    ids = {name: value["id"] for name, value in attrs.items()}
    gateways = {value["value"] for value in attrs.values()}
    if len(set(ids.values())) != 14 or len(gateways) != 1:
        raise SystemExit("Unexpected production DNS IDs or gateway addresses.")
    if target.get("resources"):
        if adopted_ids(target) != ids:
            raise SystemExit("Partial DNS handoff detected. Compare record IDs before retrying.")
        return gateways.pop(), ids

    # Move only DNS bindings between private local copies. Production remains untouched.
    old = work / "source.tfstate"
    staged = work / "terraform.tfstate"
    metadata = {key: source[key] for key in ("version", "terraform_version", "serial", "lineage")}
    old.write_text(json.dumps({**metadata, "resources": legacy, "outputs": {}}))
    if target:
        staged.write_text(json.dumps(target))
    for name in ids:
        tofu(work, "state", "mv", f"-state={old}", f"-state-out={staged}",
             f"twc_dns_rr.{name}", f'twc_dns_rr.timeweb["{name}"]')
    if adopted_ids(json.loads(staged.read_text())) != ids:
        raise SystemExit("DNS record IDs changed while staging the handoff.")
    return gateways.pop(), ids


def plan(directory, plan_file, expected):
    tofu(directory, "plan", "-input=false", "-lock-timeout=60s", f"-out={plan_file}")
    changes = json.loads(tofu(directory, "show", "-json", plan_file)).get("resource_changes", [])
    preserved = {}
    names = {
        "contabo_identity": "identity.contabo",
        "contabo_kargo": "kargo.contabo",
        "contabo_rustfs": "rustfs.contabo",
        "contabo_openbao": "secrets.contabo",
        "contabo_grafana": "grafana.contabo",
        "contabo_argocd": "argocd.contabo",
        "contabo_headlamp": "k8s.contabo",
        "contabo_sonar": "sonar.contabo",
        "contabo_s3": "s3",
    }
    gateways = {name: set() for name in names}
    for r in changes:
        if r["mode"] != "managed":
            continue
        actions = r["change"]["actions"]
        print(r["address"], *actions)
        if expected:
            if r["type"] == "twc_dns_rr" and r["name"] == "timeweb" and actions == ["no-op"]:
                preserved[r["index"]] = r["change"]["before"]["id"]
            elif (r["type"] == "twc_dns_rr" and r["name"] in names
                  and actions in (["create"], ["no-op"]) and r["change"]["after"]["name"] == names[r["name"]]):
                gateways[r["name"]].add(r["index"])
            elif (r["type"] == "twc_dns_rr" and r["name"] in {"contabo_vpn", "contabo_wg"}
                  and actions in (["create"], ["no-op"])
                  and r["change"]["after"]["name"] == r["name"].removeprefix("contabo_") + ".contabo"):
                continue
            else:
                raise SystemExit("Only new Contabo DNS records may change during handoff.")
    if expected and (preserved != expected or any(nodes != {"a", "b"} for nodes in gateways.values())):
        raise SystemExit("Expected all existing record IDs and both Contabo gateway records.")


def run(action, work):
    if action == "check-release":
        planned = json.loads(tofu(PRODUCTION, "show", "-json", "production.tfplan"))
        verify_release(planned.get("resource_changes", []), work)
        return

    a, b, _ = verified_addresses(os.environ.pop("SSH_KNOWN_HOSTS"))
    os.environ["TF_VAR_contabo_gateway_addresses"] = json.dumps({"a": a, "b": b})
    target = pull(DNS)
    gateway = target.get("outputs", {}).get("timeweb_gateway_ipv4", {}).get("value")
    expected = {}
    if not gateway:
        gateway, expected = prepare_snapshot(work, other_state(PRODUCTION, work), target)
    os.environ["TF_VAR_kubernetes_gateway_public_ipv4"] = os.getenv("TIMEWEB_GATEWAY_IPV4") or gateway

    staged = work / "terraform.tfstate"
    plan_file = work / "dns.tfplan"
    if staged.exists():
        for file in ("main.tf", "dns.tf", ".terraform.lock.hcl"):
            shutil.copy(DNS / file, work)
        tofu(work, "init", "-input=false", "-lockfile=readonly", f"-plugin-dir={DNS / '.terraform/providers'}")
        plan(work, plan_file, expected)
        if action == "plan":
            return
        if pull(DNS) != target:
            raise SystemExit("DNS state changed during handoff. Plan again.")
        tofu(DNS, "state", "push", "-lock-timeout=60s", staged)
        if adopted_ids(pull(DNS)) != expected:
            raise SystemExit("Failed to verify the new DNS state. Production ownership was retained.")

    plan(DNS, plan_file, expected)
    if action == "apply":
        tofu(DNS, "apply", "-input=false", "-lock-timeout=60s", "-parallelism=1", plan_file)
        print("DNS apply completed.")


if __name__ == "__main__":
    if sys.argv[1:] not in (["plan"], ["apply"], ["check-release"]):
        raise SystemExit("Expected plan, apply or check-release.")
    os.umask(0o077)
    with TemporaryDirectory() as directory:
        run(sys.argv[1], Path(directory))
