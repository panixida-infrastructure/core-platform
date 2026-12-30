from copy import deepcopy
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/kubernetes"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    grafana = runpy.run_path(str(SCRIPTS / "configure-grafana.py"))


class GrafanaClient(unittest.TestCase):
    def test_confidential_client_and_scoped_groups(self):
        client = deepcopy(grafana["CLIENT"])
        self.assertFalse(client["publicClient"])
        self.assertEqual(client["redirectUris"], ["https://grafana.contabo.panixida.ru/login/generic_oauth"])
        self.assertEqual(client["attributes"]["pkce.code.challenge.method"], "S256")
        self.assertFalse(client["directAccessGrantsEnabled"])
        self.assertEqual(client["protocolMappers"][0]["config"]["full.path"], "true")
        api = Mock()
        responses = [[], None, [{"id": "one"}], client, {"value": "fixture"}]
        for name in ("grafana-admins", "grafana-viewers"):
            responses.extend([[{"id": name}], {"path": "/" + name, "attributes": {"core-platform": ["grafana"]}}])
        api.side_effect = responses + responses[2:]
        grafana["configure"](api, "fixture")
        grafana["configure"](api, "fixture")
        writes = [args for args, _ in api.call_args_list if len(args) > 1]
        self.assertEqual(writes, [("clients", "POST", client | {"secret": "fixture"})])

    def test_refuse_drift_or_secret_mismatch(self):
        for change in ({"attributes": {}}, {"redirectUris": ["*"]}, {"publicClient": True}, {}):
            api = Mock(side_effect=[[{"id": "one"}], grafana["CLIENT"] | change, {"value": "other"}])
            with self.assertRaises(SystemExit):
                grafana["configure"](api, "fixture")
            self.assertTrue(all(len(args) == 1 for args, _ in api.call_args_list))
