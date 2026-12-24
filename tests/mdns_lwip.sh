#!/usr/bin/env bash
# Native lwIP mDNS backend with the real binding and the pinned lwIP core
# against fake OpenThread mDNS and a hand-driven TCP/IP mailbox.
set -euo pipefail
cd "$(dirname "$0")/.."
idf=${IDF_PATH:?Source ESP-IDF first}
ot="$idf/components/openthread/openthread"
lwip="$idf/components/lwip/lwip"
core="$lwip/src/core"
build=${LAB_MDNS_LWIP_BUILD:-build-host}
mkdir -p "$build"
sanitize=("-fsanitize=address,undefined" -fno-sanitize-recover=all -fno-omit-frame-pointer)
# Enable real Ethernet neighbor resolution for this host build only.
flags=(-std=gnu11 "${sanitize[@]}" -DLWIP_ETHERNET=1 -I tests/mdns_lwip -I main -I "$ot/include" -I "$lwip/src/include"
    -I "$lwip/contrib/ports/unix/port/include"
    -DLAB_SRP=1 -DLAB_SRP_MDNS=1 -DOPENTHREAD_CONFIG_MULTICAST_DNS_ENABLE=1
    -DOPENTHREAD_CONFIG_MULTICAST_DNS_PUBLIC_API_ENABLE=1 -DOPENTHREAD_CONFIG_MULTICAST_DNS_AUTO_ENABLE_ON_INFRA_IF=0)
cc "${flags[@]}" -Wall -Wextra -Werror -c main/mdns_lwip.c -o "$build/mdns_lwip.backend.o"
cc "${flags[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -c main/srp_mdns.c -o "$build/mdns_lwip.binding.o"
cc "${flags[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -c tests/mdns_lwip.c -o "$build/mdns_lwip.test.o"
cc "${flags[@]}" "$build"/mdns_lwip.{backend,binding,test}.o \
    "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats,udp}.c \
    -I "$core/ipv6" main/mdns_nd6.c "$core"/ipv6/{ip6,ip6_addr,icmp6,mld6,ethip6}.c "$lwip/src/netif/ethernet.c" -o "$build/test-mdns-lwip"
"$build/test-mdns-lwip" > "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS backend stays closed until bound and started' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS accepts only hop limit 255 for unicast and multicast' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS backend sends hop limit 255 and hears its own multicast' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS backend refuses stale frames and stops on link or SRP loss' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS rejects pre-open mailbox frames and disconnects during RX copy' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS backend survives a full TCP/IP mailbox and failed opens' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS confirms backend port release after queued and interrupted socket work' "$build/mdns-lwip.log"
for released in 0 1; do
    grep -Eq "^mdns_lwip bound=1 open=0 socket=0 opened=[1-9][0-9]* .* stops=[0-9]+ released=$released$" "$build/mdns-lwip.log"
done
for cause in link route; do
    grep -Eq "^$cause-fenced mdns_lwip bound=1 open=1 socket=0 .* released=0$" "$build/mdns-lwip.log"
    grep -Eq "^$cause-rearmed mdns_lwip bound=1 open=1 socket=1 .* released=0$" "$build/mdns-lwip.log"
done
grep -Fxq 'PASS  lwIP mDNS bounds async socket open across clock wrap and rejects late callbacks' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS stops on silent link and address loss' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS stops on lost MLD membership and preserves a replacement join' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS ignores a removed interface and a replacement at its old index' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS isolates queued replies across same-link session replacement' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS fences queued traffic on route changes with Ethernet still up' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS suppresses stale unicast after late neighbor resolution' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS bounds unresolved replies and expires them across clock wrap' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS preserves unicast reply order across neighbor resolution' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS fences announcements after a missed probe and permits fresh probes after rearm' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS detects link-local replacement during RX, queued TX and multicast join' "$build/mdns-lwip.log"
grep -Fxq 'PASS  worker samples fence queued mDNS on transient address or membership loss' "$build/mdns-lwip.log"
grep -Fxq 'PASS  lwIP mDNS resolves a replacement MAC after reconnect with a warm neighbor cache' "$build/mdns-lwip.log"
grep -Fxq 'PASS  queued mDNS keeps the socket source when another link-local becomes preferred' "$build/mdns-lwip.log"
echo "PASS  lwIP mDNS backend host checks"
