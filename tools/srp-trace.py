#!/usr/bin/env python3
"""Quantify OpenThread SRP advertising-proxy simulation traces offline.

Reads captured ot-test-srp_adv_proxy logs, including truncated or
stderr-interleaved failures. Compares observed DNS-SD and client-callback
times with the pinned test waits. Does not infer jitter values unless the
trace actually logged them.
"""
import argparse
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIME = re.compile(r"(?:^|\s)(\d{2}):(\d{2}):(\d{2})\.(\d{3})\s+(.*)$")
FAILED = re.compile(
    r"FAILED\s+(?:(\w+):(\d+)\s+-\s+)?(.*)$")
TEST_START = re.compile(r"^(Test\w+)$")
TEST_END = re.compile(r"^End of (Test\w+)$")
ADVANCE = re.compile(r"^AdvanceTime for (\d+)\.(\d{3})$")
REGISTER_KEY = re.compile(r"^otPlatDnssdRegisterKey\(")
REGISTER_HOST = re.compile(r"^otPlatDnssdRegisterHost\(")
REGISTER_SERVICE = re.compile(r"^otPlatDnssdRegisterService\(")
CALLBACK = re.compile(r"^HandleSrpClientCallback\(\) called with error (\w+)$")
JITTER_DRAW = re.compile(r"Use random tx jitter (\d+) from ")
JITTER_LOG = re.compile(
    r"Use random tx jitter|Applying remaining max jitter|"
    r"Requesting max tx jitter|Requested max tx jitter")

# First advertisement waits taken from the pinned unit test when sources
# are unavailable. Values are milliseconds of simulated time.
DEFAULT_WAITS = {
    "TestSrpAdvProxyDelayedCallback": {
        "register": "Register a service, invoke the registration callback after some delay",
        "first_wait_ms": 1000,
        "first_assert": "sDnssdRegKeyRequests.GetLength() == aRequestCounts.mKeyReg",
    },
    "TestSrpAdvProxyReplacedEntries": {
        "register": "Register a service and do not invoke the registration request callbacks",
        "first_wait_ms": 1200,
        "retry_wait_ms": 2000,
        "first_assert": "sDnssdRegKeyRequests.GetLength() == aRequestCounts.mKeyReg",
        "retry_assert": "advProxy->GetCounters().mAdvTotal == 2",
    },
    "TestSrpAdvProxyPendingNameConflicts": {
        "register": None,
        "first_wait_ms": 1000,
        "first_assert": "advProxy->GetCounters().mAdvTotal == 1",
    },
}

DEFAULT_CLIENT = {
    "min_tx_jitter_ms": 10,
    "max_tx_jitter_default_ms": 500,
    "max_tx_jitter_reboot_ms": 700,
    "max_tx_jitter_server_start_ms": 10000,
    "max_tx_jitter_slaac_add_ms": 10000,
    "min_retry_wait_ms": 1800,
}


def parse_ms(hours, minutes, seconds, millis):
    return ((int(hours) * 3600 + int(minutes) * 60 + int(seconds)) * 1000
            + int(millis))


def read_cmake_value(cache, key):
    prefix = key + ":"
    for line in Path(cache).read_text().splitlines():
        if line.startswith(prefix) or line.startswith(key + "="):
            return line.split("=", 1)[1]
        if ":" in line and line.split(":", 1)[0] == key:
            return line.split("=", 1)[1]
    return None


def openthread_from_cache(cache):
    cache = Path(cache)
    idf = read_cmake_value(cache, "esp-idf_SOURCE_DIR")
    if idf:
        root = Path(idf) / "components/openthread/openthread"
        if root.is_dir():
            return root
    home = read_cmake_value(cache, "CMAKE_HOME_DIRECTORY")
    if home and (Path(home) / "tests/unit/test_srp_adv_proxy.cpp").is_file():
        return Path(home)
    source = read_cmake_value(cache, "openthread_SOURCE_DIR")
    if source and Path(source).is_dir():
        return Path(source)
    raise ValueError(f"no OpenThread sources in {cache}")


