import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "reconcile_wireguard", ROOT / "scripts/sonarqube/reconcile-wireguard.py"
)
sync = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(ROOT / "kubernetes/apps-contabo/wireguard-portal"), *sys.path]):
    spec.loader.exec_module(sync)


class WireGuardReconciliationTests(unittest.TestCase):
    repository = "example/api"
    marker = "sonarqube-repository:12345"
    timestamp = "2026-12-27T12:00:00Z"
    server_key = "S" * 43 + "="

    def test_inventory_requires_a_boolean_wireguard_option_when_present(self):
        entry = {
            "repository": self.repository,
            "projectKey": "example-api",
            "projectName": "API",
            "newCode": "PREVIOUS_VERSION",
        }
        validator = ROOT / "scripts/sonarqube/validate-repositories.sh"
        cases = [(True, True), (False, True), ("false", False), (None, False)]
        with tempfile.TemporaryDirectory() as directory:
            inventory = Path(directory) / "repositories.json"
            for value, valid in cases:
                with self.subTest(value=value):
                    inventory.write_text(json.dumps({"repositories": [entry | {"useWireGuard": value}]}))
                    result = subprocess.run(["bash", str(validator), str(inventory)], capture_output=True,
                                            text=True, timeout=10)
                    self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)

    def test_repository_sync_requires_explicit_wireguard_opt_in(self):
        script = (ROOT / "scripts/sonarqube/reconcile-repositories.sh").read_text()
        start = script.index("  use_wireguard=")
        end = script.index('\n  if [[ -z "${configured_organizations', start)
        program = """set -euo pipefail
entry="$1"
repository=example/api
installation_token=test
github_repository='{"id":12345}'
python3() { printf '%s\\n' "$@"; }
if [[ "$2" == enabled ]]; then
  PORTAL_TOKEN=test
  READER_SECRET=test
  GROUP_ID=test
else
  unset PORTAL_TOKEN READER_SECRET GROUP_ID
fi
""" + script[start:end]
        cases = [({}, False), ({"useWireGuard": True}, True), ({"useWireGuard": False}, False)]
        for fields, enabled in cases:
            with self.subTest(fields=fields):
                result = subprocess.run(["bash", "-c", program, "test", json.dumps(fields),
                                         "enabled" if enabled else "disabled"],
                                        capture_output=True, text=True, timeout=10, check=True)
                args = ["-Bu", "/work/reconcile-wireguard.py", self.repository, "12345"]
                self.assertEqual(result.stdout.splitlines(), args if enabled else [])

    def select_inventory(self, current, previous=None, wireguard_only=False):
        runner = (ROOT / "scripts/sonarqube/run-contabo-sync.sh").read_text()
        start = runner.index('if [[ "${WIREGUARD_ONLY:-false}"')
        end = runner.index('\npython3 -B scripts/kubernetes/inventory.py', start)
        program = """set -euo pipefail
inventory_file="$1"
NODE_SSH_DIR="$2"
previous_file="$3"
PREVIOUS_REVISION="$4"
WIREGUARD_ONLY="$5"
git() { cat "$previous_file"; }
""" + runner[start:end] + '\ncat "$inventory_file"\n'
        with tempfile.TemporaryDirectory() as directory:
            old_file = Path(directory) / "previous.json"
            inventory = Path(directory) / "inventory.json"
            old_file.write_text(json.dumps(previous))
            inventory.write_text(json.dumps(current))
            result = subprocess.run(
                ["bash", "-c", program, "test", str(inventory), directory, str(old_file),
                 "previous" if previous is not None else "", str(wireguard_only).lower()],
                capture_output=True, text=True, timeout=10, check=True,
            )
        return json.loads(result.stdout)

    def test_push_sync_includes_only_added_or_changed_repositories(self):
        direct = {"repository": "example/direct"}
        updated = {"repository": self.repository, "useWireGuard": True}
        added = {"repository": "example/new", "useWireGuard": True}
        previous = {"repositories": [direct, {"repository": self.repository}, {"repository": "example/old"}]}
        current = {"repositories": [direct, updated, added]}
        self.assertEqual(self.select_inventory(current, previous), {"repositories": [updated, added]})

    def test_wireguard_only_sync_excludes_direct_repositories(self):
        direct = {"repository": "example/direct"}
        disabled = {"repository": "example/disabled", "useWireGuard": False}
        enabled = {"repository": self.repository, "useWireGuard": True}
        current = {"repositories": [direct, disabled, enabled]}
        self.assertEqual(self.select_inventory(current, wireguard_only=True), {"repositories": [enabled]})

    def peer(self, **changes):
        return {
            "Identifier": "K" * 43 + "=",
            "UserIdentifier": "ci-user",
            "InterfaceIdentifier": "wg-users",
            "Mode": "client",
            "Notes": self.marker,
            "Disabled": False,
            "ExtraAllowedIPs": [],
            "Addresses": ["10.78.0.3/24"],
            "PrivateKey": "P" * 43 + "=",
            "PresharedKey": "",
        } | changes

    def reconcile(self, portal, timestamp, publish):
        with (patch.object(sync, "portal", side_effect=portal) as request,
              patch.object(sync, "secret_timestamp", side_effect=timestamp),
              patch.object(sync, "publish", side_effect=publish) as write,
              patch.object(sync, "ci_owner", return_value="ci-user"),
              contextlib.redirect_stdout(io.StringIO())):
            sync.reconcile(self.repository, "12345")
        return request, write

    def test_matching_secret_keeps_existing_peer(self):
        peer = self.peer(Notes=f"{self.marker} {self.timestamp}")
        portal, publish = self.reconcile([[peer], {"PublicKey": self.server_key}], [self.timestamp], [])
        self.assertEqual(portal.call_count, 2)
        publish.assert_not_called()

    def test_lookup_timeouts_reuse_existing_peer(self):
        peer = self.peer(Notes=f"{self.marker} {self.timestamp}")
        with patch.object(sync.time, "sleep") as wait, contextlib.redirect_stderr(io.StringIO()):
            portal, publish = self.reconcile(
                [TimeoutError(), [peer], {"PublicKey": self.server_key}],
                [URLError(TimeoutError()), self.timestamp], [],
            )
        self.assertEqual(portal.call_count, 3)
        self.assertEqual(wait.call_count, 2)
        publish.assert_not_called()

    def test_unmanaged_repository_secret_is_preserved(self):
        portal, publish = self.reconcile([[]], [self.timestamp], [])
        portal.assert_called_once_with("peer/by-interface/wg-users")
        publish.assert_not_called()

    def test_new_peer_is_recorded_under_the_repository_id(self):
        peer = self.peer()
        prepared = peer | {"UserIdentifier": "", "Notes": ""}
        portal, publish = self.reconcile(
            [[], prepared, peer, {"PublicKey": self.server_key}, peer], [None, None, self.timestamp], [None]
        )
        self.assertEqual(portal.call_args_list[2].args, (
            "peer/new", "POST", peer | {"DisplayName": self.repository}
        ))
        self.assertEqual(portal.call_args.args[2]["Notes"], f"{self.marker} {self.timestamp}")
        self.assertEqual(publish.call_args.args[0], self.repository)

    def test_existing_peer_is_republished_without_creating_another_peer(self):
        peer = self.peer()
        portal, publish = self.reconcile(
            [[peer], {"PublicKey": self.server_key}, peer], [None, None, self.timestamp], [None]
        )
        self.assertEqual(publish.call_count, 1)
        profile = publish.call_args.args[1]
        self.assertIn("Address = 10.78.0.3/32", profile)
        self.assertIn("AllowedIPs = 10.78.0.1/32", profile)
        self.assertIn("~sonar.contabo.panixida.ru", profile)
        self.assertIn("Endpoint = wg.contabo.panixida.ru:51821", profile)
        self.assertEqual(portal.call_args.args[1], "PUT")
        self.assertEqual(portal.call_args.args[2]["Notes"], f"{self.marker} {self.timestamp}")

    def test_disabled_peer_cannot_be_published(self):
        with self.assertRaisesRegex(RuntimeError, "SonarQube VPN policy"):
            sync.config(self.peer(Disabled=True), self.server_key, "ci-user")


if __name__ == "__main__":
    unittest.main()
