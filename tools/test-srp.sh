#!/usr/bin/env bash
# Native simulation only. The proxy test supplies its own fake DNS-SD platform.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=build-ot-srp
selection=-DOPENTHREAD_CONFIG_PLATFORM_DNSSD_ALLOW_RUN_TIME_SELECTION=1
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=simulation \
    -DOT_BORDER_ROUTER=ON -DOT_BORDER_ROUTING=ON -DOT_COMPILE_WARNING_AS_ERROR=OFF \
    -DOT_SERVICE=ON -DOT_SRP_SERVER=ON -DOT_SRP_CLIENT=ON -DOT_ECDSA=ON -DOT_SRP_ADV_PROXY=ON \
    -DOT_DNS_CLIENT=ON -DOT_DNSSD_SERVER=ON -DOT_DNSSD_DISCOVERY_PROXY=ON \
    -DOT_MDNS=ON -DOT_PLATFORM_DNSSD=ON \
    -DCMAKE_C_FLAGS="$selection" -DCMAKE_CXX_FLAGS="$selection"
cmake --build "$build" --target ot-test-srp_server ot-test-srp_adv_proxy ot-test-dnssd_discovery_proxy ot-test-mdns ot-test-dns_client
for suite in srp_server srp_adv_proxy dnssd_discovery_proxy mdns dns_client; do
    "$build/tests/unit/ot-test-$suite" > "$build/$suite.log"
    # Compiled-out tests also return zero.
    grep -Fxq 'All tests passed' "$build/$suite.log"
done
grep -Fq 'End of TestSrpServerRetainedServiceKeyLease' "$build/srp_server.log"
grep -Fq 'End of TestSrpAdvProxyDelayedCallback' "$build/srp_adv_proxy.log"
grep -Fq 'End of TestSrpAdvProxyPendingNameConflicts' "$build/srp_adv_proxy.log"
grep -Eq 'End of TestDnsClient$' "$build/dns_client.log"
grep -Eq 'End of TestDnssdSoaNsResponse$' "$build/dns_client.log"
for scenario in Basic Timeout SharedResolver FilterInvalidAddresses StateChanges; do
    grep -Eq "End of TestProxy${scenario}$" "$build/dnssd_discovery_proxy.log"
done
grep -Fq 'End of TestRecordQuerierNullNextLabels' "$build/mdns.log"
echo "PASS  Simulated DNS-SD discovery proxy and mDNS"
echo "PASS  OpenThread SRP server and simulated advertising proxy"
