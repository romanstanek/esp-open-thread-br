import assert from "node:assert/strict";

// Simulate an indirect queue after lwIP output. Matter's own MRP timers
// generate the retries. A poll here is a delivery gate, with no radio model.
export async function delayed({ left, right, primary, secondary, paths, until, sleep, traffic, host }) {
    const changes = [];
    const record = value => changes.push(value);
    const queue = [];
    let parent = primary;
    let command;
    paths.use(primary, secondary);
    right.light.events.onOff.onOff$Changed.on(record);
    paths.intercept(({ packet, frame, deliver, counts }) => {
        if (packet.sourceAddress !== host || packet.destAddress !== right.ip) return false;
        assert.equal(counts, parent.counts);
        command ??= frame;
        assert.ok(frame === command, "expected a byte-identical retry while the second lamp sleeps");
        queue.push(deliver);
        return true;
    });
    try {
        // Toggle is deliberately non-idempotent. A duplicate application would
        // switch the light off again, even if the controller missed the report.
        const toggle = right.remote.act(a => a.onOff.toggle());
        await until(() => queue.length > 0);
        await left.remote.act(a => a.onOff.on());
        await until(() => left.light.state.onOff.onOff && left.remote.state.onOff.onOff);
        assert.deepEqual(changes, []);
        assert.equal(right.light.state.onOff.onOff, false);

        // Losing the first path loses its queued copy too. Deliver only real
        // controller retransmissions that crossed the surviving router.
        await until(() => primary.idle() && secondary.idle());
        queue.length = 0;
        parent = secondary;
        paths.use(secondary, secondary);
        await until(() => queue.length >= 2);
        assert.deepEqual(changes, []);
        assert.equal(right.light.state.onOff.onOff, false);
        paths.intercept(undefined);
        for (const deliver of queue.splice(0)) deliver();
        await toggle;
        await until(() => right.light.state.onOff.onOff && right.remote.state.onOff.onOff);
        await sleep(600);
        assert.deepEqual(changes, [true]);

        traffic.length = 0;
        await right.light.set({ onOff: { onOff: false } });
        await until(() => !right.remote.state.onOff.onOff);
        assert.equal(traffic.find(event => event.ip === right.ip)?.wired, false,
            "local change must reach the controller without a read");
        assert.deepEqual(changes, [true, false]);
        assert.ok(left.light.state.onOff.onOff && left.remote.state.onOff.onOff);
        for (const { dev, peer } of [left, right]) {
            assert.ok(dev.lifecycle.isCommissioned && await peer.act(a => a.network.subscriptionActive));
        }
        await sleep(600);
        assert.ok(primary.idle() && secondary.idle());
        console.log("Delayed delivery passed. The first lamp stayed controllable, two retries produced one Toggle on poll, and both subscriptions survived.");
    } finally {
        paths.intercept(undefined);
        right.light.events.onOff.onOff$Changed.off(record);
    }
}
