// Optional isolated replay through two independent firmware/lwIP processes.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { bridge } from "./bench-bridge.mjs";

export function handoff() {
    const binary = fileURLToPath(new URL("../build-host/matter-transit", import.meta.url));
    const a = bridge(binary), b = bridge(binary);
    const start = process.hrtime.bigint();
    const elapsed = () => Number(process.hrtime.bigint() - start);
    const ms = () => Math.floor(elapsed() / 1e6);
    const events = [];
    const lost = new Map();
    let survivor = false, restored = false;
    let pending = Promise.resolve();

    // Serialize link transitions with packet processing in both directions.
    function enqueue(work) {
        pending = pending.then(work);
        pending.catch(() => {
            console.error("Firmware handoff bridge failed");
            process.exit(1);
        });
    }

    return {
        route(packet, outbound, shouldDrop, deliver) {
            enqueue(async () => {
                const router = outbound || survivor ? a : b;
                const result = await router.forward(packet, ms());
                events.push([elapsed(), router === a ? "a" : "b", result.sourceAddress, result.sourcePort,
                    result.destAddress, result.destPort, Buffer.from(result.payload).toString("hex")]);
                // Lose both first inbound datagrams *after* observing them at the wired tap.
                if (!outbound && shouldDrop(result)) {
                    assert.equal(router, b);
                    lost.set(result.sourceAddress, result);
                    if (lost.size === 2) {
                        await b.down();
                        survivor = true;
                        events.push([elapsed(), "cut"]);
                        for (const probe of lost.values()) await b.forward(probe, ms(), false);
                    }
                    return;
                }
                deliver(result);
            });
        },
        async restore() {
            await pending;
            assert.ok(survivor && !restored);
            await b.up();
            // Reinstalling the routes cannot revive either old permission.
            for (const probe of lost.values()) await b.forward(probe, ms(), false);
            await b.grant(ms());
            survivor = false;
            restored = true;
            events.push([elapsed(), "restore"]);
        },
        async check() {
            await pending;
            assert.ok(restored);
            const script = fileURLToPath(new URL("../tests/bench_capture.py", import.meta.url));
            const replay = spawnSync("python3", [script], { input: JSON.stringify(events), encoding: "utf8" });
            if (replay.status !== 0) throw new Error("Synthetic handoff capture failed verification");
            console.log(replay.stdout.trim());
        },
        async close() {
            await pending;
            await Promise.all([a.close(), b.close()]);
        },
    };
}
