import importlib.util
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import tempfile
import subprocess
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "kubernetes/apps-contabo/wireguard-portal"
spec = importlib.util.spec_from_file_location("vpn", APP / "reconcile.py")
vpn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vpn)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(directory) / "peers"
        self.metrics = vpn.Metrics()

    @patch.object(vpn, "reconcile")
    def test_failed_cycle_keeps_snapshot_and_retries_quickly(self, reconcile):
        self.state.write_text("previous\n", encoding="utf-8")
        modified = self.state.stat().st_mtime_ns

        def fail(metrics):
            with metrics.stage("portal_users"):
                raise TimeoutError

        reconcile.side_effect = fail
        self.enterContext(patch("builtins.print"))
        self.assertEqual(vpn.refresh(self.state, self.metrics), 2)
        self.assertEqual(self.state.read_text(encoding="utf-8"), "previous\n")
        self.assertEqual(self.state.stat().st_mtime_ns, modified)
        metrics = self.metrics.render(self.state).decode()
        self.assertIn('wireguard_reconcile_attempts_total{outcome="failure"} 1', metrics)
        self.assertIn('wireguard_reconcile_stage_failures_total{stage="portal_users"} 1', metrics)
        self.assertIn("wireguard_reconcile_snapshot_present 1", metrics)
        self.assertIsNone(vpn.ATTEMPT_DEADLINE.get())

    @patch.object(vpn, "reconcile", return_value=[])
    @patch.object(vpn, "remaining_time", side_effect=[1, TimeoutError()])
    def test_expired_attempt_cannot_publish_empty_snapshot(self, remaining_time, reconcile):
        self.state.write_text("previous\n", encoding="utf-8")
        self.enterContext(patch("builtins.print"))
        self.assertEqual(vpn.refresh(self.state, self.metrics), 2)
        self.assertEqual(self.state.read_text(encoding="utf-8"), "previous\n")
        self.assertFalse(self.state.with_suffix(".tmp").exists())

    @patch.object(vpn, "reconcile", return_value=[])
    def test_success_publishes_empty_snapshot_and_restores_regular_interval(self, reconcile):
        self.assertIn(b"wireguard_reconcile_snapshot_present 0", self.metrics.render(self.state))
        self.state.write_text("previous\n", encoding="utf-8")
        self.assertEqual(vpn.refresh(self.state, self.metrics), 20)
        self.assertEqual(self.state.read_text(encoding="utf-8"), "")
        metrics = self.metrics.render(self.state).decode()
        self.assertIn('wireguard_reconcile_attempts_total{outcome="success"} 1', metrics)
        self.assertIn("wireguard_reconcile_snapshot_age_seconds ", metrics)

    @patch.object(vpn, "HTTPConnection")
    @patch.object(vpn.time, "monotonic", return_value=100)
    def test_request_does_not_exceed_remaining_budget(self, monotonic, connection):
        connection.return_value.getresponse.return_value.status = 204
        token = vpn.ATTEMPT_DEADLINE.set(103)
        self.addCleanup(vpn.ATTEMPT_DEADLINE.reset, token)
        vpn.request("example", "/", "", timeout=8)
        connection.assert_called_once_with("example", timeout=3)


class AccessTests(unittest.TestCase):
    @patch.object(vpn, "request")
    def test_all_membership_pages_are_checked(self, request):
        request.side_effect = [[{"id": "one", "enabled": False}],
                               [{"id": "two", "enabled": True}], []]
        self.assertEqual(vpn.group_members("test", "Bearer test"), {"one": False, "two": True})
        self.assertIn("first=2", request.call_args.args[1])

    @patch.dict(os.environ, READER_SECRET="test", GROUP_ID="users")
    @patch.object(vpn, "request")
    @patch.object(vpn, "group_members")
    def test_user_and_ci_membership_grant_combined_access(self, group_members, request):
        request.side_effect = [{"access_token": "test"}, {"id": "ci"}]
        group_members.side_effect = [{"both": True, "user": True, "disabled": True},
                                     {"both": True, "ci": True, "disabled": False}]
        self.assertEqual(vpn.members(), {"both": "user", "user": "user", "ci": "ci"})

    @patch.dict(os.environ, READER_SECRET="test", GROUP_ID="users")
    @patch.object(vpn, "request")
    @patch.object(vpn, "group_members", return_value={"user": True})
    def test_rollout_before_ci_group_provisioning(self, group_members, request):
        request.side_effect = [{"access_token": "test"}, None]
        self.assertEqual(vpn.members(), {"user": "user"})
        self.assertTrue(request.call_args.kwargs["allow_missing"])
        group_members.assert_called_once_with("users", "Bearer test")

    @patch.object(vpn, "portal")
    @patch.object(vpn, "members")
    def test_revoke_every_key_on_disable_removal_and_retry(self, members, portal):
        members.return_value = {"ok": "user", "ci-admin": "ci", "ci": "ci"}
        users = [{"Identifier": name, "AuthSources": ["oauth"], "Disabled": name == "retry", "Locked": False,
                  "IsAdmin": name == "ci-admin"}
                 for name in ("disabled", "removed", "ok", "retry", "ci-admin", "ci")]
        devices = [{"Identifier": f"key/{i}=", "UserIdentifier": name, "Disabled": name == "retry",
                    "Addresses": [f"10.78.0.{i}/24"], "ExtraAllowedIPs": []}
                   for i, name in enumerate(("disabled", "disabled", "removed", "retry", "ok", "ci-admin", "ci"), 2)]
        reads = {"interface/all": [vpn.INTERFACE | {"Disabled": False}], "user/all": users,
                 "peer/by-interface/wg-users": devices}
        portal.side_effect = lambda path, *args: reads.get(path)
        self.assertEqual(vpn.reconcile(), ["key/6= 10.78.0.6/32 user", "key/8= 10.78.0.8/32 ci"])
        updates = [c.args for c in portal.call_args_list if len(c.args) > 1]
        self.assertEqual([u[0] for u in updates[:3]],
                         ["user/by-id/disabled", "user/by-id/removed", "user/by-id/ci-admin"])
        self.assertTrue(all(u[2]["Disabled"] for u in updates[:3]))
        self.assertEqual(updates[3:], [(f"peer/by-id/key%2F{i}%3D", "DELETE") for i in (2, 3, 4, 5, 7)])

    @patch.object(vpn, "portal")
    @patch.object(vpn, "members", side_effect=TimeoutError)
    def test_keycloak_outage_is_not_empty_membership(self, members, portal):
        portal.side_effect = [[vpn.INTERFACE | {"Disabled": False}], []]
        with self.assertRaises(TimeoutError):
            vpn.reconcile()
        self.assertEqual(portal.call_count, 2)