def _const_int(text, name):
    match = re.search(
        rf"{name}\s*=\s*([^;]+);", text)
    if not match:
        return None
    expr = match.group(1).strip()
    expr = expr.replace("Time::kOneSecondInMsec", "1000")
    expr = expr.replace("u", "")
    if re.fullmatch(r"[0-9+\-*() ]+", expr):
        return int(eval(expr, {"__builtins__": {}}, {}))
    number = re.search(r"(\d+)", expr)
    return int(number.group(1)) if number else None


def _define_int(text, name):
    match = re.search(rf"#define\s+{name}\s+(.+)", text)
    if not match:
        return None
    expr = match.group(1).split("//", 1)[0].strip()
    expr = expr.replace("u", "")
    if re.fullmatch(r"[0-9+\-*() ]+", expr):
        return int(eval(expr, {"__builtins__": {}}, {}))
    return None


def load_source_constants(ot_root):
    ot_root = Path(ot_root)
    client_hpp = (ot_root / "src/core/net/srp_client.hpp").read_text()
    client_cfg = (ot_root / "src/core/config/srp_client.h").read_text()
    logging = (ot_root / "src/core/config/logging.h").read_text()
    test = (ot_root / "tests/unit/test_srp_adv_proxy.cpp").read_text()
    constants = dict(DEFAULT_CLIENT)
    mapping = {
        "min_tx_jitter_ms": "kMinTxJitter",
        "max_tx_jitter_default_ms": "kMaxTxJitterDefault",
        "max_tx_jitter_reboot_ms": "kMaxTxJitterOnDeviceReboot",
        "max_tx_jitter_server_start_ms": "kMaxTxJitterOnServerStart",
        "max_tx_jitter_slaac_add_ms": "kMaxTxJitterOnSlaacAddrAdd",
    }
    for key, name in mapping.items():
        value = _const_int(client_hpp, name)
        if value is not None:
            constants[key] = value
    retry = _define_int(client_cfg, "OPENTHREAD_CONFIG_SRP_CLIENT_MIN_RETRY_WAIT_INTERVAL")
    if retry is not None:
        constants["min_retry_wait_ms"] = retry
    log_level = None
    match = re.search(r"#define\s+OPENTHREAD_CONFIG_LOG_LEVEL\s+(\S+)", logging)
    if match:
        log_level = match.group(1)
    waits = {name: dict(spec) for name, spec in DEFAULT_WAITS.items()}
    delayed = re.search(
        r"void TestSrpAdvProxyDelayedCallback\(void\)\s*\{(.*?)^void ",
        test, re.S | re.M)
    replaced = re.search(
        r"void TestSrpAdvProxyReplacedEntries\(void\)\s*\{(.*?)^void ",
        test, re.S | re.M)
    pending = re.search(
        r"void TestSrpAdvProxyPendingNameConflicts\(void\)\s*\{(.*?)^void ",
        test, re.S | re.M)
    if delayed:
        waits["TestSrpAdvProxyDelayedCallback"]["first_wait_ms"] = _first_wait_after(
            delayed.group(1), "Register a service, invoke the registration callback")
    if replaced:
        body = replaced.group(1)
        waits["TestSrpAdvProxyReplacedEntries"]["first_wait_ms"] = _first_wait_after(
            body, "Register a service and do not invoke")
        waits["TestSrpAdvProxyReplacedEntries"]["retry_wait_ms"] = _retry_wait(body)
    if pending:
        waits["TestSrpAdvProxyPendingNameConflicts"]["first_wait_ms"] = _pending_wait(
            pending.group(1))
    return {
        "openthread": str(ot_root),
        "client": constants,
        "waits": waits,
        "source_default_log_level": log_level,
    }


def _first_wait_after(body, marker):
    index = body.find(marker)
    if index < 0:
        raise ValueError(f"missing marker {marker}")
    match = re.search(r"AdvanceTime\((\d+)(?:\s*\*\s*1000)?\)", body[index:])
    if not match:
        raise ValueError(f"missing AdvanceTime after {marker}")
    value = int(match.group(1))
    return value * 1000 if "* 1000" in match.group(0) else value


def _retry_wait(body):
    match = re.search(
        r"AdvanceTime\(1200\);.*?AdvanceTime\((\d+)(?:\s*\*\s*1000)?\)",
        body, re.S)
    if not match:
        match = re.search(
            r"min retry is 1800 msec.*?AdvanceTime\((\d+)(?:\s*\*\s*1000)?\)",
            body, re.S)
    if not match:
        raise ValueError("missing ReplacedEntries retry wait")
    value = int(match.group(1))
    return value * 1000 if "* 1000" in match.group(0) else value


