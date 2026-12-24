"""Bound UDP ingress time from a gateway's relative report trace and host timestamps."""
from fractions import Fraction
from math import ceil, floor


def bracket(arm, end, sent, echo, first_us, elapsed_us):
    """Return inclusive ingress bounds in ns after the third send on the host.

    Assume a constant board clock rate within 1 ms per 30 s. Normalize each
    host clock at the send and require one timeline compatible with both.
    """
    if (type(first_us) is not int or type(elapsed_us) is not int or
            not 0 <= first_us <= elapsed_us <= 30_000_000 or not elapsed_us):
        raise ValueError("invalid report trace duration")
    try:
        points = (arm["start"], arm["end"], end["start"], end["end"],
                  (echo["time_ns"], echo["monotonic_ns"]))
        origin = (sent["time_ns"], sent["monotonic_ns"])
        if any(not isinstance(p, (list, tuple)) or len(p) != 2 or
               any(type(n) is not int for n in p) for p in (*points, origin)):
            raise ValueError("invalid report timestamps")
    except (KeyError, TypeError) as error:
        raise ValueError("missing report timestamps") from error

    arm_lo, arm_hi, end_lo, end_hi, reply = [
        [value - base for value, base in zip(pair, origin)] for pair in points]
    a, b = max(arm_lo), min(arm_hi)
    c, d = max(end_lo), min(end_hi)
    if a > b or c > d:
        raise ValueError("inconsistent report command clocks")

    # For board rate r (host ns per board us), ingress x requires
    # a <= x - first*r <= b and c <= x + remaining*r <= d.
    # The weighted endpoint bounds enforce the *same* r in both halves.
    slow, fast = Fraction(29999, 30), Fraction(30001, 30)
    remaining = elapsed_us - first_us
    lo = max(0, max(reply) - 100_000_000, a + first_us * slow, c - remaining * fast,
             Fraction(a * remaining + c * first_us, elapsed_us))
    hi = min(min(reply), b + first_us * fast, d - remaining * slow,
             Fraction(b * remaining + d * first_us, elapsed_us))
    if ceil(lo) > floor(hi):
        raise ValueError("report trace cannot match the third UDP exchange")
    return [ceil(lo), floor(hi)]
