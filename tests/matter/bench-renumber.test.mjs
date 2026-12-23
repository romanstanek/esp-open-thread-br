// No network, storage or commissioning. The trial acts on mock SDK peers.
import assert from "node:assert/strict";
import { test } from "node:test";
import { config } from "@matter/nodejs/config";

Object.assign(config, {
    installNetwork: false, initializeStorage: false, loadConfigFile: false,
    loadProcessArgv: false, loadProcessEnv: false, trapUnhandledErrors: false,
});
const { BenchNetwork, renumber } = await import("./bench.mjs");
const { Network } = await import("@matter/general");
const { PeerSet } = await import("@matter/main/protocol");

async function trial() {
    const previous = {
        interface: "fake0", controller: "fd11::2", port: 5550,
        always_on: { address: "fd22::3", endpoint: 1 }, sleepy: { address: "fd22::4", endpoint: 2 },
    };
    const next = structuredClone(previous);
    next.always_on.address = "fd33::5";
    next.sleepy.address = "fd33::6";
    const identity = { fingerprint: "a".repeat(64), fabric: { fabricIndex: 1, icd: { wakefulnessFor() {} } } };
    const network = new BenchNetwork({ async createUdpSocket() {
        return { port: next.port, supports() { return true; }, async close() {} };
    } }, next, "both");
    const socket = await network.createUdpSocket({
        type: "udp6", listeningAddress: next.controller, listeningPort: next.port,
    });
    const records = new Map(), clients = new Map(), starts = [];
    const roles = ["always_on", "sleepy"];
    for (const [index, role] of roles.entries()) {
        const nodeId = BigInt(11 + index);
        const record = {
            descriptor: { operationalAddress: { type: "udp", ip: previous[role].address, port: 5540 } },
            sessions: new Set(),
            get hasSession() { return this.sessions.size > 0; },
            newestSession() { return this.sessions.values().next().value; },
        };
        records.set(nodeId, record);
        const peer = {
            peerAddress: { fabricIndex: 1, nodeId },
            lifecycle: { isCommissioned: true, isOnline: false, shouldBeOffline: true },
            maybeFeaturesOf() {},
            endpoints: { for(number) {
                assert.equal(number, previous[role].endpoint);
                return { state: { onOff: { onOff: false } } };
            } },
            async act(fn) { return fn({ network: { subscriptionActive: this.subscribed } }); },
            async start() {
                starts.push(role);
                assert.deepEqual([...records.values()].map(r => r.descriptor.operationalAddress.ip),
                    roles.map(key => next[key].address));
                this.subscribed = true;
                record.sessions.add({
                    isSecure: true, isPase: false, peerIs: a => a.fabricIndex === 1 && a.nodeId === nodeId,
                    channel: { transportChannel: { type: "udp" },
                        networkAddress: { ip: next[role].address, port: 5540 } },
                });
                await this.afterStart?.();
            },
        };
        clients.set(nodeId, peer);
    }
    const peers = { get: a => records.get(a.nodeId) };
    const node = {
        peers: { get: a => clients.get(a.nodeId), commissioned: [...clients.values()] },
        env: { get(type) { assert.ok(type === Network || type === PeerSet); return type === Network ? network : peers; } },
    };
    return { previous, next, records, clients, starts, node, network, socket,
        run: () => renumber(node, previous, next, identity, "ipc") };
}

test("both addresses change before either client starts and receipts contain no addresses", async () => {
    const t = await trial();
    const result = await t.run();
    assert.deepEqual(t.starts, ["always_on", "sleepy"]);
    assert.match(result.binding, /^[0-9a-f]{64}$/);
    assert.deepEqual(result, { role: "both", action: "renumber", transport: "ipc",
        subscribed: true, fabric: "a".repeat(16), binding: result.binding });
});

test("a missing, changed or active second peer blocks both writes", async () => {
    for (const corrupt of [
        t => t.records.delete(12n),
        t => t.records.get(12n).descriptor.operationalAddress.ip = t.previous.always_on.address,
        t => t.records.get(12n).sessions.add({}),
        t => t.clients.get(12n).lifecycle.shouldBeOffline = false,
        t => t.clients.get(12n).lifecycle.isCommissioned = false,
        t => t.clients.get(12n).peerAddress.fabricIndex++,
        t => t.node.peers.commissioned.push({}),
        t => t.network.targets.clear(),
        t => t.next.sleepy.endpoint++,
        t => t.next.controller = "fd11::99",
    ]) {
        const t = await trial();
        corrupt(t);
        const before = [...t.records.values()].map(r => r.descriptor.operationalAddress.ip);
        await assert.rejects(t.run());
        assert.deepEqual(t.starts, []);
        assert.deepEqual([...t.records.values()].map(r => r.descriptor.operationalAddress.ip), before);
    }
});

test("both new CASE paths and subscriptions must still be live after the second start", async () => {
    for (const corrupt of [
        (s, t) => t.clients.get(11n).subscribed = false,
        (s, t) => t.records.get(11n).sessions.clear(),
        (s, t) => t.socket.close(),
        s => s.isSecure = false,
        s => s.isPase = true,
        s => s.peerIs = () => false,
        s => s.channel.transportChannel.type = "tcp",
        s => s.channel.networkAddress.port++,
        (s, t) => s.channel.networkAddress.ip = t.next.sleepy.address,
        (s, t) => s.channel.networkAddress.ip = t.previous.always_on.address,
        (s, t) => t.records.get(11n).descriptor.operationalAddress.ip = t.previous.always_on.address,
    ]) {
        const t = await trial();
        t.clients.get(12n).afterStart = () => corrupt(t.records.get(11n).newestSession(), t);
        await assert.rejects(t.run(), /Unexpected bench state/);
        assert.deepEqual(t.starts, ["always_on", "sleepy"]);
    }
});
