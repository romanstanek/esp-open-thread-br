"""Isolated timed-radio experiment. Run with build-ot-radio [--sweep] after test-return-path."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from pathlib import Path
import re
import shlex
from statistics import median
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent


def instrument(build, temp, commands, suffix, digest, changes, *, header="nexus_reply.hpp"):
    cmd, = [shlex.split(c) for c in commands if c.endswith(suffix) and " -c " in c]
    source = build / cmd[-1]
    data = source.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"unexpected OpenThread source {suffix}")
    module = {"/core/net/icmp6.cpp": "echo_reply", "/core/thread/mesh_forwarder.cpp": "frag_timeouts"}.get(suffix)
    if module:
        # Exercise the firmware generator before adding the independent
        # test probes and allocator fault in this disposable target.
        script = temp / "generate.cmake"
        script.write_text('include("${MODULE}")\nopenbr_' + module + '("${INPUT}" "${OUTPUT}")\n')
        generated = temp / (module + ".cpp")
        subprocess.run(["cmake", f"-DMODULE={HERE.parent}/boards/{module}.cmake", f"-DINPUT={source}",
                        f"-DOUTPUT={generated}", "-P", script], check=True)
        data = generated.read_bytes()
    code = data.decode().replace('#include "instance/instance.hpp"',
                                 f'#include "instance/instance.hpp"\n#include "{header}"')
    for old, new in changes:
        if code.count(old) != 1:
            raise ValueError(f"unexpected layout in {suffix}")
        code = code.replace(old, new)
    copy = temp / source.name
    copy.write_text(code)
    obj = copy.with_suffix(".o")
    subprocess.run(cmd[:cmd.index("-MD")] + ["-I" + str(source.parent), "-I" + str(HERE),
                                            "-c", copy, "-o", obj], cwd=build, check=True)
    return obj


def instrument_reply(build, temp, commands):
    """Observe IPv6 submission. Inject failures only for the targeted reply."""
    changes = (
        ("    char outcome = 's';",
         """    char outcome = 's';
    Error allocation;
    const bool watched = intervalReply.Match(&GetInstance(), aRequestHeader.GetSequence());
    if (watched) ++intervalReply.entered;"""),
        ("    if (Get<Ip6>().NewMessage(replyMessage) != kErrorNone)\n    {",
         """    if (watched)
    {
        ++intervalReply.allocations;
        intervalReply.allocating = true;
    }
    allocation = Get<Ip6>().NewMessage(replyMessage);
    if (watched) intervalReply.allocating = false;
    if (allocation != kErrorNone)
    {
        if (watched) ++intervalReply.failures;"""),
        ("error = replyMessage->AppendBytes(&replyHeader, Header::kDataFieldOffset)",
         "error = watched && intervalReply.fault == 7 ? kErrorNoBufs : "
         "replyMessage->AppendBytes(&replyHeader, Header::kDataFieldOffset)"),
        ("    SuccessOrExit(error = Get<Ip6>().SendDatagram(replyMessage.PassOwnership(), replyMessageInfo, kProtoIcmp6));",
         """    error = watched && intervalReply.fault == 8 ? kErrorNoRoute :
            Get<Ip6>().SendDatagram(replyMessage.PassOwnership(), replyMessageInfo, kProtoIcmp6);
    if (watched)
    {
        if (intervalReply.fault != 8) ++intervalReply.submitted;
        if (error == kErrorNone) ++intervalReply.accepted;
    }
    SuccessOrExit(error);"""))
    icmp = instrument(build, temp, commands, "/core/net/icmp6.cpp",
                      "f90c0510fe187df6db236d2469f0e455c8655611bbed1bd5aef2580fd8bbd401", changes)
    alloc = "static_cast<Buffer *>(Heap::CAlloc(1, sizeof(Buffer)))"
    pool = instrument(build, temp, commands, "/core/common/message.cpp",
                      "b6c70c86e3c4d48b77bbebefcb607a3766a7c0987f2bd0a8adefecdf321323f1",
                      [(alloc, f"(intervalReply.Deny(&GetInstance()) ? nullptr : {alloc})")])
    return icmp, pool


def compile_trial(build, temp, *, interval=False, fragments=None):
    # Reuse the existing two lwIP instances and pinned libraries. Compile only
    # a disposable variant of the fixture, never change the shared Ninja tree.
    commands = subprocess.check_output(["ninja", "-C", build, "-t", "commands", "openbr-stop-path"],
                                       text=True).splitlines()
    compile_cmd, = [shlex.split(c) for c in commands if c.endswith(" -c " + str(HERE / "stop_path.cpp"))]
    link = shlex.split(commands[-1])
    if link[:2] != [":", "&&"] or link[-2:] != ["&&", ":"] or link[link.index("-o")+1] != "openbr-stop-path":
        raise ValueError("expected a plain Ninja link command for openbr-stop-path")
    link = link[2:-2]
    obj, = [arg for arg in link if arg.endswith("/stop_path.cpp.o")]
    link[link.index(obj)] = temp / "trial.o"
    link[link.index("-o")+1] = temp / "trial"
    code = (HERE / "mesh_load.hpp").read_text()
    patches = (
        ('#include "mesh_cut.hpp"', '#include "mesh_cut.hpp"\n#include "nexus_fade.hpp"', 1),
        ("round < 10;", "round < 2;", 1),
        ("MeshPing forward, reverse;", "MeshPing forward, reverse; NexusFade fade{};", 1),
        ("forward.Start(src, dst);", "fade.Start(sim, src, dst, forward, round);", 3),
        ("forward.Check();", "fade.Check(sim, forward, round, a, b, aCounts, bCounts);", 1),
        ("aCounts.requests == 10 && aCounts.replies == 10 && bCounts.requests == 10 && bCounts.replies == 10",
         "aCounts.replies == 2 && bCounts.requests == 2 && wired == 8", 1),
    )
    if interval:
        pos = link.index(temp / "trial.o")
        link[pos:pos] = instrument_reply(build, temp, commands)
        code = '''#include "nexus_reply.hpp"
extern "C" void lab_echo_outcome(otInstance *instance, uint16_t seq, char outcome)
{
    if (intervalReply.Match(instance, seq))
    {
        VerifyOrQuit(!intervalReply.outcome);
        intervalReply.outcome = outcome;
    }
}
''' + code
        marker = "    for (unsigned round = 0; round < 10; ++round)"
        patches = (patches[0], (marker, '#include "nexus_interval.inc"\n' + marker, 1))
    elif fragments is not None:
        pos = link.index(temp / "trial.o")
        link[pos:pos] = fragments(build, temp, commands)
        marker = "    for (unsigned round = 0; round < 10; ++round)"
        patches = (('#include "mesh_cut.hpp"', '#include "mesh_cut.hpp"\n#include "fragment_loss.hpp"', 1),
                   (marker, '    return FragmentLoss(sim, right[0]);\n' + marker, 1))
    for old, new, count in patches:
        if code.count(old) != count:
            raise ValueError(f"mesh load fixture changed at {old}")
        code = code.replace(old, new)
    (temp / "mesh_load.hpp").write_text(code)
    source = temp / "stop_path.cpp"
    source.write_bytes((HERE / "stop_path.cpp").read_bytes())
    subprocess.run(compile_cmd[:compile_cmd.index("-MD")] +
                   ["-I" + str(HERE), "-c", source, "-o", temp / "trial.o"], cwd=build, check=True)
    subprocess.run(link, cwd=build, check=True)


def trial(temp, mode, reply, duration, seed, offset):
    run = subprocess.run([temp / "trial", "--mesh-load", "same", mode, "b-first"], cwd=temp,
                         env=dict(os.environ, OT_NEXUS_SEED=str(seed), FADE_REPLY=str(reply),
                                  FADE_DURATION=str(duration), FADE_OFFSET=str(offset)), text=True, timeout=30,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    rows = re.findall(r"^fade hits=(\d+) success=([01]) rtt=(\d+) "
                      r"request_a=([01]) reply_b=([01]) expired_a=([01]) expired_b=([01])$", run.stdout, re.M)
    end = re.search(rf"load_result same {mode} b-first wired=8 retries=\d+ cca=\d+ expired=(\d+)\n\Z", run.stdout)
    if run.returncode or len(rows) != 1 or not end:
        raise ValueError(f"{seed=} {mode=} {reply=} {duration=} {run.stdout[-500:]}")
    hits, success, rtt, request_a, reply_b, expired_a, expired_b = map(int, rows[0])
    expired = int(end[1])
    unexpected_drop = hits and (not duration or (offset and mode != "overlap"))
    if (reply_b != success or request_a != (success or reply) or expired_a != request_a - reply_b
            or expired_b != 1 - request_a or expired != expired_a + expired_b
            or (not success and not hits) or unexpected_drop):
        raise ValueError(f"inconsistent delivery {seed=} {mode=} {duration=} {reply=} {rows=} {expired=}")
    return hits, success, rtt, expired_a, expired_b


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    parser.add_argument("--offset", type=int, choices=(0, 70), default=70,
                        help="start impairment this many ms after mesh dispatch")
    args = parser.parse_args()
    seeds = range(1, 101) if args.sweep else (1, 2, 18)
    with TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=3) as pool:
        temp = Path(directory)
        compile_trial(args.build.resolve(), temp)
        for duration in (0, 80, 180, 300):
            for reply in range(2 if duration else 1):
                for mode in ("serial", "after", "overlap"):
                    rows = list(pool.map(lambda seed: trial(temp, mode, reply, duration, seed, args.offset), seeds))
                    times = [rtt for _, ok, rtt, *_ in rows if ok]
                    misses = len(rows) - len(times)
                    print(mode, "reply" if reply else "request", duration, "ms",
                          "affected", sum(bool(hits) for hits, *_ in rows), "misses", misses,
                          "direct expiries A/B", sum(r[3] for r in rows), sum(r[4] for r in rows),
                          "median successful ms", median(times) if times else "-", flush=True)
                    if args.offset and mode == "overlap" and duration == 180 and not 0 < misses < len(rows):
                        raise ValueError("expected both delivery and loss in the partial overlap control")
                    if not args.offset and mode != "overlap" and duration:
                        if not all(hits for hits, *_ in rows) or misses != (len(rows) if duration >= 180 else 0):
                            raise ValueError("unexpected retry outcome at dispatch in the serial controls")
    print(f"PASS  {len(seeds)} seeds, eight wired replies and next reverse mesh probe intact in each trial")


if __name__ == "__main__":
    main()
