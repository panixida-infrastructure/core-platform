#!/usr/bin/env bash
set -euo pipefail

systemctl is-active k0scontroller
systemctl is-active k0s-ingress
systemctl is-active wg-quick@wg-k0s
systemctl is-enabled k0s-ingress
systemctl is-enabled wg-quick@wg-k0s
nft list chain inet k0s_ingress public_ingress >/dev/null
nft list chain inet k0s_ingress host_to_service >/dev/null

nodes=(node/panixida-k0s-{a,b,c})
k0s kubectl wait --for=create "${nodes[@]}" --timeout=300s
k0s kubectl wait --for=condition=Ready "${nodes[@]}" --timeout=300s
k0s kubectl get --raw='/readyz?verbose' | grep -Fx '[+]etcd ok'
k0s etcd member-list | python3 -c '
import json, sys
from urllib.parse import urlsplit
members = json.load(sys.stdin)["members"]
if {urlsplit(u).hostname for u in members.values()} != {"10.77.0.1", "10.77.0.2", "10.77.0.3"} or len(members) != 3:
    raise SystemExit("Expected three etcd members on WireGuard")
print("Three etcd members on WireGuard")
'
k0s kubectl -n kube-system wait --for=create daemonset/kube-router deployment/coredns --timeout=300s
k0s kubectl -n kube-system rollout status daemonset/kube-router --timeout=300s
k0s kubectl -n kube-system rollout status deployment/coredns --timeout=300s
k0s kubectl -n argocd rollout status statefulset/argo-cd-argocd-application-controller --timeout=300s
k0s kubectl -n argocd wait application.argoproj.io/core-platform-contabo --for=jsonpath='{.status.sync.status}'=Synced --timeout=180s
k0s kubectl get nodes
k0s kubectl get pods -n kube-system
