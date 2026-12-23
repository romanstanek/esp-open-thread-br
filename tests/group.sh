#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
lwip="${IDF_PATH:?Source ESP-IDF first}/components/lwip/lwip"
core="$lwip/src/core"
mkdir -p build-host
flags=(-std=gnu11 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
       -DLAB_BBR=1 -DLAB_MLD=1 -DLAB_BTMF=1 -DLWIP_ETHERNET=1
       -I tests/lwip -I main -I "$IDF_PATH/components/openthread/openthread/include"
       -I "$lwip/src/include" -I "$lwip/contrib/ports/unix/port/include")
objects=()
for src in main/{forward,nd,policy,group,listeners,listener_snapshot,listener_exchange,thread_listeners,mld}.c tests/group.c; do
    obj="build-host/group-${src//\//-}.o"
    cc "${flags[@]}" -Wall -Wextra -Werror -c "$src" -o "$obj"
    objects+=("$obj")
done
cc "${flags[@]}" "${objects[@]}" "$lwip/src/netif/ethernet.c" \
    "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats,udp}.c \
    "$core"/ipv6/{ethip6,ip6,ip6_addr,nd6,icmp6,mld6}.c -o build-host/test-group
build-host/test-group
