"""Check staged native mDNS responses independently of OpenThread's DNS parser."""
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from mdns_wire import AAAA, KEY, NSEC, PTR, SRV, TXT, records, require


SERVICE = (b"_demo", b"_udp", b"local")
HOST = (b"awesomehost", b"local")
REPLACEMENT = (b"replacement", b"local")
OFFICE = (b"office",) + SERVICE
STUDIO = (b"studio",) + SERVICE
STAGES = ("replay", "browse", "renamed", "restart", "expiry")
UNICAST = (IPv6Network("fc00::/7"), IPv6Network("2000::/3"))
GOODBYE = {"renamed": OFFICE, "expiry": STUDIO, "cleanup": OFFICE}
# Exact wire strings from the pinned test_srp_server.cpp PrepareService1.
INITIAL_TXT = (b"ABCD=a0", b"Z0=123", b"D=\0")


def verify(lines, follow=False, *, pending=False, renumber=False):
    pending = pending or renumber
    require(not (follow and pending), "ambiguous follow mode")
    if pending:
        stages = ("replay", "browse", "update", "empty", "retry", "rebrowse", "cleanup")
        marker = ("PASS  native SRP pending update retries on a replacement OMR" if renumber else
                  "PASS  native SRP pending update retries after discovery restart")
    elif follow:
        stages = ("replay", "browse", "empty", "fresh", "rebrowse")
        marker = "PASS  native SRP follow clears live registrations and accepts a fresh service"
    else:
        stages = STAGES
        marker = "PASS  native mDNS with the routing manager running"
    evidence = {stage: set() for stage in stages}
    observed = []
    registered = set()
    replacement = None
    complete = retry_confirmed = False
    for number, line in enumerate(lines, 1):
        if line.startswith("PENDING "):
            require(pending and not retry_confirmed and observed[-1:] == ["cleanup"] and
                    line.strip() == "PENDING interrupted=1 rejected=1 retried=1",
                    "invalid pending update result")
            retry_confirmed = True
        if line.strip() == marker:
            require(not complete and (not pending or retry_confirmed), "unexpected completion marker")
            complete = True
        if line.startswith(("OMR ", "NEW_OMR ")):
            match = re.fullmatch(r"(OMR|NEW_OMR) ([0-9a-f]{32})", line.strip())
            require(match, "invalid OMR address")
            address = IPv6Address(bytes.fromhex(match[2]))
            require(any(address in prefix for prefix in UNICAST) and any(address.packed[8:]),
                    "non-routable OMR address")
            if match[1] == "OMR":
                require(not observed, "late initial OMR address")
                registered.add(address)
            else:
                require(renumber and replacement is None and observed and
                        observed[-1] in ("browse", "update", "empty") and registered and
                        all(old.packed[:8] != address.packed[:8] for old in registered),
                        "invalid replacement OMR")
                replacement = address
            continue
        if not line.startswith("WIRE "):
            continue
        require(not complete and not retry_confirmed, "late wire evidence")
        match = re.fullmatch(r"WIRE (\w+) ((?:[0-9a-fA-F]{2})+)", line.rstrip("\r\n"))
        require(match and (match[1] in evidence or (stages == STAGES and match[1] == "expired")),
                f"invalid WIRE line {number}")
        stage = match[1]
        if not observed or observed[-1] != stage:
            observed.append(stage)
        restarted = follow and stage in ("empty", "fresh", "rebrowse")
        target = REPLACEMENT if restarted else HOST
        initial = stage in ("replay", "browse", "update")
        if renumber and stage != "empty":
            require(initial == (replacement is None), "replacement OMR out of order")
        instance = OFFICE if initial or pending else STUDIO
        port = 777 if initial else 888
        txt = (b"v=2",) if pending and not initial else INITIAL_TXT
        seen = evidence.get(stage, set())
        for owner, kind, ttl, value in records(bytes.fromhex(match[2])):
            if ttl == 0:
                if owner == SERVICE and kind == PTR and value == GOODBYE.get(stage):
                    seen.add("goodbye")
                continue
            if pending and stage == "empty":
                require(owner not in (SERVICE, OFFICE, HOST), "service visible before retry")
            if restarted:
                require(owner not in (OFFICE, HOST) and not (kind == PTR and value == OFFICE) and
                        not (kind == SRV and value[1] == HOST), "restart replayed old registration")
                if stage == "empty":
                    require(owner not in (SERVICE, STUDIO, REPLACEMENT),
                            "service visible before fresh registration")
            if stage == "expired":
                require(not (owner == SERVICE and kind == PTR or
                             owner in (STUDIO, OFFICE) and kind in (TXT, SRV)),
                        "browse returned an expired service")
            if stage in ("restart", "expiry", "expired"):
                # The retained SRP key lease may outlive the removed service.
                require((owner != OFFICE or kind in (KEY, NSEC)) and not (kind == PTR and value == OFFICE),
                        "restart advertised stale office instance")
            if owner == SERVICE and kind == PTR and value == instance:
                seen.add("PTR")
            if owner == instance and kind == SRV:
                require(value == (port, target), f"{stage} conflicting live SRV")
                seen.add("SRV")
            if owner == instance and kind == TXT:
                require(value == txt, f"{stage} conflicting live TXT")
                seen.add("TXT")
            if owner == target and kind == AAAA:
                if renumber and not initial:
                    require(value == replacement, "AAAA does not match the replacement OMR address")
                else:
                    require(value in registered, "AAAA does not match a registered OMR address")
                seen.add("AAAA")

    require(complete, "incomplete native mDNS run")
    if pending:
        # Neither the interrupted update nor a browse of an empty server
        # necessarily produces outbound multicast. Check both if emitted.
        stages = tuple(s for s in stages if s not in ("update", "empty") or s in observed)
    if follow or pending:
        require(tuple(observed) == stages, "missing or reordered follow phases")
    for stage, seen in evidence.items():
        if stage in ("empty", "update"):
            continue
        needed = {"PTR", "SRV", "TXT", "AAAA"}
        if stage == "renamed":
            needed.add("goodbye")
        elif stage in ("expiry", "cleanup"):
            needed = {"goodbye"}
        missing = needed - seen
        require(not missing, f"{stage} missing {', '.join(sorted(missing))}")


if __name__ == "__main__":
    follow = len(sys.argv) == 3 and sys.argv[1] == "--follow"
    pending = len(sys.argv) == 3 and sys.argv[1] == "--follow-pending"
    renumber = len(sys.argv) == 3 and sys.argv[1] == "--follow-renumber"
    if len(sys.argv) != 2 and not (follow or pending or renumber):
        sys.exit("usage: native_mdns.py [--follow | --follow-pending | --follow-renumber] LOG")
    try:
        with Path(sys.argv[-1]).open(encoding="ascii", errors="replace") as stream:
            verify(stream, follow, pending=pending, renumber=renumber)
    except OSError:
        sys.exit("FAIL  could not read native mDNS log")
    except ValueError as error:
        sys.exit(f"FAIL  native mDNS: {error}")
    print("PASS  native mDNS retry publishes only the updated service on the replacement OMR" if renumber else
          "PASS  native mDNS retry publishes only the updated service" if pending else
          "PASS  native mDNS follow keeps the old registration absent after restart" if follow else
          "PASS  native mDNS replay, browse, rename, restart and expiry")