def _pending_wait(body):
    match = re.search(
        r"AddService\(service1\);\s*AdvanceTime\((\d+)(?:\s*\*\s*1000)?\)",
        body)
    if not match:
        raise ValueError("missing PendingNameConflicts first wait")
    value = int(match.group(1))
    return value * 1000 if "* 1000" in match.group(0) else value


def reconstruct_lines(text):
    """Join stdout fragments split by an unbuffered FAILED line."""
    raw = text.splitlines()
    lines = []
    pending_fail = []
    index = 0
    while index < len(raw):
        line = raw[index]
        if line.startswith("FAILED "):
            fail = line
            index += 1
            if (index < len(raw) and raw[index]
                    and not raw[index].startswith("FAILED ")
                    and TIME.search(raw[index]) is None
                    and lines):
                lines[-1] = lines[-1] + raw[index]
                index += 1
            pending_fail.append(fail.rstrip())
            continue
        lines.append(line)
        index += 1
    return lines, pending_fail


def parse_trace(text):
    lines, failed = reconstruct_lines(text)
    events = []
    tests = []
    current = None
    last_ms = None
    jitter_logs = []
    for number, raw in enumerate(lines, 1):
        match = TIME.search(raw)
        if not match:
            if raw.strip() == "All tests passed":
                events.append({"line": number, "kind": "passed", "text": raw})
            continue
        stamp = parse_ms(*match.group(1, 2, 3, 4))
        message = match.group(5).strip()
        last_ms = stamp
        start = TEST_START.match(message)
        end = TEST_END.match(message)
        if start:
            current = {
                "name": start.group(1),
                "start_line": number,
                "events": [],
                "ended": False,
            }
            tests.append(current)
        event = {"line": number, "time_ms": stamp, "text": message}
        if current is not None:
            current["events"].append(event)
        events.append(event)
        if JITTER_LOG.search(raw) or JITTER_LOG.search(message):
            jitter_logs.append({"line": number, "time_ms": stamp, "text": message})
        if end and current is not None and current["name"] == end.group(1):
            current["ended"] = True
            current["end_ms"] = stamp
            current = None
    assertions = []
    for item in failed:
        parsed = FAILED.search(item)
        name = parsed.group(1) if parsed else None
        assertions.append({
            "text": item,
            "test": name if name and name.startswith("Test") else None,
            "helper": name if name and not name.startswith("Test") else None,
            "line": int(parsed.group(2)) if parsed and parsed.group(2) else None,
            "check": parsed.group(3).strip() if parsed else item,
        })
    passed = (bool(events) and events[-1].get("kind") == "passed"
              and sum(e.get("kind") == "passed" for e in events) == 1
              and not assertions and all(t["ended"] for t in tests)
              and DEFAULT_WAITS.keys() <= {t["name"] for t in tests})
    return {
        "tests": tests,
        "assertions": assertions,
        "jitter_logs": jitter_logs,
        "passed": passed,
        "last_ms": last_ms,
        "complete": passed or bool(assertions),
    }


def _events(test, predicate):
    return [event for event in test["events"] if predicate(event["text"])]


def _first(test, predicate):
    found = _events(test, predicate)
    return found[0] if found else None


def initial_jitter(events, register, wait_ms):
    """Only compare a single client draw immediately preceding the pinned wait."""
    # PendingNameConflicts logs only the wait. In the other scenarios
    # the explicit registration marker bounds the start of the search.
    start = events.index(register)
    if ADVANCE.match(register["text"]):
        end = start
        while start and events[start - 1]["time_ms"] == register["time_ms"]:
            if ADVANCE.match(events[start - 1]["text"]):
                break
            start -= 1
    else:
        end = start + 1
        while end < len(events) and not ADVANCE.match(events[end]["text"]):
            if events[end]["time_ms"] != register["time_ms"]:
                return None
            end += 1
    if end == len(events) or events[end]["time_ms"] != register["time_ms"]:
        return None
    wait = ADVANCE.match(events[end]["text"])
    if int(wait[1]) * 1000 + int(wait[2]) != wait_ms:
        return None
    return single_draw(events[start:end])


