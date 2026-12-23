// Optional isolated replay through two independent firmware/lwIP processes.
import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { MessageCodec, SessionType, UNICAST_UNSECURE_SESSION_ID } from "@matter/main/protocol";
import { SECURE_CHANNEL_PROTOCOL_ID, SecureMessageType } from "@matter/main/types";
import { bridge } from "./bench-bridge.mjs";

// Check-In uses an unsecured unicast exchange with a protected application
// payload. Identify the wire message here. The controller authenticates it.
function checkInPaths(events, config) {
    const paths = ["b", "a", "b"];
    const seen = new Set(), bodies = new Set();
    let phase = 0;
    for (const [, via, src, sport, dst, dport, hex] of events) {
        if (via === "cut" || via === "restore") {
            assert.equal(via, phase === 0 ? "cut" : "restore");
            ++phase;
            continue;
        }
        const packet = MessageCodec.decodePacket(Buffer.from(hex, "hex"));
        if (packet.header.sessionType !== SessionType.Unicast ||
            packet.header.sessionId !== UNICAST_UNSECURE_SESSION_ID) continue;
        const { payloadHeader, payload } = MessageCodec.decodePayload(packet);
        if (payloadHeader.protocolId !== SECURE_CHANNEL_PROTOCOL_ID ||
            payloadHeader.messageType !== SecureMessageType.IcdCheckInMessage) continue;
        assert.ok(payloadHeader.isInitiatorMessage && !payloadHeader.requiresAck);
        assert.ok(src === config.sleepy.address && sport === 5540 && dst === config.controller && dport === config.port);
        assert.equal(via, paths[phase]);
        // A replay with a new exchange header cannot establish a fresh wake.
        // Pinned encodeIcd includes nonce, counter, active-mode threshold and MIC.
        assert.equal(payload.byteLength, 13 + 4 + 2 + 16);
        const body = Buffer.from(payload).toString("hex");
        if (!bodies.has(body)) seen.add(phase);
        bodies.add(body);
    }
    assert.equal(phase, 2);
    assert.equal(seen.size, 3, "Missing distinct LIT Check-In before, during or after handoff");
}

export function handoff() {
    const binary = fileURLToPath(new URL("../build-host/matter-transit", import.meta.url));
    const a = bridge(binary), b = bridge(binary);
    const epochMs = Date.now();
    const start = process.hrtime.bigint();
    const elapsed = () => Number(process.hrtime.bigint() - start);
    const ms = () => Math.floor(elapsed() / 1e6);
    const stamp = () => {
        const ns = elapsed();
        assert.ok(Math.abs(Date.now() - epochMs - ns / 1e6) < 3);
        return ns;
    };
    const repeats = new Map();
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
                events.push([stamp(), router === a ? "a" : "b", result.sourceAddress, result.sourcePort,
                    result.destAddress, result.destPort, Buffer.from(result.payload).toString("hex")]);
                // Lose both first inbound datagrams *after* observing them at the wired tap.
                if (!outbound && shouldDrop(result)) {
                    assert.equal(router, b);
                    lost.set(result.sourceAddress, result);
                    if (lost.size === 2) {
                        await delay(5);
                        await b.down();
                        survivor = true;
                        events.push([stamp(), "cut"]);
                        for (const probe of lost.values()) await b.forward(probe, ms(), false);
                    }
                    return;
                }
                // Make survivor delivery observably later than capture even
                // with the controller's millisecond timestamp resolution.
                if (!outbound && survivor) {
                    const peer = result.sourceAddress;
                    if (!repeats.has(peer) && lost.has(peer) &&
                        Buffer.from(result.payload).equals(Buffer.from(lost.get(peer).payload)))
                        repeats.set(peer, events.at(-1)[0]);
                    await delay(5);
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
            events.push([stamp(), "restore"]);
        },
        async check(watch, config, { requireCheckIn = false } = {}) {
            await pending;
            assert.ok(restored);
            if (requireCheckIn) checkInPaths(events, config);
            assert.equal(repeats.size, 2);
            for (const state of watch[1].states) {
                const ns = repeats.get(config[state.role].address);
                assert.ok(ns < (state.changed_ms - epochMs) * 1e6);
            }
            const script = fileURLToPath(new URL("../tests/bench_capture.py", import.meta.url));
            const replay = spawnSync("python3", [script], { input: JSON.stringify({ epochMs, events, watch }), encoding: "utf8" });
            if (replay.status !== 0) throw new Error("Synthetic handoff capture failed verification");
            console.log(replay.stdout.trim());
        },
        async close() {
            await pending;
            await Promise.all([a.close(), b.close()]);
        },
    };
}
