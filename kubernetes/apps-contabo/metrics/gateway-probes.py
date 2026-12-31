"""Expose HTTPS probe metrics for the platform's concrete Gateway listeners."""

import http.client
import json
import re
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


NAMESPACE = "envoy-gateway-system"
PRIVATE_GATEWAY = f"core-platform-https.{NAMESPACE}.svc"
KNATIVE_GATEWAY = f"core-platform-knative.{NAMESPACE}.svc"
GATEWAYS = {"core-platform": "private", "core-platform-public": "public"}
ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
KNATIVE_TARGETS = {"k8s.contabo.panixida.ru": ("headlamp", "headlamp-serving", "headlamp")}
HEALTH_PATHS = {
    "grafana.contabo.panixida.ru": "/api/health",
    "identity.contabo.panixida.ru": "/realms/panixida/.well-known/openid-configuration",
    "rustfs.contabo.panixida.ru": "/rustfs/console",
    "s3.panixida.ru": "/tactical-heroes-files/.healthcheck",
    "secrets.contabo.panixida.ru": "/v1/sys/health?standbyok=true&perfstandbyok=true",
    "sonar.contabo.panixida.ru": "/api/system/status",
    "vpn.contabo.panixida.ru": "/app/",
}
HOST = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.panixida\.ru")


def kube_get(path):
    conn = http.client.HTTPSConnection(
        "kubernetes.default.svc", timeout=3,
        context=ssl.create_default_context(cafile=ACCOUNT / "ca.crt"),
    )
    try:
        conn.request("GET", path,
                     headers={"Authorization": "Bearer " + (ACCOUNT / "token").read_text().strip()})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Kubernetes API returned HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()
def discover(gateway):
    doc = kube_get(f"/apis/gateway.networking.k8s.io/v1/namespaces/{NAMESPACE}/gateways/{gateway}")
    return [(item["hostname"], GATEWAYS[gateway], item["name"]) for item in doc["spec"]["listeners"]
            if item["protocol"] == "HTTPS" and item["port"] == 443 and HOST.fullmatch(item.get("hostname", ""))]


class GatewayConnection(http.client.HTTPSConnection):
    def __init__(self, host, target, port=443):
        super().__init__(host, port, timeout=3, context=ssl.create_default_context())
        self.target = target

    def connect(self):
        tcp = socket.create_connection((self.target, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(tcp, server_hostname=self.host)
        except OSError:
            tcp.close()
            raise


def route_ready(namespace, name, listener=None):
    route = kube_get(f"/apis/gateway.networking.k8s.io/v1/namespaces/{namespace}/httproutes/{name}")
    for parent in route.get("status", {}).get("parents", []):
        ref = parent["parentRef"]
        if (ref["name"], ref.get("namespace"), ref.get("sectionName")) != ("core-platform", NAMESPACE, listener):
            continue
        ready = {c["type"] for c in parent.get("conditions", [])
                 if c["status"] == "True" and c.get("observedGeneration") == route["metadata"]["generation"]}
        return {"Accepted", "ResolvedRefs"} <= ready
    return False


def knative_state(host, access, listener):
    namespace, name, route = KNATIVE_TARGETS[host]
    if access != "private":
        return False, False
    with closing(GatewayConnection(host, PRIVATE_GATEWAY)) as conn:
        conn.connect()
    with closing(GatewayConnection(host, KNATIVE_GATEWAY, 8443)) as conn:
        conn.connect()
    if not route_ready(namespace, route, listener) or not route_ready(namespace, f"{name}.{namespace}.svc.cluster.local"):
        return False, False

    service = kube_get(f"/apis/serving.knative.dev/v1/namespaces/{namespace}/services/{name}")
    status = service.get("status", {})
    if status.get("observedGeneration") != service["metadata"]["generation"] or not any(
        c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", [])
    ):
        return False, False
    traffic = [target["revisionName"] for target in status.get("traffic", []) if target.get("percent", 0) > 0]
    if not traffic:
        return False, False
    scales = [kube_get(f"/apis/autoscaling.internal.knative.dev/v1alpha1/namespaces/{namespace}/podautoscalers/{revision}")
              .get("status", {}) for revision in traffic]
    return True, all(scale.get("desiredScale") == scale.get("actualScale") == 0 for scale in scales)


def check(target):
    host, access, listener = target
    if host in KNATIVE_TARGETS:
        try:
            ready, sleeping = knative_state(host, access, listener)
        except (ValueError, KeyError, OSError, http.client.HTTPException) as error:
            print(f"{host}: Knative probe failed ({type(error).__name__})", flush=True)
            ready, sleeping = False, False
        return host, access, int(ready), None, None, int(sleeping)

    started = time.monotonic()
    conn = GatewayConnection(host, PRIVATE_GATEWAY if access == "private" else host)
    try:
        conn.request("GET", HEALTH_PATHS.get(host, "/"), headers={"Host": host, "Connection": "close"})
        response = conn.getresponse()
        if host == "s3.panixida.ru":
            ok = response.status == 200 or (response.status == 403 and b"<Code>AccessDenied</Code>" in response.read(8192))
        else:
            ok = 200 <= response.status < 400
        return host, access, int(ok), response.status, time.monotonic() - started, None
    except (OSError, http.client.HTTPException):
        return host, access, 0, 0, time.monotonic() - started, None
    finally:
        conn.close()


def collect():
    targets, discovery = set(), []
    for gateway, access in GATEWAYS.items():
        try:
            targets.update(discover(gateway))
        except (ValueError, KeyError, OSError, http.client.HTTPException) as error:
            print(f"{gateway}: discovery failed ({type(error).__name__})", flush=True)
            discovery.append(f'platform_endpoint_discovery_up{{access="{access}"}} 0')
        else:
            discovery.append(f'platform_endpoint_discovery_up{{access="{access}"}} 1')
    with ThreadPoolExecutor(max_workers=8) as executor:
        for host, access, up, status, duration, sleeping in executor.map(check, sorted(targets)):
            labels = f'host="{host}",access="{access}"'
            discovery.append(f"platform_endpoint_up{{{labels}}} {up}")
            if sleeping is not None:
                discovery.append(f"platform_endpoint_sleeping{{{labels}}} {sleeping}")
            else:
                discovery.append(f"platform_endpoint_http_status_code{{{labels}}} {status}")
                discovery.append(f"platform_endpoint_duration_seconds{{{labels}}} {duration:.3f}")
    return discovery


def main():
    samples = b""

    def refresh():
        nonlocal samples
        while True:
            samples = ("\n".join(collect()) + "\n").encode()
            time.sleep(30)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/metrics", "/healthz"):
                self.send_error(404)
                return
            body = samples if self.path == "/metrics" else b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    threading.Thread(target=refresh, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 9090), Handler).serve_forever()


if __name__ == "__main__":
    main()