def single_draw(events):
    draws = [e["text"] for e in events if "Use random tx jitter" in e["text"]]
    if len(draws) != 1:
        return None
    match = re.fullmatch(r"\[I\] SrpClient-+: Use random tx jitter (\d+) from \[(\d+), (\d+)\]", draws[0])
    if not match:
        return None
    delay, low, high = map(int, match.groups())
    return delay if low <= delay <= high else None


def retry_jitter(events, callback, first_check, retry_wait):
    """Bind a logged draw to the first timeout in the second simulated wait."""
    end = events.index(callback)
    stamp = callback["time_ms"]
    if not first_check <= stamp <= first_check + retry_wait:
        return None
    advances = [i for i in range(end) if ADVANCE.match(events[i]["text"])]
    if not advances:
        return None
    start = advances[-1]
    wait = ADVANCE.match(events[start]["text"])
    if events[start]["time_ms"] != first_check or int(wait[1]) * 1000 + int(wait[2]) != retry_wait:
        return None
    # The pinned client schedules the retry before reporting ResponseTimeout.
    # Reject mixed draws, incomplete transitions and unrelated timer events.
    window = events[start + 1:end]
    if sum("Use random tx jitter" in e["text"] for e in window) != 1:
        return None
    if len(window) < 3 or any(e["time_ms"] != stamp for e in window[-3:]):
        return None
    messages = [e["text"] for e in window[-3:]]
    if (not re.fullmatch(r"\[I\] SrpClient-+: Timed out, no response", messages[-3])
            or not re.fullmatch(r"\[I\] SrpClient-+: State Updating -> ToUpdate", messages[-2])):
        return None
    return single_draw([events[end - 1]])


