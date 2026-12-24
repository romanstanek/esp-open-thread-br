# Verify peer addresses for a four-board rotation

Use [handoff_peers.py](../tools/handoff_peers.py) to connect the echo targets in the probe logs to observations from the board consoles. Plan assignments with the [rotation checker](../tools/handoff_rotation.py) and review coverage with the [matrix checker](../tools/handoff_matrix.py). All three tools run offline.

## Capture one stable session

1. Retain the trusted builds installed on the four boards. The default build directories are `build-s3`, `build-waveshare`, `build-mp10` and `build-p4-router`. Each needs its original `CMakeCache.txt`, `config/sdkconfig.h` and `open_br_ping.elf`. For a BTMF fleet use `--btmf` with `build-btmf-s3`, `build-btmf-waveshare`, `build-btmf-mp10` and `build-p4-btmf`. Use `--build-root DIR` for an archived checkout.
2. Keep all console and address evidence private. Use `umask 077` and create new `private/before` and `private/after` directories for this session. Record the active OMR /64 from the `thread=` field of `routes ready ethernet=… thread=…` in `lab status` on a running gateway. Check agreement across active gateways and again after the rotation. Use that prefix for the checker, even if other preferred SLAAC prefixes appear.
3. Immediately before the first trial capture the following three read-only commands in order on **each** board. Save one excerpt per console in `private/before`. Use `s.log` for S3, `w.log` for Waveshare, `m.log` for MP10 and `p.log` for P4.

   ```text
   lab status
   ot ipaddr -v
   lab status
   ```

   Keep each command echo, optionally including the `open-br> ` prompt. For **each** status retain the lines beginning with `app_elf_sha256=`, `host=` and `thread_router `, followed by `uart_boot_id=` or `p4_boot_id=` when the image prints it. The ID must be present in every poll for that image and stable throughout the session. Older firmware without the field provides no boot ID evidence.

   For the address command keep **every** row through the final `Done`. Omit timestamps, colors, trailing prompts and unrelated log messages. Preserve the original full captures separately. Recapture incomplete or interleaved output.
4. Repeat independently in `private/after` as soon as the trial series ends. A single pair of snapshots may bracket both rotations only when the same network, roles, router locators, firmware and addresses remain stable. Start a new session after any known change. Never substitute a later snapshot for missing historical evidence.

## Create and use the private map

Set `OMR` privately to the observed network prefix including `/64`. The prefix is visible in the local process arguments. Use an unused output name on a filesystem supporting hard links.

```sh
python3 tools/handoff_peers.py private/before private/after --omr "$OMR" --output private/peers.json
python3 tools/handoff_rotation.py plan
python3 tools/handoff_rotation.py review immediate private/trials/run1.txt private/trials/r1 --peer-map private/peers.json
python3 tools/handoff_rotation.py review staged private/trials/staged1.txt private/trials/t1 --peer-map private/peers.json
python3 tools/handoff_matrix.py --preflight --peer-map private/peers.json private/trials/r1-??.log private/trials/t1-??.log
```

Use `--alternate` on a rotation review only when that series used the second spare peer for each direction. The mode alone does not choose this assignment. Replace the example stems and summaries with those from the bracketed session. Retain the accompanying `.large` and `.ping` files beside each trial log.

The map writer exits silently on success, publishes a new mode `0600` JSON file and refuses to replace an existing path. Its keys are `s`, `w`, `m` and `p`. Its values are private addresses. It checks distinct firmware digests against the retained builds, board selection and transport settings, router or leader status, a shared channel, partition and mesh-local prefix, and four distinct router locators. Each table must contain the corresponding Thread RLOC and exactly one address in the selected OMR /64, marked `origin:slaac plen:64 preferred:1 valid:1`. Other prefixes are allowed.

These excerpts establish agreement at the sampling points. They cannot authenticate physical hardware, date the captures, exclude a move away and back between snapshots, or prove packet delivery. Review trial evidence independently. Historical rotations that used only the first spare peer cannot establish the unused fourth address from ping logs alone.
