"""Validate a traced four-second handoff followed by a twelve-second reverse isolation."""
from relay_steer import require
from relay_stream import rotated


def analyze(stdout, mode, cut, payload, *, stock=None):
    """Return per-leg delivery times in seconds relative to each leg's start."""
    require(mode in ("low", "equal") and cut in (22, 24) and payload in (8, 1232), "invalid trial")
    if stock is None:
        # Mutation checks edit one trace. Paired runs supply an independent control.
        stock = "\n".join(line for line in stdout.splitlines() if not line.startswith(("forward ", "finish ")))
    legs = ({}, {})
    try:
        rotated(stock, stdout, mode, cut, payload=payload, isolation=12, observations=legs)
    except IndexError as error:
        raise ValueError("incomplete relay trace") from error
    return legs
