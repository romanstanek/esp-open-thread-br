# Two-light Matter bench checklist

## Before ordering

- [ ] Select **two independently controllable Matter-over-Thread lights**.
  One must keep its receiver on while idle. The other must operate as a
  sleepy Thread child. Confirm the actual radio modes with the supplier
  or a sample unit. Power source alone cannot establish either role.
- [ ] Each light must expose its own Matter OnOff server with On and Off
  commands, a readable Boolean state and subscription reports. Require
  a way to change each light locally while keeping it powered and joined.
- [ ] Confirm a way to join each light to the isolated lab Thread network
  **before pairing**. The [wired controller](matter-controller.md) pairs
  over IPv6 and provides neither BLE onboarding nor Thread provisioning.
  Each light needs UDP 5540, an available fabric slot, a commissioning
  window and access to the numeric setup PIN for that window.
- [ ] For the optional [group trial](matter-controller.md#two-light-group-control),
  also confirm Groups, Group Key Management and Access Control on both
  devices. Matter long idle time (LIT) support is optional for the sleepy
  child. A LIT device must support Check-In registration and a repeatable
  wake for fresh controller sessions.

## On arrival

- [ ] Use a separate, authorized bench. Leave endurance runs undisturbed.
  Verify both radio roles. On a qualified parent, match the sleepy
  light's address to a child with `R=0` and `D=0`. Retain the
  [parent observations](sleepy-child.md) before and after testing.
- [ ] Identify each light's actual OnOff endpoint (1–65534) and distinct
  routable `fd` address on the same Thread /64. Verify UDP 5540.
  Configure the wired Mac on a separate /64 and run
  [preflight](matter-controller.md#prepare-and-verify) before opening a
  pairing window. Verify endpoint identity and reachability separately.
- [ ] Start both lights Off. Prepare the [tap and command log](matter-controller.md#match-commands-to-the-wired-path)
  before commissioning. Verify both routers' two-peer grants. Pair one
  light at a time using the numeric PIN via protected standard input.
  QR payloads and manual pairing codes cannot be used directly. Keep PINs
  out of logs. Pairing adds a fabric, so inspect any failure before retrying.
- [ ] Record `pair`, `on`, `off` for each light and observe both lights
  during every change. In a separate `both watch` run, change each locally
  within 90 seconds of `waitingForChange`. Verify both reports and retain
  the fabric for recovery tests. Restore the initial states and revoke
  both grants.
