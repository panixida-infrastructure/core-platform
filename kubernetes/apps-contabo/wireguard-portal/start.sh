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
    chain input {
        type filter hook input priority -100; policy accept;
        iifname "wg-users" ip saddr @clients ip daddr 10.78.0.1 tcp dport { 53, 443, 6443 } accept
        iifname "wg-users" ip saddr @clients ip daddr 10.78.0.1 udp dport 53 accept
        iifname "wg-users" drop
        tcp dport { 53, 443, 6443 } drop
        udp dport 53 drop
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
    live=$(wg show wg-users allowed-ips) || return 1
    {
        echo 'flush set inet user_vpn clients'
        while read -r key route; do
            grep -Fxq "$key $route" /access/peers || continue
            printf 'add element inet user_vpn clients { %s }\n' "${route%/32}"
        done <<EOF
$live
EOF
    } | nft -f -
}

while true; do
    refresh || nft flush set inet user_vpn clients
    sleep 5
done &
exec /app/wg-portal