def analyze_test(test, waits, client, assertions=()):
    spec = waits.get(test["name"])
    if spec is None:
        return None
    register = None
    if spec["register"]:
        register = _first(test, lambda text: text == spec["register"])
    else:
        advances = _events(test, lambda text: ADVANCE.match(text) is not None)
        # PendingNameConflicts starts the 1 s wait immediately after adding
        # the service; the log line is the AdvanceTime itself at 22.000.
        for event in advances:
            parsed = ADVANCE.match(event["text"])
            duration = int(parsed.group(1)) * 1000 + int(parsed.group(2))
            if duration == spec["first_wait_ms"] and event["time_ms"] == 22000:
                register = event
                break
    first_key = _first(test, lambda text: REGISTER_KEY.match(text) is not None)
    first_host = _first(test, lambda text: REGISTER_HOST.match(text) is not None)
    first_service = _first(test, lambda text: REGISTER_SERVICE.match(text) is not None)
    timeouts = _events(test, lambda text: CALLBACK.match(text) is not None
                       and CALLBACK.match(text).group(1) == "ResponseTimeout")
    callbacks = _events(test, lambda text: CALLBACK.match(text) is not None)
    last = test["events"][-1]["time_ms"] if test["events"] else None
    result = {
        "name": test["name"],
        "ended": test["ended"],
        "register_ms": None if register is None else register["time_ms"],
        "first_wait_ms": spec["first_wait_ms"],
        "first_key_ms": None if first_key is None else first_key["time_ms"],
        "first_host_ms": None if first_host is None else first_host["time_ms"],
        "first_service_ms": None if first_service is None else first_service["time_ms"],
        "timeouts_ms": [event["time_ms"] for event in timeouts],
        "callbacks": [
            {"time_ms": event["time_ms"],
             "error": CALLBACK.match(event["text"]).group(1)}
            for event in callbacks
        ],
        "last_ms": last,
        "jitter_evidence": "absent",
    }
    if register is not None:
        check_ms = register["time_ms"] + spec["first_wait_ms"]
        result["first_check_ms"] = check_ms
        draw = initial_jitter(test["events"], register, spec["first_wait_ms"])
        if draw is not None:
            result["first_jitter_ms"] = draw
            result["first_jitter_margin_ms"] = spec["first_wait_ms"] - draw
        if first_key is not None:
            delay = first_key["time_ms"] - register["time_ms"]
            result["first_delay_ms"] = delay
            result["first_margin_ms"] = spec["first_wait_ms"] - delay
            result["first_within_wait"] = delay <= spec["first_wait_ms"]
        else:
            observed = 0 if last is None else max(0, last - register["time_ms"])
            failed_here = any(item["test"] == test["name"] and spec["first_assert"] in item["check"]
                              for item in assertions)
            # A failed count after the wait means the advertisement was still
            # absent at check time, even if later stdout never flushed.
            if failed_here:
                observed = max(observed, spec["first_wait_ms"])
            result["first_delay_ms"] = None
            result["first_delay_lower_bound_ms"] = observed
            result["first_margin_ms"] = None
            result["first_within_wait"] = False
            result["wait_finished_in_trace"] = (
                (last is not None and last >= check_ms) or failed_here)
    if test["name"] == "TestSrpAdvProxyReplacedEntries" and register is not None:
        retry_wait = spec.get("retry_wait_ms", 2000)
        retry_check = register["time_ms"] + spec["first_wait_ms"] + retry_wait
        result["retry_wait_ms"] = retry_wait
        result["retry_check_ms"] = retry_check
        result["min_retry_wait_ms"] = client["min_retry_wait_ms"]
        if first_key is not None and timeouts:
            timeout = timeouts[0]["time_ms"]
            result["timeout_after_first_ms"] = timeout - first_key["time_ms"]
            result["timeout_matches_min_retry"] = (
                timeout - first_key["time_ms"] == client["min_retry_wait_ms"])
            result["remaining_after_timeout_ms"] = retry_check - timeout
            if result["first_within_wait"] and result["timeout_matches_min_retry"]:
                retry_draw = retry_jitter(test["events"], timeouts[0], result["first_check_ms"], retry_wait)
                if retry_draw is not None:
                    result["retry_jitter_ms"] = retry_draw
                    result["retry_jitter_margin_ms"] = retry_check - timeout - retry_draw
            result["remaining_vs_default_jitter_max_ms"] = (
                client["max_tx_jitter_default_ms"] - (retry_check - timeout))
        later_keys = [event["time_ms"] for event in _events(
            test, lambda text: REGISTER_KEY.match(text) is not None)
            if first_key is not None and event["time_ms"] > first_key["time_ms"]
            and event["time_ms"] <= retry_check]
        result["later_key_before_retry_check_ms"] = later_keys
    delay = result.get("first_delay_ms")
    bound = result.get("first_delay_lower_bound_ms")
    measured = delay if delay is not None else bound
    if measured is not None:
        # A lower bound can prove a maximum was exceeded. It cannot prove
        # the delay stayed inside that maximum.
        if delay is not None or measured > client["max_tx_jitter_default_ms"]:
            result["exceeds_default_jitter_max"] = measured > client["max_tx_jitter_default_ms"]
        if delay is not None or measured > client["max_tx_jitter_reboot_ms"]:
            result["exceeds_reboot_jitter_max"] = measured > client["max_tx_jitter_reboot_ms"]
    return result


