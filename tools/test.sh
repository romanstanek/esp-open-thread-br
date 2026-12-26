#!/usr/bin/env bash
# Parse the whole command list before running it. An in-place edit during a
# long test can otherwise leave Bash reading from the middle of a command.
{
set -euo pipefail
mode=all
if [[ $# == 1 && ( $1 == --core || $1 == --ot-fast ) ]]; then
    mode=$1
elif [[ $# != 0 ]]; then
    echo "Usage: tools/test.sh [--core|--ot-fast]" >&2
    exit 2
fi
IDF_PATH=$(CDPATH= cd -- "${IDF_PATH:?Source ESP-IDF first}" && pwd -P)
export IDF_PATH
cd "$(dirname "$0")/.."
mkdir -p build-host
ot="$IDF_PATH/components/openthread/openthread"
sanitize=(-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer)
if [[ $mode == all || $mode == --core ]]; then
python3 tests/locked_idf.py
cc -I "$ot/include" -std=c11 -Wall -Wextra -Werror -I main main/policy.c tests/policy.c -o build-host/test-policy
build-host/test-policy
cc -std=c11 "${sanitize[@]}" -Wall -Wextra -Werror tests/echo_queue_ring.c -o build-host/echo-queue-ring
python3 tests/echo_queue.py --ring build-host/echo-queue-ring
cc -std=c11 "${sanitize[@]}" -Wall -Wextra -Werror tests/frag_timeout_ring.c -o build-host/frag-timeout-ring
python3 -B tests/frag_timeouts.py --ring build-host/frag-timeout-ring
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -I main tests/listeners.c main/listeners.c -o build-host/test-listeners
build-host/test-listeners
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -I main tests/thread_listeners.c main/thread_listeners.c main/listeners.c -o build-host/test-thread-listeners
build-host/test-thread-listeners
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -I main tests/listener_snapshot.c main/listener_snapshot.c \
    main/thread_listeners.c main/listeners.c -o build-host/test-listener-snapshot
build-host/test-listener-snapshot
cc -std=c11 -pthread "${sanitize[@]}" -Wall -Wextra -Werror -I main tests/listener_exchange.c \
    main/listener_exchange.c main/listener_snapshot.c main/thread_listeners.c main/listeners.c -o build-host/test-listener-exchange
build-host/test-listener-exchange
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -I main tests/mld.c main/mld.c main/thread_listeners.c main/listeners.c -o build-host/test-mld
build-host/test-mld
for test in boot restore; do
    cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -I tests/platform -I "$ot/include" -I main \
        "tests/$test.c" -o "build-host/test-$test"
    "build-host/test-$test" | tee "build-host/$test.log"
done
grep -Fxq 'boot_restore=armed started_ms=234 finished_ms=2234 role_waits=1 link_waits=0 role_retries=1 link_retries=0' build-host/restore.log
grep -Fxq 'boot_restore=unarmed started_ms=234 finished_ms=234 role_waits=0 link_waits=0 role_retries=0 link_retries=0' build-host/restore.log
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -pthread -I tests/trial -I tests/platform -I "$ot/include" \
    tests/trial.c -o build-host/test-trial
for scenario in valid unreadable ok bad rollback alone alone-ok expired late write create start lost; do
    build-host/test-trial "$scenario"
done
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -pthread -I tests/trial -I tests/platform -I "$ot/include" \
    -DCONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM=1 tests/trial.c -o build-host/test-trial-usb
for scenario in ok alone-ok expired late; do
    build-host/test-trial-usb "$scenario"
done
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -pthread -I tests/trial -I tests/platform -I "$ot/include" \
    -DCONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM=1 -DLAB_USB_RECOVERY=1 -DLAB_OTA=1 \
    tests/trial.c -o build-host/test-trial-usb-ota
for scenario in valid unreadable ok bad rollback alone alone-ok expired late write create start lost; do
    build-host/test-trial-usb-ota "$scenario"
done
bash tests/ota_boot.sh
bash tests/health.sh
bash tests/spinel_reset.sh
bash tests/spinel_live.sh
bash tests/matter_transit.sh
python3 tests/matter_prefix.py

lwip="$IDF_PATH/components/lwip/lwip"
core="$lwip/src/core"
includes=(-I tests/lwip -I main -I "$ot/include" -I "$lwip/src/include" -I "$lwip/contrib/ports/unix/port/include")
cc -std=gnu11 -Wall -Wextra -Werror "${includes[@]}" -fsyntax-only main/forward.c
for suffix in "" -usb-recovery -esp-router; do
    stack_flags=()
    if [[ $suffix == -esp-router ]]; then stack_flags=(-DESP_LWIP=1 -DLWIP_FORCE_ROUTER_FORWARDING=1); fi
    # The transit tests drive the bench recorders. The syntax check above and
    # the Matter and group tests compile the standard image's packet path.
    flags=(-DLAB_DIAG=1)
    sources=(main/listeners.c main/mld.c main/forward.c main/nd.c main/policy.c main/listener_snapshot.c
             main/listener_exchange.c main/thread_listeners.c main/group.c tests/group_stubs.c tests/transit.c)
    if [[ $suffix == -usb-recovery ]]; then flags+=(-DLAB_USB_RECOVERY=1); fi
    objects=()
    for src in "${sources[@]}"; do
        obj="build-host/${src##*/}.o"
        cc -std=gnu11 "${flags[@]}" ${stack_flags[@]+"${stack_flags[@]}"} -Wall -Wextra -Werror "${includes[@]}" -c "$src" -o "$obj"
        objects+=("$obj")
    done
    cc -std=gnu11 ${stack_flags[@]+"${stack_flags[@]}"} "${includes[@]}" "${objects[@]}" "$lwip/src/netif/ethernet.c" \
        "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats,udp}.c \
        "$core"/ipv6/{ip6,ip6_addr,nd6,icmp6,mld6}.c -o build-host/transit
    build-host/transit | tee "build-host/transit$suffix.log"
    python3 tests/udp_errors.py build-host/transit
done
grep -Fxq 'PASS  NA flags routing=1 solicited=0xe0 dad=0xa0' build-host/transit-esp-router.log
grep -Fxq 'manual_reverse_echo=0 reverse_requests=1 reverse_replies=1' build-host/transit.log
# lwIP also drops expired ICMP errors. Verify only the ten valid replies
# passed the hook, even when a later drop would hide an incorrect admission.
grep -Eq '^manual_service=.* service_unreachable=10$' build-host/transit.log
# Validate the parser against the actual firmware format and a drained FIFO.
python3 tools/election-delta.py build-host/transit.log | tee build-host/election.log
grep -Fq 'balanced with enqueued +' build-host/election.log
python3 tests/election_delta.py
python3 tests/ota_layout.py
python3 tests/verify_board.py
python3 tests/mp10_adapter.py
python3 tests/p4_transport.py
bash tests/lab-env.sh

cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -I tests/platform -I "$ot/include" \
    -DLAB_SRP_INTERPOSE=1 -DOPENTHREAD_CONFIG_DNSSD_SERVER_ENABLE=1 -DOPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1 \
    -DOPENTHREAD_CONFIG_BORDER_ROUTING_ENABLE=1 "${includes[@]}" \
    main/policy.c main/storage.c main/srp.c tests/srp.c tests/infra.c \
    main/bbr_observer.c main/listener_snapshot.c main/thread_listeners.c main/listeners.c -o build-host/test-infra
build-host/test-infra | tee build-host/infra.log
grep '^election_event ' build-host/infra.log | diff -u - <(cat <<'EVENTS'
election_event at_ms=3070 event=promotion
election_event at_ms=3175 event=neighbor_seen
election_event at_ms=15000 event=promotion
election_event at_ms=20000 event=grace_ended
election_event at_ms=24001 event=promotion
election_event at_ms=24001 event=neighbor_seen
election_event at_ms=34003 event=promotion
election_event at_ms=34005 event=neighbor_seen
election_event at_ms=100000 event=promotion
election_event at_ms=104100 event=neighbor_seen
election_event at_ms=113000 event=promotion
EVENTS
)
# One warning per outage, even if the worker polls repeatedly. Three tests lose the address once each.
[[ $(grep -cFx 'Manual Ethernet address unavailable' build-host/infra.log) == 3 ]]
grep -Fx 'srp state=running owned=1 port=53535 mode=unicast hosts=2 services=2' build-host/infra.log
grep -Fx 'dnssd_success=15 dnssd_srp=12 dnssd_name_error=2 dnssd_failure=1' build-host/infra.log
for line in 'PASS  mDNS worker' 'PASS  explicit discovery follow waits' 'PASS  manual discovery binds the live interface' \
    'PASS  required mDNS withdraws' 'PASS  automatic discovery shares the running manager' \
    'PASS  live OMR replacement revokes discovery' 'PASS  automatic discovery loses both grants' \
    'PASS  BBR worker' 'PASS  manual BTMF' 'PASS  automatic BTMF' 'PASS  BTMF remains off'; do
    grep -F "$line" build-host/infra.log
done
fi
if [[ $mode == all || $mode == --ot-fast ]]; then
tools/test-routing.sh
if [[ $mode == all ]]; then
    tools/test-return-path.sh
fi
python3 tests/srp_trace.py
tools/test-native-discovery.sh
tools/test-srp.sh
bash tools/test-bbr.sh
bash tests/mdns_lwip.sh
bash tests/eth_membership.sh
bash tests/btmf.sh
bash tools/test-btmf-dispatch.sh
bash tests/group.sh
bash tests/group_tx.sh
bash tools/test-mpl.sh
fi
# Exit inside the group so Bash never reads a newly appended tail.
exit
}
