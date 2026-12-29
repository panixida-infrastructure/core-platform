import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "opentofu/scripts/check-contabo-plan.py"
SPEC = importlib.util.spec_from_file_location("guard", SOURCE)
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)


class ContaboPlanTests(unittest.TestCase):
    def setUp(self):
        self.nodes = [
            {"mode": "managed", "address": address, "change": {
                "actions": ["create"], "after": dict(guard.EXPECTED, display_name=name, ssh_keys=[42])
            }} for address, name in guard.NODES.items()
        ]
        self.nodes[0]["change"]["actions"] = ["no-op"]
        self.node = self.nodes[1]["change"]
        self.key = {"actions": ["no-op"], "after": {"type": "ssh", "id": "42"}}
        self.config = {"ssh_keys": {"references": [guard.KEY + ".id"]}}
        self.plan = {
            "resource_changes": [
                *self.nodes,
                {"mode": "managed", "address": guard.KEY, "change": self.key},
            ],
            "configuration": {"root_module": {"resources": [
                {"address": guard.NODE, "expressions": self.config}
            ]}},
        }
        self.check = self.enterContext(patch.object(guard, "ensure_instance_absent"))

    def test_only_missing_nodes_are_ordered(self):
        guard.verify(self.plan)
        self.assertEqual([args.args[0] for args in self.check.call_args_list], ["panixida-k0s-b", "panixida-k0s-c"])
        self.check.reset_mock()
        self.node["actions"] = ["no-op"]
        guard.verify(self.plan)
        self.check.assert_called_once_with("panixida-k0s-c")

    def test_reject_missing_first_node_or_key(self):
        for change in (self.nodes[0]["change"], self.key):
            with patch.dict(change, actions=["create"]), self.assertRaises(SystemExit):
                guard.verify(self.plan)
        self.check.assert_not_called()

    def test_unchanged_state_does_not_order(self):
        for node in self.nodes:
            node["change"]["actions"] = ["no-op"]
        guard.verify(self.plan)
        self.check.assert_not_called()

    def test_wrong_product_region_period_or_image(self):
        for field, value in (("period", 24), ("region", "US-east"), ("image_id", "other"),
                             ("product_id", "V155"), ("ssh_keys", [11]), ("display_name", "duplicate")):
            with self.subTest(field=field), patch.dict(self.node["after"], {field: value}):
                with self.assertRaises(SystemExit):
                    guard.verify(self.plan)
        self.check.assert_not_called()

    def test_reject_reinstall_replacement_or_deletion(self):
        for actions in (["update"], ["delete"], ["delete", "create"], ["create", "delete"]):
            self.node["actions"] = actions
            with self.subTest(actions=actions), self.assertRaises(SystemExit):
                guard.verify(self.plan)

    def test_reject_addons_and_missing_ssh_reference(self):
        for config in ({"add_ons": [{}]}, {"license": {}}, {"ssh_keys": {}}):
            with self.subTest(config=config), patch.dict(self.config, config):
                with self.assertRaises(SystemExit):
                    guard.verify(self.plan)

    def test_reject_drift_or_extra_resources(self):
        with patch.dict(self.plan, {"resource_drift": [{}]}), self.assertRaises(SystemExit):
            guard.verify(self.plan)
        self.plan["resource_changes"].append(
            {"mode": "managed", "address": "contabo_instance.node_b", "change": self.node})
        with self.assertRaises(SystemExit):
            guard.verify(self.plan)

    def test_move_and_provider_refresh_preserve_node_identity(self):
        address = self.nodes[0]["address"]
        old = {"id": "123", "status": "installing"}
        guard.check_refresh({"address": address, "previous_address": "contabo_instance.node_a",
                             "change": {"before": old, "after": old, "actions": ["no-op"]}})
        refreshed = {"status": "running", "created_date": "today", "add_ons": [{"id": "1501", "quantity": 1}]}
        for values in (refreshed, dict(refreshed, add_ons=[{"id": "other", "quantity": 1}]),
                       {"status": "running"}, {"status": "stopped"}, {"status": "running", "id": "456"},
                       {"status": "running", "ssh_keys": [1]}):
            item = {"address": address, "change": {"before": old, "after": dict(old, **values), "actions": ["update"]}}
            if values in (refreshed, {"status": "running"}):
                guard.check_refresh(item)
            else:
                with self.assertRaises(SystemExit):
                    guard.check_refresh(item)


class InstanceCheckTests(unittest.TestCase):
    def test_pending_payment_also_blocks_purchase(self):
        credentials = {"CNTB_OAUTH2_" + name: "test" for name in ("CLIENT_ID", "CLIENT_SECRET", "USER", "PASS")}
        pending = {"data": [{"status": "pending_payment"}], "_pagination": {"totalElements": 1}}
        with patch.dict(guard.os.environ, credentials), patch.object(
            guard, "request", side_effect=[{"access_token": "test"}, pending]
        ) as request:
            with self.assertRaisesRegex(SystemExit, "matching Contabo instance"):
                guard.ensure_instance_absent("panixida-k0s-b")
            self.assertEqual(request.call_args.args[1], "GET")
            self.assertIn("displayName=panixida-k0s-b", request.call_args.args[2])
