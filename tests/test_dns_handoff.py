"""Safety checks for the one-time transfer of Timeweb records between states."""

import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("dns_handoff", Path(__file__).parents[1] / "opentofu/scripts/dns.py")
dns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dns)


def record(name, index, action, record_id=None, host="identity.contabo"):
    return {
        "mode": "managed", "type": "twc_dns_rr", "name": name, "index": index,
        "address": f"twc_dns_rr.{name}",
        "change": {"actions": [action], "before": {"id": record_id}, "after": {"name": host}},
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
        gateways = [
            record("contabo_" + service, node, "create", host=host)
            for service, host in (("identity", "identity.contabo"), ("kargo", "kargo.contabo"),
                                  ("rustfs", "rustfs.contabo"), ("openbao", "secrets.contabo"),
                                  ("grafana", "grafana.contabo"), ("sonar", "sonar.contabo"), ("argocd", "argocd.contabo"),
                                  ("headlamp", "k8s.contabo"), ("s3", "s3"))
            for node in "ab"
        ]
        existing = record("timeweb", "identity", "no-op", "101")
        self.check_plan([existing, *gateways])
        vpn = record("contabo_vpn", None, "create")
        vpn["change"]["after"]["name"] = "vpn.contabo"
        self.check_plan([existing, *gateways, vpn])
        wg = record("contabo_wg", None, "create")
        wg["change"]["after"]["name"] = "wg.contabo"
        self.check_plan([existing, *gateways, vpn, wg])
        wg["change"]["after"]["name"] = "vpn.contabo"
        with self.assertRaises(SystemExit):
            self.check_plan([existing, *gateways, vpn, wg])
        vpn["change"]["actions"] = ["delete"]
        with self.assertRaises(SystemExit):
            self.check_plan([existing, *gateways, vpn])
        for item in gateways:
            others = [r for r in gateways if r != item]
            with self.assertRaises(SystemExit):
                self.check_plan([existing, *others])
            wrong = record(item["name"], item["index"], "create", host="wrong")
            with self.assertRaises(SystemExit):
                self.check_plan([existing, *others, wrong])
            item["change"]["actions"] = ["no-op"]
            self.check_plan([existing, *gateways])
        for bad in (gateways, [existing], [record("timeweb", "identity", "no-op", "999"), *gateways],
                    [existing, *gateways, record("other", "extra", "create")]):
            with self.assertRaises(SystemExit):
                self.check_plan(bad)
        for action in ("update", "create", "delete"):
            with self.assertRaises(SystemExit):
                self.check_plan([record("timeweb", "identity", action, "101"), *gateways])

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
