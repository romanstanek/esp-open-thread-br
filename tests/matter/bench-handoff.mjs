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
function checkInBody(config, src, sport, dst, dport, bytes) {
    const packet = MessageCodec.decodePacket(bytes);
    if (packet.header.sessionType !== SessionType.Unicast ||
        packet.header.sessionId !== UNICAST_UNSECURE_SESSION_ID) return;
    const { payloadHeader, payload } = MessageCodec.decodePayload(packet);
    if (payloadHeader.protocolId !== SECURE_CHANNEL_PROTOCOL_ID ||
        payloadHeader.messageType !== SecureMessageType.IcdCheckInMessage) return;
    assert.ok(payloadHeader.isInitiatorMessage && !payloadHeader.requiresAck);
    assert.ok(src === config.sleepy.address && sport === 5540 && dst === config.controller && dport === config.port);
    // Pinned encodeIcd includes nonce, counter, active-mode threshold and MIC.
    assert.equal(payload.byteLength, 13 + 4 + 2 + 16);
    return Buffer.from(payload).toString("hex");
}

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
        const body = checkInBody(config, src, sport, dst, dport, Buffer.from(hex, "hex"));
        if (!body) continue;
        assert.equal(via, paths[phase]);
        // A replay with a new exchange header cannot establish a fresh wake.
        if (!bodies.has(body)) seen.add(phase);
        bodies.add(body);
    }
    assert.equal(phase, 2);
    assert.equal(seen.size, 3, "Missing distinct LIT Check-In before, during or after handoff");
}

export function handoff({ symmetric = false } = {}) {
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
    let survivor = false, restored = false, coldConfig, commissioning;
    const controls = [];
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
        async controlWindow(run) {
            await pending;
            assert.ok(controls.length === 0 ? survivor && !restored : controls.length === 1 && restored);
            const start = events.length;
            const rows = await run();
            await pending;
            controls.push({ start, end: events.length, rows });
        },
        async endCommissioning(rows) {
            await pending;
            assert.ok(!survivor && !restored && !commissioning && rows.length === 6);
            commissioning = { rows, events: events.splice(0) };
        },
        async cutBeforeWake(config) {
            enqueue(async () => {
                assert.ok(!survivor && !restored && !lost.size);
                assert.ok(events.some(([, via, src]) => via === "b" && src === config.sleepy.address));
                await b.down();
                coldConfig = config;
                survivor = true;
                events.push([stamp(), "cut"]);
            });
            await pending;
        },
        async checkCold() {
            await pending;
            assert.ok(coldConfig && restored && lost.size === 1);
            let phase = 0;
            const wakes = new Set();
            for (const [, via, src, sport, dst, dport, hex] of events) {
                if (via === "cut" || via === "restore") {
                    assert.equal(via, phase === 0 ? "cut" : "restore");
                    assert.equal(wakes.size, phase);
                    ++phase;
                    continue;
                }
                if (!phase || src !== coldConfig.sleepy.address) continue;
                assert.equal(via, phase === 1 ? "a" : "b");
                const body = checkInBody(coldConfig, src, sport, dst, dport, Buffer.from(hex, "hex"));
                if (body) {
                    assert.ok(!wakes.has(body));
                    wakes.add(body);
                }
            }
            assert.equal(phase, 2);
            assert.equal(wakes.size, 2);
        },
        route(packet, outbound, shouldDrop, deliver) {
            enqueue(async () => {
                const router = survivor || (outbound && !symmetric) ? a : b;
                if (coldConfig && survivor && !outbound && !lost.size) {
                    // Check the very same Check-In on the disconnected path
                    // and again after link-up before renewing its grant.
                    assert.ok(checkInBody(coldConfig, packet.sourceAddress, packet.sourcePort,
                        packet.destAddress, packet.destPort, packet.payload));
                    await b.forward(packet, ms(), false);
                    lost.set(packet.sourceAddress, packet);
                }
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
                    if (!coldConfig && !repeats.has(peer) && lost.has(peer) &&
                        Buffer.from(result.payload).equals(Buffer.from(lost.get(peer).payload)))
                        repeats.set(peer, events.at(-1)[0]);
                    await delay(5);
                }
                deliver(result);
            });
        },
        async restore() {
            enqueue(async () => {
                assert.ok(survivor && !restored);
                await b.up();
                // Reinstalling the routes cannot revive either old permission.
                for (const probe of lost.values()) await b.forward(probe, ms(), false);
                await b.grant(ms());
                survivor = false;
                restored = true;
                events.push([stamp(), "restore"]);
            });
            await pending;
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
            assert.equal(controls.length, 2);
            const replay = spawnSync("python3", [script], { input: JSON.stringify({ epochMs, events, watch, commissioning, controls, pathMode: symmetric ? "symmetric" : "split" }), encoding: "utf8" });
            if (replay.status !== 0) {
                // Locate the failing check without printing packet data or identifiers.
                const frames = [...(replay.stderr ?? "").matchAll(/File "[^"]*\/(\w+\.py)", line (\d+)/g)];
                const where = frames.map(([, file, line]) => `${file}:${line}`).join(" -> ");
                throw new Error(`Synthetic handoff capture failed verification (${where || replay.signal || replay.status})`);
            }
            console.log(replay.stdout.trim());
        },
        async close() {
            await pending;
            await Promise.all([a.close(), b.close()]);
        },
    };
}

