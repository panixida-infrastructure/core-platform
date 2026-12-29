import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "opentofu/scripts/check-vps-pilot-plan.py"
SPEC = importlib.util.spec_from_file_location("pilot", SOURCE)
pilot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pilot)


class PilotPlanTests(unittest.TestCase):
    def setUp(self):
        self.node = {"actions": ["create"], "after": dict(pilot.EXPECTED)}
        self.key = {"actions": ["create"], "after": {"type": "ssh"}}
        self.config = {"ssh_keys": {"references": [pilot.KEY + ".id"]}}
        self.plan = {
            "resource_changes": [
                {"mode": "managed", "address": pilot.NODE, "change": self.node},
                {"mode": "managed", "address": pilot.KEY, "change": self.key},
            ],
            "configuration": {"root_module": {"resources": [
                {"address": pilot.NODE, "expressions": self.config}
            ]}},
        }
        self.check = self.enterContext(patch.object(pilot, "ensure_instance_absent"))

    def test_first_order_checks_for_duplicates(self):
        pilot.verify(self.plan)
        self.check.assert_called_once_with()

    def test_unchanged_state_does_not_order(self):
        self.node["actions"] = self.key["actions"] = ["no-op"]
        pilot.verify(self.plan)
        self.check.assert_not_called()

    def test_wrong_product_region_period_or_image(self):
        for field, value in (("period", 24), ("region", "US-east"), ("image_id", "other"),
                             ("product_id", "V155")):
            with self.subTest(field=field), patch.dict(self.node["after"], {field: value}):
                with self.assertRaises(SystemExit):
                    pilot.verify(self.plan)
        self.check.assert_not_called()

    def test_reject_reinstall_replacement_or_deletion(self):
        for actions in (["update"], ["delete"], ["delete", "create"], ["create", "delete"]):
            self.node["actions"] = actions
            with self.subTest(actions=actions), self.assertRaises(SystemExit):
                pilot.verify(self.plan)

    def test_reject_addons_and_missing_ssh_reference(self):
        for config in ({"add_ons": [{}]}, {"license": {}}, {"ssh_keys": {}}):
            with self.subTest(config=config), patch.dict(self.config, config):
                with self.assertRaises(SystemExit):
                    pilot.verify(self.plan)

    def test_reject_drift_or_extra_resources(self):
        with patch.dict(self.plan, {"resource_drift": [{}]}), self.assertRaises(SystemExit):
            pilot.verify(self.plan)
        self.plan["resource_changes"].append(
            {"mode": "managed", "address": "contabo_instance.node_b", "change": self.node})
        with self.assertRaises(SystemExit):
            pilot.verify(self.plan)


class InstanceCheckTests(unittest.TestCase):
    def test_pending_payment_also_blocks_purchase(self):
        credentials = {"CNTB_OAUTH2_" + name: "test" for name in ("CLIENT_ID", "CLIENT_SECRET", "USER", "PASS")}
        pending = {"data": [{"status": "pending_payment"}], "_pagination": {"totalElements": 1}}
        with patch.dict(pilot.os.environ, credentials), patch.object(
            pilot, "request", side_effect=[{"access_token": "test"}, pending]
        ) as request:
            with self.assertRaisesRegex(SystemExit, "matching Contabo instance"):
                pilot.ensure_instance_absent()
            self.assertEqual(request.call_args.args[1], "GET")
            self.assertIn("displayName=panixida-k0s-a", request.call_args.args[2])
