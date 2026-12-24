// Run alongside bench.mjs in build-matter. No platform network or storage.
import assert from "node:assert/strict";
import { test } from "node:test";
import { config } from "@matter/nodejs/config";
import { checkInGuard } from "./bench-bridge.mjs";

Object.assign(config, {
    installNetwork: false, initializeStorage: false, loadConfigFile: false,
    loadProcessArgv: false, loadProcessEnv: false, trapUnhandledErrors: false,
});
const { BenchNetwork, checkInWitness, closeLitSessions, operate, requireLitRegistration, watchClock } = await import("./bench.mjs");
const { IcdManagement } = await import("@matter/main/clusters/icd-management");

test("a swallowed early send fails the missed-wake trial even after a successful retry", async () => {
    let accepted = false, forwarded = 0;
    const socket = { async send() { ++forwarded; } };
    const order = checkInGuard(() => accepted);
    order.observe(socket);
    const premature = socket.send();
    accepted = true; // Before the mock router's async delivery would run.
    await assert.rejects(premature, /before a fresh Check-In/);
    await socket.send();
    assert.equal(forwarded, 1);
    assert.throws(() => order.verify(), /before a fresh Check-In/);
});

test("LIT requires a committed registration and a restored receive path on restart", async () => {
    let active = true, registered = false, restoredPath = false, reads = 0;
    const peer = {
        peerAddress: { nodeId: 12n },
        behaviors: { has: () => true },
        maybeFeaturesOf: () => ({ longIdleTimeSupport: true }),
        maybeStateOf: () => ({ operatingMode: IcdManagement.OperatingMode.Lit, specificationVersion: 0x01040000 }),
        async act(fn) {
            ++reads;
            return fn({ network: { subscriptionActive: active }, get: () => ({ isRegistered: registered }) });
        },
    };
    const fabric = { icd: { wakefulnessFor(id) {
        assert.equal(id, peer.peerAddress.nodeId);
        return restoredPath ? { requiresAwait: true } : undefined;
    } } };
    await assert.rejects(requireLitRegistration(peer, fabric, undefined, 0));
    registered = true;
    await assert.rejects(requireLitRegistration(peer, fabric, true, 0));
    restoredPath = true;
    // A new auto-registration cannot stand in for the pre-start snapshot.
    await assert.rejects(requireLitRegistration(peer, fabric, false));
    active = false;
    await assert.rejects(requireLitRegistration(peer, fabric, true));
    active = true;
    await requireLitRegistration(peer, fabric, true);
    const before = reads;
    registered = false;
    setImmediate(() => { registered = true; });
    await requireLitRegistration(peer, fabric, undefined, 1000);
    assert.ok(reads >= before + 2);
    peer.act = () => new Promise(() => {});
    await assert.rejects(requireLitRegistration(peer, fabric, true, 5), /ICD timeout/);
});

test("graceful close targets only LIT sessions and bounds stuck or deferred closes", async () => {
    const session = { isClosed: false, async initiateClose() { setImmediate(() => { this.isClosed = true; }); } };
    const fabric = { fabricIndex: 1, icd: { wakefulnessFor: id => ({ requiresAwait: id === 12n }) } };
    const node = { env: { get: () => ({ sessionsFor(address) {
        assert.deepEqual(address, { fabricIndex: 1, nodeId: 12n });
        return [session];
    } }) } };
    await closeLitSessions(node, { fabric }, "both");
    assert.ok(session.isClosed);
    session.isClosed = false;
    session.initiateClose = async () => {};
    await assert.rejects(closeLitSessions(node, { fabric }, "sleepy", 5));
    session.initiateClose = () => new Promise(() => {});
    await assert.rejects(closeLitSessions(node, { fabric }, "sleepy", 5), /ICD timeout/);
});

test("non-ICD and short-idle operation do not require LIT registration", async () => {
    await requireLitRegistration({ maybeFeaturesOf: () => undefined }, {}, false);
    const peer = { maybeFeaturesOf: () => ({ longIdleTimeSupport: true }),
        maybeStateOf: () => ({ operatingMode: IcdManagement.OperatingMode.Sit }) };
    await requireLitRegistration(peer, {}, false);
    peer.maybeStateOf = () => ({});
    await assert.rejects(requireLitRegistration(peer, {}, false));
});

