#!/usr/bin/env bash
# Pilot bring-up. Requires a dedicated, already configured IPv4 test uplink.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
[[ $EUID == 0 && $# == 2 ]] || { echo '사용법 oniq-rd-namespace <업링크 인터페이스> <공인 HTTPS IPv4 허용 목록 파일>'; exit 2; }
uplink="$1"
[[ $uplink =~ ^[a-zA-Z0-9_.-]{1,15}$ && $uplink != lo && $uplink != oniqrdh && $uplink != oniqrdn ]]
ip link show dev "$uplink" >/dev/null
[[ $(cat /proc/sys/net/ipv4/ip_forward) == 1 ]] || { echo 'IPv4 전달이 구성된 시험망이 필요합니다.'; exit 2; }
[[ ! -e /run/netns/oniq-rd && ! -e /etc/netns/oniq-rd ]]
if nft list table inet oniq_rd >/dev/null 2>&1 \
  || ip link show dev oniqrdh >/dev/null 2>&1 \
  || ip link show dev oniqrdn >/dev/null 2>&1; then
  echo '원격 점검 시험망 또는 같은 이름의 링크가 이미 있습니다.'
  exit 2
fi

# Validate all interpolated nft input and limit entries to exact globally routable IPv4 addresses.
https_ips="$(/usr/bin/python3 - "$2" <<'PY'
import ipaddress
import sys
from pathlib import Path

data = Path(sys.argv[1]).read_text()
addresses = [ipaddress.IPv4Address(line.strip()) for line in data.splitlines() if line.strip()]
assert 0 < len(addresses) <= 256
assert all(ip.is_global and not ip.is_multicast for ip in addresses)
print(", ".join(str(ip) for ip in sorted(set(addresses))))
PY
)"
created_namespace=0
created_veth=0
created_filter=0
created_dns=0
cleanup() {
  if (( created_veth )); then ip link del oniqrdh || true; fi
  if (( created_namespace )); then ip netns del oniq-rd || true; fi
  if (( created_filter )); then nft delete table inet oniq_rd || true; fi
  if (( created_dns )); then rm -f /etc/netns/oniq-rd/resolv.conf && rmdir /etc/netns/oniq-rd; fi
}
trap cleanup EXIT

# Apply the whole firewall transaction before the link can carry any packets.
nft -f - <<NFT
table inet oniq_rd {
  set https_out {
    type ipv4_addr
    elements = { $https_ips }
  }
  chain input {
    type filter hook input priority -10; policy accept;
    iifname "oniqrdh" drop
  }
  chain forward {
    type filter hook forward priority -10; policy accept;
    iifname "oniqrdh" oifname "$uplink" ip saddr 169.254.203.2 ip daddr @https_out tcp dport 443 ct state { new, established } accept
    iifname "oniqrdh" oifname "$uplink" ip saddr 169.254.203.2 ip daddr 1.1.1.1 udp dport 53 ct state { new, established } accept
    iifname "oniqrdh" oifname "$uplink" ip saddr 169.254.203.2 ip daddr 1.1.1.1 tcp dport 53 ct state { new, established } accept
    iifname "oniqrdh" drop
    iifname "$uplink" oifname "oniqrdh" ip daddr 169.254.203.2 ct state { established, related } accept
    oifname "oniqrdh" drop
  }
  chain postrouting {
    type nat hook postrouting priority srcnat; policy accept;
    oifname "$uplink" ip saddr 169.254.203.2 masquerade
  }
}
NFT
created_filter=1
mkdir -p /etc/netns
mkdir -m 755 /etc/netns/oniq-rd
created_dns=1
printf 'nameserver 1.1.1.1\noptions timeout:2 attempts:1\n' > /etc/netns/oniq-rd/resolv.conf
chmod 644 /etc/netns/oniq-rd/resolv.conf
ip netns add oniq-rd
created_namespace=1
ip netns exec oniq-rd nft -f - <<NFT
table inet oniq_rd_guard {
  set https_out {
    type ipv4_addr
    elements = { $https_ips }
  }
  chain input {
    type filter hook input priority filter; policy drop;
    iifname "lo" accept
    iifname "oniqrdn" ip daddr 169.254.203.2 ct state { established, related } accept
  }
  chain output {
    type filter hook output priority filter; policy drop;
    oifname "lo" accept
    oifname "oniqrdn" ip saddr 169.254.203.2 ip daddr @https_out tcp dport 443 ct state { new, established } accept
    oifname "oniqrdn" ip saddr 169.254.203.2 ip daddr 1.1.1.1 udp dport 53 ct state { new, established } accept
    oifname "oniqrdn" ip saddr 169.254.203.2 ip daddr 1.1.1.1 tcp dport 53 ct state { new, established } accept
  }
  chain forward {
    type filter hook forward priority filter; policy drop;
  }
}
NFT
ip link add oniqrdh type veth peer name oniqrdn
created_veth=1
ip link set oniqrdn netns oniq-rd
ip addr add 169.254.203.1/30 dev oniqrdh
ip -n oniq-rd addr add 169.254.203.2/30 dev oniqrdn
ip -n oniq-rd link set lo up
ip -n oniq-rd link set oniqrdn up
ip -n oniq-rd route add default via 169.254.203.1
ip link set oniqrdh up
trap - EXIT
