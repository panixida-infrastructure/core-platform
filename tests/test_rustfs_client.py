from copy import deepcopy
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/kubernetes"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    rustfs = runpy.run_path(str(SCRIPTS / "configure-rustfs.py"))


class RustfsClient(unittest.TestCase):
    def test_provision_and_repeat_without_writes(self):
        client = deepcopy(rustfs["CLIENT"])
        self.assertEqual(client["redirectUris"], [
            "https://rustfs.contabo.panixida.ru/rustfs/admin/v3/oidc/callback/default",
        ])
        self.assertFalse(client["publicClient"])
        self.assertFalse(client["fullScopeAllowed"])
        self.assertEqual(client["attributes"]["pkce.code.challenge.method"], "S256")
        mapper, = client["protocolMappers"]
        self.assertEqual(mapper["config"]["usermodel.clientRoleMapping.clientId"], "rustfs")
        self.assertEqual(mapper["config"]["claim.name"], "rustfs_policies")
        self.assertEqual(mapper["config"]["id.token.claim"], "true")
        existing = [{"id": "r"}]
        responses = [[], None, existing, client, []]
        repeat = [existing, existing, client, []]
        writes = [("clients", "POST", client)]
        for group, policy in (("rustfs-admins", "consoleAdmin"), ("rustfs-viewers", "readonly")):
            role = {"id": policy, "name": policy}
            group_data = {"name": group, "attributes": {"core-platform": ["rustfs"]}}
            stored = group_data | {"path": "/" + group, "id": group}
            responses += [None, role, [], None, [stored], stored, [], None, [role]]
            repeat[3].append(role)
            repeat += [[stored], [stored], stored, [role], [role]]
            writes += [
                ("clients/r/roles", "POST", {"name": policy}),
                ("groups", "POST", group_data),
                (f"groups/{group}/role-mappings/clients/r", "POST", [role]),
            ]
        api = Mock(side_effect=responses + [{"value": "test"}] + repeat + [{"value": "test"}])
        for _ in range(2):
            self.assertEqual(rustfs["configure"](api), "test")
        self.assertEqual([args for args, _ in api.call_args_list if len(args) > 1], writes)

    def test_reject_client_drift_before_granting_access(self):
        existing = [{"id": "r"}]
        for change in ({"attributes": {}}, {"redirectUris": ["*"]}, {"protocolMappers": []},
                       {"publicClient": True}, {"fullScopeAllowed": True}):
            api = Mock(side_effect=[existing, existing, rustfs["CLIENT"] | change])
            with self.assertRaises(SystemExit):
                rustfs["configure"](api)
            self.assertEqual(api.call_count, 3)
