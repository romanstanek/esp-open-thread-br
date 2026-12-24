"""Reject contradictory copies of the paired seed-1 Nexus deadline logs."""
import argparse
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from echo_promotion import review


def replay(source, directory):
    prefix = "echo-" if (source / "echo-deadline-1.log").is_file() else ""
    modes = ("immediate", "deadline", "settled")
    files = {mode: directory / f"{mode}-1.log" for mode in modes}
    logs = {mode: (source / (prefix + path.name)).read_text() for mode, path in files.items()}
    for mode, text in logs.items():
        files[mode].write_text(text)

    def reject(mode, changed, *, required=False):
        if changed == logs[mode]:
            raise AssertionError(f"ineffective {mode} mutation")
        files[mode].write_text(changed)
        try:
            review(directory, [1], require_promotion=required)
        except ValueError:
            return
        finally:
            files[mode].write_text(logs[mode])
        raise AssertionError(f"accepted contradictory {mode} evidence")

    def line(mode, start):
        row, = [s for s in logs[mode].splitlines(keepends=True) if s.startswith(start)]
        return row

    result = review(directory, 1, require_promotion=True)
    if result["deadline"]["missing"] != 1 or any(result[m]["missing"] for m in ("settled", "immediate")):
        raise AssertionError("expected one missing callback in the delayed arm only")
    delayed = logs["deadline"]
    missing = line("deadline", "missing ")
    a = line("deadline", "deadline from=A ")
    b = line("deadline", "deadline from=B ")
    for bad in ("", missing * 2, missing.replace("unknown=1", "unknown=0"),
                missing.replace("994500", "994501"), missing.replace("994500", "987750"),
                missing.replace("child_to_router=1", "child_to_router=0")):
        reject("deadline", delayed.replace(missing, bad))
    reject("deadline", delayed.replace(a + b, b + a))
    reject("deadline", delayed.replace("promotions=1", "promotions=0"))
    reject("deadline", delayed.replace("credited_at_tie=0", "credited_at_tie=58", 1))
    reject("deadline", delayed.replace("missing=1 promotions=", "missing=0 promotions="))
    reject("deadline", delayed.replace("retry_seq=3", "retry_seq=4", 1))
    reject("deadline", delayed.replace("reply_seq=1", "reply_seq=2", 1))
    reject("deadline", delayed.replace("PASS  ", "FAIL  "))
    reject("settled", logs["settled"].replace("promotions=0", "promotions=1", 1))
    reject("immediate", logs["immediate"].replace("early=57", "early=56", 1))
    reject("immediate", logs["immediate"].replace("rx_security_errors=1", "rx_security_errors=0", 1))

    # Removing every marker leaves a valid legacy summary. It must never
    # count as a complete instrumented run, even with matching totals.
    legacy = {mode: re.sub(r"^(?:promotion|first_frame) .*\n", "", text, flags=re.M) for mode, text in logs.items()}
    reject("deadline", delayed.replace("role=child", "role=router"))
    reject("deadline", delayed.replace(line("deadline", "first_frame "), ""))
    marker = line("deadline", "promotion ")
    reject("deadline", legacy["deadline"])
    reject("deadline", delayed.replace(marker, marker * 2))
    reject("deadline", delayed.replace(marker + missing, missing + marker))
    for key, value in (("from", "B"), ("seq", "6"), ("delay_us", "994750"),
                       ("unknown", "0"), ("missing", "0"), ("hits", "2"),
                       ("first_due_us", "994499"), ("router_us", "1500001")):
        bad = re.sub(rf"\b{key}=\S+", f"{key}={value}", marker)
        reject("deadline", delayed.replace(marker, bad), required=True)
    for mode, changes in (
        ("deadline", ({"router_us": 1499999}, {"added_us": 1500000},
                      {"removed_us": 1499999, "added_us": 1499999})),
        ("immediate", ({"hits": 1}, {"unknown": 1}, {"seq": 32}, {"first_due_us": 1499999})),
    ):
        original = line(mode, "promotion ")
        for fields in changes:
            bad = original
            for key, value in fields.items():
                bad = re.sub(rf"\b{key}=\S+", f"{key}={value}", bad)
            reject(mode, logs[mode].replace(original, bad), required=True)
    for mode in modes:
        files[mode].write_text(legacy[mode])
    review(directory, [1])
    try:
        review(directory, [1], require_promotion=True)
    except ValueError:
        return
    raise AssertionError("accepted legacy summary as instrumented evidence")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    with TemporaryDirectory() as tmp:
        replay(parser.parse_args().build, Path(tmp))
    print("PASS  promotion replay rejects inconsistent paired logs and missing required instrumentation")