test("a bad observer timestamp permanently invalidates later watch samples", () => {
    for (const [fault, tick] of [[1099, 101], [1302, 201], [1201, 99], [NaN, 201], [null, 201]]) {
        let wall = 1000, mono = 0;
        const clock = watchClock(() => {
            if (wall === null) throw new Error("clock failure");
            return wall;
        }, () => mono);
        assert.equal(clock.ready_ms, 1000);
        wall = 1100;
        mono = 100;
        assert.equal(clock.stamp(), 1100);
        wall = fault;
        mono = tick;
        assert.equal(clock.stamp(), null);
        wall = 1500;
        mono = 500;
        assert.equal(clock.stamp(), null);
        assert.equal(clock.stamp(), null);
    }
});

test("watch accepts simultaneous changes and enforces both 90-second deadlines", () => {
    for (const [wall, tick] of [[90001, 90000], [90000, 90001]]) {
        let now = 0, mono = 0;
        const clock = watchClock(() => 1000 + now, () => mono);
        now = mono = 90000;
        assert.equal(clock.stamp(), 91000);
        assert.equal(clock.stamp(), 91000);
        now = wall;
        mono = tick;
        assert.equal(clock.stamp(), null);
    }
});

const cfg = {
    interface: "fake0", controller: "fd11::2", port: 5550,
    always_on: { address: "fd22::3", endpoint: 1 },
    sleepy: { address: "fd22::4", endpoint: 1 },
};
const bind = { type: "udp6", listeningPort: cfg.port, listeningAddress: cfg.controller };
const payload = Uint8Array.of(0, 127, 255);

async function directPeer(peer, read) {
    const { BasicSet, Observable } = await import("@matter/general");
    peer.sessions = new BasicSet({});
    Object.defineProperty(peer, "hasSession", { get() { return this.sessions.size > 0; } });
    peer.events = { network: { subscriptionStatusChanged: Observable() } };
    peer.interaction = { async *read(request) {
        assert.equal(request.includeKnownVersions, true);
        const path = { endpointId: 1, clusterId: 6, attributeId: 0 };
        assert.deepEqual(request.attributeRequests, [path]);
        const value = read();
        if (Array.isArray(value)) yield value;
        else if (value !== undefined) yield [{ kind: "attr-value", path, value }];
    } };
    return peer;
}

test("restore checks the individual peer before startup and after subscription", async () => {
    const identity = { fingerprint: "a".repeat(64), fabric: { fabricIndex: 1, icd: { wakefulnessFor() {} } } };
    const expected = { type: "udp", ip: "FD22:0:0:0:0:0:0:3", port: 5540 };
    let saved, active, starts = 0;
    const peer = {
        peerAddress: { nodeId: 11n, fabricIndex: 1 },
        async start() { starts++; saved = active; },
        async act(fn) { return fn({ network: { subscriptionActive: true } }); },
        maybeFeaturesOf() {},
        endpoints: { for: () => ({ state: { onOff: { onOff: false } } }) },
    };
    const peers = { get(address) {
        assert.deepEqual(address, peer.peerAddress);
        return saved;
    } };
    const node = { peers: { get: () => peer }, env: { get: () => peers } };
    const run = (role, action) => operate(node, cfg, role, action, undefined, identity, "ipc");
    const swapped = { ...expected, ip: cfg.sleepy.address };
    for (saved of [undefined, {}, { descriptor: {} }, ...[swapped, { ...expected, type: "tcp" },
        { ...expected, port: 5541 }, { ...expected, ip: "fd22::3%fake0" }]
        .map(operationalAddress => ({ descriptor: { operationalAddress } }))]) {
        await assert.rejects(run("both", "watch"), /Unexpected bench state/);
        assert.equal(starts, 0);
    }
    saved = { descriptor: { operationalAddress: expected } };
    active = { descriptor: { operationalAddress: swapped } };
    await assert.rejects(run("always_on", "status"), /Unexpected bench state/);
    assert.equal(starts, 1);
    peer.descriptor = { operationalAddress: expected };
    await directPeer(peer, () => false);
    saved = active = peer;
    peers.checkPath = () => {};
    assert.equal((await run("always_on", "status")).on, false);
    // An interface failure discovered after subscription must prevent
    // entry into the light's actuation callback.
    peers.checkPath = () => { throw new Error("wired path lost"); };
    for (const action of ["on", "off"])
        await assert.rejects(run("always_on", action), /wired path lost/);
});

