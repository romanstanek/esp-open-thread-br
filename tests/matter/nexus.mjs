// Bridge the five encrypted group trials to a single Nexus simulation.
// Keep payloads and simulator chatter out of assertion errors and CI logs.
import { spawn } from "node:child_process";
import { isAbsolute } from "node:path";
import { createInterface } from "node:readline";

const masks = [1, 3, 0, 3, 2];
const success = "PASS  multicast payloads crossed MPL and sleepy polling";

export async function nexus(address) {
    const executable = process.env.OPENBR_MLR;
    if (!executable || !isAbsolute(executable)) throw new Error("OPENBR_MLR must be an absolute path");
    const child = spawn(executable, ["--matter", address], { stdio: ["pipe", "pipe", "ignore"] });
    const timings = [], rearmed = [];
    let takeover, restored;
    let step = 0, pending, failure, passed = false, closing = false, exited = false;

    function fail(reason) {
        failure ??= new Error(reason);
        if (pending) {
            clearTimeout(pending.timer);
            pending.reject(failure);
            pending = undefined;
        }
        if (!exited) child.kill("SIGKILL");
        return failure;
    }

    const finished = new Promise(resolve => child.once("close", code => {
        exited = true;
        if (code !== 0 || !passed || pending) fail("Nexus ended without a successful trial");
        resolve();
    }));
    child.on("error", () => fail("Nexus process error"));
    child.stdin.on("error", () => fail("Nexus input error"));
    const lines = createInterface({ input: child.stdout });
    lines.on("error", () => fail("Nexus output error"));
    lines.on("line", line => {
        if (failure) return;
        if (line === success) {
            if (passed || step !== masks.length) fail("Unexpected Nexus completion");
            else passed = true;
            return;
        }
        const timing = /^(takeover|restored) ms=(\d+)$/.exec(line);
        if (timing) {
            const ms = Number(timing[2]);
            if (timing[1] === "takeover" && step === 3 && takeover === undefined && ms >= 20000 && ms <= 421000) takeover = ms;
            else if (timing[1] === "restored" && step === 4 && restored === undefined && ms > 0 && ms <= 200000) restored = ms;
            else fail("Invalid Nexus takeover or restoration time");
            return;
        }
        const permission = /^permission step=([34]) elapsed=(\d+) rearm=([01])$/.exec(line);
        if (permission) {
            const elapsed = Number(permission[2]);
            const expected = takeover + (step === 4 ? restored + 30000 : 0);
            const expired = elapsed >= 298000 && !rearmed.includes(true);
            if (Number(permission[1]) !== step || step !== rearmed.length + 3 ||
                elapsed !== expected || Boolean(Number(permission[3])) !== expired) {
                return fail("Incorrect standby permission or elapsed time");
            }
            rearmed.push(expired);
            return;
        }
        if (!/^MATTER(?:\s|$)/.test(line)) return;
        const match = /^MATTER ([0-3]) (\S+) (\S+) (\d+) (\d+)$/.exec(line);
        if (!pending || !match) return fail("Unexpected Nexus response");
        const { mask, hex, resolve, timer } = pending;
        const [, received, awake, sleepy, pollText, timeText] = match;
        const polls = Number(pollText), ms = Number(timeText);
        if (Number(received) !== mask || awake !== (mask & 1 ? hex : "-") ||
            sleepy !== (mask & 2 ? hex : "-") || !Number.isSafeInteger(polls) ||
            ((mask & 2) && polls === 0) || (mask ? ms <= 0 || ms > 20000 : ms !== 0)) {
            return fail("Invalid Nexus delivery or polling evidence");
        }
        timings.push(ms);
        clearTimeout(timer);
        pending = undefined;
        step++;
        resolve([awake, sleepy]);
    });

    return {
        async transmit(mask, hex) {
            if (failure) throw failure;
            if (closing || pending || step >= masks.length || mask !== masks[step] ||
                typeof hex !== "string" || !/^(?:[0-9a-f]{2}){1,1232}$/.test(hex)) {
                throw fail("Invalid Nexus request or trial order");
            }
            return new Promise((resolve, reject) => {
                const timer = setTimeout(() => fail("Nexus response timed out"), 30000);
                pending = { mask, hex, resolve, reject, timer };
                child.stdin.write(mask + " " + hex + "\n");
            });
        },
        async close() {
            if (!closing) {
                closing = true;
                if (step !== masks.length) fail("Incomplete Nexus trial");
                if (!exited && !failure) child.stdin.end();
            }
            let timer;
            try {
                await Promise.race([finished, new Promise((_, reject) => {
                    timer = setTimeout(() => reject(fail("Nexus shutdown timed out")), 10000);
                })]);
            } finally {
                clearTimeout(timer);
            }
            if (failure) throw failure;
            if (rearmed.length !== 2) throw new Error("Incomplete Nexus permission evidence");
            console.log("Nexus simulated milliseconds", { takeover, restored, rearmed, timings });
        },
    };
}
