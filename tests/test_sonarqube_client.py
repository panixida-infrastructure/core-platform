import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


class SonarQubeClient(unittest.TestCase):
    def setUp(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts" / "kubernetes"
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            self.module = runpy.run_path(str(scripts / "configure-sonarqube.py"))
        self.items = {}

    def api(self, path, method="GET", data=None):
        kind = path.split("?")[0].split("/")[0]
        if method == "POST":
            self.assertNotIn(kind, self.items)
            self.items[kind] = dict(data, id=kind, path="/" + data["name"])
        elif "?" in path:
            return [self.items[kind]] if kind in self.items else []
        else:
            return self.items[kind]

    def test_idempotent_signed_saml_client(self):
        configure = self.module["configure"]
        configure(self.api)
        configure(self.api)
        client = self.items["clients"]
        self.assertEqual(client["redirectUris"], ["https://sonar.contabo.panixida.ru/oauth2/callback/saml"])
        self.assertEqual(self.items["groups"]["path"], "/sonar-administrators")
        client["attributes"] = {**client["attributes"], "saml.assertion.signature": "false"}
        with self.assertRaises(SystemExit):
            configure(self.api)

    def test_restored_settings(self):
        settings = {}
        self.module["configure_server"](lambda _, item: settings.update({item["key"]: item["value"]}), "test")
        self.assertEqual(settings["sonar.core.serverBaseURL"], "https://sonar.contabo.panixida.ru")
        self.assertEqual(settings["sonar.auth.saml.providerId"], "https://identity.contabo.panixida.ru/realms/panixida")
        self.assertEqual(settings["sonar.auth.saml.certificate.secured"], "test")
        self.assertEqual(settings["sonar.forceAuthentication"], "true")
        self.assertEqual(settings["sonar.auth.saml.group.name"], "groups")
