#!/usr/bin/env bash
# Use the actual OpenThread native proxy, with an in-memory Ethernet boundary.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build="${LAB_NATIVE_MDNS_BUILD:-build-ot-native-mdns}"
flags="-DOPENTHREAD_CONFIG_MULTICAST_DNS_PUBLIC_API_ENABLE=1 -DOPENTHREAD_CONFIG_MULTICAST_DNS_AUTO_ENABLE_ON_INFRA_IF=0"
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=simulation \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/native_mdns.cmake" \
    -DOT_BORDER_ROUTER=ON -DOT_BORDER_ROUTING=ON -DOT_COMPILE_WARNING_AS_ERROR=OFF \
    -DOT_SERVICE=ON -DOT_SRP_SERVER=ON -DOT_SRP_CLIENT=ON -DOT_ECDSA=ON -DOT_SRP_ADV_PROXY=ON \
    -DOT_DNS_CLIENT=ON -DOT_DNSSD_SERVER=ON -DOT_DNSSD_DISCOVERY_PROXY=ON \
    -DOT_MDNS=ON -DOT_PLATFORM_DNSSD=OFF -DCMAKE_C_FLAGS="$flags" -DCMAKE_CXX_FLAGS="$flags"
cmake --build "$build" --target openbr-native-mdns openbr-native-ownership openbr-native-reverse openbr-native-reverse-split
for mode in early wrap pause auto mdns-auto mdns-manual pending; do
    "$build/openbr-native-ownership" "--$mode" >"$build/ownership-$mode.log"
    grep -Fx "PASS  native SRP ownership $mode" "$build/ownership-$mode.log"
done
"$build/openbr-native-mdns" >"$build/wire.log"
grep -Fx 'PASS  native mDNS with the routing manager running' "$build/wire.log"
python3 tests/native_mdns.py "$build/wire.log"
"$build/openbr-native-mdns" --missed-probe >"$build/missed-probe.log"
grep -Fx 'PASS  native mDNS stops after a rejected probe and probes again on explicit restart' "$build/missed-probe.log"
"$build/openbr-native-mdns" --follow >"$build/follow.log"
python3 tests/native_mdns.py --follow "$build/follow.log"
"$build/openbr-native-mdns" --follow-pending >"$build/follow-pending.log"
python3 tests/native_mdns.py --follow-pending "$build/follow-pending.log"
"$build/openbr-native-mdns" --follow-renumber >"$build/follow-renumber.log"
python3 tests/native_mdns.py --follow-renumber "$build/follow-renumber.log"
marker='PASS  native Thread browse resolves Ethernet rename, withdrawal, silent expiry and restart'
"$build/openbr-native-reverse" >"$build/reverse.log"
grep -Fx "$marker" "$build/reverse.log"
grep -Fx 'PASS  four stock pending browses returned stale TXT at unchanged port 631 after delayed AAAA' "$build/reverse.log"
grep -Fx 'PASS  stock pending LAN browse reproduces mixed and withdrawn answers' "$build/reverse.log"
grep -Fx 'PASS  stock cold direct Matter resolution reproduces mixed and withdrawn answers' "$build/reverse.log"
"$build/openbr-native-reverse-split" >"$build/reverse-split.log"
grep -Fxq "$marker" "$build/reverse-split.log"
python3 tests/native_lifecycle.py "$build/reverse.log"
python3 tests/native_lifecycle.py "$build/reverse-split.log"
grep -Fx 'PASS  paired Matter fallback rechecked changed TXT and target, shutdown and ambiguous lookups' "$build/reverse-split.log"
grep -Fx 'PASS  four pending browses returned updated TXT at unchanged port 631 after delayed AAAA' "$build/reverse-split.log"
grep -Fx 'PASS  pending LAN browse rechecks updates, goodbye, expiry and shutdown' "$build/reverse-split.log"
grep -Fx 'PASS  cold direct Matter resolution rechecks updates and withdrawal before returning an address' "$build/reverse-split.log"
controller='PASS  cold direct controller lookup verifies port 5550, empty TXT, fabric subtype and withdrawal'
grep -Fx "$controller" "$build/reverse.log"
grep -Fxq "$controller" "$build/reverse-split.log"
fabric='PASS  Thread DNS browse finds only the matching Matter fabric and clears on withdrawal'
grep -Fx "$fabric" "$build/reverse.log"
grep -Fxq "$fabric" "$build/reverse-split.log"
echo "$marker (split responder)"
python3 tests/mdns_wire.py
python3 tests/test_mdns_pcap.py
"$build/openbr-native-mdns" --trial >"$build/trial.log"
python3 tests/discovery_capture.py "$build/trial.log"
echo "PASS  simulated SRP lifecycle replayed through synthetic Ethernet capture"
