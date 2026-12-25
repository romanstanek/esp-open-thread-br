# Four-board failover checklist

Use this for one retained Backbone TMF candidate on Espressif S3 (`s`),
Waveshare S3 (`w`), MP10 (`m`) and P4 (`p`). The commands below read
local evidence or print a plan. Physical steps require an attended bench.

## Before reserving the bench

- [ ] Set `BUILD_ROOT` to the clean candidate checkout. Obtain
  `EXPECTED_REPORT_SHA256` from the independent release record. In that
  checkout with the pinned SDK active, run the [fleet rehearsal](../README.md#four-board-backbone-tmf-preflight).
  Match its printed report digest to the selected release. Simulations
  establish no physical result.

  ```sh
  python3 tools/qualify_fleet.py --check --replay
  python3 tools/handoff_rotation.py plan
  ```

- [ ] From the current development checkout, check the retained images
  **before opening any console**. The check reads local files. It
  requires the withdrawal receipt format in all four ELFs and checks
  their digests against the selected report. Omit both flags to check
  the local baseline. The installed December baseline lacks the receipt.
  The collector also checks the running ELF identities and still requires
  a live receipt after each stop.

  ```sh
  python3 tools/handoff_trial.py --build-root "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256"
  ```

## Before any fault

- [ ] Wait for the endurance owner to release all four consoles and confirm
  no follow-up reservation. Opening USB can reset a host. A free port
  or an exclusive lock does not guarantee a reset-free connection.
  Reuse an established console owner where available. Avoid forcing
  DTR and RTS low during open. The [25 December interruption](../docs/logs/roadmap-2026-12.md#usb-console-interruption-on-25-december)
  affected all four hosts during that setup. If startup output appears
  or uptime or boot identity changes, abort the trial and check the
  entire fleet before attempting recovery. If changing
  firmware, complete the [factory comparison](../README.md#compare-factory-applications-before-a-fleet-change)
  and [attended backup](../README.md#collect-current-factory-backups-during-attended-maintenance)
  first. Keep installation and readback evidence for each board.
- [ ] Lock all four consoles. Follow the [live preflight](../README.md#four-board-backbone-tmf-preflight)
  for exact command order and filenames. Require one leader, four
  distinct router locators on one isolated dataset, channel and partition,
  matching images, live radio replies and clean P4 USB counters. From
  the candidate checkout recheck the saved logs.

  ```sh
  python3 tools/qualify_fleet.py --check --status-dir "$STATUS_DIR"
  ```

- [ ] Map board labels to Ethernet MACs, link-local hops and consoles.
  Use a shared OMR /64, a wired Mac with its own link kept up and no
  static route, and an independent synchronized Ethernet tap after
  checksum offload. Confirm the preferred peer address and actual path.
  Record clock uncertainty, time zone and capture drops. Keep each run
  in a fresh private directory. Separate cold starts from steady traffic.

## Planned withdrawal · 48 handoffs

- [ ] Start with MP10 automatic and P4 custom low on the shared OMR.
  Keep S3 and Waveshare attached with routing idle. Follow the
  [exclusive-owner runner](../FAILOVER-PLAN.md#repeat-each-direction-with-the-other-echo-peer)
  using the current development checkout's `handoff_trial.run_all`,
  `btmf=True`, the independent report digest and `status_dir` pointing
  to the saved radio preflight logs. The runner bundled with `a261523`
  predates this argument. It takes four boot IDs to link the saved
  preflight to the first live poll. During each pass opening, changes
  in identity or routing state and decreases in forwarding counters
  stop the run. These checks cannot detect a reset that happened
  before the saved observations or prevent USB resets.
  Run both peer assignments for immediate and staged withdrawal.
  Arrange [48 handoff captures and four restoration captures](../FAILOVER-PLAN.md#replay-synchronized-captures-for-all-48-handoffs)
  before starting. Include [both peer streams](../FAILOVER-PLAN.md#probe-both-independent-peers-before-staged-withdrawal)
  in each staged trial capture and retain `session-xy.other`.
  Keep each staged tap running for the [post-stop probes](../FAILOVER-PLAN.md#verify-both-peers-after-staged-withdrawal)
  and retain `session-xy.after` and `session-xy.after.json`.
  Verify 96 secondary replies before withdrawal and 72 full-size
  replies afterward in the campaign and tap reports.
  Save both restoration probe trains in each pass's
  `restored.pcap`. Verify MP10/P4 restoration and both peer probes after
  each pass. On a failed guard preserve the surviving path and inspect
  any active spare or uncleared preference before retrying.
  For an [aborted staged handoff](../docs/logs/failover-simulations-2026-12.md#aborted-staged-handoffs)
  before the stop, retain both gateways' favored prefix, route preference
  and local Network Data reads alongside all four learned views. Allow
  30 seconds between the first clean check and the recheck. If the
  on-link prefix is empty, verify router discovery and Ethernet address
  readiness before relying on the gateway again.
- [ ] Replay both the console campaign and independent taps. Check
  [radio continuity](../FAILOVER-PLAN.md#radio-health-across-a-handoff-campaign)
  and report late and missing replies separately by mode.

  ```sh
  python3 tools/handoff_rotation.py campaign "$CAMPAIGN" --build-root "$BUILD_ROOT" --btmf --report-sha256 "$EXPECTED_REPORT_SHA256"
  python3 tools/handoff_taps.py "$CAMPAIGN" "$TAPS" --build-root "$BUILD_ROOT" --btmf --report-sha256 "$EXPECTED_REPORT_SHA256" --zone "$ZONE"
  ```

  Check [steering and both peer paths](../FAILOVER-PLAN.md#verify-steering-and-simultaneous-peer-paths-on-the-tap).
  Look for 24 each in `staged_low_rio_before_overlap` and
  `staged_overlap_on_survivor`. Investigate any `stale_forwarding`
  before accepting the campaign. A successful replay can include
  these warnings.

  Review `staged_guard_on_survivor` separately. A count of 24 means
  sequences 18–21 passed through the survivor in both directions before
  the stop in every staged trial. Replay can succeed with a lower count.
  Inspect each affected tap before claiming a two-way handoff. Recovery
  after an interruption can also succeed with the returning pair
  splitting requests and replies between gateways.

## Ethernet cable loss · both directions per selected pair

- [ ] With only the selected pair forwarding, establish traffic through A.
  Pull only A's Ethernet cable. Keep Thread and both radios running.
  Record carrier edges, `lab status`, Thread Network Data, host routes
  and wired 1 Hz probes. Require traffic through B **before** reconnect.
  Reconnect A without a manager restart. Check fresh advertisements,
  ready routes and stable delivery. Swap A and B and repeat.
- [ ] Use the [route and probe recorder](../FAILOVER-PLAN.md#distinguish-loss-of-power-from-a-reboot)
  and [gateway evidence](../FAILOVER-PLAN.md#gateway-path-evidence).
  A cached route alone cannot prove transit. Keep brief pulls separate
  from the [silent-expiry control](renumbering.md#separate-silent-expiry-control).
  Do not issue `lab stop` during a cable trial.

- [ ] For a shared OMR, [replay the synchronized tap and host log](../FAILOVER-PLAN.md#replay-a-shared-prefix-ethernet-cable-pull).
  [Bracket the probes with both consoles](../FAILOVER-PLAN.md#correlate-cable-loss-with-both-consoles)
  and require the selected report digest during replay. Record independent
  cable times, their error bounds and capture drops.
  For a short traced run, arm only the survivor via `trace_return=True`
  and replay with `--require-return-trace`. Distinguish requests sent
  into a disconnected port from replies seen at the survivor.
  Compare A's manager and route readiness intervals with its first
  returning advertisement in `console.recovery_relative_to_rio`.
  Keep overlapping intervals unresolved and investigate late readiness.
  Check whether A actually carried a full round trip after reconnect.
  Six replies via B alone establish continued service only.

## Leader power loss and automatic return · 24 trials

- [ ] Use one fixed, separate Thread echo peer and only the selected pair
  of gateways. Run all 12 ordered pairs with 8-byte and 1,232-byte payloads
  separately. A must be the selected leader. Confirm its saved profile
  using the [candidate collector](../FAILOVER-PLAN.md#derive-the-promotion-interval-from-the-surviving-console)
  with `lab boot check`. Start probes on its ready signal only.
- [ ] Follow the [guarded cut](../FAILOVER-PLAN.md#replay-a-selected-leader-power-cut-through-election).
  After at least 30 seconds of successful 1 Hz sends via A, remove power from A
  and its radio, excluding USB back-power. Record the actual power edge
  and B's promotion bracket. Keep at least 60 seconds of successful
  post-promotion traffic. Finish the cut capture with A still off.
- [ ] Start the [separate return capture](../FAILOVER-PLAN.md#verify-the-original-leaders-automatic-return)
  with B's route visible and 30 seconds of successful probes via B.
  Restore A without `lab auto`. Verify a fresh boot on A, continuity on B,
  a round trip through A and 60 seconds of successful sends after A's
  advertisement. Compare A's first positive OMR route on the tap with
  its [address validation and forwarding readiness](../FAILOVER-PLAN.md#delayed-advertisements-during-recovery).
  Retain link-layer frames so replay can compare A's first transmission
  with its uptime. Record the first request via A and the first complete
  round trip via A separately. Treat events within clock uncertainty as unordered.
  Preserve the [six files per trial and matrix manifest](../FAILOVER-PLAN.md#replay-four-board-power-loss-and-return).

  ```sh
  python3 tools/power_matrix.py "$POWER_DIRECTORY" --build-root "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256"
  ```

Before releasing the bench, restore the agreed routing and boot policies,
verify both wired targets and record any intervention. Report missing
sequences, longest reply gap, first survivor delivery, denials and IP
errors. A successful replay can include packet loss.
