"""Safety checks for the one-time transfer of Timeweb records between states."""

import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("dns_handoff", Path(__file__).parents[1] / "opentofu/scripts/dns.py")
dns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dns)


def record(name, index, action, record_id=None):
    return {
        "mode": "managed", "type": "twc_dns_rr", "name": name, "index": index,
        "address": f"twc_dns_rr.{name}",
        "change": {"actions": [action], "before": {"id": record_id}, "after": {"name": "identity.contabo"}},
    }


class DnsHandoff(unittest.TestCase):
    def setUp(self):
        output = patch("builtins.print")
        output.start()
        self.addCleanup(output.stop)

    def check_plan(self, changes):
        with patch.object(dns, "tofu", return_value=json.dumps({"resource_changes": changes})):
            dns.plan(None, None, {"identity": "101"})

    def test_first_plan_preserves_existing_ids_and_creates_only_contabo_records(self):
        identity = [record("contabo_identity", node, "create") for node in "ab"]
        kargo = [record("contabo_kargo", node, "create") for node in "ab"]
        for item in kargo:
            item["change"]["after"]["name"] = "kargo.contabo"
        pair = identity + kargo
        existing = record("timeweb", "identity", "no-op", "101")
        self.check_plan([existing, *pair])
        vpn = record("contabo_vpn", None, "create")
        vpn["change"]["after"]["name"] = "vpn.contabo"
        self.check_plan([existing, *pair, vpn])
        wg = record("contabo_wg", None, "create")
        wg["change"]["after"]["name"] = "wg.contabo"
        self.check_plan([existing, *pair, vpn, wg])
        wg["change"]["after"]["name"] = "vpn.contabo"
        with self.assertRaises(SystemExit):
            self.check_plan([existing, *pair, vpn, wg])
        vpn["change"]["actions"] = ["delete"]
        with self.assertRaises(SystemExit):
            self.check_plan([existing, *pair, vpn])
        self.check_plan([existing, *kargo, identity[0], record("contabo_identity", "b", "no-op")])
        with self.assertRaises(SystemExit):
            self.check_plan([existing, *identity, kargo[0]])
        with self.assertRaises(SystemExit):
            self.check_plan([existing, *identity, kargo[0], record("contabo_kargo", "b", "create")])
        for bad in (pair, [existing], [record("timeweb", "identity", "no-op", "999"), *pair],
                    [existing, *pair, record("other", "extra", "create")]):
            with self.assertRaises(SystemExit):
                self.check_plan(bad)
        for action in ("update", "create", "delete"):
            with self.assertRaises(SystemExit):
                self.check_plan([record("timeweb", "identity", action, "101"), *pair])

    def test_production_only_forgets_records_after_matching_handoff(self):
        changes = [record("identity", None, "forget", "101")]
        adopted = {"outputs": {"timeweb_gateway_ipv4": {"sensitive": True}}, "resources": [{
            "mode": "managed", "type": "twc_dns_rr", "name": "timeweb",
            "instances": [{"index_key": "identity", "attributes": {"id": "101"}}],
        }]}
        with patch.object(dns, "other_state", return_value=adopted):
            dns.verify_release(changes, None)
            for change in (record("identity", None, "delete", "101"), record("identity", None, "forget", "999")):
                with self.assertRaises(SystemExit):
                    dns.verify_release([change], None)
        for state in ({}, {"resources": adopted["resources"]}):
            with patch.object(dns, "other_state", return_value=state), self.assertRaises(SystemExit):
                dns.verify_release(changes, None)

    def test_no_production_dns_means_no_cross_state_lookup(self):
        with patch.object(dns, "other_state") as read:
            dns.verify_release([], None)
            read.assert_not_called()
