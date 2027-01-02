"""Check all Contabo sources and the platform settings shared across them."""

import importlib.util
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from contabo_manifests import read_yaml, render, render_application, validate_schemas


class ContaboApps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.version = read_yaml("kubernetes/k0s/contabo.yaml")["spec"]["k0s"]["version"].split("+")[0]
        cls.root = read_yaml("kubernetes/bootstrap/contabo/argocd-root.yaml")
        source = cls.root["spec"]["source"]
        cls.apps, cls.resources = {}, {}
        cls.entries = render("kubectl", "kustomize", source["path"])
        for app in cls.entries:
            if app["kind"] in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"):
                continue
            name = app["metadata"]["name"]
            if name in cls.apps:
                raise ValueError(f"Duplicate root entry {name}")
            cls.apps[name] = app
            docs = render_application(app, source, cls.version)
            if not docs:
                raise ValueError(f"{name} produced no manifests")
            cls.resources[name] = docs
            print(f"{name}: rendered {len(docs)} resources", flush=True)

    def resource(self, app, kind, name):
        matches = [r for r in self.resources[app] if r["kind"] == kind and r["metadata"]["name"] == name]
        self.assertEqual(len(matches), 1, f"{app}: expected one {kind}/{name}")
        return matches[0]

    def test_schemas(self):
        docs = [r for resources in self.resources.values() for r in resources]
        docs.extend(entry for entry in self.entries if entry["kind"] != "Chart")
        docs.append(read_yaml("scripts/sonarqube/job.yaml"))
        validate_schemas([self.root, *docs], self.version)

    def test_bootstrap(self):
        self.assertEqual(self.root["spec"]["source"]["path"], "kubernetes/apps-contabo")
        chart = self.apps["argo-cd"]
        self.assertEqual(chart, read_yaml("kubernetes/apps-contabo/argocd.yaml"))
        self.assertEqual(chart["metadata"]["namespace"], "kube-system")
        self.assertEqual(chart["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=false,Delete=false")

    def test_admin_ui(self):
        chart = yaml.safe_load(self.apps["argo-cd"]["spec"]["values"])
        self.assertEqual(chart["configs"]["cm"]["admin.enabled"], "true")
        self.assertTrue(chart["configs"]["params"]["server.insecure"])
        self.assertEqual(chart["configs"]["rbac"]["policy.default"], "role:authenticated")
        self.assertIn("g, /argocd-admins, role:admin", chart["configs"]["rbac"]["policy.csv"])
        argo = self.resource("argo-cd", "Deployment", "argo-cd-argocd-server")
        self.assertEqual(argo["spec"]["template"]["spec"]["hostAliases"], chart["global"]["hostAliases"])
        service = self.resource("argo-cd", "Service", "argo-cd-argocd-server")
        self.assertTrue(any(p["port"] == 80 for p in service["spec"]["ports"]))
        headlamp = self.resource("headlamp", "Service", "headlamp-serving")
        self.assertEqual(headlamp["apiVersion"], "serving.knative.dev/v1")
        self.assertEqual(headlamp["metadata"]["labels"]["networking.knative.dev/visibility"], "cluster-local")
        self.assertEqual(headlamp["spec"]["template"]["metadata"]["annotations"]["autoscaling.knative.dev/min-scale"], "0")
        self.assertFalse(any(r["kind"] == "Deployment" for r in self.resources["headlamp"]))
        self.assertEqual(headlamp["spec"]["template"]["spec"]["hostAliases"], chart["global"]["hostAliases"])
        bindings = {
            r["metadata"]["name"]: (r["roleRef"]["name"], [(s["kind"], s["name"]) for s in r["subjects"]])
            for r in self.resources["headlamp"] if r["kind"] == "ClusterRoleBinding"
        }
        self.assertEqual(bindings, {
            "headlamp-admins": ("cluster-admin", [("Group", "keycloak:headlamp-admins")]),
            "headlamp-viewers": ("view", [("Group", "keycloak:headlamp-viewers")]),
            "headlamp-cluster-view": ("headlamp-cluster-view", [("Group", "keycloak:headlamp-viewers")]),
        })
        role = self.resource("headlamp", "ClusterRole", "headlamp-cluster-view")
        for rule in role["rules"]:
            self.assertNotIn("secrets", rule["resources"])
            self.assertNotIn("*", rule["resources"])
            self.assertEqual(rule["verbs"], ["get", "list", "watch"])
        container, = headlamp["spec"]["template"]["spec"]["containers"]
        self.assertIn("-oidc-use-pkce=true", container["args"])
        self.assertIn("-oidc-callback-url=https://k8s.contabo.panixida.ru/oidc-callback", container["args"])
        route = self.resource("headlamp", "HTTPRoute", "headlamp")
        self.assertEqual(route["spec"]["parentRefs"][0]["name"], "core-platform")
        rule, = route["spec"]["rules"]
        self.assertEqual(rule["filters"][0]["urlRewrite"]["hostname"], "headlamp-serving.headlamp.svc.cluster.local")
        self.assertEqual(rule["backendRefs"], [{"name": "core-platform-knative", "namespace": "envoy-gateway-system", "port": 8443}])
        tls = self.resource("headlamp", "BackendTLSPolicy", "headlamp-knative")
        self.assertEqual(tls["spec"]["validation"], {"hostname": "k8s.contabo.panixida.ru", "wellKnownCACertificates": "System"})
        self.assertEqual(tls["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"],
                         route["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])
        self.assertEqual(self.resource("headlamp", "ReferenceGrant", "headlamp-knative")["spec"]["to"],
                         [{"group": "", "kind": "Service", "name": "core-platform-knative"}])
        policy = self.resource("headlamp", "NetworkPolicy", "headlamp-serving")["spec"]
        self.assertEqual(policy["podSelector"]["matchLabels"], {"serving.knative.dev/service": "headlamp-serving"})
        self.assertEqual(policy["ingress"][0]["ports"], [{"port": 8012}])
        self.assertEqual([p["podSelector"]["matchLabels"] for p in policy["ingress"][0]["from"]],
                         [{"gateway.envoyproxy.io/owning-gateway-name": "core-platform"}, {"app": "activator"}])

    def test_gateway_monitoring(self):
        role = self.resource("metrics", "Role", "gateway-probes")
        self.assertEqual(role["rules"][0]["resourceNames"], ["core-platform", "core-platform-public"])
        self.assertEqual(role["rules"][0]["verbs"], ["get"])
        role = self.resource("headlamp", "Role", "gateway-probes-headlamp")
        self.assertTrue(all(r["verbs"] == ["get"] for r in role["rules"]))
        self.assertEqual(role["rules"][1]["resourceNames"], ["headlamp-serving"])
        catalog = self.resource("grafana", "ConfigMap", "infrastructure-releases")["data"]["catalog.json"]
        components = json.loads(catalog)["components"]
        self.assertFalse(any(c["installed"].get("kind", "").startswith("timeweb-") for c in components))
        self.assertIn("RustFS", {c["name"] for c in components})
        headlamp, = [c for c in components if c["name"] == "Headlamp"]
        self.assertEqual(headlamp["installed"]["kind"], "knative-service")
        self.assertNotIn("Headlamp chart", {c["name"] for c in components})
        release = self.resource("grafana", "Deployment", "infrastructure-releases")
        self.assertNotIn("timeweb-token", {v["name"] for v in release["spec"]["template"]["spec"]["volumes"]})

    def test_headlamp_probe_does_not_make_an_http_request(self):
        spec = importlib.util.spec_from_file_location("gateway_probes", Path("kubernetes/apps-contabo/metrics/gateway-probes.py"))
        probes = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probes)
        host = "k8s.contabo.panixida.ru"
        service = {"metadata": {"generation": 3}, "status": {
            "observedGeneration": 3, "conditions": [{"type": "Ready", "status": "True"}],
            "traffic": [{"revisionName": "headlamp-serving-00001", "percent": 100}],
        }}
        scale = {"status": {"desiredScale": 0, "actualScale": 0}}
        with patch.object(probes.socket, "create_connection") as connect, \
                patch.object(probes.ssl, "create_default_context") as context, \
                patch.object(probes, "route_ready", return_value=True) as ready, \
                patch.object(probes, "kube_get", side_effect=[service, scale]):
            result = probes.check((host, "private", "headlamp-https"))
            self.assertEqual(result, (host, "private", 1, None, None, 1))
            self.assertEqual(ready.call_count, 2)
            self.assertEqual(connect.call_count, 2)
            tls = context.return_value.wrap_socket.return_value
            self.assertEqual(tls.close.call_count, 2)
            tls.sendall.assert_not_called()
        with patch.object(probes, "GatewayConnection") as connection:
            self.assertEqual(probes.check((host, "public", "https")), (host, "public", 0, None, None, 0))
            connection.assert_not_called()

    def test_envoy_gateway(self):
        app, ns = "envoy-gateway", "envoy-gateway-system"
        self.assertEqual(self.apps[app]["spec"]["destination"]["namespace"], ns)
        self.assertEqual(self.resource(app, "Deployment", app)["spec"]["replicas"], 2)
        for crd in ("gateways.gateway.networking.k8s.io", "envoyproxies.gateway.envoyproxy.io"):
            self.resource(app, "CustomResourceDefinition", crd)

        ref = self.resource(app, "GatewayClass", "envoy")["spec"]["parametersRef"]
        self.assertEqual(ref["namespace"], ns)
        proxy = self.resource(app, "EnvoyProxy", ref["name"])
        self.assertEqual(proxy["metadata"]["namespace"], ns)
        provider = proxy["spec"]["provider"]["kubernetes"]
        self.assertEqual(provider["envoyService"]["type"], "ClusterIP")
        self.assertEqual(provider["envoyDeployment"]["replicas"], 2)
        self.assertEqual(provider["envoyPDB"]["minAvailable"], 1)
        self.assertNotIn("envoyDaemonSet", provider)

        for name in ("core-platform", "core-platform-public"):
            gateway = self.resource(app, "Gateway", name)
            self.assertEqual(gateway["metadata"]["namespace"], ns)
            self.assertEqual(gateway["spec"]["gatewayClassName"], "envoy")
            listener, = [item for item in gateway["spec"]["listeners"] if item["name"] == "http"]
            self.assertEqual((listener["protocol"], listener["port"]), ("HTTP", 80))
            allowed = listener["allowedRoutes"]["namespaces"]
            self.assertEqual(allowed["from"], "Selector")
            rule, = allowed["selector"]["matchExpressions"]
            self.assertEqual(rule["key"], "kubernetes.io/metadata.name")
            self.assertEqual(rule["operator"], "In")
            namespaces = [ns, "tactical-heroes-admin-development"]
            if name == "core-platform":
                namespaces.append("headlamp")
            else:
                namespaces += [
                    "tactical-heroes-development", "dotnet-template-development",
                    "tactical-heroes-production", "tactical-heroes-admin-production", "dotnet-template-production",
                ]
            self.assertCountEqual(rule["values"], namespaces)
        internal = self.resource(app, "Gateway", "core-platform")["spec"]
        self.assertNotIn("infrastructure", internal)
        listener, = [l for l in internal["listeners"] if l["name"] == "headlamp-knative-https"]
        self.assertEqual((listener["protocol"], listener["port"]), ("HTTPS", 8443))
        self.assertEqual(listener["allowedRoutes"]["namespaces"]["selector"]["matchLabels"],
                         {"kubernetes.io/metadata.name": "headlamp"})
        public = self.resource(app, "Gateway", "core-platform-public")["spec"]
        self.assertNotIn(8443, [l["port"] for l in public["listeners"]])

    def test_public_gateway(self):
        app = "envoy-gateway"
        gateway = self.resource(app, "Gateway", "core-platform-public")["spec"]
        issuer = self.resource("keycloak", "Issuer", "letsencrypt-production")
        solver, = issuer["spec"]["acme"]["solvers"]
        self.assertEqual(solver["http01"]["gatewayHTTPRoute"]["parentRefs"], [{
            "name": "core-platform-public", "namespace": "envoy-gateway-system",
            "kind": "Gateway", "sectionName": "http",
        }])
        ref = gateway["infrastructure"]["parametersRef"]
        proxy = self.resource(app, "EnvoyProxy", ref["name"])
        self.assertEqual(proxy["metadata"]["namespace"], "envoy-gateway-system")
        provider = proxy["spec"]["provider"]["kubernetes"]
        self.assertEqual(provider["envoyService"]["type"], "ClusterIP")
        self.assertNotIn("envoyDeployment", provider)
        daemon = provider["envoyDaemonSet"]
        affinity = daemon["pod"]["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        term, = affinity["nodeSelectorTerms"]
        rule, = term["matchExpressions"]
        self.assertEqual(rule["key"], "kubernetes.io/hostname")
        self.assertEqual(rule["operator"], "In")
        self.assertCountEqual(rule["values"], ["panixida-k0s-a", "panixida-k0s-b"])
        self.assertEqual(daemon["patch"]["type"], "StrategicMerge")
        pod = daemon["patch"]["value"]["spec"]["template"]["spec"]
        self.assertFalse(pod.get("hostNetwork"))
        container, = pod["containers"]
        self.assertEqual(container["name"], "envoy")
        self.assertCountEqual([(p["hostPort"], p["containerPort"], p["protocol"]) for p in container["ports"]],
                              [(80, 10080, "TCP"), (443, 10443, "TCP")])

    def test_prune_after_healthy_sync(self):
        for entry in self.entries:
            meta = entry["metadata"]
            options = meta["annotations"]["argocd.argoproj.io/sync-options"].split(",")
            self.assertTrue({"Prune=false", "Delete=false"}.issubset(options), meta["name"])

        for app in [self.root, *self.entries]:
            if app["kind"] != "Application":
                continue
            with self.subTest(app=app["metadata"]["name"]):
                policy = app["spec"]["syncPolicy"]
                automated = policy["automated"]
                self.assertIs(automated.get("enabled", True), True)
                self.assertIs(automated["prune"], True)
                self.assertFalse(automated.get("allowEmpty"))
                self.assertIn("PruneLast=true", policy["syncOptions"])
                self.assertNotIn("Prune=false", policy["syncOptions"])

    def test_development_cutover(self):
        self.verify_application_routes_and_releases("development", "development")

    def test_production_cutover(self):
        self.verify_application_routes_and_releases("production", "main")

    def verify_application_routes_and_releases(self, environment, branch):
        namespace = self.resource(f"{environment}-secrets", "Namespace", f"{environment}-applications")
        self.assertEqual(namespace["metadata"]["labels"].get("kargo.akuity.io/project"), "true")
        public = self.resource("envoy-gateway", "Gateway", "core-platform-public")["spec"]
        releases = {
            "tactical-heroes": "tactical-heroes-api",
            "tactical-heroes-admin": "tactical-heroes-admin",
            "dotnet-template": "dotnet-template",
        }
        for project, release in releases.items():
            namespace = f"{project}-{environment}"
            with self.subTest(application=namespace):
                app = self.apps[namespace]
                self.assertEqual(app["spec"]["destination"]["namespace"], namespace)
                self.assertEqual(app["metadata"]["annotations"]["kargo.akuity.io/authorized-stage"],
                                 f"{environment}-applications:{release}")
                store = self.resource(namespace, "SecretStore", "openbao")["spec"]
                self.assertEqual(store["controller"], namespace)
                provider = store["provider"]["vault"]
                self.assertTrue(provider["server"].startswith("https://"))
                self.assertEqual(provider["auth"]["kubernetes"]["role"], f"contabo-{namespace}")
                route, = [r["spec"] for r in self.resources[namespace] if r["kind"] == "HTTPRoute"
                          and any(rule.get("backendRefs") for rule in r["spec"]["rules"])]
                parent, = route["parentRefs"]
                self.assertEqual(parent["name"], "core-platform-public")
                listener, = [listener for listener in public["listeners"] if listener["name"] == parent["sectionName"]]
                certificate = self.resource("envoy-gateway", "Certificate", namespace)["spec"]
                self.assertEqual(certificate["dnsNames"], route["hostnames"])
                self.assertEqual(listener["tls"]["certificateRefs"], [{"name": certificate["secretName"]}])
                self.assertEqual(listener["allowedRoutes"]["namespaces"]["selector"]["matchLabels"],
                                 {"kubernetes.io/metadata.name": namespace})

                stage = self.resource(f"{environment}-kargo", "Stage", release)
                warehouse = self.resource(f"{environment}-kargo", "Warehouse", release)["spec"]
                self.assertEqual(len(warehouse["subscriptions"]), 2)
                for subscription in warehouse["subscriptions"]:
                    self.assertEqual(subscription["image"]["allowTagsRegexes"], [f"^{environment}-[0-9]+$"])
                steps = stage["spec"]["promotionTemplate"]["spec"]["steps"]
                self.assertEqual(steps[0]["config"]["checkout"][0]["branch"], branch)
                self.assertEqual(steps[-1]["config"]["apps"], [{"name": namespace, "namespace": "argocd"}])

    def test_development_uses_shared_valkey(self):
        self.verify_shared_valkey("development")

    def test_production_uses_shared_valkey(self):
        self.verify_shared_valkey("production")

    def verify_shared_valkey(self, environment):
        app = f"tactical-heroes-{environment}"
        secret = self.resource(app, "ExternalSecret", "tactical-heroes-api-config")["spec"]
        template = secret["target"]["template"]["data"]
        database = "valkey-cluster.valkey.svc.cluster.local"
        self.assertIn(database + ":6379,ssl=true,sslHost=" + database, template["ConnectionStrings__Redis"])
        self.assertIn(f"user=tactical-heroes-{environment}", template["ConnectionStrings__Redis"])
        self.assertEqual(template["SignalR__Redis__ChannelPrefix"], f"tactical-heroes:{environment}")
        workload = self.resource(app, "Deployment", f"tactical-heroes-api-{environment}-application")
        pod = workload["spec"]["template"]["spec"]
        self.assertIn({"name": "valkey-ca", "configMap": {"name": "valkey-trust"}}, pod["volumes"])
        secret_ref = {"secretRef": {"name": secret["target"]["name"]}}
        self.assertTrue(any(secret_ref in container.get("envFrom", []) for container in pod["containers"]))
        self.assertFalse(any(r["kind"] == "StatefulSet" for r in self.resources[app]))
        cluster = self.resource("valkey", "ValkeyCluster", "cluster")["spec"]
        acl = next(user for user in cluster["acl"]["users"] if user["name"] == app)
        self.assertEqual(acl["password"]["secret"]["name"], "valkey-credentials")
        self.assertIn("cluster|nodes", acl["commands"]["allow"])
        self.assertEqual(acl["channels"]["patterns"], [f"tactical-heroes:{environment}*"])
        cert = self.resource("valkey", "Certificate", "valkey-cluster-tls")["spec"]
        self.assertEqual(cluster["networking"]["tls"]["certificates"]["server"]["secretName"], cert["secretName"])
        self.assertEqual(cert["dnsNames"], [database, "*." + database])
        policy = self.resource("valkey", "NetworkPolicy", "valkey-cluster")["spec"]
        self.assertEqual(policy["podSelector"]["matchLabels"]["valkey.io/cluster"], "cluster")
        peer = {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": app}},
            "podSelector": {"matchLabels": {"app.kubernetes.io/instance": f"tactical-heroes-api-{environment}"}},
        }
        self.assertTrue(any(peer in rule["from"] and rule["ports"] == [{"port": 6379}]
                            for rule in policy["ingress"]))

    def test_valkey_cluster_topology(self):
        cluster = self.resource("valkey", "ValkeyCluster", "cluster")
        spec = cluster["spec"]
        self.assertEqual((spec["shards"], spec["replicasPerShard"]), (3, 1))
        self.assertEqual(spec["scheduling"]["node"]["spread"], {
            "shard": {"mode": "Required"},
            "primaries": {"mode": "Preferred"},
        })
        self.assertEqual(spec["persistence"]["reclaimPolicy"], "Retain")
        self.assertEqual(spec["config"]["appendonly"], "yes")
        self.assertEqual(spec["networking"]["discovery"]["preferredEndpointType"], "Hostname")
        self.assertIn("Prune=false", cluster["metadata"]["annotations"]["argocd.argoproj.io/sync-options"])
        self.assertFalse(any(resource["kind"] in ("StatefulSet", "Deployment", "Service")
                             for resource in self.resources["valkey"]))
        operator = self.resource("valkey-operator", "Deployment", "valkey-operator")
        containers = operator["spec"]["template"]["spec"]["containers"]
        self.assertTrue(any(c["image"].endswith(":v1.0.0-rc1") for c in containers))
        crd = self.resource("valkey-operator", "CustomResourceDefinition", "valkeyclusters.valkey.io")
        self.assertIn({"name": "v1beta1", "storage": True},
                      [{"name": version["name"], "storage": version["storage"]} for version in crd["spec"]["versions"]])

    def test_prune_protection(self):
        policy, = [r for r in self.entries if r["kind"] == "ValidatingAdmissionPolicy"]
        binding, = [r for r in self.entries if r["kind"] == "ValidatingAdmissionPolicyBinding"]
        self.assertEqual(binding["spec"], {"policyName": policy["metadata"]["name"], "validationActions": ["Deny"]})

        def wave(r):
            return int(r["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0"))

        self.assertLess(wave(policy), wave(binding))
        self.assertLess(wave(binding), min(map(wave, self.apps.values())))
        controller, = [r for r in self.resources["argo-cd"] if r["kind"] == "StatefulSet"
                       and r["metadata"]["name"].endswith("-application-controller")]
        sa = controller["spec"]["template"]["spec"]["serviceAccountName"]
        namespace = self.apps["argo-cd"]["spec"]["namespace"]
        spec = policy["spec"]
        self.assertEqual(spec["failurePolicy"], "Fail")
        self.assertEqual(spec["validations"][0]["expression"],
                         f"request.userInfo.username != 'system:serviceaccount:{namespace}:{sa}'")
        self.assertNotIn("matchConditions", spec)
        self.assertEqual(set(spec["matchConstraints"]), {"resourceRules"})
        protected = set()
        for rule in spec["matchConstraints"]["resourceRules"]:
            self.assertEqual(rule["operations"], ["DELETE"])
            self.assertEqual(rule["apiVersions"], ["*"])
            self.assertNotIn("resourceNames", rule)
            group, = rule["apiGroups"]
            protected.update((group, resource) for resource in rule["resources"])
        self.assertEqual(protected, {
            ("", "namespaces"), ("", "persistentvolumes"), ("", "persistentvolumeclaims"), ("", "secrets"),
            ("apiextensions.k8s.io", "customresourcedefinitions"), ("external-secrets.io", "externalsecrets"),
            ("postgresql.cnpg.io", "clusters"), ("postgresql.cnpg.io", "databases"),
            ("postgresql.cnpg.io", "databaseroles"), ("postgresql.cnpg.io", "backups"),
            ("valkey.io", "valkeyclusters"), ("valkey.io", "valkeynodes"),
            ("storage.k8s.io", "storageclasses"), ("longhorn.io", "volumes"), ("longhorn.io", "backups"),
            ("argoproj.io", "applications"), ("argoproj.io", "applicationsets"), ("helm.k0sproject.io", "charts"),
        })

    def test_data_retention(self):
        for name, resources in self.resources.items():
            for item in resources:
                kind, meta = item["kind"], item["metadata"]
                options = (meta.get("annotations") or {}).get("argocd.argoproj.io/sync-options", "").split(",")
                if kind in ("Cluster", "Database", "DatabaseRole") and item["apiVersion"].startswith("postgresql.cnpg.io/"):
                    self.assertTrue({"Prune=false", "Delete=false"}.issubset(options), meta["name"])
                if kind == "ConfigMap" and name in ("wireguard-portal", "keycloak"):
                    self.assertNotIn("Prune=false", options, meta["name"])
                if kind == "StatefulSet" and item["spec"].get("volumeClaimTemplates"):
                    retention = item["spec"].get("persistentVolumeClaimRetentionPolicy", {})
                    self.assertEqual(retention.get("whenDeleted", "Retain"), "Retain", meta["name"])

    def test_user_vpn_gateway(self):
        ns = "envoy-gateway-system"
        app = "wireguard-portal"
        service = self.resource("envoy-gateway", "Service", "core-platform-https")
        self.assertEqual(service["metadata"]["namespace"], ns)
        self.assertEqual(service["spec"]["type"], "ClusterIP")
        self.assertEqual(service["spec"]["selector"], {
            "gateway.envoyproxy.io/owning-gateway-name": "core-platform",
            "gateway.envoyproxy.io/owning-gateway-namespace": ns,
        })
        port, = service["spec"]["ports"]
        self.assertEqual((port["port"], port["targetPort"]), (443, 10443))

        pod = self.resource(app, "Deployment", app)["spec"]["template"]["spec"]
        containers = {c["name"]: c for c in pod["containers"]}
        relay = containers["private-gateway"]
        self.assertEqual(relay["args"][1], f"TCP4:{service['metadata']['name']}.{ns}.svc:443")
        self.assertTrue(relay["args"][0].startswith("TCP4-LISTEN:443,"))
        self.assertEqual([p["hostPort"] for c in pod["containers"] for p in c.get("ports", [])
                          if "hostPort" in p], [51821])
        config, = [r for r in self.resources[app] if r["kind"] == "ConfigMap"]
        dns = containers["private-dns"]
        mount, = dns["volumeMounts"]
        volume, = [v for v in pod["volumes"] if v["name"] == mount["name"]]
        self.assertEqual(volume["configMap"]["name"], config["metadata"]["name"])
        self.assertEqual(dns["args"], ["-conf", mount["mountPath"] + "/Corefile"])

        public = self.resource("envoy-gateway", "Gateway", "core-platform-public")["spec"]
        private = self.resource("envoy-gateway", "Gateway", "core-platform")["spec"]
        for owner, section in (("keycloak", "identity-https"), (app, "vpn-https"),
                               ("kargo", "kargo-https"), ("rustfs", "rustfs-https"),
                               ("openbao", "openbao-https"), ("sonarqube", "sonarqube-https"),
                               ("grafana", "grafana-https"), ("argocd-ui", "argocd-https"),
                               ("headlamp", "headlamp-https")):
            route = self.resource(owner, "HTTPRoute", owner)["spec"]
            host, = route["hostnames"]
            self.assertIn(host, config["data"]["Corefile"].split())
            parents = [{"name": "core-platform", "namespace": ns, "sectionName": section}]
            if owner == "sonarqube":
                parents.append({"name": "core-platform", "namespace": ns, "sectionName": "sonarqube-ci-https"})
            self.assertEqual(route["parentRefs"], parents)
            self.assertNotIn(host, [listener.get("hostname") for listener in public["listeners"]])
            tls, = [x for x in private["listeners"] if x["name"] == section]
            self.assertEqual((tls["hostname"], tls["protocol"], tls["port"]), (host, "HTTPS", 443))
            self.assertEqual(tls["tls"]["mode"], "Terminate")
            allowed = tls["allowedRoutes"]["namespaces"]
            self.assertEqual(allowed["from"], "Selector")
            namespace = self.resource(owner, "HTTPRoute", owner)["metadata"]["namespace"]
            self.assertEqual(allowed["selector"]["matchLabels"]["kubernetes.io/metadata.name"], namespace)
            cert, = [r for r in self.resources[owner] if r["kind"] == "Certificate" and host in r["spec"].get("dnsNames", [])]
            self.assertEqual(tls["tls"]["certificateRefs"], [{"name": cert["spec"]["secretName"]}])
            self.assertEqual(cert["spec"]["issuerRef"]["name"], "letsencrypt-production")

            if owner == "headlamp":
                continue
            policy = self.resource(owner, "NetworkPolicy", owner)["spec"]
            backend, = [b for rule in route["rules"] for b in rule.get("backendRefs", [])]
            workloads = "argo-cd" if owner == "argocd-ui" else owner
            service = self.resource(workloads, "Service", backend["name"])["spec"]
            self.assertEqual(service.get("type", "ClusterIP"), "ClusterIP")
            port, = [p for p in service["ports"] if p["port"] == backend["port"]]
            target = port.get("targetPort", port["port"])
            pod, = [r["spec"]["template"] for r in self.resources[workloads]
                    if r["kind"] in ("Deployment", "StatefulSet") and
                    service["selector"].items() <= r["spec"]["template"]["metadata"]["labels"].items()]
            self.assertTrue(policy["podSelector"]["matchLabels"].items() <= pod["metadata"]["labels"].items())
            if isinstance(target, str):
                target, = [p["containerPort"] for c in pod["spec"]["containers"] for p in c.get("ports", [])
                           if p.get("name") == target]
            ingress, = [rule for rule in policy["ingress"]
                        if any(p["port"] == target for p in rule["ports"])
                        and any(src.get("namespaceSelector", {}).get("matchLabels", {}).get(
                            "kubernetes.io/metadata.name") == ns for src in rule["from"])]
            self.assertEqual(ingress["from"], [{
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}},
                "podSelector": {"matchLabels": {"gateway.envoyproxy.io/owning-gateway-name": "core-platform"}},
            }])

    def test_sonarqube_repository_job_has_private_service_access(self):
        job = read_yaml("scripts/sonarqube/job.yaml")
        labels = job["spec"]["template"]["metadata"]["labels"]
        namespace = job["metadata"]["namespace"]
        source = {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}},
            "podSelector": {"matchLabels": labels},
        }
        for app, port in (("openbao", 8200), ("sonarqube", 9000), ("wireguard-portal", 8888)):
            with self.subTest(app=app):
                policy = self.resource(app, "NetworkPolicy", app)
                target = self.apps[app]["spec"]["destination"]["namespace"]
                peer = source if target != namespace else {"podSelector": source["podSelector"]}
                rule, = [r for r in policy["spec"]["ingress"] if r.get("from") == [peer]]
                self.assertEqual([p["port"] for p in rule["ports"]], [port])

    def test_ci_vpn_only_relays_to_sonarqube(self):
        ns = "envoy-gateway-system"
        service = self.resource("envoy-gateway", "Service", "sonarqube-ci-https")
        self.assertEqual(service["metadata"]["namespace"], ns)
        self.assertEqual(service["spec"]["type"], "ClusterIP")
        self.assertEqual(service["spec"]["selector"], {
            "gateway.envoyproxy.io/owning-gateway-name": "core-platform",
            "gateway.envoyproxy.io/owning-gateway-namespace": ns,
        })
        port, = service["spec"]["ports"]
        self.assertEqual(port["port"], 443)

        private = self.resource("envoy-gateway", "Gateway", "core-platform")["spec"]
        listener, = [item for item in private["listeners"] if item["port"] == port["targetPort"]]
        self.assertEqual((listener["name"], listener["hostname"], listener["protocol"]),
                         ("sonarqube-ci-https", "sonar.contabo.panixida.ru", "HTTPS"))
        self.assertEqual(listener["tls"], {
            "mode": "Terminate", "certificateRefs": [{"name": "sonarqube-contabo-tls"}],
        })
        self.assertEqual(listener["allowedRoutes"], {
            "kinds": [{"kind": "HTTPRoute"}],
            "namespaces": {"from": "Selector", "selector": {"matchLabels": {"kubernetes.io/metadata.name": "quality"}}},
        })

        pod = self.resource("wireguard-portal", "Deployment", "wireguard-portal")["spec"]["template"]["spec"]
        relay, = [container for container in pod["containers"] if container["name"] == "sonar-gateway"]
        self.assertTrue(relay["args"][0].startswith("TCP4-LISTEN:8443,"))
        self.assertEqual(relay["args"][1], f"TCP4:{service['metadata']['name']}.{ns}.svc:443")

    def test_grafana(self):
        server, = self.resource("grafana", "Deployment", "grafana")["spec"]["template"]["spec"]["containers"]
        env = {entry["name"]: entry.get("value") for entry in server["env"]}
        self.assertEqual(env["GF_AUTH_GENERIC_OAUTH_ROLE_ATTRIBUTE_STRICT"], "true")
        self.assertEqual(env["GF_AUTH_BASIC_ENABLED"], "true")
        self.assertEqual(env["GF_AUTH_DISABLE_LOGIN_FORM"], "false")
        self.assertEqual(env["GF_AUTH_ANONYMOUS_ENABLED"], "false")
        self.assertEqual(env["GF_DATABASE_SSL_MODE"], "verify-full")
        sources = self.resource("grafana", "ConfigMap", "grafana-datasources")["data"]["datasources.yml"]
        stores = {s["uid"]: s for s in yaml.safe_load(sources)["datasources"]}
        self.assertEqual(set(stores), {"victoriametrics", "victorialogs", "victoriatraces", "alertmanager"})
        for name in ("victoriametrics", "victorialogs", "victoriatraces"):
            self.assertTrue(stores[name]["url"].startswith("https://"))
            self.assertTrue(stores[name]["jsonData"]["tlsAuthWithCACert"])
            for key in ("basicAuthPassword", "tlsCACert"):
                self.assertIn(stores[name]["secureJsonData"][key].removeprefix("$"), env)
        dashboards = self.resource("grafana", "ConfigMap", "grafana-dashboards")["data"]
        self.assertGreaterEqual(len(dashboards), 9)
        for raw in dashboards.values():
            self.assertTrue(json.loads(raw)["panels"])
            self.assertNotIn("timeweb-", raw.lower())
        self.assertIn("cnpg_collector_up", dashboards["postgresql-managed.json"])
        self.assertIn("redis_up", dashboards["valkey-managed.json"])

    def test_control_plane_and_pipeline_metrics(self):
        collector = read_yaml("kubernetes/apps-contabo/metrics/collector-values.yaml")
        scrape_configs = collector["alternateConfig"]["receivers"]["prometheus/kubernetes"]["config"]["scrape_configs"]
        by_job = {job["job_name"]: job for job in scrape_configs}
        relabel, = by_job["kubernetes-apiserver"]["metric_relabel_configs"]
        self.assertEqual(relabel["action"], "keep")
        for name in ("apiserver_resource_objects", "go_memstats_heap_alloc_bytes",
                     *(f"apiserver_request_duration_seconds_{suffix}" for suffix in ("bucket", "sum", "count"))):
            self.assertIsNotNone(re.fullmatch(relabel["regex"], name))

        traces = by_job["victoriatraces"]
        self.assertEqual(traces["scheme"], "https")
        self.assertEqual(traces["static_configs"], [
            {"targets": ["victoriatraces.observability.svc.cluster.local:10428"]}])
        self.assertEqual(traces["basic_auth"], {
            "username": "collector", "password_file": "/etc/otel/traces-scrape/password"})
        self.assertEqual(traces["tls_config"], {"ca_file": "/etc/otel/traces-scrape/ca.crt"})
        deploy = self.resource("metrics", "Deployment", "otel-collector")
        pod = deploy["spec"]["template"]["spec"]
        projected, = [v["projected"] for v in pod["volumes"] if v["name"] == "traces-scrape"]
        self.assertEqual(projected["sources"], [
            {"secret": {"name": "victoriatraces-tls", "items": [{"key": "ca.crt", "path": "ca.crt"}]}},
            {"secret": {"name": "victoriatraces-credentials", "items": [{"key": "password", "path": "password"}]}},
        ])
        self.assertIn({"name": "traces-scrape", "mountPath": "/etc/otel/traces-scrape", "readOnly": True},
                      pod["containers"][0]["volumeMounts"])
        policy = self.resource("traces", "NetworkPolicy", "victoriatraces")["spec"]
        ingress, = policy["ingress"]
        self.assertIn({"podSelector": {"matchLabels": {
            "app.kubernetes.io/instance": "metrics", "app.kubernetes.io/name": "otel-collector",
        }}}, ingress["from"])
        self.assertEqual(ingress["ports"], [{"port": 10428}])

        data = self.resource("grafana", "ConfigMap", "grafana-dashboards")["data"]
        kube = {p["id"]: p for p in json.loads(data["kubernetes-control-plane.json"])["panels"]}
        self.assertIn("max by (group, resource) (apiserver_resource_objects", kube[12]["targets"][0]["expr"])
        pipeline = json.loads(data["observability-pipeline.json"])
        panels = {p["id"]: p for p in pipeline["panels"]}
        self.assertEqual(len(panels), len(pipeline["panels"]))
        self.assertIn('service_name="victoriatraces"', panels[5]["targets"][0]["expr"])
        self.assertIn("otelcol_process_memory_rss", panels[17]["targets"][1]["expr"])
        self.assertIn("otelcol_process_cpu_seconds_total", panels[18]["targets"][1]["expr"])
        collector_variable, = [item["query"] for item in pipeline["templating"]["list"] if item["name"] == "collector"]
        self.assertEqual(collector_variable, 'label_values(up{collector!=""}, collector)')
        for target in panels[9]["targets"]:
            self.assertIn("or (0 * sum by (collector, exporter)", target["expr"])
        options = panels[20]["fieldConfig"]["defaults"]["mappings"][0]["options"]
        self.assertEqual(options["0"]["text"], "No traffic")
        self.assertEqual(options["-1"]["text"], "Metrics unavailable")
        valkey = {p["id"]: p for p in json.loads(data["valkey-managed.json"])["panels"]}
        options = valkey[14]["fieldConfig"]["defaults"]["mappings"][0]["options"]
        self.assertEqual(options["-1"]["text"], "No cache lookups")
        self.assertEqual(options["-2"]["text"], "Metrics unavailable")
        self.assertIn("redis_up", valkey[14]["targets"][0]["expr"])

    def test_rustfs(self):
        stateful = self.resource("rustfs", "StatefulSet", "rustfs")["spec"]
        self.assertEqual(stateful["replicas"], 3)
        self.assertEqual(stateful["podManagementPolicy"], "Parallel")
        claims = stateful["volumeClaimTemplates"]
        self.assertEqual([c["spec"]["storageClassName"] for c in claims], ["longhorn-local"] * 2)
        pod = stateful["template"]["spec"]
        affinity = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        self.assertEqual(affinity[0]["topologyKey"], "kubernetes.io/hostname")
        self.assertIn({"secretRef": {"name": "rustfs-credentials"}}, pod["containers"][0]["envFrom"])
        self.assertFalse(any(r["kind"] in ("Secret", "Ingress") for r in self.resources["rustfs"]))
        config = self.resource("rustfs", "ConfigMap", "rustfs-bucket")["data"]
        filename = "storage-noncurrent-versions.json"
        self.assertEqual(json.loads(config[filename]), read_yaml("scripts/timeweb/" + filename))

        public = self.resource("envoy-gateway", "Gateway", "core-platform-public")["spec"]
        route = self.resource("rustfs", "HTTPRoute", "s3")["spec"]
        self.assertEqual(route["parentRefs"], [{
            "name": "core-platform-public", "namespace": "envoy-gateway-system", "sectionName": "s3-https",
        }])
        tls, = [item for item in public["listeners"] if item["name"] == "s3-https"]
        self.assertEqual(route["hostnames"], [tls["hostname"]])
        cert = self.resource("rustfs", "Certificate", "s3-panixida")["spec"]
        self.assertEqual(cert["dnsNames"], route["hostnames"])
        self.assertEqual(tls["tls"]["certificateRefs"], [{"name": cert["secretName"]}])
        rule, = route["rules"]
        self.assertEqual(rule["backendRefs"], [{"name": "rustfs-svc", "port": 9000}])
        match, = rule["matches"]
        self.assertEqual(match["path"]["type"], "RegularExpression")
        self.assertRegex("/tactical-heroes-files/files/test", match["path"]["value"])
        for path in ("/", "/rustfs/admin/v3/info", "/rustfs/console/", "/panixida-storage/key"):
            self.assertNotRegex(path, match["path"]["value"])

    def test_rustfs_login(self):
        pod = self.resource("rustfs", "StatefulSet", "rustfs")["spec"]["template"]["spec"]
        settings = {e["name"]: e for e in pod["containers"][0]["env"]}
        issuer = self.resource("kargo", "ConfigMap", "kargo-api")["data"]["OIDC_ISSUER_URL"]
        self.assertEqual(settings["RUSTFS_OUTBOUND_ALLOW_ORIGINS"]["value"], issuer.split("/realms/")[0])
        oidc = {k.removeprefix("RUSTFS_IDENTITY_OPENID_"): v for k, v in settings.items()}
        self.assertEqual(oidc["CONFIG_URL"]["value"], issuer)
        self.assertEqual(oidc["CLIENT_SECRET"]["valueFrom"]["secretKeyRef"],
                         {"name": "rustfs-keycloak", "key": "client-secret"})
        self.assertNotIn("ROLE_POLICY", oidc)
        for key in ("CLAIM_NAME", "GROUPS_CLAIM", "ROLES_CLAIM"):
            self.assertEqual(oidc[key]["value"], "rustfs_policies")
        console = self.resource("rustfs", "HTTPRoute", "rustfs")["spec"]
        origin = "https://" + console["hostnames"][0]
        self.assertEqual(oidc["REDIRECT_URI"]["value"], origin + "/rustfs/admin/v3/oidc/callback/default")
        self.assertEqual(oidc["REDIRECT_URI_DYNAMIC"]["value"], "off")
        persistence = console["rules"][0]["sessionPersistence"]
        self.assertEqual(persistence["type"], "Cookie")
        self.assertEqual(persistence["cookieConfig"]["lifetimeType"], "Session")
        self.assertNotIn("absoluteTimeout", persistence)
        public = self.resource("rustfs", "HTTPRoute", "s3")["spec"]
        self.assertTrue(all("sessionPersistence" not in rule for rule in public["rules"]))

    def test_private_issuer_resolution(self):
        service = self.resource("envoy-gateway", "Service", "core-platform-https")
        address = service["spec"]["clusterIP"]
        host, = self.resource("keycloak", "HTTPRoute", "keycloak")["spec"]["hostnames"]
        portal = self.resource("wireguard-portal", "Deployment", "wireguard-portal")
        aliases = portal["spec"]["template"]["spec"]["hostAliases"]
        self.assertIn({"ip": address, "hostnames": [host]}, aliases)
        bao = self.resource("openbao", "StatefulSet", "openbao")["spec"]["template"]["spec"]
        self.assertIn({"ip": address, "hostnames": [host]}, bao["hostAliases"])
        for app, kind, name in (("kargo", "Deployment", "kargo-api"), ("rustfs", "StatefulSet", "rustfs")):
            spec = self.resource(app, kind, name)["spec"]["template"]["spec"]
            mount, = [m for m in spec["containers"][0]["volumeMounts"] if m["mountPath"] == "/etc/hosts"]
            volume, = [v for v in spec["volumes"] if v["name"] == mount["name"]]
            hosts = self.resource(app, "ConfigMap", volume["configMap"]["name"])["data"][mount["subPath"]]
            self.assertIn(f"{address} {host}", hosts.splitlines())
        play, = read_yaml("ansible/prepare-node.yml")
        entry, = [t["ansible.builtin.lineinfile"] for t in play["tasks"]
                  if "ansible.builtin.lineinfile" in t and "private-oidc" in t.get("tags", [])]
        self.assertEqual((entry["path"], entry["line"]), ("/etc/hosts", f"{address} {host}"))

    def test_kargo_login(self):
        api = self.resource("kargo", "ConfigMap", "kargo-api")["data"]
        issuer = read_yaml("kubernetes/k0s/contabo.yaml")["spec"]["k0s"]["config"]["spec"]["api"]["extraArgs"]
        self.assertEqual(api["OIDC_ISSUER_URL"], issuer["oidc-issuer-url"])
        self.assertEqual(api["OIDC_CLIENT_ID"], "kargo")
        self.assertEqual(api["OIDC_ENABLED"], "true")
        self.assertEqual(api["ADMIN_ACCOUNT_ENABLED"], "true")
        for role in ("admin", "viewer"):
            account = self.resource("kargo", "ServiceAccount", "kargo-" + role)
            claims = account["metadata"]["annotations"]["rbac.kargo.akuity.io/claims"]
            self.assertEqual(json.loads(claims), {"groups": [f"/kargo-{role}s"]})

    def test_openbao_migration(self):
        migration = Path("scripts/openbao/postgresql-to-raft.hcl").read_text(encoding="utf-8")
        seal = read_yaml("kubernetes/charts/core-platform-workloads/values.yaml")["openbao"]["staticSeal"]
        sts = self.resource("openbao", "StatefulSet", "openbao")
        spec = sts["spec"]
        self.assertIn(spec["replicas"], (0, 3))
        self.assertEqual(spec["persistentVolumeClaimRetentionPolicy"]["whenScaled"], "Retain")
        server = spec["template"]["spec"]["containers"][0]
        self.assertEqual(server["readinessProbe"]["httpGet"]["path"], "/v1/sys/health?standbyok=true")
        env = {item["name"]: item for item in server["env"]}
        self.assertEqual(env[seal["key"]]["valueFrom"]["secretKeyRef"],
                         {"name": seal["secretName"], "key": seal["key"]})
        config = self.resource("openbao", "ConfigMap", "openbao-config")["data"]["extraconfig-from-values.hcl"]
        self.assertIn(f'current_key_id = "{seal["currentKeyId"]}"', config)
        self.assertIn(f'current_key = "env://{seal["key"]}"', config)
        self.assertEqual(env["BAO_RAFT_NODE_ID"]["valueFrom"]["fieldRef"]["fieldPath"], "metadata.name")
        first = sts["metadata"]["name"] + "-0"
        addr = env["BAO_CLUSTER_ADDR"]["value"].replace("$(BAO_K8S_POD_NAME)", first)
        self.assertIn(f'node_id = "{first}"', migration)
        self.assertIn(f'cluster_addr = "{addr}"', migration)
        data, = [m for m in server["volumeMounts"] if m["name"] == "data"]
        for text in (config, migration):
            self.assertIn(f'path = "{data["mountPath"]}"', text)
        for i in range(3):
            peer = env["BAO_API_ADDR"]["value"].replace("$(BAO_K8S_POD_NAME)", f"openbao-{i}")
            self.assertIn(f'leader_api_addr = "{peer}"', config)
        rules = self.resource("openbao", "NetworkPolicy", "openbao")["spec"]["ingress"]
        ingress, = [r for r in rules if any(p["port"] == 8201 for p in r["ports"])]
        self.assertEqual(ingress["from"], [{"podSelector": spec["selector"]}])
        self.assertCountEqual([p["port"] for p in ingress["ports"]], [8200, 8201])

    def test_alert_delivery(self):
        configs = {key: value for obj in self.resources["alerting"] if obj["kind"] == "ConfigMap"
                   for key, value in obj["data"].items()}
        rules = yaml.safe_load(configs["rules.yml"])["groups"]
        names = [rule["alert"] for group in rules for rule in group["rules"]]
        self.assertEqual(len(set(names)), len(names))
        self.assertIn("KubernetesContainerCrashLoopBackOff", names)
        self.assertIn("TelegramAlertGatewayDown", names)
        self.assertNotIn("timeweb", configs["rules.yml"].lower())
        receiver, = yaml.safe_load(configs["alertmanager.yml"])["receivers"]
        hook, = receiver["webhook_configs"]
        self.assertEqual(hook["url"], "http://telegram-alert-gateway.observability.svc.cluster.local/api/v1/webhooks/alertmanager")
        self.assertTrue(hook["send_resolved"])
        for name in ("alertmanager", "vmalert"):
            self.resource("alerting", "NetworkPolicy", name)
            pod = self.resource("alerting", "Deployment", name)["spec"]["template"]["spec"]
            self.assertFalse(pod["automountServiceAccountToken"])
            auth, = [v for v in pod["volumes"] if v["name"] == "auth"]
            if name == "alertmanager":
                self.assertEqual(auth["secret"]["items"], [{"key": "Webhook__Token", "path": "webhook-token"}])
                self.assertEqual(hook["http_config"]["authorization"]["credentials_file"], "/etc/gateway/webhook-token")
            else:
                self.assertIn("-datasource.tlsCAFile=/etc/vm/ca.crt", pod["containers"][0]["args"])

    def test_openbao_access(self):
        app = "external-secrets"
        store = self.resource(app, "SecretStore", "openbao")
        provider = store["spec"]["provider"]["vault"]
        tls = self.resource("openbao", "BackendTLSPolicy", "openbao")["spec"]
        validation = tls["validation"]
        self.assertEqual(provider["server"], "https://" + validation["hostname"] + ":8200")
        self.assertEqual(validation["caCertificateRefs"], [
            {"group": "", "kind": "ConfigMap", "name": provider["caProvider"]["name"]}])
        cert = self.resource("openbao", "Certificate", "openbao-tls")
        self.assertIn(validation["hostname"], cert["spec"]["dnsNames"])
        issuer = provider["auth"]["kubernetes"]["serviceAccountRef"]
        self.assertEqual(issuer["audiences"], ["openbao"])
        sa = self.resource(app, "ServiceAccount", issuer["name"])
        self.assertFalse(sa["automountServiceAccountToken"])
        binding = self.resource(app, "RoleBinding", "external-secrets-token")
        role = self.resource(app, "Role", binding["roleRef"]["name"])
        for obj in (sa, role, binding):
            self.assertEqual(obj["metadata"]["namespace"], store["metadata"]["namespace"])
        self.assertEqual(role["rules"], [{"apiGroups": [""], "resources": ["serviceaccounts/token"],
                                          "resourceNames": [issuer["name"]], "verbs": ["create"]}])
        controller = self.resource(app, "Deployment", app)["spec"]["template"]
        self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "namespace": app,
                                                "name": controller["spec"]["serviceAccountName"]}])
        rules = self.resource("openbao", "NetworkPolicy", "openbao")["spec"]["ingress"]
        self.assertEqual(len(rules), 4)
        eso, = [r for r in rules if r["from"][0].get("namespaceSelector") ==
                {"matchLabels": {"kubernetes.io/metadata.name": app}}]
        self.assertEqual(eso["ports"], [{"port": 8200, "protocol": "TCP"}])
        origin, = eso["from"]
        self.assertEqual(origin["podSelector"]["matchLabels"], {"app.kubernetes.io/name": "external-secrets"})
        releases, = origin["podSelector"]["matchExpressions"]
        self.assertEqual(releases["key"], "app.kubernetes.io/instance")
        self.assertEqual(releases["operator"], "In")
        controllers = [r["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/instance"]
                       for docs in self.resources.values() for r in docs if r["kind"] == "Deployment"
                       and r["spec"]["template"]["metadata"]["labels"].get("app.kubernetes.io/name") == app]
        self.assertCountEqual(releases["values"], controllers)

    def test_telegram_release(self):
        app, project = "telegram-alert-gateway-production", "telegram-alert-gateway"
        kargo = project + "-kargo"
        timeweb = render("kubectl", "kustomize", "kubernetes/apps")
        old, = [r for r in timeweb if r["kind"] == "Application" and r["metadata"]["name"] == app]
        old_values = old["spec"]["sources"][0]["helm"]["valuesObject"]
        self.assertEqual(old_values["replicaCount"], 0)
        self.assertFalse(old_values["migrations"]["enabled"])
        config, = [r for r in timeweb if r["kind"] == "ProjectConfig" and r["metadata"]["name"] == project]
        self.assertFalse(config["spec"]["promotionPolicies"][0]["autoPromotionEnabled"])
        policy, = self.resource(kargo, "ProjectConfig", project)["spec"]["promotionPolicies"]
        self.assertTrue(policy["autoPromotionEnabled"])
        stage = self.resource(kargo, "Stage", policy["stageSelector"]["name"])
        self.assertEqual(self.apps[app]["metadata"]["annotations"]["kargo.akuity.io/authorized-stage"],
                         project + ":" + stage["metadata"]["name"])
        task, = stage["spec"]["promotionTemplate"]["spec"]["steps"]
        args = {v["name"]: v["value"] for v in task["vars"]}
        self.assertEqual(args["argocdApp"], app)
        sources = self.apps[app]["spec"]["sources"]
        values, = [s for s in sources if s.get("ref") == "gateway"]
        self.assertEqual((values["repoURL"], values["targetRevision"]), (args["gitRepo"], args["targetBranch"]))
        chart, = [s for s in sources if s.get("helm", {}).get("valueFiles")]
        self.assertIn("$gateway/" + args["valuesFile"], chart["helm"]["valueFiles"])
        warehouse = self.resource(kargo, "Warehouse", stage["spec"]["requestedFreight"][0]["origin"]["name"])
        images = {s["image"]["repoURL"] for s in warehouse["spec"]["subscriptions"]}
        deployment = self.resource(app, "Deployment", project)
        migration = self.resource(app, "Job", project + "-migrate")
        self.assertLess(int(migration["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]),
                        int(deployment["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]))
        containers = [obj["spec"]["template"]["spec"]["containers"][0] for obj in (deployment, migration)]
        self.assertEqual({c["image"].split(":")[0] for c in containers}, images)
        self.assertEqual(len({c["image"].split(":")[1] for c in containers}), 1)
        self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")
        self.assertEqual(deployment["spec"]["replicas"], 1)
        self.assertNotIn("envFrom", containers[1])
        role = self.resource(app, "DatabaseRole", project + "-user")
        self.assertEqual(role["spec"]["name"], "telegram_alert_gateway")
        for container in containers:
            env = {e["name"]: e for e in container["env"]}
            self.assertEqual(env["PGPASSWORD"]["valueFrom"]["secretKeyRef"]["name"], project + "-db")
            connection = env["ConnectionStrings__PostgreSqlConnectionString"]["value"]
            self.assertIn("Host=postgres-rw.postgresql.svc;", connection)
            self.assertIn("SSL Mode=VerifyFull;Root Certificate=/etc/postgres/ca.crt", connection)
        runtime = {e["name"]: e.get("value") for e in containers[0]["env"]}
        self.assertEqual(runtime["Telegram__ProxyUrl"], "")
        self.assertEqual(runtime["VictoriaLogs__Endpoint"], "https://victorialogs.observability.svc.cluster.local:9428")
        self.assertFalse(any(d["kind"] in ("Ingress", "HTTPRoute", "Secret") for d in self.resources[app]))

    def test_telegram_secret_isolation(self):
        name = "telegram-alert-gateway"
        for suffix, namespace, issuer, controller in [
            ("-production", "observability", "contabo-telegram-gateway", "external-secrets"),
            ("-kargo", name, "contabo-telegram-kargo", "telegram-kargo-external-secrets"),
        ]:
            app = name + suffix
            store = self.resource(app, "SecretStore", name)
            self.assertEqual(store["metadata"]["namespace"], namespace)
            provider = store["spec"]["provider"]["vault"]
            self.assertEqual(provider["server"], "https://openbao.secrets.svc.cluster.local:8200")
            self.assertEqual(provider["caProvider"]["name"], "openbao-trust")
            auth = provider["auth"]["kubernetes"]
            self.assertEqual(auth["role"], issuer)
            self.assertEqual(auth["serviceAccountRef"]["audiences"], ["openbao"])
            role = self.resource(app, "Role", name + "-token")
            self.assertEqual(role["rules"][0]["resourceNames"], [auth["serviceAccountRef"]["name"]])
            binding = self.resource(app, "RoleBinding", name + "-token")
            self.assertEqual(binding["subjects"][0]["name"], controller)
            if suffix == "-kargo":
                pod = self.resource(app, "Deployment", controller)["spec"]["template"]["spec"]
                self.assertEqual(pod["serviceAccountName"], controller)
                self.assertIn("--controller-class=" + store["spec"]["controller"], pod["containers"][0]["args"])
                self.assertIn("--namespace=" + namespace, pod["containers"][0]["args"])
            for r in self.resources[app]:
                if r["kind"] == "ExternalSecret":
                    self.assertEqual(r["metadata"]["namespace"], namespace)
                    self.assertEqual(r["spec"]["secretStoreRef"]["name"], name)
        secret = self.resource(name + "-production", "ExternalSecret", name + "-env")
        self.assertEqual({v["remoteRef"]["property"] for v in secret["spec"]["data"]},
                         {"Telegram__BotToken", "Webhook__Token"})
        self.assertNotIn("dataFrom", secret["spec"])

    def test_keycloak_database(self):
        cluster = self.resource("postgresql", "Cluster", "postgres")["metadata"]
        role = self.resource("keycloak", "DatabaseRole", "keycloak-user")
        db = self.resource("keycloak", "Database", "keycloak")
        self.assertFalse(any(r["kind"] == "Cluster" for r in self.resources["keycloak"]))
        for resource in (role, db):
            self.assertEqual(resource["metadata"]["namespace"], cluster["namespace"])
            self.assertEqual(resource["spec"]["cluster"]["name"], cluster["name"])
        self.assertEqual(db["spec"]["owner"], role["spec"]["name"])
        self.assertEqual(role["spec"]["password"]["mode"], "generate")

        job = self.resource("keycloak", "Job", "keycloak-db-sync")
        self.assertEqual(job["metadata"]["namespace"], cluster["namespace"])
        volume, = job["spec"]["template"]["spec"]["volumes"]
        credentials, ca = [source["secret"] for source in volume["projected"]["sources"]]
        self.assertEqual(credentials["name"], role["metadata"]["name"] + "-password")
        self.assertEqual(ca["name"], cluster["name"] + "-ca")
        self.assertEqual(ca["items"], [{"key": "ca.crt", "path": "ca.crt"}])

        pod = self.resource("keycloak", "Deployment", "keycloak")["spec"]["template"]["spec"]
        env = {e["name"]: e for e in pod["containers"][0]["env"]}
        host = f"{cluster['name']}-rw.{cluster['namespace']}.svc"
        self.assertEqual(env["KC_DB_URL"]["value"], f"jdbc:postgresql://{host}:5432/{db['spec']['name']}"
                         "?sslmode=verify-full&sslrootcert=/etc/postgres/ca.crt")
        for key in ("username", "password"):
            self.assertEqual(env["KC_DB_" + key.upper()]["valueFrom"]["secretKeyRef"],
                             {"name": "keycloak-db", "key": key})

    def test_cluster_login(self):
        args = read_yaml("kubernetes/k0s/contabo.yaml")["spec"]["k0s"]["config"]["spec"]["api"]["extraArgs"]
        route = self.resource("keycloak", "HTTPRoute", "keycloak")["spec"]
        host, = route["hostnames"]
        config, = [r for r in self.resources["keycloak"] if r["kind"] == "ConfigMap"]
        deployment = self.resource("keycloak", "Deployment", "keycloak")
        volumes = deployment["spec"]["template"]["spec"]["volumes"]
        volume, = [v for v in volumes if v["name"] == "realm"]
        self.assertEqual(volume["configMap"]["name"], config["metadata"]["name"])
        realm = json.loads(config["data"]["panixida-realm.json"])
        self.assertEqual(args["oidc-issuer-url"], f"https://{host}/realms/{realm['realm']}")
        client, = [c for c in realm["clients"] if c["clientId"] == args["oidc-client-id"]]
        self.assertIs(client["publicClient"], True)
        self.assertEqual(client["attributes"]["pkce.code.challenge.method"], "S256")
        groups, = [m["config"] for m in client["protocolMappers"]
                   if m["protocolMapper"] == "oidc-group-membership-mapper"]
        self.assertEqual(groups["claim.name"], args["oidc-groups-claim"])
        self.assertEqual(groups["id.token.claim"], "true")
        self.assertEqual(groups["full.path"], "false")
        viewer, = realm["users"]
        self.assertIn("UPDATE_PASSWORD", viewer["requiredActions"])
        binding = self.resource("keycloak", "RoleBinding", "keycloak-viewers")
        self.assertEqual(binding["metadata"]["namespace"], "identity")
        self.assertEqual(binding["roleRef"]["name"], "view")
        self.assertEqual(binding["subjects"][0]["name"], args["oidc-groups-prefix"] + viewer["groups"][0].strip("/"))

    def test_knative_serving(self):
        app = "knative-serving"
        self.assertEqual(self.apps[app]["spec"]["destination"]["namespace"], app)
        self.resource(app, "CustomResourceDefinition", "services.serving.knative.dev")
        self.resource(app, "Deployment", "controller")
        self.resource(app, "Deployment", "net-gateway-api-controller")
        network = self.resource(app, "ConfigMap", "config-network")["data"]
        self.assertEqual(network["ingress-class"], "gateway-api.ingress.networking.knative.dev")
        autoscaler = self.resource(app, "ConfigMap", "config-autoscaler")["data"]
        self.assertEqual(autoscaler["enable-scale-to-zero"], "true")
        config = self.resource(app, "ConfigMap", "config-gateway")["data"]
        for key, name in (("external-gateways", "core-platform-public"), ("local-gateways", "core-platform")):
            gateway, = yaml.safe_load(config[key])
            self.assertEqual(gateway["class"], "envoy")
            self.assertEqual(gateway["gateway"], f"envoy-gateway-system/{name}")
        for doc in self.resources[app]:
            self.assertNotIn(doc["kind"], ("Gateway", "GatewayClass"))
            self.assertNotEqual(doc.get("spec", {}).get("type"), "LoadBalancer")

    def test_knative_webhook_rules(self):
        app = "knative-serving"
        spec = self.apps[app]["spec"]
        self.assertIn("RespectIgnoreDifferences=true", spec["syncPolicy"]["syncOptions"])
        expected = {
            "MutatingWebhookConfiguration": "webhook.serving.knative.dev",
            "ValidatingWebhookConfiguration": "validation.webhook.serving.knative.dev",
        }
        self.assertCountEqual(spec["ignoreDifferences"], [
            {"group": "admissionregistration.k8s.io", "kind": kind, "name": name,
             "jsonPointers": ["/webhooks/0/rules"]}
            for kind, name in expected.items()
        ])
        for kind, name in expected.items():
            webhook, = self.resource(app, kind, name)["webhooks"]
            self.assertEqual(webhook["name"], name)
            self.assertTrue(webhook["rules"])

    def test_longhorn(self):
        app = "longhorn"
        self.assertEqual(self.apps[app]["spec"]["destination"]["namespace"], "longhorn-system")
        driver = self.resource(app, "Deployment", "longhorn-driver-deployer")
        containers = driver["spec"]["template"]["spec"]["containers"]
        env = {e["name"]: e.get("value") for c in containers for e in c.get("env", [])}
        self.assertEqual(env["KUBELET_ROOT_DIR"], "/var/lib/k0s/kubelet")
        classes = [r for r in self.resources[app] if r["kind"] == "StorageClass"]
        self.assertEqual(len(classes), 3)
        settings = {}
        for sc in classes:
            name = sc["metadata"]["name"]
            self.assertEqual(sc["provisioner"], "driver.longhorn.io")
            self.assertEqual(sc["volumeBindingMode"], "WaitForFirstConsumer")
            self.assertEqual(sc["reclaimPolicy"], "Retain")
            self.assertIs(sc["allowVolumeExpansion"], True)
            default = sc["metadata"].get("annotations", {}).get("storageclass.kubernetes.io/is-default-class")
            self.assertEqual(default == "true", name == "longhorn-standard")
            settings[name] = (sc["parameters"]["numberOfReplicas"], sc["parameters"]["dataLocality"])
        self.assertEqual(settings, {
            "longhorn-local": ("1", "strict-local"),
            "longhorn-standard": ("2", "disabled"),
            "longhorn-critical": ("3", "disabled"),
        })


if __name__ == "__main__":
    unittest.main(verbosity=2)
