# Confirm a sleepy Thread child on the physical bench

Use this offline check alongside the [wired Matter trial](matter-controller.md).
The controller's `sleepy` label alone says nothing about the Thread radio.
Obtain permission to inspect the test parents, use the isolated bench and
leave active endurance runs undisturbed. Do not change child mode, poll
period, routes, commissioning or credentials to make this check pass.

## Capture both observations

Start with a trusted, retained [four-board Backbone TMF candidate](../README.md#four-board-backbone-tmf-preflight).
In that checkout, run `python3 tools/qualify_fleet.py --check` in the pinned
SDK environment. Establish the expected partition and channel from independent
router status, and the active Thread OMR /64 from the gateway's
`routes ready ethernet=… thread=…` line. Use the exact sleepy light address
bound in the controller configuration and traffic capture. A mesh-local
address on another prefix cannot substitute for the OMR address.

Immediately before the operation and again afterwards, collect this sequence
on the device's actual Thread parent. If necessary, locate the parent by
checking `ot childip` on the authorized routers first. A light can change
parent or child ID. If the parent is outside the qualified fleet, this
procedure cannot establish its identity.

```text
lab status
ot child table
ot childip
ot child table
lab status
```

Preserve the original sessions privately, with independent timing for the
operation. Make two separate excerpt files. For each `lab status`, retain
the command echo and only these three consecutive output lines, in order.

```text
app_elf_sha256=…
host=…
thread_router rloc16=… partition=…
```

For every `ot` command, keep the echo and **all** response lines through
`Done`, including other children, the table header and separator. The
pinned CLI includes the `Suprvsn` column. Command echoes may start with
`open-br> `. Omit a final bare prompt, unrelated output and timestamp
prefixes. Never edit field values or splice across sessions. If an event
interrupts the sequence, retain the attempt and recapture a complete one.

## Replay

Run from the retained checkout or add `--build-root` pointing to it.
Use actual private inputs in place of the examples. The arguments may be
visible in process listings and shell history. Protect logs, report and
configuration files and avoid sharing MAC addresses, partitions or IPs.

```sh
python3 tools/sleepy_child.py fd22::4 fd22::/64 --always-on fd22::3 --partition 12345 \
  --before s3 private/child-before.log --after p4 private/child-after.log
```

Choose each parent from `s3`, `waveshare`, `mp10` or `p4`. The channel
defaults to 20. Use `--channel` for a different known channel. Both
observations require the supplied partition unless an independently
confirmed election changed it. In that case also provide
`--after-partition` with the newly confirmed value.

Exit 0 reports whether the parent board or locator changed and the child's
age and timeout in seconds from each closing table. Exit 2 indicates
invalid arguments or evidence. The checker matches each selected board's
ELF, configuration header and BTMF cache against the retained qualification
report. It checks the live status digest, transport, attached router or
leader role, channel and partition on both sides of the excerpt. The
parent's identity must remain stable within an excerpt.

The target address must occur once in `ot childip`. Both surrounding
tables must map its locator to the same extended MAC with a valid child
ID under that parent, receiver off when idle (`R=0`), minimal device
(`D=0`) and age below timeout. The extended MAC must also match across
observations. The pinned OpenThread CLI skips restoring children.

For two-light trials, supply the other light's distinct OMR address using
`--always-on`. If present, it must resolve to a different child with
receiver on when idle (`R=1`), a valid lease and the same extended MAC
across both tables. If visible in both excerpts, its MAC must also match
across excerpts. Each phase reports `always_on_seen`. False means unknown.
The light could be a router or attached to another parent.

These are two parent observations. An unexpired registration can briefly
outlive a child's departure. The excerpts cannot establish capture time,
exclude copied logs, measure sleep duration, prove continuous attachment,
authenticate a Matter identity or show delivery of an individual packet.
Keep the original timed controller and packet evidence. Thread receiver
mode does not establish Matter long idle time mode.

## Collect timed observations for a Matter command capture

For [commissioning and retained controls](matter-controller.md#match-commands-to-the-wired-path),
use the read-only parent collector instead of making manual excerpts.
Prepare the [pinned gateway grant windows](matter-controller.md#record-both-gateway-grants-during-commissioning)
with `GatewayPair`. Legacy `lab stats` logs lack the required gateway
identity. Use the same Mac for the console owner and controller and
synchronize the Ethernet tap to its clock.

Add `tools` to the console owner's Python module path. Supply
`parent_exchange(board, command)` using the existing exclusive console
session for the **board name** (`s3`, `waveshare`, `mp10` or `p4`).
The grant helper uses separate labels `a` and `b`. Serialize access if
the parent is also a gateway. Return the complete reply without echo
or prompt, including all status lines and the final `Done` for each
`ot` command. Bound the callback yourself.

```python
from pathlib import Path
from matter_child import collect

# Immediately before the first command, using the actual parent.
collect(Path("private/initial-before.jsonl"), "s3", parent_exchange)

# After the last command, check which board is now the parent.
collect(Path("private/initial-after.jsonl"), "s3", parent_exchange)
```

Run these calls separately around the entire six-command capture, even
when it spans multiple grant windows. For the four retained commands,
repeat with new `recovery-before.jsonl` and `recovery-after.jsonl` files.
The collector issues only the five reads above. It creates each file
exclusively with mode 0600. Keep full and partial files private. They
include other children's addresses, MACs, firmware and boot identifiers.
Never splice files or repeat commissioning to repair missing evidence.

- Allow at most three seconds per exchange and between consecutive
  exchanges within an observation. Wall and monotonic clock offsets must
  agree within 100 ms of the initial offset.
- Finish the first observation within 30 seconds **before** the first
  command's start millisecond. Begin the second within 30 seconds **after**
  the last command's completion millisecond has elapsed. Leave a margin
  at both boundaries. Across this interval, wall and monotonic elapsed
  times must agree within 250 ms. Each parent reading must also align
  with the grant clock offset within 250 ms. Finish the commissioning
  observations before starting the recovery observations.
- Leave time on the child's lease through the final status and, for the
  opening observation, the first command's start millisecond. The checker
  reserves one second for the child table's whole-second age.
- An attached parent can have Ethernet forwarding disabled. If it reports
  active routes, they must agree with the two gateway prefixes.
- A parent hears a sleepy child when it relays that child's exchange or at
  a later attach. In the closing table after the commands, the sleepy
  light's age must not exceed the time since its last command started,
  with 250 ms allowed for clock alignment. The recovery baseline is bound
  the same way to the last sleepy command of the commissioning capture. An
  older row can indicate a leftover registration. This check assumes
  data polls or enhanced keep-alive support on the sleepy child. Find
  the current parent with `ot childip` and collect a new observation there. The first baseline has no earlier exchange, so
  only its lease is checked. The always-on light's age is not bounded
  because its data frames do not refresh the parent's last-heard time.
- If the parent is one of the two gateways, no parent read may overlap or
  share a timestamp with a grant exchange on that board in the supplied
  grant logs. A separate router's console is not restricted. Both sets of
  grant logs are checked against both sets of parent reads.

## Replay parent observations with command and grant logs

For the initial capture alone, append `--child-observations` followed by
`private/initial-before.jsonl` and `private/initial-after.jsonl` to the
pinned six-command replay with `--grants`. For both captures together,
use `--child-observations` for the current controls and
`--paired-child-observations` for the earlier commissioning run.
The example assumes MP10 and P4 as A and B, with initial requests via
A, replies via B, and both directions via B after recovery. Substitute
the observed paths and list every grant window in chronological order.

```sh
python3 tools/matter_commands.py private/recovery.pcap "$CONTROLLER" "$AWAKE" "$SLEEPY" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --expect-path b b \
  --commands private/recovery.jsonl --grants private/recovery-grants.jsonl \
  --child-observations private/recovery-before.jsonl private/recovery-after.jsonl \
  --retained-from private/initial.jsonl --paired-capture private/initial.pcap --paired-path a b \
  --paired-grants private/grants-01.jsonl private/grants-02.jsonl \
  --paired-child-observations private/initial-before.jsonl private/initial-after.jsonl \
  --build-root "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256" --gateways mp10 p4
```

After a Thread /64 move, also supply `--paired-peers "$OLD_AWAKE" "$OLD_SLEEPY"`.
Check `child` and `paired_child` in the report. Each parent must match
the pinned fleet, channel and partition of its capture. Parent changes
are allowed between observations. A continuing parent must retain its
router identity and boot ID within the capture. The sleepy child's
extended MAC must match across all supplied observations, including
after renumbering. The age bound rejects stale rows subject to whole-second
rounding and clock tolerance. These timed samples still cannot
prove continuous attachment or identify the parent that delivered a
particular packet.
