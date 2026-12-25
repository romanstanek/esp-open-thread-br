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
python3 tests/router_events.py
bash tests/spinel_reset.sh
bash tests/spinel_live.sh
python3 tests/fleet_endurance.py
python3 tests/soak_probes.py
python3 tests/soak_boot.py
python3 tests/echo_outcomes.py
python3 tests/soak_echo.py
python3 tests/soak_queue.py
python3 -B tests/soak_fragments.py
python3 tests/soak_capture.py
python3 tests/timed_fleet.py
python3 tests/soak_clocks.py
python3 tests/clock_limits.py
python3 tests/soak_memory.py
python3 tests/soak_shortfall.py
python3 tests/soak_report.py
python3 tests/soak_paths.py
python3 tests/soak_activity.py
python3 tests/soak_deadlines.py
python3 tests/soak_calls.py
python3 tests/watch_soak.py
python3 tests/matter_ports.py
python3 tests/matter_stats.py
python3 tests/matter_grants.py
python3 tests/matter_gateways.py
python3 tests/matter_child.py
python3 tests/matter_group_return.py
python3 tests/matter_handoff.py
bash tests/matter_transit.sh
python3 tests/matter_prefix.py
python3 tests/sleepy_child.py
python3 tests/cold_udp.py
python3 tests/report_clock.py
python3 tests/child_resolution.py
python3 tests/restore_trial.py
python3 tests/cold_start.py
python3 tests/cold_fleet.py
python3 tests/cold_carrier.py
python3 tests/cold_wire.py
python3 tests/cold_taps.py
python3 tests/cold_learning.py
python3 tests/cold_routes.py
python3 tests/usb_trial.py
python3 tests/uart_trial.py

lwip="$IDF_PATH/components/lwip/lwip"
core="$lwip/src/core"
includes=(-I tests/lwip -I main -I "$lwip/src/include" -I "$lwip/contrib/ports/unix/port/include")
cc -std=gnu11 -Wall -Wextra -Werror "${includes[@]}" -fsyntax-only main/forward.c
for suffix in "" -fast-nud -bbr -usb-recovery -esp-router; do
    stack_flags=()
    if [[ $suffix == -esp-router ]]; then stack_flags=(-DESP_LWIP=1 -DLWIP_FORCE_ROUTER_FORWARDING=1); fi
    flags=(-DLAB_MLD=1)
    sources=(main/listeners.c main/mld.c main/forward.c main/nd.c main/policy.c tests/transit.c)
    if [[ $suffix == -fast-nud ]]; then flags+=(-DLAB_FAST_NUD=1); else flags+=(-DLAB_FAST_NUD=0); fi
    if [[ $suffix == -usb-recovery ]]; then flags=(-DLAB_USB_RECOVERY=1 -DLAB_FAST_NUD=0); fi
    if [[ $suffix == -bbr ]]; then
        flags+=(-DLAB_BBR=1)
        sources+=(main/listener_snapshot.c main/listener_exchange.c main/thread_listeners.c)
    fi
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
python3 tests/watch_failover.py
python3 tests/handoff.py
python3 tests/peer_retries.py
python3 tests/maintenance.py
python3 tests/planned_handoff.py
python3 tests/leader_trial.py
python3 tests/renumber_wire.py
python3 tests/renumber_cut.py
python3 tests/renumber_return.py
python3 tests/return_delivery.py
python3 tests/withdrawal_wire.py
python3 tests/handoff_wire.py
python3 tests/power_cut.py
python3 tests/power_routes.py
python3 tests/cable_routes.py
python3 tests/cable_trial.py
python3 tests/cable_console.py
python3 tests/power_survivor.py
python3 tests/return_routes.py
python3 tests/return_routers.py
python3 tests/power_return.py
python3 tests/power_matrix.py
python3 tests/power_discovery.py
python3 tests/power_discovery_controls.py
python3 tests/handoff_preflight.py
python3 tests/handoff_matrix.py
python3 tests/handoff_peers.py
python3 tests/handoff_rotation.py
python3 tests/handoff_guard.py
python3 tests/handoff_health.py
python3 tests/handoff_topology.py
python3 tests/handoff_mac.py
python3 tests/handoff_trial.py
python3 tests/handoff_taps.py
python3 tests/handoff_deadlines.py
python3 tests/handoff_stale.py
python3 tests/handoff_recovery.py
python3 tests/election_delta.py
python3 tests/route_expiry.py
python3 tests/route_events.py
python3 tests/soak_routes.py
python3 tests/soak_neighbors.py
python3 tests/soak_blocks.py
python3 tests/soak_usb.py
python3 tests/soak_wire.py
python3 tests/soak_tap.py
python3 tests/route_failure.py
python3 tests/route_expiry_packets.py
python3 tests/expiry_replay.py
python3 tests/ota_layout.py
python3 tests/ota_preflight.py build-host/test-trial
python3 tests/verify_board.py
python3 tests/btmf_fleet.py
python3 tests/qualify_fleet.py
python3 tests/factory_transition.py
python3 tests/factory_backup.py
python3 tests/mp10_adapter.py
python3 tests/pair_preflight.py
python3 tests/p4_transport.py
python3 tests/qualify.py
python3 tests/qualification_cleanup.py
python3 tests/qualify_targets.py
python3 tests/qualify_ota.py
bash tests/lab-env.sh

cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -I tests/platform -I "$ot/include" \
    "${includes[@]}" main/policy.c main/storage.c tests/infra.c -o build-host/test-infra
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
# One warning per outage, even if the worker polls repeatedly.
[[ $(grep -cFx 'Manual Ethernet address unavailable' build-host/infra.log) == 1 ]]
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -I tests/platform -I "$ot/include" \
    -DLAB_SRP=1 -DOPENTHREAD_CONFIG_DNSSD_SERVER_ENABLE=1 -DOPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1 -DOPENTHREAD_CONFIG_BORDER_ROUTING_ENABLE=1 \
    "${includes[@]}" main/policy.c main/storage.c main/srp.c tests/srp.c tests/infra.c -o build-host/test-srp
build-host/test-srp > build-host/srp.log
grep -Fx 'srp state=running owned=1 port=53535 mode=unicast hosts=2 services=2' build-host/srp.log
grep -Fx 'dnssd_success=15 dnssd_srp=12 dnssd_name_error=2 dnssd_failure=1' build-host/srp.log
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -I tests/platform -I "$ot/include" \
    -DLAB_SRP=1 -DLAB_SRP_MDNS=1 -DLAB_SRP_INTERPOSE=1 -DOPENTHREAD_CONFIG_DNSSD_SERVER_ENABLE=1 \
    -DOPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1 -DOPENTHREAD_CONFIG_BORDER_ROUTING_ENABLE=1 \
    "${includes[@]}" main/policy.c main/storage.c main/srp.c tests/srp.c tests/infra.c -o build-host/test-mdns-worker
build-host/test-mdns-worker > build-host/mdns-worker.log
grep -F 'PASS  mDNS worker' build-host/mdns-worker.log
grep -F 'PASS  explicit discovery follow waits' build-host/mdns-worker.log
grep -F 'PASS  manual discovery binds the live interface' build-host/mdns-worker.log
grep -F 'PASS  required mDNS withdraws' build-host/mdns-worker.log
grep -F 'PASS  automatic discovery shares the running manager' build-host/mdns-worker.log
grep -F 'PASS  live OMR replacement revokes discovery' build-host/mdns-worker.log
grep -F 'PASS  automatic discovery loses both grants' build-host/mdns-worker.log
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -I tests/platform -I "$ot/include" \
    -DLAB_MLD=1 -DLAB_BBR=1 "${includes[@]}" main/policy.c main/storage.c tests/infra.c \
    main/bbr_observer.c main/listener_snapshot.c main/thread_listeners.c main/listeners.c -o build-host/test-bbr-worker
build-host/test-bbr-worker > build-host/bbr-worker.log
grep -F 'PASS  BBR worker' build-host/bbr-worker.log
cc -std=gnu11 "${sanitize[@]}" -Wall -Wextra -Werror -Wno-unused-parameter -I tests/platform -I "$ot/include" \
    -DLAB_SRP=1 -DLAB_SRP_MDNS=1 -DOPENTHREAD_CONFIG_DNSSD_SERVER_ENABLE=1 \
    -DOPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1 -DOPENTHREAD_CONFIG_BORDER_ROUTING_ENABLE=1 \
    -DLAB_MLD=1 -DLAB_BBR=1 -DLAB_BTMF=1 "${includes[@]}" \
    main/policy.c main/storage.c main/srp.c tests/srp.c tests/infra.c \
    main/bbr_observer.c main/listener_snapshot.c main/thread_listeners.c main/listeners.c -o build-host/test-btmf-worker
build-host/test-btmf-worker > build-host/btmf-worker.log
grep -F 'PASS  manual BTMF' build-host/btmf-worker.log
grep -F 'PASS  automatic BTMF' build-host/btmf-worker.log
grep -F 'PASS  BTMF remains off' build-host/btmf-worker.log
fi
if [[ $mode == all || $mode == --ot-fast ]]; then
tools/test-routing.sh
python3 -B tests/nexus_fragments_test.py
python3 tests/withdraw_payload_test.py
python3 tests/withdraw_tx_events_test.py
python3 tests/withdraw_wait_test.py
python3 tests/withdraw_four_test.py
if [[ $mode == all ]]; then
    tools/test-return-path.sh
fi
python3 tests/srp_trace.py
python3 tests/split_thread.py
python3 tests/split_publishers.py
python3 tests/reverse_thread.py
python3 tests/reverse_proxy.py
python3 tests/reverse_silent.py
python3 tests/matter_dns.py
python3 tests/split_wire.py
python3 tests/split_trial.py
python3 tests/split_registration.py
python3 tests/split_session.py
python3 tests/split_tap.py
python3 tests/split_removal.py
python3 tests/split_browser_worker.py
python3 tests/split_browser.py
python3 tests/split_run.py
python3 tests/split_wait.py
python3 tests/discovered_udp.py
python3 tests/discovered_wire.py
python3 tests/discovery_trial.py
python3 tests/studio_service.py
python3 tests/studio_samples.py
python3 tests/discovery_gap.py
python3 tests/discovery_echo.py
python3 tests/follow_trial.py
tools/test-native-discovery.sh
tools/test-srp.sh
bash tools/test-bbr.sh
bash tests/mdns_lwip.sh
bash tests/eth_membership.sh
bash tests/btmf.sh
bash tools/test-btmf-dispatch.sh
python3 tests/group_wire.py
python3 tests/group_receipts.py
python3 tests/group_trial.py
bash tests/group.sh
bash tests/group_tx.sh
bash tools/test-mpl.sh
fi
# Exit inside the group so Bash never reads a newly appended tail.
exit
}
