# Discovery after a five-second power cut

The OpenThread Nexus test starts with the [aged discovery setup](srp.md#cache-expiry-and-client-timeout-switching).
The Thread publisher registers on A, with B available as a second SRP server.
After 315 seconds of idle browsing the test powers off A. Five seconds later,
while the publisher still sees A's old server in Network Data, it restores
power and starts a second LAN browser with an empty cache.

The test rejoins A to the same Thread partition and configures the same OMR.
It explicitly starts SRP and mDNS on A when the routing manager is running
with both favored prefixes (`aged-return`), or 180 seconds later
(`aged-return-late`). The late case separates the effect of rejoining Thread
from the effect of advertising a new SRP port. Both use the stock SRP client.
These are simulated restarts with explicit discovery opt-in. Automatic
firmware recovery and physical LAN delivery need separate bench evidence.

## Repeat the comparison

In the pinned SDK shell, use the standard Nexus build directories configured
by `tools/test-return-path.sh --radio-only` and `tools/test-return-path.sh`
respectively. Both suites include this comparison. To repeat just these
cases with those directories already configured, run

```sh
for build in build-ot-radio build-ot-return; do
    cmake --build "$build" --target openbr-srp-handoff || exit 1
    python3 tests/srp_handoff.py "$build" --return || exit 1
done
```

Each run includes a control with A left off (`aged`) and uses seeds 1–100
for each mode. The runner pairs the same seed across all three runs before
computing differences in old endpoint removal and registration times. Append `--seeds 1` to the Python
command for a smoke test. Per-seed output goes to
`$build/srp-aged/<seed>.log`, `$build/srp-aged-return/<seed>.log` and `$build/srp-aged-return-late/<seed>.log`.
Repeating a seed replaces its log.

## Read the measurements

Each `return_ms` row uses simulated milliseconds since the cut, sampled every
100 ms. `router`, `ready`, `opt_in` and `advertised` track A's rejoin, usable
routes, explicit restart and visibility of its **new** SRP port. `removed`
tracks disappearance of its **old** port. `committed` records confirmed
registration on the server named by `owner`. Either A or B can win.
`fresh` records the new browser's
first complete listing. `gap` counts cumulative incomplete time on the original
browser, with `warm` the last recovery time or zero if no gap was observed.
An observed gap is reported even when the run succeeds. Sampling cannot
exclude a shorter interruption between observations.

The [Nexus assertions](../tests/srp_handoff.cpp) check for one live
registration at a time. Each browser must resolve the expected instance,
host, port and TXT with exactly one live AAAA matching the publisher's
unchanged OMR address. The Python runner requires a successful process,
the final success marker and a consistent timing row for every seed.

The test then changes both TXT and service port. `updated` is the time
**from that edit** until the owner and both browsers reflect the change.
This checks that the warm browser can follow a live update even when its
old cache never expired. The test also checks Thread-local UDP delivery
and removes the registration, requiring both browsers to clear it.
After removal it restarts the original browser with an empty cache and
checks again five seconds later. Once both browsers agree on the update,
callbacks that bring back the old TXT or service port fail the trial.

## Nexus timings

Across seeds 1–100 in each configuration, B held the registration in all
400 runs. No incomplete sample appeared on the warm browser. The table
gives simulated seconds since the cut as minimum / median / maximum.

| Transport | Discovery restart on A | A's new port advertised | Fresh listing |
| --- | --- | --- | --- |
| Radio only | At readiness | 14.8 / 16.45 / 18.9 | 6.1 / 11.9 / 16.4 |
| Radio only | 180 s later | 194.6 / 196.7 / 199.0 | 6.1 / 11.9 / 16.4 |
| TREL enabled | At readiness | 14.3 / 16.7 / 18.8 | 6.6 / 11.5 / 18.6 |
| TREL enabled | 180 s later | 194.8 / 196.9 / 198.8 | 6.6 / 11.5 / 18.6 |

With delayed restart, the fresh browser resolved the service before A
advertised its new port in every run. This also shows why a warm listing
alone cannot establish that discovery was available to a new browser
throughout the outage.

## Matched outage control

Across 600 trials, the runner compared 100 triples per transport. With A
left off, the publisher had to wait for the old endpoint to disappear.
The table reports how much earlier each event happened when A returned
after five seconds and opted in at readiness. Each cell is the minimum /
median / maximum of the 100 paired differences in simulated seconds.

| Transport | Old endpoint removed earlier | Registration committed earlier |
| --- | --- | --- |
| Radio only | 171.7 / 178.1 / 204.2 | 166.2 / 181.3 / 206.2 |
| TREL enabled | 171.3 / 177.9 / 203.7 | 165.1 / 180.6 / 208.2 |

Delaying discovery startup on A by 180 seconds left the old endpoint
removal time unchanged in all 200 pairs. Registration time was unchanged
in 98 radio-only pairs and 94 TREL pairs. Fresh resolution had the same
counts. The observed shifts for each metric ranged from −100 to +100 ms
on radio alone and −100 to +200 ms with TREL. This points to A's rejoin
and removal of the stale endpoint as the major timing change in this
topology. B remained available in every trial.
