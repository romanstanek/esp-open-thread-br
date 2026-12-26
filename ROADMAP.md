# Roadmap

Goal: a Thread border router for Ethernet-connected ESP32 hosts, built
from upstream OpenThread, ESP-IDF and lwIP without the vendor border
router library, with forwarding and route publication independent of
host chip and radio model.

| Milestone | Done when | Status |
| --- | --- | --- |
| 1. Ethernet-to-Thread ping | A separate Thread peer replies through the router | Passed on the S3/H2 reference bench |
| 2. Automatic IPv6 routing | A wired host reaches a peer without a static route | Shown on hardware, including two-router handoff. Repeat power loss, route expiry and renumbering on the candidate boards |
| 3. Service discovery | Services appear, update and expire on both networks | Built into every image, tested both ways in simulation. No real service published across the two links yet |
| 4. Multicast and Matter | A controller commissions and controls real Thread devices | Host tests and virtual Matter commissioning pass. Forwarding on hardware and a real device are open |
| 5. Recovery and endurance | The same devices recover after faults and pass a sustained test | Startup, NVS recovery and OTA trial decisions are host tested. Physical rollback and a sustained run are open |
| 6. Hardware portability | Each new board repeats the acceptance tests | S3, Waveshare, P4 and MP10 flashed and boot verified. C3 builds only |

## Next

1. Bench check the single full image on each board. Until this change the
   SRP, mDNS, listener and Backbone Router code was only built in separate
   experiment images, and never together with the dual-slot layout.
2. Publish, update and expire a real service across Ethernet and Thread.
3. Verify multicast forwarding on hardware, then commission a real Matter
   device.
4. Physical rollback of an unconfirmed OTA image, and a sustained run.
5. Repeat the acceptance procedure on each board.

## Out of scope for now

NAT64, an update transport, general application forwarding without an
explicit grant, and production hardening.
