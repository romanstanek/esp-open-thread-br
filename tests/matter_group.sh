#!/usr/bin/env bash
# Host-only multicast forwarding bridge for the virtual Matter controller.
set -euo pipefail
cd "$(dirname "$0")/.."
lwip="${IDF_PATH:?Source ESP-IDF first}/components/lwip/lwip"
core="$lwip/src/core"
mkdir -p build-host
flags=(-std=gnu11 -DLAB_BBR=1 -DLAB_MLD=1 -DLAB_BTMF=1 -DLWIP_ETHERNET=1
       -I tests/lwip -I main -I "$IDF_PATH/components/openthread/openthread/include"
       -I "$lwip/src/include" -I "$lwip/contrib/ports/unix/port/include")
sources=(tests/matter_group.c main/{forward,nd,policy,group,listeners,listener_snapshot,listener_exchange,thread_listeners,mld}.c)
cc "${flags[@]}" -Wall -Wextra -Werror -fsyntax-only "${sources[@]}"
cc "${flags[@]}" "${sources[@]}" "$lwip/src/netif/ethernet.c" \
    "$core"/{init,def,ip,inet_chksum,mem,memp,netif,pbuf,stats,udp}.c \
    "$core"/ipv6/{ethip6,ip6,ip6_addr,nd6,icmp6,mld6}.c -o build-host/matter-group

# Exercise admission independently of the encrypted SDK traffic.
python3 - <<'PY'
import subprocess

group = "ff35:40:fd00::100:1234"
frame = f"fd5a:33b4:1701:1::2 5550 {group} 5540 1234"
checks = [("0 " + frame, "PASS " + frame), ("1 " + frame, "DROP"),
          ("OFF", "OFF"), ("3000 " + frame, "DROP"),
          ("ON", "ON"), ("6000 " + frame, "PASS " + frame),
          ("RENUMBER", "RENUMBER"), ("9000 " + frame, "DROP"), ("ON", "ON"),
          ("12000 " + frame, "PASS " + frame)]
for wrong in (frame.replace("::2 ", "::3 "), frame.replace("5550", "5551"),
              frame.replace("5540", "5541"), frame.replace("ff35:", "ff02:"),
              frame.replace("100:1234", "100:1235"), frame + "1", frame + "00" * 1231):
    checks.append(("15000 " + wrong, "DROP"))
result = subprocess.run(["build-host/matter-group", group], text=True, check=True,
                        input="".join(line + "\n" for line, _ in checks), stdout=subprocess.PIPE)
if result.stdout.splitlines() != [expected for _, expected in checks]:
    raise SystemExit("Unexpected multicast bridge result")
PY
