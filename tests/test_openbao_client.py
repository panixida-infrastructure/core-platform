from copy import deepcopy
import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/kubernetes"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    bao = runpy.run_path(str(SCRIPTS / "configure-openbao.py"))


class OpenBaoClient(unittest.TestCase):
    def test_reuses_owned_client_and_group_without_granting_membership(self):
        client = deepcopy(bao["CLIENT"])
        group = {"path": "/openbao-admins", "attributes": {"core-platform": ["openbao"]}}
        found = [{"id": "one"}]
        api = Mock(side_effect=[found, found, client, found, found, group, {"value": "test"}])
        self.assertEqual(bao["configure"](api), "test")
        self.assertTrue(all(len(args) == 1 for args, _ in api.call_args_list))
        self.assertFalse(client["publicClient"])
        self.assertFalse(client["directAccessGrantsEnabled"])
        client["redirectUris"] = ["https://untrusted.invalid"]
        with self.assertRaises(SystemExit):
            bao["configure"](Mock(side_effect=[found, found, client]))

    def test_withholds_token_review_until_restored_roles_are_retired(self):
        grant = bao["enable_token_review"]
        with patch.dict(grant.__globals__, {"kubectl": Mock()}) as env:
            for roles in ([], ["observability"], ["contabo-observability", "observability"]):
                with self.assertRaises(SystemExit):
                    grant(roles)
            env["kubectl"].assert_not_called()
            grant(["contabo-observability"])
            env["kubectl"].assert_called_once()

    def test_gateway_rejects_overlapping_workers_and_promotions(self):
        verify = bao["verify_timeweb_stopped"]
        responses = [
            {"metadata": {"name": "core-platform"}},
            {"metadata": {"generation": 3}, "status": {"observedGeneration": 3},
             "spec": {"replicas": 0, "selector": {"matchLabels": {"app": "gateway"}}}},
            {"items": []}, {"spec": {"promotionPolicies": [{"autoPromotionEnabled": False}]}},
            {"items": [{"status": {"phase": "Succeeded"}}]},
        ]
        for invalid in ("replicas", "old-generation", "pod", "auto", "active", None):
            values = deepcopy(responses)
            if invalid == "replicas":
                values[1]["spec"]["replicas"] = 1
            elif invalid == "old-generation":
                values[1]["status"]["observedGeneration"] = 2
            elif invalid == "pod":
                values[2]["items"] = [{}]
            elif invalid == "auto":
                values[3]["spec"]["promotionPolicies"][0]["autoPromotionEnabled"] = True
            elif invalid == "active":
                values[4]["items"][0]["status"]["phase"] = "Running"
            get = Mock(side_effect=[json.dumps(v) for v in values])
            with self.subTest(invalid=invalid), patch.dict(verify.__globals__, {"kubectl": get}):
                if invalid:
                    with self.assertRaises(SystemExit):
                        verify("timeweb")
                else:
                    verify("timeweb")
                for call in get.call_args_list:
                    self.assertEqual(call.args[:2], ("--context", "timeweb"))

    def test_gateway_separates_registry_and_git_access(self):
        writes = {}
        bao["configure_gateway"](writes.__setitem__)
        for suffix, namespace, path in [
            ("gateway", "observability", "core-platform/telegram-alert-gateway"),
            ("kargo", "telegram-alert-gateway", "core-platform/github"),
        ]:
            name = "contabo-telegram-" + suffix
            role = writes["auth/kubernetes/role/" + name]
            self.assertEqual(role["bound_service_account_namespaces"], [namespace])
            self.assertEqual(role["bound_service_account_names"], ["telegram-alert-gateway-external-secrets"])
            self.assertEqual(role["token_policies"], [name])
            self.assertEqual(role["audience"], "openbao")
            policy = writes["sys/policies/acl/" + name]["policy"]
            self.assertEqual(policy.splitlines(), [
                'path "secret/data/' + p + '" { capabilities = ["read"] }'
                for p in (path, "applications/dotnet-template/registry")])

    def test_separates_human_and_workload_access(self):
        writes = {}
        bao["configure_auth"](writes.__setitem__, "test")
        admin = writes["auth/oidc/role/platform-admin"]
        self.assertEqual(admin["bound_claims"], {"groups": ["/openbao-admins"]})
        self.assertEqual(admin["user_claim"], "sub")
        self.assertEqual(admin["allowed_redirect_uris"], bao["CLIENT"]["redirectUris"])
        role = writes["auth/kubernetes/role/contabo-observability"]
        self.assertEqual(role["bound_service_account_names"], ["observability-external-secrets"])
        self.assertEqual(role["bound_service_account_namespaces"], ["observability"])
        self.assertEqual(role["audience"], "openbao")
        policy, = role["token_policies"]
        self.assertEqual(writes["sys/policies/acl/" + policy]["policy"],
                         'path "secret/data/core-platform/observability" { capabilities = ["read"] }')
