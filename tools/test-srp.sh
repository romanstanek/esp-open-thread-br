#!/usr/bin/env bash
# Native simulation only. The proxy test supplies its own fake DNS-SD platform.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=${LAB_SRP_BUILD:-build-ot-srp}
mkdir -p "$build"
# Lab mDNS socket binding and SRP adapter against fake OpenThread layers.
test_binding() {
    local name=$1
    shift
    cc -std=gnu11 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
        -Wall -Wextra -Werror -Wno-unused-parameter -I "$ot/include" -I main "$@" \
        -DLAB_SRP=1 -DLAB_SRP_MDNS=1 -DOPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1 -DOPENTHREAD_CONFIG_DNSSD_SERVER_ENABLE=1 \
        -DOPENTHREAD_CONFIG_BORDER_ROUTING_ENABLE=1 -DOPENTHREAD_CONFIG_MULTICAST_DNS_ENABLE=1 \
        -DOPENTHREAD_CONFIG_MULTICAST_DNS_PUBLIC_API_ENABLE=1 -DOPENTHREAD_CONFIG_MULTICAST_DNS_AUTO_ENABLE_ON_INFRA_IF=0 \
        main/srp.c main/srp_mdns.c tests/srp.c tests/srp_mdns.c -o "$build/test-$name"
    "$build/test-$name" > "$build/$name.log"
}
test_binding srp-mdns
test_binding srp-interpose -DLAB_SRP_INTERPOSE=1
grep -Fx 'PASS  Same-interface mDNS takeover closes the lab socket and preserves the external core' "$build/srp-interpose.log"
grep -Fx 'PASS  External SRP takeover closes lab mDNS and preserves the replacement server' "$build/srp-interpose.log"
grep -Fxq 'mdns enabled=1 owned=1 bound=1 listening=1 tx_multicast=1 tx_unicast=1 tx_dropped=11 rx=2 rx_dropped=13 open_failed=5' "$build/srp-mdns.log"
grep -Fxq 'mdns enabled=0 owned=0 bound=0 listening=0 tx_multicast=1 tx_unicast=1 tx_dropped=11 rx=2 rx_dropped=14 open_failed=6' "$build/srp-mdns.log"
grep -Fxq 'PASS  Lab mDNS socket binding stays closed until bound and started' "$build/srp-mdns.log"
# The binding must refuse to compile with upstream auto-enable on.
if cc -std=gnu11 -fsyntax-only -I "$ot/include" -I main -DOPENTHREAD_CONFIG_MULTICAST_DNS_ENABLE=1 \
    -DOPENTHREAD_CONFIG_MULTICAST_DNS_PUBLIC_API_ENABLE=1 main/srp_mdns.c 2>/dev/null; then
    echo "srp_mdns.c accepted mDNS auto-enable" >&2
    exit 1
fi
echo "PASS  Lab mDNS binding host checks"
tools/configure-srp.sh
cmake --build "$build" --target openbr-lifecycle openbr-startup openbr-startup-boundary openbr-reverse-discovery ot-test-srp_server ot-test-srp_adv_proxy ot-test-dnssd_discovery_proxy ot-test-mdns ot-test-dns_client
if ! "$build/openbr-lifecycle" > "$build/lifecycle.log" 2>&1; then
    tail -n 25 "$build/lifecycle.log" >&2
    exit 1
fi
grep -Fx 'PASS  simulated SRP rename, reconnect, renewal and silent lease expiry' "$build/lifecycle.log"
if ! "$build/openbr-lifecycle" --expire-keys > "$build/key-expiry.log" 2>&1; then
    tail -n 25 "$build/key-expiry.log" >&2
    exit 1
fi
grep -Fx 'PASS  simulated retained keys expire while the SRP server stays running' "$build/key-expiry.log"
if ! "$build/openbr-reverse-discovery" > "$build/reverse-discovery.log" 2>&1; then
    tail -n 25 "$build/reverse-discovery.log" >&2
    exit 1
fi
grep -Fx 'PASS  simulated reverse discovery drops stale results across removal and interface changes' "$build/reverse-discovery.log"
for log in lifecycle key-expiry; do
    grep -Fx 'PASS  late service conflict across two reconnects leaves the renewed registration intact' "$build/$log.log"
