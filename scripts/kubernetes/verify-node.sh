#!/usr/bin/env bash
set -euo pipefail

systemctl is-active k0scontroller k0s-ingress
systemctl is-enabled k0s-ingress
nft list chain inet k0s_ingress public_ingress >/dev/null

k0s kubectl wait --for=create node/panixida-k0s-a --timeout=300s
k0s kubectl wait --for=condition=Ready node/panixida-k0s-a --timeout=300s
k0s kubectl get --raw='/readyz?verbose' | grep -Fx '[+]etcd ok'
k0s kubectl -n kube-system wait --for=create daemonset/kube-router deployment/coredns --timeout=300s
k0s kubectl -n kube-system rollout status daemonset/kube-router --timeout=300s
k0s kubectl -n kube-system rollout status deployment/coredns --timeout=300s
k0s kubectl get nodes
k0s kubectl get pods -n kube-system
