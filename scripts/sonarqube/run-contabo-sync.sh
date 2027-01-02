#!/usr/bin/env bash
set -euo pipefail

: "${SSH_KNOWN_HOSTS:?Missing verified Contabo host keys}"
: "${SSH_PUBLIC_KEY:?Missing the provisioned SSH public key}"
: "${SERVER_SSH_PRIVATE_KEY:?Missing the administrator SSH key}"

umask 077
NODE_SSH_DIR="$(mktemp -d)"
export NODE_SSH_DIR

namespace=wireguard-portal
job=sonarqube-repository-sync
job_uid=
controller=
ssh_options=(-o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes
  -o "UserKnownHostsFile=$NODE_SSH_DIR/known_hosts" -o GlobalKnownHostsFile=/dev/null
  -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=2)

node_kubectl() {
  ssh -T -S none -i "$NODE_SSH_DIR/identity" "${ssh_options[@]}" "ubuntu@$controller" \
    sudo -n k0s kubectl -n "$namespace" "$@"
}

cleanup() {
  if [[ -n "$job_uid" ]]; then
    node_kubectl delete job "$job" --ignore-not-found --cascade=foreground --timeout=30s >/dev/null || true
  fi
  rm -rf -- "$NODE_SSH_DIR"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

inventory_file=inventory/sonarqube/repositories.json
bash scripts/sonarqube/validate-repositories.sh "$inventory_file"
if [[ "${WIREGUARD_ONLY:-false}" == true ]]; then
  selected_inventory="$NODE_SSH_DIR/repositories.json"
  jq '.repositories |= map(select(.useWireGuard == true))' "$inventory_file" > "$selected_inventory"
  if jq -e '.repositories | length == 0' "$selected_inventory" >/dev/null; then
    echo "No SonarQube repositories opt in to WireGuard"
    exit 0
  fi
  inventory_file="$selected_inventory"
elif [[ -n "${PREVIOUS_REVISION:-}" && ! "$PREVIOUS_REVISION" =~ ^0+$ ]]; then
  selected_inventory="$NODE_SSH_DIR/repositories.json"
  git show "${PREVIOUS_REVISION}:${inventory_file}" |
    jq --slurpfile current "$inventory_file" '
      (.repositories | INDEX(.repository | ascii_downcase)) as $previous
      | $current[0]
      | .repositories |= map(select(. != $previous[(.repository | ascii_downcase)]))
    ' > "$selected_inventory"
  if jq -e '.repositories | length == 0' "$selected_inventory" >/dev/null; then
    echo "No added or updated SonarQube repositories"
    exit 0
  fi
  inventory_file="$selected_inventory"
fi

python3 -B scripts/kubernetes/inventory.py bootstrap
mapfile -t addresses < "$NODE_SSH_DIR/addresses"
printf '%s\n' "$SERVER_SSH_PRIVATE_KEY" > "$NODE_SSH_DIR/identity"
unset SERVER_SSH_PRIVATE_KEY SSH_KNOWN_HOSTS
actual="$(ssh-keygen -y -P '' -f "$NODE_SSH_DIR/identity" | awk '{print $1, $2}')"
if [[ "$actual" != "$(awk '{print $1, $2}' <<< "$SSH_PUBLIC_KEY")" ]]; then
  echo "::error::The SSH key does not match the Contabo public key"
  exit 1
fi
unset SSH_PUBLIC_KEY actual

for controller in "${addresses[@]}"; do
  if node_kubectl get namespace "$namespace" -o name >/dev/null; then
    break
  fi
  controller=
done
if [[ -z "$controller" ]]; then
  echo "::error::No Contabo controller is reachable"
  exit 1
fi

if ! node_kubectl get configmap openbao-trust -o name >/dev/null; then
  echo "::error::Configure the Contabo OpenBao role for repository sync before starting the Job"
  exit 1
fi

job_uid="$(node_kubectl create -f - -o 'jsonpath={.metadata.uid}' < scripts/sonarqube/job.yaml)"
if [[ ! "$job_uid" =~ ^[0-9a-f-]{36}$ ]]; then
  echo "::error::Missing Kubernetes Job UID"
  exit 1
fi

kubectl -n "$namespace" create configmap "$job" --dry-run=client -o json \
  --from-file=reconcile-repositories.sh=scripts/sonarqube/reconcile-repositories.sh \
  --from-file=reconcile-wireguard.py=scripts/sonarqube/reconcile-wireguard.py \
  --from-file=validate-repositories.sh=scripts/sonarqube/validate-repositories.sh \
  --from-file="repositories.json=$inventory_file" \
  --from-file=reconcile.py=kubernetes/apps-contabo/wireguard-portal/reconcile.py \
  --from-literal=REPOSITORY_FILTER="${REPOSITORY_FILTER:-}" \
  --from-literal=ROTATE_SONAR_TOKENS="${ROTATE_SONAR_TOKENS:-false}" |
  jq --arg name "$job" --arg uid "$job_uid" \
    '.immutable = true | .metadata.ownerReferences = [{apiVersion: "batch/v1", kind: "Job", name: $name, uid: $uid}]' |
  node_kubectl create -f -

for _ in $(seq 1 175); do
  condition="$(node_kubectl get job "$job" -o json |
    jq -r '.status.conditions[]? | select(.status == "True" and (.type == "Complete" or .type == "Failed")) | .type')"
  if [[ -n "$condition" ]]; then
    node_kubectl logs "job/$job" --tail=200 || true
    [[ "$condition" == Complete ]]
    exit
  fi
  sleep 10
done
echo "::error::Repository sync did not finish before the timeout"
exit 1
