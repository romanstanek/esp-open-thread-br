#!/usr/bin/env bash
# Build the stdin/stdout Matter packet bridge against the pinned lwIP core.
set -euo pipefail
cd "$(dirname "$0")/.."
lwip="${IDF_PATH:?Source ESP-IDF first}/components/lwip/lwip"
core="$lwip/src/core"
mkdir -p build-host
flags=(-std=gnu11 -I tests/lwip -I main -I "$IDF_PATH/components/openthread/openthread/include" -I "$lwip/src/include" -I "$lwip/contrib/ports/unix/port/include")
sources=(tests/matter_transit.c tests/group_stubs.c main/forward.c main/policy.c main/nd.c main/group.c main/listeners.c
         main/mld.c main/listener_snapshot.c main/listener_exchange.c main/thread_listeners.c)
cc "${flags[@]}" -Wall -Wextra -Werror -fsyntax-only "${sources[@]}"
cc "${flags[@]}" "${sources[@]}" "$lwip/src/netif/ethernet.c" \
    "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats,udp}.c \
    "$core"/ipv6/{ip6,ip6_addr,nd6,icmp6,mld6}.c -o build-host/matter-transit
