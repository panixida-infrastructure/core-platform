"""Exercise the cluster plan only on a disposable GitHub runner."""

from pathlib import Path
import subprocess

import yaml


config = yaml.safe_load(Path("kubernetes/k0s/contabo.yaml").read_text())
spec = config["spec"]
node, = spec["hosts"]
assert node["hostname"] == "panixida-k0s-a"
assert node["role"] == "controller+worker" and node["noTaints"] is True
assert not any(flag.startswith("--single") for flag in node.get("installFlags", []))
assert spec["k0s"]["config"]["spec"]["storage"]["type"] == "etcd"

ssh = node.pop("openSSH")
assert ssh["address"] == "${NODE_IP}" and ssh["user"] == "ubuntu"
assert ssh["options"]["StrictHostKeyChecking"] is True
assert ssh["options"]["UserKnownHostsFile"] == "${NODE_SSH_DIR}/known_hosts"
node["localhost"] = True

subprocess.run(
    ["k0sctl", "apply", "--dry-run", "--config", "-"],
    input=yaml.safe_dump(config),
    text=True,
    check=True,
)
