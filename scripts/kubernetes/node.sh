#!/usr/bin/env bash
set -euo pipefail

require_confirmation() {
  if [[ "${GITHUB_REF:-}" != refs/heads/main || "${CONFIRM:-}" != "$1" || "${GITHUB_RUN_ATTEMPT:-}" != 1 ]]; then
    echo "Start a new run on main and confirm with $1." >&2
    exit 1
  fi
}

case "${1:-}" in
  plan) ansible_args=(--check) ;;
  apply) require_confirmation apply-k0s; ansible_args=() ;;
  bootstrap) require_confirmation bootstrap-argocd ;;
  *) echo "Expected plan, apply or bootstrap" >&2; exit 1 ;;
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

node_ssh() {
  ssh -T -S none -i "$NODE_SSH_DIR/identity" "${ssh_options[@]}" "ubuntu@$NODE_IP" "$@"
}

node_kubectl() {
  node_ssh sudo -n k0s kubectl "$@"
}

if [[ "$1" == bootstrap ]]; then
  node_kubectl wait --for=condition=Ready node/panixida-k0s-a --timeout=60s
  node_kubectl apply -f - < kubernetes/bootstrap/contabo/argocd.yaml
  node_kubectl -n kube-system wait chart.helm.k0sproject.io/argo-cd \
    --for=jsonpath='{.status.releaseName}'=argo-cd --timeout=11m
  node_kubectl -n argocd rollout status statefulset/argo-cd-argocd-application-controller --timeout=2m
  node_kubectl -n argocd rollout status deployment/argo-cd-argocd-repo-server --timeout=2m
  node_kubectl apply -f - < kubernetes/bootstrap/contabo/argocd-root.yaml
  node_kubectl -n argocd wait application.argoproj.io/core-platform-contabo \
    --for=jsonpath='{.status.sync.status}'=Synced --timeout=3m
  exit 0
fi

ansible-playbook -i "$NODE_IP," -u ubuntu --private-key "$NODE_SSH_DIR/identity" \
  --ssh-common-args "${ssh_options[*]}" "${ansible_args[@]}" ansible/prepare-node.yml

if [[ "$1" == plan ]]; then
  k0sctl apply --dry-run --config kubernetes/k0s/contabo.yaml
  exit 0
fi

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
