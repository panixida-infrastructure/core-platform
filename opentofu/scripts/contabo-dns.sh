#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == plan || "$1" == apply ]] || exit 1
: "${TF_VAR_twc_token:?Missing Timeweb token}"
umask 077
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT

PYTHONPATH=../../../scripts/kubernetes python3 -B - "$work/targets.tfvars.json" <<'PY'
import json
import os
from pathlib import Path
import sys

from inventory import verified_addresses

a, b, _ = verified_addresses(os.environ["SSH_KNOWN_HOSTS"])
Path(sys.argv[1]).write_text(json.dumps({"gateway_addresses": {"a": a, "b": b}}))
PY
unset SSH_KNOWN_HOSTS

run_tofu() {
  if ! tofu "$@" >"$work/log" 2>&1; then
    echo "OpenTofu $1 failed. Check the Timeweb zone, credentials and DNS state." >&2
    exit 1
  fi
}

run_tofu plan -input=false -lock-timeout=60s -no-color -var-file="$work/targets.tfvars.json" -out="$work/plan"
tofu show -json "$work/plan" | jq -r '
  .resource_changes[] | select(.mode == "managed") |
  "\(.address) \(.change.actions | join(","))"
'
if [[ "$1" == apply ]]; then
  run_tofu apply -input=false -lock-timeout=60s -parallelism=1 -no-color "$work/plan"
  grep -F 'Apply complete!' "$work/log"
fi
