# Direct Matter controller trial

Use the macOS controller on an isolated wired bench with two authorized
On/Off lights already attached to the test Thread network. One must be
always on and the other a sleepy end device. Establish their actual
radio roles, OMR addresses, commissioning windows, UDP 5540 service and
OnOff endpoint numbers independently. The controller pairs over IP.
It does not provision Thread credentials, scan with BLE, discover peers
or issue group commands. Keep the active endurance network undisturbed.

## Prepare and verify

Run from the project root with Node.js 26 and npm. Preparation installs
the locked Matter.js dependencies under `build-matter-bench`, tests
address restrictions and runs two virtual lights over process-local
IPC. A fresh controller process performs each operation using temporary
storage. No controller credentials are required for preparation.

```sh
tools/matter-bench.sh prepare
umask 077
mkdir -m 700 -p private/matter-controller
```

Create `private/matter-controller/network.json` with mode 0600. Substitute
actual values for every example below. The controller must own the wired
ULA on exactly one interface. Use two distinct addresses on the same
Thread /64 and a separate wired /64. The interface must match the Mac's
route to the chosen peer. Confirm the physical path independently with
a tap. A route lookup at startup cannot detect a subsequent route change.

```json
{
  "interface": "en0",
  "controller": "fd11::2",
  "port": 5550,
  "always_on": { "address": "fd22::3", "endpoint": 1 },
  "sleepy": { "address": "fd22::4", "endpoint": 1 }
}
```

Keep this directory dedicated to one trial. Its contents include fabric
keys. Back up the complete directory privately while the controller is
closed. The runner refuses links, shared files, changed bindings and a
missing or changed saved fabric. Even changing the spelling of a bound
address requires review. Never delete the store to retry a pairing.
Only use this tool with known test devices. It rejects hard attestation
errors and permits SDK warnings, including unavailable offline trust
data. It cannot establish production device trust.

## Pair and check both paths

1. Use the [two-peer grant](application.md#automatic-matter-pair) on both
   routers. Check counters, remaining time and two live peers on each.
   Keep both paths available throughout pairing. The grant expires after
   five minutes. Repeat explicitly as needed and record each renewal.
2. Open the commissioning window on the intended device only. Give the
   corresponding command its numeric Matter setup PIN through redirected
   standard input. Use a protected source outside the checkout. Never pass
   the PIN in command arguments, configuration or logs. A manual pairing
   code or QR payload is a different input format.
3. Pair the other device in its own window. Save the returned role,
   action, fabric fingerprint prefix, subscription status and before/after
   values privately. Each pairing permanently adds a fabric to the device.

```sh
tools/matter-bench.sh always_on pair < "$AWAKE_PIN_FILE"
tools/matter-bench.sh sleepy pair < "$SLEEPY_PIN_FILE"
```

For each role, establish the initial state and command a transition.
Observe the intended physical light and confirm that the other stays
unchanged. Repeat in the opposite direction. For `watch`, wait for
`waitingForChange`, then switch that light locally after one minute.
The controller waits up to 90 seconds for the changed value.

```sh
tools/matter-bench.sh always_on status
tools/matter-bench.sh always_on on
tools/matter-bench.sh always_on watch
tools/matter-bench.sh sleepy status
tools/matter-bench.sh sleepy on
tools/matter-bench.sh sleepy watch
```

For a short handoff, start `tools/matter-bench.sh both watch`. This
read-only action opens both subscriptions on one socket. Wait for
`waitingForChange`, perform the planned handoff, then switch both lights
locally within the same 90-second window. Both must end in the opposite
state. The check fails if the SDK signals an inactive subscription
during observation. Loss of a packet alone may not cause this event.
Use separate captures to verify the timing and path. A longer outage
can exceed the watch window and needs a separate recovery trial.

After the authorized path change and again after recovery, repeat the
status, control and watch steps without pairing. Confirm the same fabric
prefix, independently verify the path with
[Ethernet captures](application.md#automatic-matter-pair) and compare
the times with grant counters. Each invocation starts fresh subscriptions. A reported
value alone cannot establish physical actuation or the device's sleep
behavior. A timeout or error can occur after pairing or actuation.
Inspect both devices and the saved state before taking further action.
Restore the lights to their initial states. End with `lab service off`
and check both live grant fields on each router. Retain the fabric for
the planned recovery tests.
