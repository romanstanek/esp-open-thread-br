"""Check the lab status string embedded in the flashable application."""


def check_fast_nud(image, mode="OFF"):
    if mode not in ("ON", "OFF"):
        raise SystemExit(f"Invalid LAB_FAST_NUD setting {mode!r}")
    # This prefix is emitted only by the experimental path in infra.c.
    if (b"Experimental RA reachable_time_ms=" in image) != (mode == "ON"):
        raise SystemExit(f"Experimental RA marker mismatch for LAB_FAST_NUD={mode}")
