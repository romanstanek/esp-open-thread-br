#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build-host
cc -std=c11 -Wall -Wextra -Werror -I main main/policy.c tests/policy.c -o build-host/test-policy
build-host/test-policy

lwip="${IDF_PATH:?Source ESP-IDF first}/components/lwip/lwip"
core="$lwip/src/core"
cc -std=gnu11 -I tests/lwip -I main -I "$lwip/src/include" \
    -I "$lwip/contrib/ports/unix/port/include" \
    main/forward.c main/policy.c tests/transit.c "$lwip/src/netif/ethernet.c" \
    "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats}.c \
    "$core"/ipv6/{ip6,ip6_addr,nd6,icmp6}.c -o build-host/transit
build-host/transit