def analyze_trace(text, source=None):
    parsed = parse_trace(text)
    source = source or {
        "client": dict(DEFAULT_CLIENT),
        "waits": {name: dict(spec) for name, spec in DEFAULT_WAITS.items()},
        "source_default_log_level": None,
        "openthread": None,
    }
    scenarios = []
    for test in parsed["tests"]:
        analyzed = analyze_test(test, source["waits"], source["client"], parsed["assertions"])
        if analyzed:
            analyzed["jitter_draws_ms"] = [int(m[1]) for e in test["events"]
                                           if (m := JITTER_DRAW.search(e["text"]))]
            if analyzed["jitter_draws_ms"]:
                analyzed["jitter_evidence"] = "logged"
            scenarios.append(analyzed)
    findings = []
    for scenario in scenarios:
        failed_here = [item for item in parsed["assertions"]
                       if item["test"] == scenario["name"]]
        if scenario.get("first_key_ms") is None and scenario.get("wait_finished_in_trace"):
            findings.append({
                "test": scenario["name"],
                "kind": "first_advertisement_missing",
                "wait_ms": scenario["first_wait_ms"],
                "observed_lower_bound_ms": scenario.get("first_delay_lower_bound_ms"),
                "last_ms": scenario.get("last_ms"),
                "check_ms": scenario.get("first_check_ms"),
            })
        if scenario.get("first_jitter_margin_ms", 0) < 0:
            findings.append({
                "test": scenario["name"],
                "kind": "initial_jitter_exceeds_wait",
                "overrun_ms": -scenario["first_jitter_margin_ms"],
                "check_ms": scenario["first_check_ms"],
            })
        if scenario.get("retry_jitter_margin_ms", 0) < 0:
            findings.append({
                "test": scenario["name"],
                "kind": "retry_jitter_exceeds_wait",
                "overrun_ms": -scenario["retry_jitter_margin_ms"],
                "check_ms": scenario["retry_check_ms"],
            })
        remaining = scenario.get("remaining_after_timeout_ms")
        if remaining is not None and remaining < source["client"]["max_tx_jitter_default_ms"]:
            findings.append({
                "test": scenario["name"],
                "kind": "retry_window_shorter_than_default_jitter_max",
                "timeout_ms": scenario["timeouts_ms"][0],
                "retry_check_ms": scenario["retry_check_ms"],
                "remaining_ms": remaining,
                "default_jitter_max_ms": source["client"]["max_tx_jitter_default_ms"],
                "assertion_failed": any(
                    item["test"] == scenario["name"] for item in parsed["assertions"]),
            })
        if scenario["name"] == "TestSrpAdvProxyReplacedEntries" and any(
                source["waits"][scenario["name"]]["retry_assert"] in item["check"] for item in failed_here):
            if scenario.get("first_within_wait") and scenario.get("timeouts_ms"):
                findings.append({
                    "test": scenario["name"],
                    "kind": "retry_count_mismatch",
                    "first_delay_ms": scenario.get("first_delay_ms"),
                    "first_margin_ms": scenario.get("first_margin_ms"),
                    "timeout_after_first_ms": scenario.get("timeout_after_first_ms"),
                    "remaining_after_timeout_ms": remaining,
                })
    return {
        "passed": parsed["passed"],
        "complete": parsed["complete"],
        "assertions": parsed["assertions"],
        "jitter_logs": parsed["jitter_logs"],
        "jitter_measured": any(JITTER_DRAW.search(e["text"]) for e in parsed["jitter_logs"]),
        "source": {
            "openthread": source.get("openthread"),
            "source_default_log_level": source.get("source_default_log_level"),
            "client": source["client"],
            "waits": {name: {
                "first_wait_ms": spec["first_wait_ms"],
                "retry_wait_ms": spec.get("retry_wait_ms"),
            } for name, spec in source["waits"].items()},
        },
        "scenarios": scenarios,
        "findings": findings,
        "limits": [
            "Simulation traces omit client jitter unless INFO logs are present.",
            "A missing DNS-SD registration bounds the first advertisement delay from below.",
            "ReplacedEntries retry advertisements can reuse outstanding DNS-SD requests, so a second RegisterKey is not required.",
            "mAdvTotal is not printed; a failed count is known only from the assertion line.",
        ],
    }


def format_report(report, path=None):
    lines = []
    if path:
        lines.append(f"trace {path}")
    lines.append("passed " + ("yes" if report["passed"] else "no"))
    lines.append("complete " + ("yes" if report["complete"] else "no"))
    lines.append("jitter_logs " + str(len(report["jitter_logs"])))
    if report["source"].get("openthread"):
        lines.append("openthread " + report["source"]["openthread"])
    if report["source"].get("source_default_log_level"):
        lines.append("source_default_log_level " + report["source"]["source_default_log_level"])
    client = report["source"]["client"]
    lines.append(
        "client_jitter_ms min={min_tx_jitter_ms} default_max={max_tx_jitter_default_ms} "
        "reboot_max={max_tx_jitter_reboot_ms} server_start_max={max_tx_jitter_server_start_ms} "
        "slaac_add_max={max_tx_jitter_slaac_add_ms} min_retry={min_retry_wait_ms}".format(**client))
    for assertion in report["assertions"]:
        lines.append("assertion " + assertion["text"])
    for scenario in report["scenarios"]:
        lines.append(scenario["name"])
        for key in (
            "register_ms", "first_wait_ms", "first_check_ms", "first_key_ms",
            "first_jitter_ms", "first_jitter_margin_ms",
            "first_delay_ms", "first_delay_lower_bound_ms", "first_margin_ms",
            "first_within_wait", "timeouts_ms", "timeout_after_first_ms",
            "timeout_matches_min_retry", "retry_check_ms",
            "remaining_after_timeout_ms", "retry_jitter_ms", "retry_jitter_margin_ms",
            "exceeds_default_jitter_max",
            "exceeds_reboot_jitter_max", "ended", "last_ms", "jitter_evidence", "jitter_draws_ms",
        ):
            if key in scenario:
                lines.append(f"  {key}={scenario[key]}")
    for finding in report["findings"]:
        detail = " ".join(f"{key}={value}" for key, value in finding.items())
        lines.append("finding " + detail)
    lines.append("jitter_measured " + ("yes" if report["jitter_measured"] else "no"))
    for limit in report["limits"]:
        lines.append("limit " + limit)
    return "\n".join(lines) + "\n"


