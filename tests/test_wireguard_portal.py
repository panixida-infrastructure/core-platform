import importlib.util
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "kubernetes/apps-contabo/wireguard-portal"
spec = importlib.util.spec_from_file_location("vpn", APP / "reconcile.py")
vpn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vpn)


class AccessTests(unittest.TestCase):
    @patch.dict(os.environ, READER_SECRET="test", GROUP_ID="test")
    @patch.object(vpn, "request")
    def test_all_membership_pages_are_checked(self, request):
        request.side_effect = [{"access_token": "test"}, [{"id": "one", "enabled": False}],
                               [{"id": "two", "enabled": True}], []]
        self.assertEqual(vpn.members(), {"one": False, "two": True})
        self.assertIn("first=2", request.call_args.args[1])

    @patch.object(vpn, "portal")
    @patch.object(vpn, "members")
    def test_revoke_every_key_on_disable_removal_and_retry(self, members, portal):
        members.return_value = {"disabled": False, "ok": True}
        users = [{"Identifier": name, "AuthSources": ["oauth"], "Disabled": name == "retry", "Locked": False}
                 for name in ("disabled", "removed", "ok", "retry")]
        devices = [{"Identifier": f"key/{i}=", "UserIdentifier": name, "Disabled": name == "retry",
                    "Addresses": [f"10.78.0.{i}/24"], "ExtraAllowedIPs": []}
                   for i, name in enumerate(("disabled", "disabled", "removed", "retry", "ok"), 2)]
        reads = {"interface/all": [vpn.INTERFACE | {"Disabled": False}], "user/all": users,
                 "peer/by-interface/wg-users": devices}
        portal.side_effect = lambda path, *args: reads.get(path)
        self.assertEqual(vpn.reconcile(), ["key/6= 10.78.0.6/32"])
        updates = [c.args for c in portal.call_args_list if len(c.args) > 1]
        self.assertEqual([u[0] for u in updates[:2]], ["user/by-id/disabled", "user/by-id/removed"])
        self.assertTrue(all(u[2]["Disabled"] for u in updates[:2]))
        self.assertEqual(updates[2:], [(f"peer/by-id/key%2F{i}%3D", "DELETE") for i in range(2, 6)])

    @patch.object(vpn, "portal")
    @patch.object(vpn, "members", side_effect=TimeoutError)
    def test_keycloak_outage_is_not_empty_membership(self, members, portal):
        portal.side_effect = [[vpn.INTERFACE | {"Disabled": False}], []]
        with self.assertRaises(TimeoutError):
            vpn.reconcile()
        self.assertEqual(portal.call_count, 2)


@unittest.skipUnless(os.getenv("GITHUB_ACTIONS") or os.getenv("TEST_WG_DOCKER"), "requires Linux Docker")
class PortalTests(unittest.TestCase):
    def test_real_interface_and_revocation(self):
        image = next(line.split()[1] for line in (APP / "portal.yaml").read_text().splitlines()
                     if "image: wgportal/" in line)
        name = "portal-test-" + secrets.token_hex(6)
        token = secrets.token_hex(32)

        def docker(*args, data=None):
            result = subprocess.run(["docker", *args], capture_output=True, input=data, text=True,
                                    timeout=120, env=os.environ | {"WG_PORTAL_CORE_ADMIN_API_TOKEN": token})
            if result.returncode:
                self.fail(f"Docker {args[0]} failed ({result.returncode})")
            return result.stdout.strip()

        def api(path, method="GET", body=None):
            args = ["curl", "-sS", "-X", method, "-u", f"{vpn.ADMIN}:{token}",
                    "-H", "Content-Type: application/json", "-w", "\\n%{http_code}"]
            if body is not None:
                args.extend(["--data-binary", "@-"])
            output = docker("exec", "-i", name, *args, "http://127.0.0.1:8888/api/v1/" + path,
                            data=json.dumps(body) if body else None)
            payload, _, code = output.rpartition("\n")
            if code not in ("200", "204"):
                self.fail(f"{method} {path.split('/')[0]} returned {code}")
            result = json.loads(payload) if payload else None
            if path == "user/all":
                for user in result:
                    if user["Identifier"] == "viewer":
                        user["AuthSources"] = ["oauth"]
            return result

        self.addCleanup(subprocess.run, ["docker", "rm", "-fv", name], capture_output=True)
        docker("run", "-d", "--name", name, "--network", "none", "--cap-add", "NET_ADMIN",
               "--cap-drop", "ALL", "-v", f"{APP}/start.sh:/start.sh:ro", "--tmpfs", "/access",
               "-e", f"WG_PORTAL_CORE_ADMIN_USER={vpn.ADMIN}", "-e", "WG_PORTAL_CORE_ADMIN_API_TOKEN",
               "-e", "WG_PORTAL_CORE_ADMIN_PASSWORD=" + secrets.token_hex(32),
               "-e", "WG_PORTAL_ADVANCED_USE_IP_V6=false", "--entrypoint", "/bin/sh", image, "/start.sh")
        for _ in range(30):
            if subprocess.run(["docker", "exec", name, "curl", "-fsS", "http://127.0.0.1:8888/"],
                              capture_output=True).returncode == 0:
                break
            time.sleep(1)
        else:
            self.fail("Portal did not start in its isolated network namespace")
        with patch.object(vpn, "portal", api):
            vpn.ensure_interface()
            vpn.ensure_interface()
            api("user/new", "POST", {"Identifier": "viewer", "Password": secrets.token_hex(24)})
            peer = api("peer/prepare/wg-users")
            peer["UserIdentifier"] = "viewer"
            api("peer/new", "POST", peer)
            self.assertTrue(docker("exec", name, "wg", "show", "wg-users", "peers"))
            with patch.object(vpn, "members", return_value={"viewer": True}):
                binding, = vpn.reconcile()
            docker("exec", "-i", name, "sh", "-c", "cat >/access/peers", data=binding + "\n")
            time.sleep(6)
            self.assertIn("10.78.0.", docker("exec", name, "nft", "list", "set", "inet", "user_vpn", "clients"))
            with patch.object(vpn, "members", return_value={"viewer": False}):
                self.assertEqual(vpn.reconcile(), [])
            self.assertFalse(docker("exec", name, "wg", "show", "wg-users", "peers"))
