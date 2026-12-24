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
