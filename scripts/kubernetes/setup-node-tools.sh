#!/usr/bin/env bash
set -euo pipefail

tools="$RUNNER_TEMP/node-tools"
python3 -m venv "$tools"
"$tools/bin/python" -m pip install --disable-pip-version-check --quiet ansible-core==2.22.1

version=v0.35.0
sha256=ae004109ef3e6af43ab15a88d755d593951101849fee018a64b6401c647561ff
curl -fsSL --retry 3 "https://github.com/k0sproject/k0sctl/releases/download/$version/k0sctl-linux-amd64" -o "$tools/bin/k0sctl"
echo "$sha256  $tools/bin/k0sctl" | sha256sum --check
chmod 755 "$tools/bin/k0sctl"
echo "$tools/bin" >> "$GITHUB_PATH"
