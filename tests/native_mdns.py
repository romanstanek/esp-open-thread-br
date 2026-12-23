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
GOODBYE = {"renamed": OFFICE, "expiry": STUDIO}


def verify(lines, follow=False):
    stages = ("replay", "browse", "empty", "fresh", "rebrowse") if follow else STAGES
    evidence = {stage: set() for stage in stages}
    marker = ("PASS  native SRP follow clears live registrations and accepts a fresh service"
              if follow else "PASS  native mDNS with the routing manager running")
    observed = []
    registered = set()
    complete = False
    for number, line in enumerate(lines, 1):
        if line.strip() == marker:
            complete = True
        if line.startswith("OMR "):
            require(re.fullmatch(r"OMR [0-9a-f]{32}", line.strip()), "invalid OMR address")
            address = IPv6Address(bytes.fromhex(line[4:]))
            require(any(address in prefix for prefix in UNICAST), "non-routable OMR address")
            registered.add(address)
            continue
        if not line.startswith("WIRE "):
            continue
        match = re.fullmatch(r"WIRE (\w+) ((?:[0-9a-fA-F]{2})+)", line.rstrip("\r\n"))
        require(match and (match[1] in evidence or (not follow and match[1] == "expired")),
                f"invalid WIRE line {number}")
        stage = match[1]
        if not observed or observed[-1] != stage:
            observed.append(stage)
        restarted = follow and stage in ("empty", "fresh", "rebrowse")
        target = REPLACEMENT if restarted else HOST
        instance, port = (OFFICE, 777) if stage in ("replay", "browse") else (STUDIO, 888)
        seen = evidence.get(stage, set())
        for owner, kind, ttl, value in records(bytes.fromhex(match[2])):
            if ttl == 0:
                if owner == SERVICE and kind == PTR and value == GOODBYE.get(stage):
                    seen.add("goodbye")
                continue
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
            if owner == instance and kind == SRV and value == (port, target):
                seen.add("SRV")
            if owner == instance and kind == TXT and b"ABCD=a0" in value:
                seen.add("TXT")
            if owner == target and kind == AAAA:
                require(value in registered, "AAAA does not match a registered OMR address")
                seen.add("AAAA")

    require(complete, "incomplete native mDNS run")
    if follow:
        require(tuple(observed) == stages, "missing or reordered follow phases")
    for stage, seen in evidence.items():
        if stage == "empty":
            continue
        needed = {"PTR", "SRV", "TXT", "AAAA"}
        if stage == "renamed":
            needed.add("goodbye")
        elif stage == "expiry":
            needed = {"goodbye"}
        missing = needed - seen
        require(not missing, f"{stage} missing {', '.join(sorted(missing))}")


if __name__ == "__main__":
    follow = len(sys.argv) == 3 and sys.argv[1] == "--follow"
    if len(sys.argv) != 2 and not follow:
        sys.exit("usage: native_mdns.py [--follow] LOG")
    try:
        with Path(sys.argv[-1]).open(encoding="ascii", errors="replace") as stream:
            verify(stream, follow)
    except OSError:
        sys.exit("FAIL  could not read native mDNS log")
    except ValueError as error:
        sys.exit(f"FAIL  native mDNS: {error}")
    print("PASS  native mDNS follow keeps the old registration absent after restart" if follow else
          "PASS  native mDNS replay, browse, rename, restart and expiry")