def load_source(cmake_cache=None, ot_root=None):
    if ot_root is None and cmake_cache is not None:
        ot_root = openthread_from_cache(cmake_cache)
    if ot_root is None:
        default_cache = ROOT / "build-s3/CMakeCache.txt"
        if default_cache.is_file():
            try:
                ot_root = openthread_from_cache(default_cache)
            except ValueError:
                ot_root = None
        if ot_root is None:
            ot_cache = ROOT / "build-ot-srp/CMakeCache.txt"
            if ot_cache.is_file():
                try:
                    ot_root = openthread_from_cache(ot_cache)
                except ValueError:
                    ot_root = None
    if ot_root is None:
        return None
    return load_source_constants(ot_root)


def initial_overrun(report):
    """Select only an observed initial draw at the failed one-second check."""
    if report["passed"] or len(report["assertions"]) != 1:
        return None
    failure, = report["assertions"]
    name = failure["test"]
    spec = DEFAULT_WAITS.get(name)
    if (not spec or spec["first_wait_ms"] != 1000
            or failure["check"] != f'VerifyOrQuit({spec["first_assert"]})'):
        return None
    matches = [s for s in report["scenarios"] if s["name"] == name]
    if len(matches) != 1:
        return None
    row = matches[0]
    draw = row.get("first_jitter_ms")
    if (not row["ended"] and row.get("first_wait_ms") == 1000
            and all(row.get(key) is None for key in ("first_key_ms", "first_host_ms", "first_service_ms"))
            and draw is not None and 1000 < draw <= 10000):
        return draw
    return None


def replay_initial(report, binary):
    delay = initial_overrun(report)
    if delay is None:
        return
    run = subprocess.run([binary, "--first-ms", str(delay)], stdout=subprocess.PIPE, text=True)
    lines = run.stdout.splitlines()
    if (run.returncode or lines.count(f"controlled send={delay} ms deadline=1000 ms late=1") != 1
            or lines.count(f"PASS  startup pending at {delay} ms, both conflicts rejected, "
                           "registration and removal confirmed") != 1):
        raise ValueError(f"controlled startup failed at {delay} ms")
    print(f"Controlled replay only: first send at {delay} ms, both conflicts rejected, "
          "registration and removal confirmed. Original assertion failed.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", nargs="+", type=Path)
    parser.add_argument("--cmake-cache", type=Path)
    parser.add_argument("--openthread", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--replay-initial", type=Path, metavar="OPENBR_STARTUP_BOUNDARY",
                        help="replay measured first-send overruns in the standalone host simulator")
    args = parser.parse_args(argv)
    if args.json and args.replay_initial:
        parser.error("use --replay-initial with text output")
    source = load_source(args.cmake_cache, args.openthread)
    reports = []
    for path in args.traces:
        report = analyze_trace(path.read_text(errors="replace"), source)
        report["path"] = str(path)
        reports.append(report)
    if args.json:
        print(json.dumps(reports if len(reports) > 1 else reports[0], indent=2))
    else:
        for report in reports:
            print(format_report(report, report["path"]), end="")
            if args.replay_initial:
                replay_initial(report, args.replay_initial)
    failed = any(not report["passed"] for report in reports)
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        raise SystemExit(f"Cannot analyze SRP trace: {error}") from error