// Keep the survivor's link up throughout the OMR change. Use traffic
// from both live peers as probes, never delivering replayed copies.
export function renumberTransit(config) {
    const binary = fileURLToPath(new URL("../build-host/matter-transit", import.meta.url));
    const a = bridge(binary), b = bridge(binary);
    const start = performance.now();
    const ms = () => Math.floor(performance.now() - start);
    const roles = ["always_on", "sleepy"];
    const samples = new Map(), passed = new Set();
    let current = structuredClone(config), moved = false, pending = Promise.resolve();

    return {
        route(packet, outbound, shouldDrop, deliver) {
            pending = pending.then(async () => {
                const address = outbound ? packet.destAddress : packet.sourceAddress;
                const role = roles.find(key => current[key].address === address);
                assert.ok(role && (outbound ? packet.sourceAddress : packet.destAddress) === current.controller);
                const router = outbound && !moved ? a : b;
                const result = await router.forward(packet, ms());
                const key = role + (outbound ? "-out" : "-in");
                if (moved) passed.add(key);
                else samples.set(key, { role, outbound, packet: structuredClone(result) });
                assert.ok(!shouldDrop?.(result));
                deliver(result);
            });
            pending.catch(() => {
                console.error("Firmware renumber transit failed");
                process.exit(1);
            });
        },
        async renumber(next) {
            pending = pending.then(async () => {
                assert.ok(!moved && samples.size === 4 && current.controller === next.controller &&
                    current.port === next.port && roles.every(role => current[role].address !== next[role].address));
                await a.down();
                const probes = [];
                for (const { role, outbound, packet } of samples.values()) {
                    await a.forward(packet, ms(), false);
                    await b.forward(packet, ms()); // old permission was live immediately before the swap
                    const field = outbound ? "destAddress" : "sourceAddress";
                    probes.push({ old: packet, fresh: { ...packet, [field]: next[role].address } });
                }
                await b.renumber();
                for (const { old, fresh } of probes) {
                    await b.forward(old, ms(), false);
                    await b.forward(fresh, ms(), false);
                }
                await b.grant(ms());
                for (const { old, fresh } of probes) {
                    await b.forward(old, ms(), false);
                    await b.forward(fresh, ms());
                }
                current = structuredClone(next);
                moved = true;
            });
            await pending;
        },
        async check() {
            await pending;
            assert.ok(moved && samples.size === 4 && passed.size === 4);
            console.log("PASS split A/B to survivor B/B, old and ungranted new Matter paths rejected");
        },
        async close() {
            try { await pending; }
            finally { await Promise.all([a.close(), b.close()]); }
        },
    };
}

// Only firmware time advances to the five-minute boundary. Matter.js and
// the simulated light keep their normal timers throughout this short trial.
export function litExpiry(config) {
    const binary = fileURLToPath(new URL("../build-host/matter-transit", import.meta.url));
    const a = bridge(binary), b = bridge(binary);
    const listening = Promise.withResolvers(), missed = Promise.withResolvers();
    let phase = "pair", pending = Promise.resolve(), lostBody, outbound = 0;
    return {
        route(packet, sending, _drop, deliver) {
            pending = pending.then(async () => {
                const router = sending ? a : b;
                if (phase === "pair") return deliver(await router.forward(packet, 0));
                if (sending) {
                    assert.equal(phase, "accepted");
                    ++outbound;
                } else if (phase !== "accepted") {
                    const body = checkInBody(config, packet.sourceAddress, packet.sourcePort,
                        packet.destAddress, packet.destPort, packet.payload);
                    assert.ok(body, "Expected the registered light's Check-In");
                    if (phase === "expired") {
                        // Probe both identical grants without delivering these copies.
                        for (const path of [a, b]) {
                            await path.forward(packet, 299999);
                            await path.forward(packet, 300000, false);
                        }
                        lostBody = body;
                        phase = "missed";
                        missed.resolve();
                        return;
                    }
                    assert.equal(phase, "wake");
                    assert.ok(body !== lostBody, "Expected a distinct second Check-In");
                    phase = "forwarded";
                }
                deliver(await router.forward(packet, 300002));
            });
            pending.catch(() => {
                console.error("LIT grant expiry bridge failed during " + phase);
                process.exit(1);
            });
        },
        signal(event) {
            if (event === "listening") {
                assert.equal(phase, "starting");
                phase = "expired";
                listening.resolve();
            } else {
                assert.equal(event, "accepted");
                assert.equal(phase, "forwarded");
                phase = "accepted";
            }
        },
        async run(command, wake, unchanged) {
            await pending;
            phase = "starting";
            const result = command();
            const early = result.then(() => { throw new Error("Control completed before the second wake"); });
            // Race only the setup steps against early process failure.
            await Promise.race([early, (async () => {
                await listening.promise;
                await wake();
                await missed.promise;
                unchanged();
                await Promise.all([a.grant(300001), b.grant(300001)]);
                await delay(500);
                unchanged();
                assert.equal(phase, "missed");
                phase = "wake";
            })()]);
            await wake();
            const state = await result;
            await pending;
            assert.equal(phase, "accepted");
            assert.ok(outbound);
            return state;
        },
        async close() {
            await pending;
            await Promise.all([a.close(), b.close()]);
        },
    };
}
