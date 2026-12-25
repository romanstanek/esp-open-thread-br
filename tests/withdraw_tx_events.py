"""Check optional one-hop TX callbacks after validating the mixed packet stream."""
import re

from manager_return import END


def validate(lines, trace):
    def require(condition):
        if not condition:
            raise RuntimeError("inconsistent withdrawal TX evidence")

    requests = trace[2][2]
    sent = {i+1: i*1000000 for i, row in enumerate(requests) if "admit=1" in row}
    frames = set()
    events = {}
    previous = 0
    for line in lines:
        if line.startswith("resend "):
            retry = re.fullmatch(r"resend id=(\d+) ms=(\d+) ingress=A a=-?\d+ b=-?\d+", line)
            require(retry)
            rid, ms = map(int, retry.groups())
            require(END < rid <= END+15 and rid not in sent)
            sent[rid] = ms*1000
        elif line.startswith("withdraw_frame "):
            frame = re.fullmatch(r"withdraw_frame id=(\d+) bytes=(0|1232)", line)
            require(frame)
            rid = int(frame[1])
            require(rid in sent and rid not in frames)
            frames.add(rid)
        elif line.startswith("withdraw_tx"):
            match = re.fullmatch(r"withdraw_tx id=(\d+) us=(\d+) error=([A-Za-z][A-Za-z0-9]*) dest=(\d+) tag=(\d+)", line)
            require(match)
            rid, us, dest, tag = (int(match[i]) for i in (1, 2, 4, 5))
            require(rid in frames and rid not in events and sent[rid] <= us <= END*1000000)
            require(dest < 2**16 and tag < 2**32)
            require(us >= previous)
            previous = us
            events[rid] = us, match[3], dest, tag
    require(events.keys() == sent.keys())
    return events
