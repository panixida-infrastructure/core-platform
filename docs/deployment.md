# Deployment

The production path is now OpenTofu for Timeweb cloud resources and Argo CD for Kubernetes workloads.

## Repository Secrets

Repository secrets should contain only OpenTofu state backend credentials:

```text
TOFU_STATE_ACCESS_KEY
TOFU_STATE_SECRET_KEY
```

`SERVER_SSH_PRIVATE_KEY` and `TIMEWEB_TOKEN` are inherited from organization secrets and should not be shadowed at repository level.

## Self-managed Kubernetes

Run [Kubernetes Node Plan](../.github/workflows/kubernetes-node-plan.yml) from `main`
to preview changes on the Contabo nodes with [Ansible](../ansible/prepare-node.yml)
and [k0sctl](../kubernetes/k0s/contabo.yaml).

[Kubernetes Node Apply](../.github/workflows/kubernetes-node-apply.yml) requires
`apply-k0s` on `main`. All three controllers run workloads and replicate etcd over
WireGuard. Only cluster peers can reach the WireGuard port. Before expanding a
single-member cluster the workflow saves a backup in `/var/backups/k0s` on node a.

Store one verified `<IPv4> ssh-ed25519 <base64>` entry per line in the
`SSH_KNOWN_HOSTS` secret of the `contabo` environment, in a, b, c order.

Set `ipv4_only_egress: true` in a node's Ansible host variables to reject new
outbound IPv6 connections on its public interface. Dual-stack clients can retry
over IPv4. Remove the setting and run `Kubernetes Node Apply` to restore IPv6.

