#!/usr/bin/env bash
# Native lwIP IPv6/UDP, hand-drained TCP/IP mailbox and simulated OT backbone socket.
set -euo pipefail
cd "$(dirname "$0")/.."
idf=${IDF_PATH:?Source ESP-IDF first}
lwip="$idf/components/lwip/lwip"
core="$lwip/src/core"
build=${LAB_BTMF_BUILD:-build-host}
mkdir -p "$build"
flags=(-std=gnu11 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
       -I tests/mdns_lwip -I main -I "$idf/components/openthread/openthread/include"
       -I "$lwip/src/include" -I "$lwip/contrib/ports/unix/port/include"
       -DLAB_BBR=1 -DLAB_BTMF=1 -DOPENTHREAD_CONFIG_BACKBONE_ROUTER_ENABLE=1
       -DOPENTHREAD_CONFIG_PLATFORM_UDP_ENABLE=1)
cc "${flags[@]}" -Wall -Wextra -Werror -c tests/btmf.c -o "$build/btmf.test.o"
cc "${flags[@]}" -Wall -Wextra -Werror -Dpbuf_take=test_btmf_take -Dpbuf_free=test_btmf_free \
    -c main/btmf.c -o "$build/btmf.backend.o"
cc "${flags[@]}" "$build"/btmf.{test,backend}.o \
    "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats,udp}.c \
    "$core"/ipv6/{ip6,ip6_addr,nd6,icmp6,mld6}.c -o "$build/test-btmf"
"$build/test-btmf"
