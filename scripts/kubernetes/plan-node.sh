#!/usr/bin/env bash
set -euo pipefail

: "${SSH_KNOWN_HOSTS:?Set the verified node host key in the contabo environment}"
: "${SSH_PUBLIC_KEY:?Missing the provisioned SSH public key}"
: "${SERVER_SSH_PRIVATE_KEY:?Missing the administrator SSH key}"

umask 077
NODE_SSH_DIR="$(mktemp -d)"
trap 'rm -rf -- "$NODE_SSH_DIR"' EXIT
export NODE_SSH_DIR

NODE_IP="$(python3 - <<'PY'
from ipaddress import IPv4Address
import os

fields = os.environ["SSH_KNOWN_HOSTS"].strip().split()
if len(fields) != 3 or fields[1] != "ssh-ed25519":
    raise SystemExit("Expected one known_hosts entry: IPv4 ssh-ed25519 BASE64")
print(IPv4Address(fields[0]))
PY
)"
export NODE_IP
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

ansible-playbook -i "$NODE_IP," -u ubuntu --private-key "$NODE_SSH_DIR/identity" \
  --ssh-common-args "-o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$NODE_SSH_DIR/known_hosts -o GlobalKnownHostsFile=/dev/null" \
  --check ansible/prepare-node.yml

k0sctl apply --dry-run --config kubernetes/k0s/contabo.yaml
