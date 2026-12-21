#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build-host
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
cc -I "$ot/include" -std=c11 -Wall -Wextra -Werror -I main main/policy.c tests/policy.c -o build-host/test-policy
build-host/test-policy

lwip="${IDF_PATH:?Source ESP-IDF first}/components/lwip/lwip"
core="$lwip/src/core"
includes=(-I tests/lwip -I main -I "$lwip/src/include" -I "$lwip/contrib/ports/unix/port/include")
for src in main/forward.c main/nd.c main/policy.c tests/transit.c; do
    cc -std=gnu11 -Wall -Wextra -Werror "${includes[@]}" -c "$src" -o "build-host/${src##*/}.o"
done
cc -std=gnu11 "${includes[@]}" build-host/{forward,nd,policy,transit}.c.o "$lwip/src/netif/ethernet.c" \
    "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats}.c \
    "$core"/ipv6/{ip6,ip6_addr,nd6,icmp6,mld6}.c -o build-host/transit
build-host/transit
python3 tests/watch_failover.py
bash tests/lab-env.sh

cc -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -I tests/platform -I "$ot/include" \
    "${includes[@]}" main/policy.c main/storage.c tests/infra.c -o build-host/test-infra
build-host/test-infra
tools/test-routing.sh
