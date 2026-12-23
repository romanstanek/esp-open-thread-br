#!/usr/bin/env bash
# Exercise the pinned Ethernet, IPv6, MLD and UDP implementations without a device.
set -euo pipefail
cd "$(dirname "$0")/.."
lwip="${IDF_PATH:?Source ESP-IDF first}/components/lwip/lwip"
core="$lwip/src/core"
mkdir -p build-host
flags=(-std=gnu11 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
       -DLWIP_ETHERNET=1 -I tests/lwip -I "$lwip/src/include" -I "$lwip/contrib/ports/unix/port/include")
cc "${flags[@]}" -Wall -Wextra -Werror -c tests/eth_membership.c -o build-host/eth_membership.o
cc "${flags[@]}" build-host/eth_membership.o "$lwip/src/netif/ethernet.c" \
    "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats,udp}.c \
    "$core"/ipv6/{ethip6,ip6,ip6_addr,nd6,icmp6,mld6}.c -o build-host/test-eth-membership
build-host/test-eth-membership
