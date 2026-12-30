from copy import deepcopy
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/kubernetes"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    kargo = runpy.run_path(str(SCRIPTS / "configure-kargo.py"))


class KargoClient(unittest.TestCase):
    def test_create_then_verify_without_writes(self):
        api = Mock()
        client = deepcopy(kargo["CLIENT"])
        self.assertEqual(client["redirectUris"], ["https://kargo.contabo.panixida.ru/login"])
        self.assertEqual(client["attributes"]["pkce.code.challenge.method"], "S256")
        self.assertTrue(client["publicClient"])
        self.assertFalse(client["directAccessGrantsEnabled"])
        self.assertEqual(client["protocolMappers"][0]["config"]["full.path"], "true")
        existing = [{"id": "one"}]
        admins = [{"path": "/kargo-admins"}]
        viewers = [{"path": "/kargo-viewers"}]
        api.side_effect = [[], None, existing, client, [], None, admins, [], None, viewers,
                           existing, client, admins, admins, viewers, viewers]
        kargo["configure"](api)
        kargo["configure"](api)
        writes = [args for args, _ in api.call_args_list if len(args) > 1]
        self.assertEqual(writes, [
            ("clients", "POST", client),
            ("groups", "POST", {"name": "kargo-admins"}),
            ("groups", "POST", {"name": "kargo-viewers"}),
        ])

    def test_refuse_unowned_or_drifted_client(self):
        for change in ({"attributes": {}}, {"redirectUris": ["*"]}, {"protocolMappers": []}):
            api = Mock(side_effect=[[{"id": "one"}], kargo["CLIENT"] | change])
            with self.assertRaises(SystemExit):
                kargo["configure"](api)
            self.assertEqual(api.call_count, 2)