done
grep -Fx 'PASS  late AAAA after same-interface reconnect cannot answer for a replacement host' "$build/reverse-discovery.log"
# Follow each initial SRP send through both conflicting names and
# removal. Preserve the upstream suite and its one-second assertions.
mkdir -p "$build/startup-runs"
for mode in baseline early retry settled; do
    for run in {1..12}; do
        log="$build/startup-runs/$mode-$run.log"
        if ! "$build/openbr-startup" "--$mode" >"$log" 2>&1 ||
           ! awk -v mode="$mode" '
             /Use random tx jitter/ {
                 draw[++n] = $8
                 if (mode == "settled" && n <= 2 &&
                     ($10 != "[10," || $11 != "500]" || $8 < 10 || $8 > 500)) exit 1
             }
             /^retry observed by / { retries++; retry = $4 }
             /^PASS  startup pending at / { found++; elapsed = $5 }
             END {
                 if (found != 1 || draw[1] < 10 || draw[1] > 10000 || elapsed != draw[1]) exit 1
                 if (mode == "retry" || mode == "settled") {
                     # The proxy counter is sampled every 10 ms after the first deadline.
                     delay = retry - elapsed - 1800 - draw[2]
                     if (retries != 1 || draw[2] < 10 || delay < 0 || delay >= 10) exit 1
                 } else if (retries) exit 1
             }
           ' "$log"; then
            echo "Failed SRP startup timing or lifecycle check in $log" >&2
            grep -E 'FAILED|Use random tx jitter|PASS  startup' "$log" >&2 || true
            exit 1
        fi
    done
    awk -v mode="$mode" '
        /^retry observed by / && $4 > 3200 { second++ }
        /^PASS  startup pending at / {
            if ($5 > (mode == "retry" || mode == "settled" ? 1200 : 1000)) late++
            if ($5 > longest) longest = $5
        }
        END {
            printf "PASS  SRP %s startup, %d/12 past first deadline, longest %d ms, conflicts and removal checked\n",
                   mode, late, longest
            if (mode == "retry" || mode == "settled")
                printf "PASS  12 retries reused pending requests, %d beyond 3200 ms\n", second
        }
    ' "$build/startup-runs/$mode-"{1..12}.log
done
for schedule in 999 1000 1001 1091 1197 1317 1199 1200 1201 3199 3200 3201 3266; do
    log="$build/startup-runs/controlled-$schedule.log"
    if ! "$build/openbr-startup-boundary" "$schedule" >"$log" 2>&1 ||
       ! grep -q "^controlled send=$schedule ms " "$log" ||
       ! grep -q '^PASS  startup pending at ' "$log"; then
        tail -n 25 "$log" >&2
        exit 1
    fi
done
echo "PASS  controlled SRP startup and retry across 1000, 1200 and 3200 ms deadlines"
# A successful standalone replay must preserve the original failure status.
fixture="$build/startup-runs/pending-overrun.txt"
cat > "$fixture" <<'EOF'
00:00:00.000 TestSrpAdvProxyPendingNameConflicts
00:00:20.000 AdvanceTime for 2.000
00:00:22.000 [I] SrpClient-----: Use random tx jitter 1030 from [10, 1392]
00:00:22.000 AdvanceTime for 1.000
FAILED TestSrpAdvProxyPendingNameConflicts:2989 - VerifyOrQuit(advProxy->GetCounters().mAdvTotal == 1)
EOF
status=0
python3 tools/srp-trace.py --openthread "$ot" --replay-initial "$build/openbr-startup-boundary" \
    "$fixture" > "$fixture.report" || status=$?
test "$status" -eq 1
grep -Fxq 'finding test=TestSrpAdvProxyPendingNameConflicts kind=initial_jitter_exceeds_wait overrun_ms=30 check_ms=23000' "$fixture.report"
grep -Fxq 'Controlled replay only: first send at 1030 ms, both conflicts rejected, registration and removal confirmed. Original assertion failed.' "$fixture.report"
echo "PASS  replay of a 30 ms SRP overrun preserves the original failure"
for suite in srp_server srp_adv_proxy dnssd_discovery_proxy mdns dns_client; do
    # Keep the failing trace across reruns, including assertions on stderr.
    # Compiled-out tests also return zero, so check the completion marker.
    log="$build/$suite.log"
    if ! "$build/tests/unit/ot-test-$suite" > "$log" 2>&1 ||
       ! grep -Fxq 'All tests passed' "$log"; then
        trace=$(mktemp "$build/$suite.failed.XXXXXX")
        cp "$log" "$trace"
        echo "FAILED  $suite simulation. Trace saved in $trace" >&2
        # Buffered stdout can put the assertion well before the last event.
        grep -F 'FAILED ' "$trace" >&2 || true
        tail -n 15 "$trace" >&2
        if [[ $suite == srp_adv_proxy ]]; then
            # Diagnostics must never mask the original failure.
            python3 tools/srp-trace.py --openthread "$ot" \
                --replay-initial "$build/openbr-startup-boundary" "$trace" >&2 || true
        fi
        exit 1
    fi
done
grep -Fq 'End of TestSrpServerRetainedServiceKeyLease' "$build/srp_server.log"
grep -Fq 'End of TestSrpAdvProxyDelayedCallback' "$build/srp_adv_proxy.log"
grep -Fq 'End of TestSrpAdvProxyReplacedEntries' "$build/srp_adv_proxy.log"
grep -Fq 'End of TestSrpAdvProxyPendingNameConflicts' "$build/srp_adv_proxy.log"
grep -Eq 'End of TestDnsClient$' "$build/dns_client.log"
grep -Eq 'End of TestDnssdSoaNsResponse$' "$build/dns_client.log"
for scenario in Basic Timeout SharedResolver FilterInvalidAddresses StateChanges; do
    grep -Eq "End of TestProxy${scenario}$" "$build/dnssd_discovery_proxy.log"
done
grep -Fq 'End of TestRecordQuerierNullNextLabels' "$build/mdns.log"
echo "PASS  Simulated DNS-SD discovery proxy and mDNS"
echo "PASS  OpenThread SRP server and simulated advertising proxy"
