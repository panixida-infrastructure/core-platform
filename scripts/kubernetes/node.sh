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

python3 -B scripts/kubernetes/inventory.py "$1"
mapfile -t addresses < "$NODE_SSH_DIR/addresses"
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
  local address="$1"
  shift
  ssh -T -S none -i "$NODE_SSH_DIR/identity" "${ssh_options[@]}" "ubuntu@$address" "$@"
}

node_kubectl() {
  node_ssh "$controller" sudo -n k0s kubectl "$@"
}

if [[ "$1" == bootstrap ]]; then
  for controller in "${addresses[@]}"; do
    if node_kubectl get --raw=/readyz --request-timeout=5s >/dev/null; then break; fi
  done
  node_kubectl get --raw=/readyz --request-timeout=5s
  node_kubectl apply -f - < kubernetes/apps-contabo/argocd.yaml
  node_kubectl -n kube-system wait chart.helm.k0sproject.io/argo-cd \
    --for=jsonpath='{.status.releaseName}'=argo-cd --timeout=11m
  node_kubectl -n argocd rollout status statefulset/argo-cd-argocd-application-controller --timeout=2m
  node_kubectl -n argocd rollout status deployment/argo-cd-argocd-repo-server --timeout=2m
  node_kubectl apply -f - < kubernetes/bootstrap/contabo/argocd-root.yaml
  node_kubectl -n argocd wait application.argoproj.io/core-platform-contabo \
    --for=jsonpath='{.status.sync.status}'=Synced --timeout=3m
  exit 0
fi

ansible-playbook -i "$NODE_SSH_DIR/inventory.yml" -u ubuntu --private-key "$NODE_SSH_DIR/identity" \
  --ssh-common-args "${ssh_options[*]}" "${ansible_args[@]}" ansible/prepare-node.yml

controller="${addresses[0]}"
members="$(node_ssh "$controller" 'sudo -n k0s etcd member-list' | jq -er '.members | length')"
if [[ "$1" == plan ]]; then
  config=cluster.yaml
  if [[ "$members" == 1 ]]; then
    config=first.yaml
    echo 'Previewing the first controller. Joining the other two requires a working private network.'
  fi
  k0sctl apply --dry-run --config "$NODE_SSH_DIR/$config" 2>&1 | awk '
    /write k0s configuration/ {print "Write k0s configuration"}
    /restart the k0s service/ {print "Restart k0s"}
    /generate a k0s join token/ {print "Join a new node"}
    /level=fatal/ {print "k0sctl preview failed"}
    /Apply finished/ {print "k0sctl preview completed"}
  '
  exit 0
fi

for address in "${addresses[@]}"; do
  node_ssh "$address" 'sudo -n systemctl is-active --quiet k0s-ingress && sudo -n nft list chain inet k0s_ingress public_ingress >/dev/null && sudo -n wg show wg-k0s >/dev/null'
done
if [[ "$members" == 1 ]]; then
  node_kubectl wait --for=condition=Ready node/panixida-k0s-a --timeout=60s
  node_ssh "$controller" 'sudo -n install -d -m 0700 /var/backups/k0s && sudo -n k0s backup --save-path /var/backups/k0s'
  k0sctl apply --no-drain --config "$NODE_SSH_DIR/first.yaml"
  node_kubectl wait --for=condition=Ready node/panixida-k0s-a --timeout=300s
elif [[ "$members" != 2 && "$members" != 3 ]]; then
  echo 'Unexpected etcd membership' >&2
  exit 1
fi
k0sctl apply --config "$NODE_SSH_DIR/cluster.yaml"
for address in "${addresses[@]}"; do
  node_ssh "$address" 'sudo -n bash -se' < scripts/kubernetes/verify-node.sh
  readarray -t installed < <(node_ssh "$address" 'hostname -s && sudo -n k0s version')
  if [[ ! "${installed[0]:-}" =~ ^panixida-k0s-[abc]$ ||
        ! "${installed[1]:-}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+\+k0s\.[0-9]+$ ]]; then
    echo 'Could not verify the installed k0s version.' >&2
    exit 1
  fi
  node_kubectl annotate "node/${installed[0]}" "infrastructure.panixida.ru/k0s-version=${installed[1]}" --overwrite
done

python3 - <<'PY'
import os
import socket
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

def verify(address):
    try:
        with socket.create_connection((address, 6443), timeout=5):
            raise SystemExit("Kubernetes API is reachable on the public interface")
    except (TimeoutError, ConnectionRefusedError):
        print("Kubernetes API is unreachable from the runner")

with ThreadPoolExecutor(3) as pool:
    list(pool.map(verify, (Path(os.environ["NODE_SSH_DIR"]) / "addresses").read_text().splitlines()))
PY
