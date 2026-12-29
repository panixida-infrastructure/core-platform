"""Exercise the cluster plan only on a disposable GitHub runner."""

from pathlib import Path
import subprocess

import yaml


config = yaml.safe_load(Path("kubernetes/k0s/contabo.yaml").read_text())
spec = config["spec"]
for index, (node, suffix) in enumerate(zip(spec["hosts"], "abc", strict=True), 1):
    assert node["hostname"] == f"panixida-k0s-{suffix}"
    assert node["role"] == "controller+worker" and node["noTaints"] is True
    assert not any(flag.startswith("--single") for flag in node.get("installFlags", []))
    assert node["privateAddress"] == node["k0s"]["config"]["spec"]["api"]["address"] == f"10.77.0.{index}"
    ssh = node["openSSH"]
    assert ssh["address"] == "${NODE_IP_" + suffix.upper() + "}" and ssh["user"] == "ubuntu"
    assert ssh["options"]["StrictHostKeyChecking"] is True
    assert ssh["options"]["UserKnownHostsFile"] == "${NODE_SSH_DIR}/known_hosts"
assert spec["k0s"]["config"]["spec"]["storage"]["type"] == "etcd"
assert spec["k0s"]["config"]["spec"]["network"]["nodeLocalLoadBalancing"]["enabled"] is True

spec["hosts"] = spec["hosts"][:1]
node = spec["hosts"][0]
for key in ("openSSH", "privateAddress", "privateInterface", "k0s"):
    node.pop(key)
node["localhost"] = True

subprocess.run(
    ["k0sctl", "apply", "--dry-run", "--config", "-"],
    input=yaml.safe_dump(config),
    text=True,
    check=True,
)