test("direct commands require a live subscription, an explicit read and a stable final state", async () => {
    const identity = { fingerprint: "a".repeat(64), fabric: { fabricIndex: 1, icd: { wakefulnessFor() {} } } };
    const operationalAddress = { type: "udp", ip: cfg.always_on.address, port: 5540 };
    for (const action of ["on", "off"]) {
        const target = action === "on";
        const state = { onOff: { onOff: !target } };
        let invoked = false, revert = true, fault;
        let reads = 0, announced = false;
        const light = { state, async act(fn) {
            if (fault === "early") state.onOff.onOff = target;
            await fn({ onOff: {
                on() { assert.ok(announced); state.onOff.onOff = true; },
                off() { assert.ok(announced); state.onOff.onOff = false; },
            } });
            invoked = true;
            if (fault === "gap") {
                peer.sessions.delete([...peer.sessions][0]);
                peer.sessions.add({});
            }
            if (fault === "inactive") peer.events.network.subscriptionStatusChanged.emit(false);
        } };
        const peer = {
            peerAddress: { nodeId: 11n, fabricIndex: 1 },
            async start() {}, maybeFeaturesOf() {}, endpoints: { for: () => light },
            async act(fn) {
                const result = fn({ network: { subscriptionActive: true } });
                if (invoked && revert) {
                    assert.equal(state.onOff.onOff, target);
                    state.onOff.onOff = !target;
                }
                return result;
            },
        };
        await directPeer(peer, () => {
            reads++;
            if (fault === "empty") return undefined;
            const path = { endpointId: 1, clusterId: 6, attributeId: 0 };
            const report = { kind: "attr-value", path, value: target };
            if (fault === "wrong node") return [{ ...report, path: { ...path, nodeId: 12n } }];
            if (fault === "matching node") return [{ ...report, path: { ...path, nodeId: 11n } }];
            if (fault === "wrong endpoint") return [{ ...report, path: { ...path, endpointId: 2 } }];
            if (fault === "duplicate") return [report, report];
            if (fault === "status only") return [{ kind: "attr-status", path, status: 0 }];
            return fault === "stale" ? !target : target;
        });
        peer.descriptor = { operationalAddress };
        const lookup = { get: () => peer, checkPath() {} };
        const node = { peers: { get: () => peer }, env: { get: () => lookup } };
        const run = () => {
            announced = false;
            return operate(node, cfg, "always_on", action, undefined, identity, "ipc", undefined, () => {
                assert.ok(!announced);
                announced = true;
            });
        };
        await assert.rejects(run(), /Unexpected bench state/);
        assert.ok(invoked);
        revert = false;
        fault = "early";
        assert.equal((await run()).transitioned, false);
        for (fault of ["gap", "inactive", "stale", "empty", "wrong node", "wrong endpoint", "duplicate", "status only"]) {
            state.onOff.onOff = !target;
            await assert.rejects(run(), /Unexpected bench state/, fault);
        }
        fault = "matching node";
        state.onOff.onOff = !target;
        assert.equal((await run()).transitioned, true);
        fault = undefined;
        state.onOff.onOff = !target;
        reads = 0;
        for (const transitioned of [true, false]) {
            const result = await run();
            assert.equal(result.on, target);
            assert.equal(result.transitioned, transitioned);
        }
        assert.equal(reads, 2);
    }
});

function fixture(role, witness) {
    const opened = [], sent = [], lookups = [];
    const socket = {
        port: cfg.port, maxPayloadSize: 1232,
        supports() { return true; },
        async send(...args) { sent.push(args); },
        onData(listener) {
            this.listener = listener;
            return { close: async () => { this.listener = undefined; } };
        },
        async close() { this.closed = true; },
    };
    const base = {
        async getNetInterfaces() { return [{ name: "other0" }, { name: cfg.interface }]; },
        async getIpMac(name) {
            lookups.push(name);
            return { mac: "02:00:00:00:00:01", ipV4: ["192.0.2.1"], ipV6: ["fe80::1", cfg.controller] };
        },
        async createUdpSocket(options) {
            opened.push(options);
            return socket;
        },
    };
    return { network: new BenchNetwork(base, cfg, role, undefined, witness), opened, sent, socket, lookups };
}

