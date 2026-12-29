#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == plan || "$1" == apply ]] || exit 1
umask 077
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT

run_tofu() {
  if ! tofu "$@" >"$work/log" 2>&1; then
    echo "OpenTofu $1 failed. Check the state and Contabo inventory before retrying." >&2
    grep -Eo 'HTTP [0-9]{3}|[0-9]{3} (Bad Request|Unauthorized|Forbidden|Conflict|Internal Server Error)|Error acquiring the state lock|Instance cannot be destroyed|Inconsistent dependency lock file' "$work/log" >&2 || true
    exit 1
  fi
}

run_tofu plan -input=false -lock-timeout=60s -no-color -out="$work/plan"
tofu show -json "$work/plan" | python3 -B ../../scripts/check-contabo-plan.py
if [[ "$1" == apply ]]; then
  run_tofu apply -input=false -lock-timeout=60s -parallelism=1 -no-color "$work/plan"
  grep -F 'Apply complete!' "$work/log"
fi
