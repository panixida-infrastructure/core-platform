#!/bin/sh
set -eu

nft -f - <<'RULES'
destroy table inet user_vpn
table inet user_vpn {
    set clients {
        type ipv4_addr
        flags timeout
        timeout 15s
    }
    set ci_clients {
        type ipv4_addr
        flags timeout
        timeout 15s
    }
    chain ci_redirect {
        type nat hook prerouting priority dstnat; policy accept;
        iifname "wg-users" ip saddr @ci_clients ip daddr 10.78.0.1 tcp dport 443 redirect to :8443
        iifname "wg-users" ip saddr @ci_clients ip daddr 10.78.0.1 tcp dport 53 redirect to :5353
        iifname "wg-users" ip saddr @ci_clients ip daddr 10.78.0.1 udp dport 53 redirect to :5353
    }
    chain input {
        type filter hook input priority -100; policy accept;
        iifname "wg-users" ip saddr @ci_clients ip daddr 10.78.0.1 ct status dnat tcp dport { 5353, 8443 } accept
        iifname "wg-users" ip saddr @ci_clients ip daddr 10.78.0.1 ct status dnat udp dport 5353 accept
        iifname "wg-users" ip saddr @ci_clients drop
        iifname "wg-users" ip saddr @clients ip daddr 10.78.0.1 tcp dport { 53, 443, 6443 } accept
        iifname "wg-users" ip saddr @clients ip daddr 10.78.0.1 udp dport 53 accept
        iifname "wg-users" drop
        tcp dport { 53, 443, 5353, 6443, 8443 } drop
        udp dport { 53, 5353 } drop
    }
    chain forward {
        type filter hook forward priority -100; policy accept;
        iifname "wg-users" drop
        oifname "wg-users" drop
    }
}
RULES

refresh() {
    test -f /access/peers || return 1
    age=$(($(date +%s) - $(stat -c %Y /access/peers)))
    test "$age" -ge 0 && test "$age" -lt 45 || return 1
    bindings=$(cat /access/peers) || return 1
    live=$(wg show wg-users allowed-ips) || return 1
    {
        printf '%s\n' 'flush set inet user_vpn clients' 'flush set inet user_vpn ci_clients'
        while read -r key route; do
            if printf '%s\n' "$bindings" | grep -Fxq "$key $route ci"; then
                printf 'add element inet user_vpn ci_clients { %s }\n' "${route%/32}"
            elif printf '%s\n' "$bindings" | grep -Fxq "$key $route user"; then
                printf 'add element inet user_vpn clients { %s }\n' "${route%/32}"
            fi
        done <<EOF
$live
EOF
    } | nft -f -
}

while true; do
    refresh || nft -f - <<'RULES'
flush set inet user_vpn clients
flush set inet user_vpn ci_clients
RULES
    sleep 5
done &
exec /app/wg-portal