test("strict sleepy status waits for SDK acceptance and retains an early-send failure", async () => {
    for (const early of [false, true]) {
        const witness = checkInWitness();
        const { network, sent, socket } = fixture("sleepy", witness);
        const active = await network.createUdpSocket(bind);
        const send = () => active.send(cfg.sleepy.address, 5540, payload);
        const wake = {
            requiresAwait: true,
            noteCheckIn(ms) { this.threshold = ms; },
        };
        const original = wake.noteCheckIn;
        const restore = witness.observe({ icd: { wakefulnessFor(id) {
            assert.equal(id, 12n);
            return wake;
        } } });
        active.onData(() => {});
        socket.listener(cfg.interface, cfg.sleepy.address, 5540, payload);
        assert.throws(() => witness.finish()); // Receipt alone is insufficient.
        if (early) await assert.rejects(send());
        const start = Date.now();
        wake.noteCheckIn(1200);
        assert.equal(wake.threshold, 1200);
        assert.throws(() => witness.finish()); // Still no outbound exchange.
        if (early) {
            await assert.rejects(send());
            assert.throws(() => witness.finish());
            assert.equal(sent.length, 0);
        } else {
            await send();
            assert.equal(sent.length, 1);
            const result = witness.finish();
            assert.equal(result.check_in_before_send, true);
            assert.ok(start <= result.check_in_accepted_ms && result.check_in_accepted_ms <= Date.now());
        }
        restore();
        assert.equal(wake.noteCheckIn, original);
        await active.close();
    }
    for (const wake of [undefined, { requiresAwait: false, noteCheckIn() {} }, { requiresAwait: true }])
        assert.throws(() => checkInWitness().observe({ icd: { wakefulnessFor: () => wake } }));
});

test("exposes only the chosen interface and controller address", async () => {
    const { network, lookups } = fixture("always_on");
    assert.deepEqual(await network.getNetInterfaces(), [{ name: cfg.interface }]);
    assert.equal(await network.getIpMac("other0"), undefined);
    assert.deepEqual(await network.getIpMac(cfg.interface),
        { mac: "02:00:00:00:00:01", ipV4: [], ipV6: [cfg.controller] });
    assert.deepEqual(lookups, [cfg.interface]);
});

test("mDNS and ephemeral discovery sockets never reach the base transport", async () => {
    const { network, opened, sent, socket } = fixture("sleepy");
    for (const [type, group] of [["udp6", "ff02::fb"], ["udp4", "224.0.0.251"]]) {
        for (const listeningPort of [5353, 0, undefined]) {
            const local = await network.createUdpSocket({ type, listeningPort });
            const sub = local.onData(() => assert.fail("unexpected discovery packet"));
            assert.equal(local.supports(group), false);
            local.addMembership(group);
            await local.send(group, 5353, payload);
            await local.send(cfg.sleepy.address, 5540, payload);
            local.dropMembership(group);
            await sub.close();
            await local.close();
        }
    }
    assert.deepEqual(opened, []);
    assert.deepEqual(sent, []);
    assert.equal(socket.listener, undefined);
});

test("rejects other binds before creating a socket and disables reuse", async () => {
    const { network, opened } = fixture("always_on");
    for (const change of [{ netInterface: "other0" }, { type: "udp4" }, { listeningPort: 5540 }, { listeningPort: cfg.port + 1 },
                          { listeningAddress: "::" }, { listeningAddress: undefined }, { listeningAddress: "fd11::3" }]) {
        await assert.rejects(network.createUdpSocket({ ...bind, ...change }));
    }
    assert.deepEqual(opened, []);
    const socket = await network.createUdpSocket({ ...bind, reuseAddress: true });
    assert.deepEqual(opened, [{ ...bind, reuseAddress: false }]);
    await socket.close();
});

