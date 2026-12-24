import assert from "node:assert/strict";
import { PeerAckMissingError } from "@matter/main/protocol";
import { readOnOff } from "./bench.mjs";

// Reproduce the duration of a cold resolver gap after lwIP accepts a frame.
// This is a wall-clock impairment, not a Thread radio or an ICD emulator.
const gap = 18000;

export async function resolution({ left, right, primary, secondary, paths, until, sleep, host }, loseReturn) {
    const changes = [], sends = [];
    const changed = value => changes.push(value);
    const isOn = () => right.light.state.onOff.onOff;
    let initial, start, replies = 0, fresh = 0;
    assert.ok(primary.idle() && secondary.idle());
    paths.use(secondary, secondary);
    right.light.events.onOff.onOff$Changed.on(changed);
    paths.intercept(({ packet, frame, counts }) => {
        const outgoing = packet.sourceAddress === host;
        if ((outgoing ? packet.destAddress : packet.sourceAddress) !== right.ip) return false;
        assert.equal(counts, secondary.counts);
        if (!initial) {
            assert.ok(outgoing);
            initial = frame;
            start = performance.now();
        }
        const elapsed = performance.now() - start;
        if (outgoing && frame === initial) {
            assert.ok(elapsed < gap, "old invoke resurfaced after the outage");
            sends.push(Math.round(elapsed));
        }
        if (elapsed < gap) {
            if (outgoing) assert.ok(frame === initial, "unexpected second exchange during the outage");
            else replies++;
            return outgoing !== loseReturn;
        }
        if (outgoing) fresh++;
        return false;
    });
    try {
        const invoke = right.remote.act(a => a.onOff.on()).then(
            () => ({ success: true }),
            error => ({ error, elapsed: Math.round(performance.now() - start) }),
        );
        await until(() => sends.length > 0);
        await left.remote.act(a => a.onOff.on());
        await until(() => left.light.state.onOff.onOff && left.remote.state.onOff.onOff);
        assert.ok(performance.now() - start < gap, "unaffected light did not respond during the outage");
        const result = await invoke;
        assert.ok(result.error instanceof PeerAckMissingError, "expected SDK acknowledgement failure");
        assert.ok(result.elapsed < gap);
        while (performance.now() - start < gap) await sleep(Math.ceil(gap - (performance.now() - start)));
        assert.equal(sends.length, 5);
        assert.ok(sends.at(-1) < result.elapsed);
        assert.equal(replies > 0, loseReturn);
        assert.equal(isOn(), loseReturn);
        assert.deepEqual(changes, loseReturn ? [true] : []);
        assert.equal(right.remote.state.onOff.onOff, false, "cached state unexpectedly confirmed the command");

        // Resolve the ambiguity with a fresh wire read before any new actuation.
        const before = fresh;
        assert.equal(await readOnOff(right.peer, right.remote.number), loseReturn);
        assert.ok(fresh > before);
        assert.deepEqual(changes, loseReturn ? [true] : []);
        if (!loseReturn) await right.remote.act(a => a.onOff.on());
        await until(() => isOn() && right.remote.state.onOff.onOff);
        assert.deepEqual(changes, [true]);
        await right.remote.act(a => a.onOff.off());
        await until(() => !isOn() && !right.remote.state.onOff.onOff);
        assert.equal(await readOnOff(right.peer, right.remote.number), false);
        await sleep(600);
        assert.deepEqual(changes, [true, false]);
        assert.ok(left.light.state.onOff.onOff && left.remote.state.onOff.onOff);
        for (const { dev, peer } of [left, right]) {
            assert.ok(dev.lifecycle.isCommissioned && await peer.act(a => a.network.subscriptionActive));
        }
        assert.ok(primary.idle() && secondary.idle());
        console.log("PASS  simulated Matter loss", JSON.stringify({
            lost: loseReturn ? "replies" : "requests", gap_ms: gap, sends_ms: sends,
            missing_ack_ms: result.elapsed, read_on: loseReturn, transitions: changes.length,
        }));
    } finally {
        paths.intercept(undefined);
        right.light.events.onOff.onOff$Changed.off(changed);
    }
}
