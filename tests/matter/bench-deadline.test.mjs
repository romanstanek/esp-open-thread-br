import assert from "node:assert/strict";
import { test } from "node:test";
import { processDeadline } from "./bench-deadline.mjs";

test("setup expires at 180 seconds and a late ready cannot rearm it", t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    let failures = 0;
    const deadline = processDeadline(() => failures++);
    t.mock.timers.tick(179_999);
    assert.equal(failures, 0);
    t.mock.timers.tick(1);
    assert.equal(failures, 1);
    deadline.ready();
    t.mock.timers.tick(120_000);
    assert.equal(failures, 1);
});

test("slow setup leaves a full 90-second watch and 30 seconds for teardown exactly once", t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    let failures = 0;
    const deadline = processDeadline(() => failures++);
    t.mock.timers.tick(95_000);
    deadline.ready();
    t.mock.timers.tick(90_000);
    assert.equal(failures, 0);
    deadline.ready();
    t.mock.timers.tick(29_999);
    assert.equal(failures, 0);
    t.mock.timers.tick(1);
    assert.equal(failures, 1);
});

test("close cancels either phase and ignores callbacks already queued", t => {
    const queued = [];
    t.mock.method(globalThis, "setTimeout", callback => queued.push(callback));
    const cleared = t.mock.method(globalThis, "clearTimeout", () => {});
    const unexpected = () => assert.fail("stale watchdog fired");
    const setup = processDeadline(unexpected);
    setup.close();
    setup.ready();
    assert.equal(queued.length, 1);
    queued[0]();
    const watch = processDeadline(unexpected);
    watch.ready();
    queued[1]();
    watch.close();
    queued[2]();
    watch.ready();
    assert.equal(queued.length, 3);
    assert.deepEqual(cleared.mock.calls.map(call => call.arguments[0]), [1, 2, 3]);
});
