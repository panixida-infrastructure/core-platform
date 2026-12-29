#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  plan) ansible_args=(--check) ;;
  apply)
    if [[ "${GITHUB_REF:-}" != refs/heads/main || "${CONFIRM:-}" != apply-k0s || "${GITHUB_RUN_ATTEMPT:-}" != 1 ]]; then
      echo "Start a new run on main and confirm with apply-k0s." >&2
      exit 1
    fi
    ansible_args=()
    ;;
  *) echo "Expected plan or apply" >&2; exit 1 ;;
esac

: "${SSH_KNOWN_HOSTS:?Set the verified node host key in the contabo environment secrets}"
: "${SSH_PUBLIC_KEY:?Missing the provisioned SSH public key}"
: "${SERVER_SSH_PRIVATE_KEY:?Missing the administrator SSH key}"

umask 077
NODE_SSH_DIR="$(mktemp -d)"
trap 'rm -rf -- "$NODE_SSH_DIR"' EXIT
export NODE_SSH_DIR

NODE_IP="$(python3 - <<'PY'
import os
import re
from ipaddress import IPv4Address

entry = re.fullmatch(r"([0-9.]+) ssh-ed25519 [A-Za-z0-9+/=]+", os.environ["SSH_KNOWN_HOSTS"])
if not entry:
    raise SystemExit("Expected one known_hosts entry: IPv4 ssh-ed25519 BASE64")
try:
    print(IPv4Address(entry[1]))
except ValueError:
    raise SystemExit("Invalid SSH host IPv4 address") from None
PY
)"
export NODE_IP
if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
  printf '::add-mask::%s\n' "$NODE_IP" "${SSH_KNOWN_HOSTS##* }"
fi
printf '%s\n' "$SSH_KNOWN_HOSTS" > "$NODE_SSH_DIR/known_hosts"
printf '%s\n' "$SERVER_SSH_PRIVATE_KEY" > "$NODE_SSH_DIR/identity"
unset SERVER_SSH_PRIVATE_KEY SSH_KNOWN_HOSTS
ssh-keygen -l -f "$NODE_SSH_DIR/known_hosts" >/dev/null
actual="$(ssh-keygen -y -P '' -f "$NODE_SSH_DIR/identity" | awk '{print $1, $2}')"
if [[ "$actual" != "$(awk '{print $1, $2}' <<< "$SSH_PUBLIC_KEY")" ]]; then
  echo "The administrator key does not match the provisioned public key." >&2
  exit 1
fi
unset SSH_PUBLIC_KEY actual

ssh_options=(-o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes
  -o "UserKnownHostsFile=$NODE_SSH_DIR/known_hosts" -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=15)
ansible-playbook -i "$NODE_IP," -u ubuntu --private-key "$NODE_SSH_DIR/identity" \
  --ssh-common-args "${ssh_options[*]}" "${ansible_args[@]}" ansible/prepare-node.yml

if [[ "$1" == plan ]]; then
  k0sctl apply --dry-run --config kubernetes/k0s/contabo.yaml
  exit 0
fi

node_ssh() {
  ssh -T -S none -i "$NODE_SSH_DIR/identity" "${ssh_options[@]}" "ubuntu@$NODE_IP" "$@"
}

node_ssh 'sudo -n systemctl is-active --quiet k0s-ingress && sudo -n nft list chain inet k0s_ingress public_ingress >/dev/null'
k0sctl apply --config kubernetes/k0s/contabo.yaml
node_ssh 'sudo -n bash -se' < scripts/kubernetes/verify-node.sh

python3 - <<'PY'
import os
import socket

try:
    with socket.create_connection((os.environ["NODE_IP"], 6443), timeout=5):
        raise SystemExit("Kubernetes API is reachable on the public interface")
except (TimeoutError, ConnectionRefusedError):
    print("Kubernetes API is unreachable from the runner")
PY