The [Contabo root](../kubernetes/bootstrap/contabo/argocd-root.yaml) syncs
[Argo CD's own k0s Chart](../kubernetes/apps-contabo/argocd.yaml) from `main`.
Edit its version or values in Git for routine upgrades.

Contabo applications prune obsolete resources after the new resources are healthy.
The [deletion policy](../kubernetes/apps-contabo/prune-protection.yaml) blocks
direct deletes by the Argo CD controller for the listed resource types, including
those rendered by Helm. A blocked sync requires review. Restore the manifest in
Git or retire the resource separately after checking its data and dependents.
Keep volume retention enabled for StatefulSets. Deletion by other controllers
and Kubernetes garbage collection are outside this policy.

[Knative Serving](../kubernetes/apps-contabo/knative-serving/kustomization.yaml) sends
cluster-local routes to [core-platform](../kubernetes/apps-contabo/envoy-gateway/gateway.yaml)
and external routes to [core-platform-public](../kubernetes/apps-contabo/envoy-gateway/public-gateway.yaml).
Both use the same Envoy Gateway controller and separate ClusterIP Services.

After Argo CD syncs, check both gateways with `kubectl -n envoy-gateway-system wait gateway/core-platform gateway/core-platform-public --for=condition=Programmed --timeout=5m`.
Verify the public DaemonSet is ready on nodes a and b before running `Kubernetes Node Apply`
to allow IPv4 TCP ports 80 and 443 on those nodes. Only the private Gateway
terminates TLS for Keycloak and WireGuard Portal. Keep their public A records
and the HTTP listener on port 80 for cert-manager HTTP-01 challenges.

[cert-manager](../kubernetes/apps-contabo/cert-manager.yaml) uses the Gateway API CRDs
installed by Envoy Gateway. During recovery, if the controller starts before those
CRDs are established, restart it with `kubectl -n cert-manager rollout restart deployment/cert-manager`
once they are ready.

For initial setup or recovery, run [Kubernetes Bootstrap](../.github/workflows/kubernetes-bootstrap.yml)
on `main` with `target=contabo` and `bootstrap-argocd`. It applies the same Chart over
SSH before creating the root application. Revert a broken Chart in `main` before recovery.

### Contabo identity

[Keycloak](../kubernetes/apps-contabo/keycloak.yaml) imports an isolated realm on first start.
The shared PostgreSQL 19 cluster hosts the [keycloak database](../kubernetes/apps-contabo/keycloak/database.yaml)
owned by `keycloak_user`. CloudNativePG generates a new password. After password or CA changes,
sync the Keycloak application in Argo CD and restart the deployment in `identity`.
Keep the certificate-based admin context for recovery.

**Before merging the VPN cutover**, keep an SSH session open and run the reviewed
`ansible/prepare-node.yml` with `--tags private-oidc` and the verified three-node
inventory. Argo CD follows `main` immediately. The controllers and portal must
resolve the unchanged OIDC issuer to the existing `core-platform-https` ClusterIP
(`10.106.84.59`). On each controller verify the address with
`getent ahostsv4 identity.contabo.panixida.ru` and fetch discovery and its
`jwks_uri` over HTTPS. Stop if either fails. The single portal pod restarts
during sync. Reverting the Git change restores the public routes.

1. On `main`, run `OpenTofu Plan` then `OpenTofu Apply` with `dns` and
   `apply-dns`. Check both A records against nodes a and b.
2. Wait for `Certificate/identity-contabo` in `envoy-gateway-system` to be ready.
   From each controller verify HTTPS and the issuer at
   `https://identity.contabo.panixida.ru/realms/panixida/.well-known/openid-configuration`.
3. Run `Kubernetes Node Plan` then `Kubernetes Node Apply` to enable OIDC.
4. Use [kubelogin](https://github.com/int128/kubelogin) with the private Contabo
   context. Sign in as `k0s-test` and change the temporary password from
   `identity/keycloak-viewer-credentials` (key `password`) in a private session.

```bash
kubectl config set-credentials contabo-viewer --exec-command=kubectl \
  --exec-api-version=client.authentication.k8s.io/v1beta1 \
  --exec-arg=oidc-login --exec-arg=get-token --exec-arg=--oidc-client-id=kubernetes \
  --exec-arg=--oidc-issuer-url=https://identity.contabo.panixida.ru/realms/panixida \
  --exec-arg=--oidc-pkce-method=S256
kubectl --user=contabo-viewer auth whoami
kubectl --user=contabo-viewer auth can-i list pods -n identity     # yes
kubectl --user=contabo-viewer auth can-i get secrets -n identity   # no
kubectl --user=contabo-viewer auth can-i list pods -n kube-system  # no
```

### Contabo user VPN

[WireGuard Portal](../kubernetes/apps-contabo/wireguard-portal.yaml) runs on node A.
The pod owns `wg-users` (10.78.0.0/24), separate from the hosts' `wg-k0s`.
If A fails the user VPN is unavailable. Keep the private admin context for recovery.

1. Plan and apply `dns`, then run Kubernetes Node Plan and Apply for Contabo.
   Check the certificate for `vpn.contabo.panixida.ru` and UDP 51821 on A only.
2. Once Argo CD creates the namespace, run
   `python scripts/kubernetes/configure-vpn.py` with a private Contabo admin context.
   The portal waits for `wireguard-keycloak` until this succeeds. The script forwards
   Keycloak to loopback, prompts for a temporary master service client, registers
   the two clients in the existing realm and stores their credentials in Kubernetes.
   If there is no admin yet, use [Keycloak admin recovery](https://www.keycloak.org/server/bootstrap-admin-recovery)
   during a maintenance window with Keycloak stopped. Remove the temporary client
   afterwards. The reader uses the `kc-admin-api` client scope
   and the `realm-management/view-users` role. Setup verifies access to the group.
3. Grant direct membership in `/vpn-users`. Reserve additional `/vpn-admins`
   membership for trusted portal administrators. Use the recovery tunnel for
   first access or issue the first device profile as a VPN administrator. Sign in at
   [VPN](https://vpn.contabo.panixida.ru) and create one peer per device.
   Keep `wireguard-credentials` with the encrypted PostgreSQL data during recovery.
4. In a separate kubeconfig use `https://10.78.0.1:6443`, TLS server name
   `kubernetes.default.svc`, the cluster CA and the OIDC user above. Check
   `kubectl auth whoami`. The TCP relay preserves API authentication and RBAC.

Argo CD prunes old generated portal ConfigMaps after a healthy rollout.
Other portal resources stay protected from automatic pruning.

Authorized peers can reach DNS (UDP/TCP 53), private HTTPS (TCP 443) and the
Kubernetes API (TCP 6443) on `10.78.0.1`. The tunnel provides no general
forwarding or recursive DNS.

For CI, run `python scripts/kubernetes/configure-vpn.py` to create `/vpn-ci` in
the existing realm. After the VPN rollout, give a dedicated non-admin account
direct membership only in `/vpn-ci` and issue its peer through the portal as a VPN
administrator. The peer can reach HTTPS on `sonar.contabo.panixida.ru` and DNS
for that name. Accounts in both groups have the regular VPN access granted by
`/vpn-users`, which includes SonarQube.
Store the profile in GitHub Actions Secrets. Route only the SonarQube hostname
through the VPN DNS and use `wg.contabo.panixida.ru:51821` as the public endpoint.

For split DNS, apply the `dns` target and verify that
`wg.contabo.panixida.ru` resolves publicly to node A. Set the client endpoint to
`wg.contabo.panixida.ru:51821` **before** directing `vpn.contabo.panixida.ru`,
`identity.contabo.panixida.ru`, `kargo.contabo.panixida.ru` and `rustfs.contabo.panixida.ru`
to DNS server `10.78.0.1`. Keep all other
lookups on the existing resolver. Existing and newly downloaded portal profiles
use the original public endpoint until edited. Keep `AllowedIPs = 10.78.0.1/32`.

Check all three names with `dig @10.78.0.1` and `dig +tcp @10.78.0.1`, then open the
portal and sign in. From outside the VPN check both public nodes with the
original SNI and Host. Neither `/app/` nor the realm discovery document should
be reachable. Check both certificates remain Ready.

Disable a test account in Keycloak or remove its VPN membership. Check that all
its peers disappear, its tunnel stops passing traffic and another user's access
survives. The controller polls every 20 seconds. On failed checks, firewall grants
expire within 60 seconds of the last successful snapshot. Restoring membership
requires a portal administrator to re-enable the account and issue fresh keys.

#### Recovery without a working user VPN

SSH to a healthy controller with its verified host key. Use `sudo k0s kubectl`
for certificate-based administration even if Keycloak or the portal is down.
If direct SSH fails, use another verified controller as a jump host.

For a lost device, forward the private Gateway from a trusted workstation.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:443:10.106.84.59:443 ubuntu@"$CONTROLLER"
```

Temporarily map both web names to `127.0.0.1` locally and bypass browser proxies
for them. Use the original HTTPS URLs and Keycloak sign-in to revoke the lost
peer and issue a replacement. Remove both mappings and stop SSH after testing
the new peer. Keep the WireGuard endpoint on public DNS throughout.

### Contabo Kargo

Keep the recovery SSH session open during sync. The DNS change restarts the
single VPN portal pod. Apply the `dns` target for the public HTTP-01 challenge
and wait for `Certificate/kargo-contabo` in `envoy-gateway-system`.

Run `python scripts/kubernetes/configure-kargo.py` with the private Contabo admin
context and a temporary Keycloak service client as for VPN setup. Remove that
client afterwards. Assign `/kargo-viewers` for read access or `/kargo-admins` for
administration. Verify [Kargo](https://kargo.contabo.panixida.ru) sign-in over
the VPN and check that neither public gateway node serves the UI.

Timeweb continues to promote releases. This installation creates no stages.

### Contabo storage

The root syncs the [Longhorn application](../kubernetes/apps-contabo/longhorn.yaml).
Run `Kubernetes Node Apply` after merging the host prerequisites and before creating
the first PVC. Check that Longhorn reports three schedulable nodes.

| StorageClass | Copies | Use |
| --- | ---: | --- |
| `longhorn-local` | 1 | Locally pinned data replicated by the application across nodes |
| `longhorn-standard` (default) | 2 | General workloads |
| `longhorn-critical` | 3 | Critical data without application replication |

Volumes are provisioned when a pod uses the claim. Deleting a claim retains the
volume for manual recovery or cleanup. A local volume stays on its original node.

### Contabo administration

Argo CD and Headlamp use the private gateway at argocd.contabo.panixida.ru and
k8s.contabo.panixida.ru. Apply the DNS target and run
`python scripts/kubernetes/configure-admin-ui.py` to register the Keycloak clients.
Grant Argo CD access through `argocd-admins` or `argocd-viewers`. Headlamp uses
Kubernetes RBAC through `headlamp-admins` (`cluster-admin`) or `headlamp-viewers`.
The `keycloak-admins` group grants `realm-admin` in `panixida`. Assign user
memberships directly in Keycloak. Headlamp also accepts a short-lived Kubernetes token.
Local accounts remain available in Argo CD, Grafana, Kargo and WireGuard Portal.

### Contabo Grafana

[Grafana](https://grafana.contabo.panixida.ru) uses the private gateway, the restored
`grafana` database and the shared dashboard definitions. The collector scrapes
CloudNativePG, each Valkey shard member and each Kubernetes API server.

Before the first start, verify the restored account against Keycloak, remap its
OAuth subject and revoke copied sessions in Contabo. Retire the old datasource
credentials before provisioning with the new encryption key. Leave Timeweb intact.
After the credential bootstrap, run `python scripts/kubernetes/configure-grafana.py`
with the private admin context. Assign `grafana-admins` or `grafana-viewers`
explicitly and remove temporary Keycloak access. Verify all four data sources
and the links between logs and traces through the VPN.

### Contabo SonarQube

Argo CD deploys the single Community Build server in `quality` against the
restored `sonar` database. The matching Community Branch Plugin is required.
Keep the Timeweb server and GitHub Actions URL unchanged until CI has a private
network path. Do not enable duplicate PR cleanup or analysis on the copy.

Use a private Contabo admin context. Run
`python scripts/kubernetes/configure-sonarqube.py` with a temporary Keycloak
administrator client and remove that client afterwards. Grant
`/sonar-administrators` only to approved operators. After the server reports
`UP`, run the same command with `--server` using the restored SonarQube admin
password. This replaces the old SAML issuer and signing certificate. Repeat
after rotating the Keycloak signing key. Apply the DNS target for HTTP-01.
Verify the private [SonarQube](https://sonar.contabo.panixida.ru) login and
check that the public gateway has no SonarQube route.

PostgreSQL 19 is outside the [documented database matrix](https://docs.sonarsource.com/sonarqube-community-build/server-installation/installing-the-database).
Validate future upgrades on a disposable copy before pointing CI at this instance.

### Contabo RustFS

Apply the `dns` target for both certificates. Route only the [console](https://rustfs.contabo.panixida.ru)
through the VPN. The public endpoint `https://s3.panixida.ru` accepts path-style
requests for objects in the private `tactical-heroes-files` bucket. Sign URLs
with this hostname. Keep the generated `rustfs-credentials` Secret for administration.

Before the OIDC rollout, run `python scripts/kubernetes/configure-rustfs.py` with
the private Contabo admin context and a temporary Keycloak service client.
Remove the temporary client afterwards. The script creates `rustfs-keycloak` in
the `rustfs` namespace. Restart RustFS after rotating its client secret.

Assign `/rustfs-admins` for administration or `/rustfs-viewers` for read access.
Verify Keycloak sign-in via the VPN. Keep the local key login for recovery.

The [RustFS application](../kubernetes/apps-contabo/rustfs.yaml) enables versioning,
expires noncurrent versions after one day and aborts incomplete multipart uploads
after one day. OpenTofu state and backups stay in external storage.

### Contabo PostgreSQL

The [CloudNativePG application](../kubernetes/apps-contabo/cloudnative-pg.yaml)
installs the operator and CRDs. A separate [PostgreSQL application](../kubernetes/apps-contabo/postgresql.yaml)
creates the [cluster](../kubernetes/apps-contabo/postgresql/cluster.yaml) with one
local volume per node. Use `postgres-rw.postgresql.svc` for writes over TLS.

After sync, check `kubectl -n postgresql get cluster,pods,pvc -o wide`.
On the primary, `SELECT state, sync_state FROM pg_stat_replication;` should show
two streaming standbys, one `sync` and one `potential`. Commits wait for one
standby. If both are unavailable, writes wait. Automatic promotion requires
failover quorum.

Verify off-site backup and restore before migrating Timeweb data.

### Contabo Valkey

[Valkey Operator](../kubernetes/apps-contabo/valkey-operator.yaml) runs the
[Valkey application](../kubernetes/apps-contabo/valkey.yaml) with three shards.
Each shard has a primary and an asynchronous replica on separate nodes. AOF
lives on retained Longhorn volumes. Clients discover the topology over TLS at
`valkey-cluster.valkey.svc.cluster.local:6379`.

Before switching from Sentinel, pause clients and check `INFO keyspace` on its
primary. If it contains keys, take an off-cluster backup and plan a separate
key migration that preserves TTLs. The new shard volumes start empty. Keep the
old PVCs and `valkey-credentials` until rollback is no longer needed.

Check `kubectl -n valkey get valkeyclusters,valkeynodes,pods,pvc -o wide` and wait
for the `cluster` resource to become Ready. Verify all 16,384 slots, the three
primary/replica pairs, SignalR across API replicas and six exporter targets.
Run the application access configuration to publish the CA and credentials before
starting clients. To roll back, restore the previous Valkey manifests and use
the retained Sentinel PVCs before resuming clients.

### Contabo OpenBao

The [OpenBao application](../kubernetes/apps-contabo/openbao.yaml) runs three
Raft voters. The [UI](https://secrets.contabo.panixida.ru) and CLI use the
private Gateway over the corporate VPN. Apply the DNS target for ACME and route
this hostname through the corporate tunnel. Only members of `/openbao-admins`
receive the `platform-admin` policy through Keycloak.

For a restored installation, retire old Kubernetes auth roles before allowing
TokenReview. With the Contabo admin context and a temporary Keycloak service
client, run [configure-openbao.py](../scripts/kubernetes/configure-openbao.py).
It publishes the public OpenBao CA to the Gateway backend and SecretStore,
registers the OIDC client and configures the existing auth mounts. It grants
TokenReview only after verifying the Kubernetes role list. Remove the
temporary client. Repeat CA publication when rotating the CA.

The [External Secrets operator](../kubernetes/apps-contabo/external-secrets.yaml)
watches `observability`. Its `openbao` SecretStore uses short-lived tokens for
`observability-external-secrets` and can read only `secret/core-platform/observability`.
Check `kubectl -n observability describe secretstore openbao` and verify each
ExternalSecret separately.

#### Offline restore

Hold the StatefulSet at zero replicas in Git during the copy. Kubernetes retains
all three PVCs. Never run `bao operator init` on the target.

1. Before cutover, verify access to the original static seal key and an
   operator token. Keep Timeweb OpenBao stopped via GitOps and restore the final
   PostgreSQL backup into an isolated writable database. The
   [migrator](https://openbao.org/docs/commands/operator/migrate/) writes a lock.
2. In Contabo, check `kubectl -n secrets get sts,pods,pvc,certificate`. Wait for
   zero OpenBao pods, three detached volumes and a ready TLS certificate. Verify
   all data directories are unused. Stop if any contain previous Raft data.
3. In a temporary pod using the server image and UID/GID, mount only
   `data-openbao-0` at `/openbao/data` and the
   [migration config](../scripts/openbao/postgresql-to-raft.hcl) at `/migrate.hcl`
   read-only. Inject `BAO_PG_CONNECTION_URL` for the restored database from a
   temporary Secret. Run `bao operator migrate -config=/migrate.hcl` once.
   No seal key is needed for the copy. On failure keep replicas at zero and
   investigate before retrying. Remove the pod and temporary credentials.
4. Once the copy succeeds and the volume detaches, provision
   `secrets/openbao-static-seal` out of band with the original
   `OPENBAO_STATIC_SEAL_KEY` for `static-20260613-1`. Change `ha.replicas` to
   three in a separate PR. The other servers join over TLS with empty volumes.
5. Check `bao status` on each pod and `bao operator raft list-peers` with
   operator access. Verify three unsealed voters on separate nodes, one leader
   and expected KV versions. Only peer traffic and DNS are allowed during
   validation. In a follow-up, allow egress to the Kubernetes API and Keycloak,
   rebind Kubernetes auth and OIDC to Contabo, then enable clients and verify
   External Secrets synchronization.

For rollback before client writes, stop Contabo via Git, wait for zero pods
and resume Timeweb against its original database. Never run both copies at once.

### Telegram Alert Gateway cutover

Both clusters use the [same Kargo release](../kubernetes/kargo/telegram-alert-gateway).
Timeweb scales the gateway to zero and suspends auto-promotion. Contabo uses
the restored database, local VictoriaLogs over TLS and direct Telegram delivery.
Until the new Alertmanager is connected, Timeweb metric alerts lose this receiver.

Once the old pods are gone and the new Kargo namespace exists, use a private
Contabo admin context as the current context and run
`python scripts/kubernetes/configure-openbao.py --telegram-from-timeweb <timeweb-context>`.
The command checks the stopped sender, inactive promotions and the restored
queue before granting the two OpenBao roles. It prompts for the operator token.
Check both SecretStores and all five ExternalSecrets, the migration, readiness
and the Kargo stage. Never enable both senders or both promotion policies together.
For rollback, stop Contabo and reconcile queued deliveries before resuming Timeweb.

### Contabo development cutover

Tactical Heroes API, Tactical Heroes Admin and .NET Backend Template use their
existing `development` image values, hostnames and release branches. Contabo Kargo
promotes the app and migrator tags together in `development-applications`.
The Timeweb GitOps applications for these environments pause auto-sync and
promotion when the cutover configuration merges.

1. Let Argo CD create the Contabo namespaces and the scoped secret controllers.
   Finish Timeweb development promotions. Scale the three Timeweb development
   deployments to zero and wait for their pods to terminate. Check that other
   writers and in-flight uploads have finished before reconciling data.
2. Check the final copies of `tactical_heroes_dev` and `dotnet_template_dev` in
   Contabo and verify database ownership and schema permissions. Reconcile the
   Tactical Heroes development objects and their version IDs before enabling the
   API. Keep the original OAuth signing and encryption certificates and service
   client credentials. The Admin and API use the same Tactical Heroes database.
3. In Contabo OpenBao, stage the environment values at
   `applications/{tactical-heroes-api,tactical-heroes-admin,dotnet-template}/contabo-development`.
   Set all three PostgreSQL connection strings to
   `postgres-rw.postgresql.svc.cluster.local` with TLS and credentials for the
   restored databases. Point the API's File Manager to `https://s3.panixida.ru`
   with credentials scoped to its development objects. Keep environment values
   and credentials in OpenBao.
4. With the Contabo admin context active, run
   `python scripts/kubernetes/configure-openbao.py --development-from-timeweb <timeweb-context>`.
   The script checks the stopped development deployments and promotions, the
   staged database destinations and the RustFS configuration before granting
   access. It publishes the existing Valkey CA and the dedicated development ACL
   credential. The API uses the shared Valkey Cluster over TLS with a dedicated
   SignalR channel prefix. Check the Valkey rollout, the
   SecretStores, the migration jobs and the deployments.
5. Run the OpenTofu Plan workflow for `dns`. Expect three existing A records
   to move to Contabo node A and three new records for node B. Apply `dns`
   after the applications are ready. The public listener serves HTTP-01
   challenges after the DNS change. If HTTPS needs to be ready before cutover,
   seed the matching valid certificates in Contabo first. Check HTTPS on both
   gateways, Admin login, the API and Template health endpoints, a SignalR
   session, both directions of a presigned file transfer and a Kargo promotion.

For rollback, stop the Contabo development workloads and promotions, reconcile
any writes before resuming Timeweb and re-point both sets of A records. Keep the
original Timeweb databases available until validation finishes.

### Contabo production cutover

Complete the development DNS apply before merging the production cutover. Finish
the Tactical Heroes `development` to `main` release reviews and verify that CI
published matching production app and migrator images for the selected release.
The production workloads track `main`. Kargo in `production-applications`
selects only `production-*` images.

Follow the same handoff as development. Stop the three Timeweb production
deployments and promotions, reconcile final writes and verify recovery before
starting Contabo. Use `tactical_heroes_prod` and `dotnet_template_prod`. Stage the
environment values under
`applications/{tactical-heroes-api,tactical-heroes-admin,dotnet-template}/contabo-production`.
Keep production OAuth certificates and client credentials. Reconcile the
production objects and their stored version IDs and use a production-scoped RustFS
credential. The shared Valkey Cluster has a separate production ACL and SignalR
channel prefix.

With the private Contabo admin context active, run
`python scripts/kubernetes/configure-openbao.py --production-from-timeweb <timeweb-context>`.
Check that the selected production images are ready in Contabo, then run the
OpenTofu `dns` plan. Confirm that its changes are limited to the three production
hostnames on the two Contabo ingress nodes. Apply after validation. Check the API, Admin sign-in, SignalR, the
.NET Template, file uploads and downloads, and a production Kargo promotion.

### Contabo metrics

The [metrics application](../kubernetes/apps-contabo/metrics.yaml) collects kubelet,
cAdvisor, node-exporter, kube-state-metrics and Collector metrics every 30 seconds.
VictoriaMetrics retains 30 days on a 20 GiB `longhorn-standard` volume.

Gateway probes discover named HTTPS listeners on both Envoy gateways. They
validate TLS and report availability and response time. The unsigned S3 object probe expects AccessDenied. Certificate expiry comes from
cert-manager. Infrastructure release checks use the Contabo Kubernetes inventory
and public upstream release sources.
Node Exporter uses the host network to read interface counters. It listens on
the node's WireGuard address and requires the Collector's client certificate.
The first sync creates `observability/victoriametrics-credentials`. Subsequent
syncs preserve it. cert-manager issues the internal TLS certificate.

Check `kubectl -n observability get pods,pvc,certificate -o wide`. After two
scrape intervals, query `count by (service_name) (up == 1)` in VMUI through
`kubectl -n observability port-forward svc/victoriametrics 8428:8428`.
Use `https://127.0.0.1:8428/vmui/` with the CA from `victoriametrics-tls` and
user `collector`. Expect three targets each for `kubernetes-nodes`,
`kubernetes-cadvisor` and `linux-node-exporter`, plus one for `kube-state-metrics`.

### Contabo logs

The [logs application](../kubernetes/apps-contabo/logs.yaml) runs one OpenTelemetry
Collector per node. Each agent reads container stdout and stderr from active
`/var/log/pods/*/*/*.log` files, skips its own pods and keeps offsets and a
64 MiB export queue under `/var/lib/core-platform/otel-logs` on that node.
VictoriaLogs retains up to 14 days on a 10 GiB `longhorn-standard` volume
with an 80% disk usage limit.

Check `kubectl -n observability get ds/otel-logs-agent sts/victorialogs`.
Forward `svc/victorialogs` on port 9428 in the same namespace. Use
`https://127.0.0.1:9428/select/vmui/` with the CA from `victorialogs-tls` and
user `collector` with the password from `victorialogs-credentials`.
Run `_time:5m | stats by (k8s.node.name) count()` to check recent logs per node.

### Contabo traces

The [traces application](../kubernetes/apps-contabo/traces.yaml) routes the
`otel-collector` ClusterIP to a dedicated `otel-ingest` Deployment. It accepts
traces from `observability` and namespaces labelled `observability.panixida.ru/otlp=enabled`.
Use a trace-specific OTLP endpoint inside the cluster.

- gRPC uses `http://otel-collector.observability.svc.cluster.local:4317`.
- HTTP/protobuf uses `http://otel-collector.observability.svc.cluster.local:4318/v1/traces`.

VictoriaTraces retains up to 14 days on 10 GiB of `longhorn-standard` with an
80% disk usage limit. To verify a trace, forward `svc/victoriatraces` on port
10428 in `observability` and query `https://127.0.0.1:10428/select/jaeger/api/traces/<trace-id>`
with the CA from `victoriatraces-tls`, user `collector` and the password from
`victoriatraces-credentials`.

## OpenTofu

Choose the same `target` in `OpenTofu Plan` and `OpenTofu Apply`. The default
`production` target uses Timeweb and requires `apply-production` for changes.
The [Contabo environment](../opentofu/envs/contabo) uses `target=contabo` on `main`
and requires `apply-contabo` for the paid order. Only `production` supports `skip_refresh`.

[`dns`](../opentofu/envs/dns) manages the platform DNS records in Timeweb.
Run it on `main` with `apply-dns`. The two Contabo addresses come from nodes a and b
in `SSH_KNOWN_HOSTS`. The Timeweb gateway address is carried over from state.
Set the optional `TIMEWEB_GATEWAY_IPV4` secret to change it.

For the [first handoff](state.md#dns-handoff), plan and apply `dns` before `production`.

With `target=production`, `OpenTofu Apply` reconciles these resources from `opentofu/envs/production`:

```text
core-platform-network       Timeweb VPC in MSK-1
core-platform               Timeweb Managed Kubernetes cluster in MSK-1
core-platform-infrastructure Infrastructure worker node group with public worker IPv4 for registry/API egress
postgres                    Managed PostgreSQL cluster in MSK-1
panixida-storage            S3 bucket for OpenTofu state and platform storage
```

The retired `infrastructure` VM, its floating IP, SSH key, Ansible bootstrap, and Docker Compose deployments are no longer part of the desired state.

## Managed PostgreSQL

OpenTofu creates the MSK-1 managed PostgreSQL cluster and private network. The manual `Managed PostgreSQL` workflow reconciles logical databases, users, automatic backups, and OpenBao connection settings.

The platform uses the managed cluster for:

```text
keycloak
sonar
grafana
openbao
dotnet_template_dev
dotnet_template_prod
telegram_alert_gateway
```

The workflow writes service connection settings to:

```text
secret/core-platform/identity
secret/core-platform/sonarqube
secret/core-platform/observability
secret/core-platform/openbao
secret/core-platform/applications
secret/core-platform/telegram-alert-gateway
```

The manual `Tactical Heroes Mail` workflow reconciles the single paid `tactical-heroes@panixida.ru` mailbox through the Timeweb API. It preserves the mailbox password in `secret/core-platform/applications` and merges SMTP settings into both Tactical Heroes application paths in OpenBao. The current Timeweb provider has no mail resource, and keeping this operation outside OpenTofu also prevents the mailbox password from entering its state.

## Managed Kubernetes

OpenTofu creates the Timeweb Managed Kubernetes cluster and one infrastructure worker node group. Workers currently use public IPv4 for reliable registry and Timeweb API egress; public application traffic still enters through the Envoy Gateway LoadBalancer. Run `Kubernetes Bootstrap` with `target=production` and `bootstrap-kubernetes` to read the kubeconfig from OpenTofu state, install the Helm-managed controllers, apply the Argo CD root application, and install the Timeweb CSI driver.

Bootstrap and `Timeweb CSI Repair` apply `kubernetes/bootstrap/timeweb-csi-health-monitor-patch.yaml` after installing or repairing CSI. The external health monitor uses a 60-second timeout: successful `ControllerGetVolume` calls were observed taking 19–35 seconds during provider delays, exceeding the upstream 15-second default. Monitoring and error reporting remain enabled. The controller uses `IfNotPresent` for the provider's mutable driver image so configuration rollouts reuse the installed image on existing workers; a worker without that image still pulls the current tag. Driver upgrades must be verified separately. After applying the patch, check controller readiness, successful checks for every bound volume, and unchanged volume attachments. This timeout does not configure filesystem I/O or attach/detach operations in other CSI sidecars.

The worker group registers with Timeweb autoscaling, with both `min_size` and `max_size` set to `k8s_worker_node_count` (currently two). This preserves the fixed worker count while avoiding repeated `twcp: groups not found` errors when Timeweb excludes groups with autoscaling disabled. Autohealing remains enabled. Change the fixed count through OpenTofu; remove this workaround once Timeweb fixes the disabled-autoscaling case.

The bootstrap also pins the Timeweb-managed Cilium agent and operator to the direct Kubernetes API endpoint from kubeconfig. This prevents a Cilium restart from depending on the unavailable in-cluster API service route while the node network is still initializing.

GitOps pull through Argo CD is the steady state. The `platform-workloads` Argo CD application deploys the Helm chart at:

```text
kubernetes/charts/core-platform-workloads
```

Application deployment is also pull-based through Argo CD. The root `core-platform` application creates development and production child applications:

```text
dotnet-template-development   development branch dev.api.dotnet-template.panixida.ru
dotnet-template-production    main branch        api.dotnet-template.panixida.ru
tactical-heroes-development  development branch dev.api.tactical-heroes.panixida.ru
tactical-heroes-production   main branch        api.tactical-heroes.panixida.ru
telegram-alert-gateway       main branch        internal observability service
```

The application chart lives in the application repository at `deploy/helm/dotnet-template`. GitHub Actions builds API and EF migrator images. Kargo watches `development-*` image tags for the development stage and `production-*` image tags for the production stage, writes promoted tags to the matching `images-*.yaml` file, and asks Argo CD to sync the target application.

Application runtime secrets are pulled by External Secrets Operator from OpenBao. The chart creates a namespace-scoped `SecretStore` that authenticates through OpenBao Kubernetes auth and syncs `dotnet-template-api-env` from:

```text
secret/applications/dotnet-template/development
secret/applications/dotnet-template/production
```

Development uses `dotnet_template_dev` with `dotnet_template_user_dev`. Production uses `dotnet_template_prod` with `dotnet_template_user_prod`. The chart also expects registry pull credentials in:

```text
secret/applications/dotnet-template/registry
```

The application repository CI updates this registry path through the `dotnet-template-github-actions` OpenBao JWT role. That role is scoped only to registry pull credentials and cannot read application database secrets.

Tactical Heroes follows the same flow with values under `deploy/helm/tactical-heroes-api`, Kargo project `tactical-heroes`, OpenBao paths under `secret/applications/tactical-heroes-api`, and separate `tactical_heroes_dev` and `tactical_heroes_prod` databases.

The manual `Kubernetes Secrets Sync` workflow copies runtime secrets from OpenBao into Kubernetes secrets, syncs the OpenBao static seal key from the `OPENBAO_STATIC_SEAL_KEY` GitHub secret, and reapplies OpenBao auth/SSO configuration from this repository. It does not write secret values to GitHub logs or repository files. Run it after `Managed PostgreSQL` has reconciled database users and before relying on the Kubernetes workload chart.

Platform SSO uses Keycloak as the OIDC provider. OpenTofu configures Timeweb Kubernetes OIDC for the `kubernetes` client, Argo CD is configured through the bootstrap Helm values, and the workload chart reconciles Keycloak clients for Argo CD, Kubernetes/Headlamp, Grafana, OpenBao, and Kargo.

Kubernetes workloads use the public Keycloak issuer URL directly. The Timeweb LoadBalancer is configured as TCP passthrough, so TLS is terminated by Envoy Gateway with cert-manager certificates.

Public DNS for platform domains points to the Kubernetes Envoy Gateway LoadBalancer:

```text
identity.panixida.ru
secrets.panixida.ru
grafana.panixida.ru
argocd.panixida.ru
k8s.panixida.ru
kargo.panixida.ru
api.dotnet-template.panixida.ru
dev.api.dotnet-template.panixida.ru
api.tactical-heroes.panixida.ru
dev.api.tactical-heroes.panixida.ru
```

VictoriaMetrics, VictoriaLogs, VictoriaTraces, and Alertmanager are kept internal to the cluster and are consumed through Grafana, OpenTelemetry Collector, and vmalert. OpenTelemetry Collector receives application OTLP metrics/logs/traces, scrapes kubelet and cAdvisor metrics through Kubernetes service discovery, and runs HTTP endpoint checks through the `http_check` receiver. An OpenTelemetry `filelog` DaemonSet also tails Kubernetes container stdout/stderr on every node and stores offsets on the node so application and infrastructure logs remain available in VictoriaLogs across collector restarts. Their runtime state is stored on Timeweb NVMe network-drive PVCs created through the Kubernetes CSI storage class. Grafana dashboards are provisioned from the workload chart and cover endpoint health, Kubernetes resource usage, observability pipeline health, application OpenTelemetry metrics, logs, and traces.

Alertmanager groups metric and health alerts by owner/environment and posts authenticated webhooks to `telegram-alert-gateway`. The gateway persists notifications in PostgreSQL, keeps `firing`/`resolved`, paginates long groups without dropping alerts, and routes each alert to exactly one owner forum topic: `tactical-heroes`, `dotnet-template`, `postgresql`, `core-platform`, or `observability`. Unknown owners use `unclassified`; only synthetic checks with an explicit owner use `tests`.

The gateway also polls completed one-minute VictoriaLogs windows and sends each distinct error as a self-contained log notification; repeated copies of the same normalized error in one window are collapsed into an occurrence count. For OTLP-enabled API containers, the filelog collector skips the duplicate stdout copy while Kubernetes logs remain available through `kubectl logs`. Containers without direct OTLP log export continue to be collected from stdout/stderr.

Telegram delivery uses the official .NET client. It prefers the WireGuard-backed `telegram-vpn` HTTP proxy and falls back to direct egress for transport and gateway failures. Alertmanager retains a narrow native Telegram emergency receiver only for gateway/downstream delivery alerts, so a gateway outage can still be reported. Synthetic checks monitor the VPN and final egress routes, and vmalert watches gateway readiness, gateway delivery failures, and Alertmanager webhook failures.

Linux host metrics for Kubernetes worker nodes are collected by a `node-exporter` DaemonSet and scraped by OpenTelemetry Collector with the `linux-node-exporter` job. Kubelet `/metrics` remains enabled for Kubernetes node/kubelet metrics, while kubelet cAdvisor remains the source for pod and container CPU, memory, filesystem, and network usage.

Managed PostgreSQL metrics are collected from the Timeweb DBaaS Prometheus exporter. OpenTelemetry Collector scrapes both the PostgreSQL exporter endpoint for database metrics and the DB host `node_exporter` endpoint for server metrics, then stores them in VictoriaMetrics. The exporter id and basic-auth credentials live in the OpenBao `secret/core-platform/observability` path and are synced into the `observability/observability-secrets` Kubernetes secret.

Kubernetes workloads connect to Managed PostgreSQL through its private VPC address. The public floating IP remains available only for external administration and database migration, so replacing that IP does not require changing workload connection strings.

Applications should send OTLP traffic to the in-cluster collector:

```text
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector.observability.svc.cluster.local:4317
OTEL_EXPORTER_OTLP_PROTOCOL=grpc
```

If an application uses OTLP/HTTP instead of OTLP/gRPC, use port `4318` and protocol `http/protobuf`.

Kubernetes stdout/stderr logs are tailed on every node by the OpenTelemetry filelog DaemonSet. Applications with direct OTLP log export are excluded from duplicate filelog ingestion per container; applications without OTLP continue to use filelog as their VictoriaLogs source.

The filelog collector joins SonarQube stack traces, indented .NET console output from migrators and Tactical Heroes Admin, and Squid continuation lines to their original event before parsing its severity. Batches are isolated by container log file and stdout/stderr stream, retain the first line's timestamp, and flush after two seconds or 256 KiB. Orphan continuation lines remain unspecified instead of receiving an invented level. The joined record receives one `log.record.uid`.

Recognised Squid startup/cache maintenance messages and successful Keycloak configuration CLI messages are classified as INFO. Squid WARNING/ERROR/FATAL prefixes, including child-process prefixes such as `pinger` and `kid1`, retain those levels; socket-open/receive failures are ERROR. An Envoy access record with status 0 and `filter_chain_not_found` is classified as WARN; native library-load failures from migrators are ERROR. Unknown formats remain unspecified. These rules apply to newly collected records; existing VictoriaLogs records are not rewritten. Run `tests/verify_log_levels.py` against Helm-rendered manifests to verify classification and multiline isolation with the configured Collector image.

Both collector log pipelines add a UUID in the OpenTelemetry `log.record.uid` attribute when it is missing or empty, before batching and export. An ID supplied by the producer is preserved. This also covers managed control-plane logs forwarded from the Timeweb API through the OTLP collector. VictoriaLogs stores the ID as an ordinary searchable field; it is not a stream label. The stream labels remain `service.name`, `deployment.environment.name`, and `platform.name`, supporting source queries and efficient storage. VictoriaLogs retention remains 14 days. IDs apply to newly collected records; older records and direct VictoriaLogs inserts that bypass the collectors do not receive them. Export retries keep the assigned ID, but rereading a source record without a producer ID can generate a new one; this is not an exactly-once ingestion guarantee.
