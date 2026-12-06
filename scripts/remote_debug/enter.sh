#!/usr/bin/env bash
# Installed root-owned at /usr/local/libexec/oniq-remote-debug-enter by the pilot provisioner.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
[[ $# == 2 && ${SUDO_UID:-0} =~ ^[1-9][0-9]*$ && ${SUDO_GID:-} =~ ^[0-9]+$ ]]
[[ $1 =~ ^/dev/shm/oniq-rd-[a-z0-9_]{8}$ && -d $1 && ! -L $1 && $(stat -c '%u:%a' -- "$1") == "$SUDO_UID:700" ]]
[[ $2 =~ ^/data/tailscale/managed/release-[a-z0-9_]{8}$ && -d $2 && ! -L $2 ]]
[[ $(cat /proc/sys/net/ipv4/ip_forward) == 1 && $(stat -f -c %T /dev/shm) == tmpfs ]]
# A missing firewall or namespace is a hard admission failure.
nft list chain inet oniq_rd input >/dev/null
nft list chain inet oniq_rd forward >/dev/null
nft list chain inet oniq_rd postrouting >/dev/null
ip netns exec oniq-rd nft list chain inet oniq_rd_guard output >/dev/null
host_ns="$(readlink /proc/self/ns/net)"
exec ip netns exec oniq-rd setpriv --reuid="$SUDO_UID" --regid="$SUDO_GID" --clear-groups \
  --no-new-privs --bounding-set=-all --inh-caps=-all --ambient-caps=-all \
  /usr/bin/python3 -I /usr/local/libexec/oniq-remote-debug-watchdog.py "$1" "$2" "$host_ns"