for (const [role, other] of [["always_on", "sleepy"], ["sleepy", "always_on"]]) {
    test(role + " permits only its own unscoped peer on UDP 5540 in both directions", async () => {
        const { network, opened, sent, socket } = fixture(role);
        const active = await network.createUdpSocket(bind);
        const received = [];
        const sub = active.onData((...args) => received.push(args));
        const peer = cfg[role].address;
        const expanded = "FD22:0000:0000:0000:0000:0000:0000:000" + peer.at(-1);
        for (const [ip, port] of [[cfg[other].address, 5540], [cfg.controller, 5540], ["fd22::5", 5540],
                                  [peer + "%fake0", 5540], ["ff02::fb", 5353], ["ff35::1", 5540],
                                  [peer, 5353], [peer, 5541], [peer, "5540"]]) {
            await assert.rejects(active.send(ip, port, payload));
            socket.listener(cfg.interface, ip, port, payload);
        }
        assert.deepEqual(sent, []);
        assert.deepEqual(received, []);
        for (const ip of [peer, expanded]) {
            await active.send(ip, 5540, payload);
            socket.listener(cfg.interface, ip, 5540, payload);
        }
        assert.deepEqual(sent, [peer, expanded].map(ip => [ip, 5540, payload]));
        assert.deepEqual(received, [peer, expanded].map(ip => [cfg.interface, ip, 5540, payload]));
        assert.equal(opened.length, 1);
        await sub.close();
        assert.equal(socket.listener, undefined);
        await active.close();
        assert.equal(socket.closed, true);
    });
}

const group = "ff35:40:fd01:2345:6789:abcd:ef00:1234";

test("only both peers can authorize one Matter application group", async () => {
    for (const role of ["always_on", "sleepy"]) {
        const { network } = fixture(role);
        await assert.rejects(network.allowGroup(group));
    }
    const { network, opened, sent, socket } = fixture("both");
    const active = await network.createUdpSocket(bind);
    assert.deepEqual(opened, [{ ...bind, netInterface: cfg.interface, reuseAddress: false }]);
    assert.equal(network.groupSent, 0);
    for (const bad of [undefined, {}, "ff02::fb", "ff05::fa", cfg.sleepy.address, group + "%fake0",
                       "ff35:40:fd00::1234", "ff35:40::1", group.replace("fd01", "fc01"),
                       group.replace("ef00", "ef01"), group.replace("1234", "0"), group.replace("1234", "ff00")])
        await assert.rejects(network.allowGroup(bad));
    await assert.rejects(active.send(group, 5540, payload));
    await network.allowGroup(group);
    await assert.rejects(network.allowGroup(group.replace("1234", "1235")));
    const received = [];
    const sub = active.onData((...args) => received.push(args));
    active.addMembership(group);
    for (const [ip, port] of [[group, 5541], [group, "5540"], [group + "%fake0", 5540],
                              [group.replace("1234", "1235"), 5540], ["ff02::fb", 5353]]) {
        await assert.rejects(active.send(ip, port, payload));
        socket.listener(cfg.interface, ip, port, payload);
    }
    socket.listener(cfg.interface, group, 5540, payload);
    assert.deepEqual(received, []);
    assert.deepEqual(sent, []);
    const first = active.send(group.toUpperCase(), 5540, payload);
    const second = active.send(group, 5540, payload);
    assert.equal(network.groupSent, 0);
    await assert.rejects(second);
    await first;
    assert.equal(network.groupSent, 1);
    assert.deepEqual(sent, [[group, 5540, payload]]);
    await assert.rejects(network.allowGroup(group));
    await assert.rejects(active.send(group, 5540, payload));
    for (const peer of [cfg.sleepy.address, cfg.always_on.address]) {
        await active.send(peer, 5540, payload);
        socket.listener(cfg.interface, peer, 5540, payload);
    }
    assert.equal(received.length, 2);
    assert.equal(sent.length, 3);
    assert.equal(network.groupSent, 1);
    await sub.close();
    await active.close();
});

