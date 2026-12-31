# Platform Domains

Timeweb and Contabo serve their own endpoints through Envoy Gateway.

```text
identity.panixida.ru           Keycloak (Timeweb)
identity.contabo.panixida.ru   Keycloak (Contabo VPN)
vpn.contabo.panixida.ru        WireGuard Portal (Contabo VPN)
wg.contabo.panixida.ru         WireGuard (public UDP 51821)
secrets.panixida.ru            OpenBao
grafana.panixida.ru            Grafana
argocd.panixida.ru             Argo CD (Timeweb)
argocd.contabo.panixida.ru     Argo CD (Contabo VPN)
k8s.panixida.ru                Headlamp (Timeweb)
k8s.contabo.panixida.ru        Headlamp (Contabo VPN)
kargo.panixida.ru              Kargo
sonar.panixida.ru              SonarQube
```

Application endpoints:

```text
api.dotnet-template.panixida.ru       dotnet-template production API, DNS/Gateway prepared
dev.api.dotnet-template.panixida.ru   dotnet-template development API
api.tactical-heroes.panixida.ru       Tactical Heroes production API
dev.api.tactical-heroes.panixida.ru   Tactical Heroes development API
tactical-heroes.panixida.ru           Tactical Heroes production admin
dev.tactical-heroes.panixida.ru       Tactical Heroes development admin
```

Retired platform endpoints:

```text
traefik.panixida.ru
komodo.panixida.ru
auth.panixida.ru
metrics.panixida.ru
logs.panixida.ru
traces.panixida.ru
alerts.panixida.ru
headlamp.panixida.ru
```

The DNS records are managed by OpenTofu in `opentofu/envs/dns/dns.tf`.

TLS certificates for the Kubernetes UI endpoints are issued by cert-manager through the shared Envoy Gateway HTTP listener. The Timeweb LoadBalancer is configured as TCP passthrough, so public HTTPS traffic reaches Envoy Gateway and uses the cert-manager certificates.

VictoriaMetrics, VictoriaLogs, VictoriaTraces, and Alertmanager are internal ClusterIP services. Their public routes and DNS records are intentionally absent; operators should use Grafana for dashboards, logs, traces, and alert visibility.