@unittest.skipUnless(os.getenv("GITHUB_ACTIONS") or os.getenv("TEST_WG_DOCKER"), "requires Linux Docker")
class PortalTests(unittest.TestCase):
    def test_private_dns(self):
        image = next(line.split()[1] for line in (APP / "portal.yaml").read_text().splitlines()
                     if "image: coredns/" in line)
        name = "vpn-dns-test-" + secrets.token_hex(6)
        self.addCleanup(subprocess.run, ["docker", "rm", "-f", name], capture_output=True)
        public = [arg for port in (53, 5353) for protocol in ("udp", "tcp")
                  for arg in ("-p", f"127.0.0.1::{port}/{protocol}")]
        subprocess.run(["docker", "run", "-d", "--name", name, "--cap-drop", "ALL", "--read-only",
                        "--cap-add", "NET_BIND_SERVICE", "--security-opt", "no-new-privileges",
                        "--user", "65532:65532", "--sysctl", "net.ipv4.ip_unprivileged_port_start=53",
                        *public,
                        "-v", f"{APP}/Corefile:/Corefile:ro", image, "-conf", "/Corefile"], check=True)

        def query(host, tcp, port=53):
            labels = b"".join(bytes([len(part)]) + part.encode() for part in host.split("."))
            packet = struct.pack("!6H", 1, 256, 1, 0, 0, 0) + labels + b"\x00\x00\x01\x00\x01"
            with socket.socket(type=socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as sock:
                sock.settimeout(2)
                sock.connect(("127.0.0.1", ports[port, tcp]))
                if tcp:
                    sock.sendall(struct.pack("!H", len(packet)) + packet)
                    with sock.makefile("rb") as stream:
                        length, = struct.unpack("!H", stream.read(2))
                        return stream.read(length)
                sock.send(packet)
                return sock.recv(512)

        try:
            ports = {(port, tcp): int(subprocess.check_output(["docker", "port", name, f"{port}/{protocol}"],
                                                               text=True).rsplit(":", 1)[1])
                     for port in (53, 5353) for tcp, protocol in ((False, "udp"), (True, "tcp"))}
        except subprocess.CalledProcessError:
            subprocess.run(["docker", "logs", name], check=False)
            raise
        for _ in range(15):
            try:
                query("vpn.contabo.panixida.ru", False)
                break
            except OSError:
                time.sleep(0.2)
        for tcp in (False, True):
            for host in ("identity.contabo.panixida.ru", "kargo.contabo.panixida.ru",
                         "rustfs.contabo.panixida.ru", "secrets.contabo.panixida.ru",
                         "grafana.contabo.panixida.ru", "sonar.contabo.panixida.ru", "vpn.contabo.panixida.ru"):
                response = query(host, tcp)
                self.assertEqual(response[3] & 15, 0)
                self.assertEqual(response[6:8], b"\x00\x01")
                self.assertEqual(response[-4:], socket.inet_aton("10.78.0.1"))
            for host in ("wg.contabo.panixida.ru", "s3.panixida.ru",
                         "kubernetes.default.svc.cluster.local", "example.org"):
                response = query(host, tcp)
                self.assertEqual(response[6:8], b"\x00\x00")
                self.assertFalse(response[3] & 128)
            response = query("sonar.contabo.panixida.ru", tcp, 5353)
            self.assertEqual(response[6:8], b"\x00\x01")
            self.assertEqual(response[-4:], socket.inet_aton("10.78.0.1"))
            for host in ("identity.contabo.panixida.ru", "grafana.contabo.panixida.ru", "example.org"):
                self.assertEqual(query(host, tcp, 5353)[6:8], b"\x00\x00")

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
            for role, expected, blocked in (("user", "clients", "ci_clients"), ("ci", "ci_clients", "clients")):
                with patch.object(vpn, "members", return_value={"viewer": role}):
                    binding, = vpn.reconcile()
                docker("exec", "-i", name, "sh", "-c", "cat >/access/peers", data=binding + "\n")
                time.sleep(6)
                self.assertIn("10.78.0.", docker("exec", name, "nft", "list", "set", "inet", "user_vpn", expected))
                self.assertNotIn("10.78.0.", docker("exec", name, "nft", "list", "set", "inet", "user_vpn", blocked))
            with patch.object(vpn, "members", return_value={}):
                self.assertEqual(vpn.reconcile(), [])
            self.assertFalse(docker("exec", name, "wg", "show", "wg-users", "peers"))