test("a failed group send consumes permission without counting success", async () => {
    const { network, socket } = fixture("both");
    let attempts = 0;
    socket.send = async () => { ++attempts; throw new Error("uncertain send"); };
    await network.allowGroup(group);
    const active = await network.createUdpSocket(bind);
    await assert.rejects(active.send(group, 5540, payload), /uncertain send/);
    await assert.rejects(active.send(group, 5540, payload), /Unexpected bench state/);
    assert.equal(attempts, 1);
    assert.equal(network.groupSent, 0);
    await active.close();
});

test("wired group socket configures IPv6 loopback without transmitting", async () => {
    const { networkInterfaces } = await import("node:os");
    const { ChannelType } = await import("@matter/general");
    const { GroupNetwork } = await import("./bench-wired.mjs");
    const local = Object.entries(networkInterfaces()).find(([, entries]) =>
        entries.some(entry => entry.internal && entry.address === "::1"));
    assert.ok(local);
    const network = new GroupNetwork();
    const options = { type: "udp6", listeningAddress: "::1", listeningPort: 0, netInterface: local[0], reuseAddress: false };
    const active = await network.createUdpSocket(options);
    try {
        assert.ok(active.port > 0);
        assert.equal(active.maxPayloadSize, 1232);
        assert.ok(active.supports(ChannelType.UDP, group));
        assert.equal(active.supports(ChannelType.UDP, "127.0.0.1"), false);
        const sub = active.onData(() => assert.fail("unexpected input"));
        await sub.close();
        for (const change of [{ reuseAddress: true }, { netInterface: undefined }, { listeningAddress: "::" },
                              { type: "udp4" }, { listeningPort: active.port }])
            await assert.rejects(network.createUdpSocket({ ...options, ...change }));
    } finally {
        await active.close();
    }
});

test("a watch detects loss of the last session even if the SDK keeps subscriptionActive", async t => {
    const { BasicSet, Observable } = await import("@matter/general");
    const identity = { fingerprint: "a".repeat(64), fabric: { fabricIndex: 1, icd: { wakefulnessFor() {} } } };
    const peers = new Map();
    for (const [role, nodeId] of [["always_on", 11n], ["sleepy", 12n]]) {
        const light = { state: { onOff: { onOff: false } }, events: { onOff: { onOff$Changed: Observable() } } };
        peers.set(nodeId, {
            peerAddress: { nodeId, fabricIndex: 1 },
            sessions: new BasicSet({}),
            get hasSession() { return this.sessions.size > 0; },
            descriptor: { operationalAddress: { type: "udp", ip: cfg[role].address, port: 5540 } },
            events: { network: { subscriptionStatusChanged: Observable() } },
            async start() {}, maybeFeaturesOf() {},
            async act(fn) { return fn({ network: { subscriptionActive: true } }); },
            endpoints: { for: () => light },
        });
    }
    const lookup = { get: ({ nodeId }) => peers.get(nodeId) };
    const node = { peers: lookup, env: { get: () => lookup } };
    const watch = () => operate(node, cfg, "both", "watch", undefined, identity, "ipc");
    const first = peers.get(11n).sessions;
    let gap = false, reverse = false, ready = 0;
    t.mock.method(console, "log", line => {
        assert.ok(JSON.parse(line).waitingForChange);
        ready++;
        for (const [id, peer] of peers) {
            const light = peer.endpoints.for(1);
            light.state.onOff.onOff = !light.state.onOff.onOff;
            light.events.onOff.onOff$Changed.emit(light.state.onOff.onOff);
            if (id === 11n) {
                // The first light may report again while waiting for sleepy.
                // Returning to the target cannot erase an intervening reversal.
                const target = light.state.onOff.onOff;
                for (const value of reverse ? [!target, target] : [target]) {
                    light.state.onOff.onOff = value;
                    light.events.onOff.onOff$Changed.emit(value);
                }
                const [old] = first;
                if (!gap) first.add({});
                first.delete(old);
                if (gap) first.add({});
            }
        }
    });
    assert.equal((await watch()).subscribed, true); // overlapping sessions
    reverse = true;
    await assert.rejects(watch(), /Unexpected bench state/);
    reverse = false;
    gap = true;
    await assert.rejects(watch(), /Unexpected bench state/);
    assert.equal(ready, 3);
    first.delete([...first][0]);
    await assert.rejects(watch(), /Unexpected bench state/);
    assert.equal(ready, 3); // no readiness announcement without a session
});
