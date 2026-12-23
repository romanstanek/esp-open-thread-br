// Direct-address controller. No BLE, Thread provisioning or DNS-SD traffic.
import { createHash } from "node:crypto";
import { setTimeout as sleep } from "node:timers/promises";
import { ServerNode, ControllerBehavior, NodeId, Seconds } from "@matter/main";
import { FabricAuthority, PeerSet } from "@matter/main/protocol";
import { Network, ipv6ToBytes } from "@matter/general";

const ids = { always_on: NodeId(11n), sleepy: NodeId(12n) };
const normalized = ip => new URL("http://[" + ip + "]/").hostname;
function requireState(condition) {
    if (!condition) throw new Error("Unexpected bench state");
}

// Bind a private capture to the same controller, ordered peers and UDP port.
function captureBinding(config) {
    const hash = createHash("sha256");
    for (const ip of [config.controller, config.always_on.address, config.sleepy.address])
        hash.update(ipv6ToBytes(normalized(ip).slice(1, -1)));
    const port = Buffer.alloc(2);
    port.writeUInt16BE(config.port);
    return hash.update(port).digest("hex");
}

// The SDK initializes mDNS even with scans disabled. Terminate that transport
// locally and open only the specified point-to-point UDP socket.
export class BenchNetwork extends Network {
    constructor(base, config, role) {
        super();
        this.base = base;
        this.config = config;
        const roles = role === "both" ? Object.keys(ids) : [role];
        this.targets = new Set(roles.map(key => normalized(config[key].address)));
    }
    async getNetInterfaces() {
        return (await this.base.getNetInterfaces()).filter(i => i.name === this.config.interface);
    }
    async getIpMac(name) {
        if (name !== this.config.interface) return;
        const info = await this.base.getIpMac(name);
        if (info) return { mac: info.mac, ipV4: [], ipV6: [this.config.controller] };
    }
    async createUdpSocket(opts) {
        const { controller, port } = this.config;
        if (opts.listeningPort === 5353 || !opts.listeningPort) {
            return { port: 5353, maxPayloadSize: 1232, addMembership() {}, dropMembership() {},
                supports: () => false, onData: () => ({ async close() {} }), async send() {}, async close() {} };
        }
        requireState(opts.type === "udp6" && opts.listeningPort === port &&
            opts.listeningAddress === controller &&
            (!opts.netInterface || opts.netInterface === this.config.interface));
        const socket = await this.base.createUdpSocket({ ...opts, reuseAddress: false });
        const allowed = (ip, service) => service === 5540 && !ip.includes("%") &&
            this.targets.has(normalized(ip));
        return {
            port: socket.port, maxPayloadSize: socket.maxPayloadSize,
            supports: socket.supports.bind(socket), close: socket.close.bind(socket),
            addMembership() {}, dropMembership() {},
            onData: listener => socket.onData((iface, ip, service, data) => {
                if (allowed(ip, service)) listener(iface, ip, service, data);
            }),
            async send(ip, service, data) {
                requireState(allowed(ip, service));
                await socket.send(ip, service, data);
            },
        };
    }
}

export async function openController(env, config) {
    env.vars.set("mdns.ipv4", false);
    env.vars.set("mdns.networkInterface", config.interface);
    const node = await ServerNode.create(ServerNode.RootEndpoint.with(ControllerBehavior), {
        environment: env, id: "openbr-controller",
        network: { port: config.port, listeningAddressIpv6: config.controller,
            ipv4: false, tcp: false, ble: false, autoStartCommissionedPeers: false },
        commissioning: { enabled: false }, controller: { ip: false, ble: false },
    });
    try {
        await node.start();
        await node.act(a => a.load(ControllerBehavior));
        return node;
    } catch (error) {
        await node.close();
        throw error;
    }
}

export async function loadFabric(node, initialize) {
    const authority = await node.env.load(FabricAuthority);
    if (initialize) {
        requireState(!authority.fabrics.length && ![...node.peers].length);
        const options = await node.act(a => a.get(ControllerBehavior).fabricAuthorityConfig);
        await authority.defaultFabric(options);
    }
    requireState(authority.fabrics.length === 1);
    const [fabric] = authority.fabrics;
    const fingerprint = createHash("sha256").update(Buffer.from(fabric.rootCert))
        .update([fabric.fabricId, fabric.nodeId, fabric.fabricIndex].join("/")).digest("hex");
    return { fabric, fingerprint };
}

async function connect(node, config, role, action, passcode, { fabric }) {
    requireState(Object.hasOwn(ids, role) && ["pair", "status", "on", "off", "watch"].includes(action));
    const nodeId = ids[role];
    const address = { type: "udp", ip: config[role].address, port: 5540 };
    const { fabricIndex } = fabric;
    let peer = node.peers.get({ fabricIndex, nodeId });
    if (action === "pair") {
        requireState(!peer && Number.isInteger(passcode) && passcode > 0 && passcode <= 99999998);
        const peers = node.env.get(PeerSet);
        // CASE follows PASE using the same independently verified OMR address.
        const seed = p => {
            if (p.address.fabricIndex === fabricIndex && p.address.nodeId === nodeId)
                p.descriptor.operationalAddress = address;
        };
        peer = await node.peers.forDescriptor({ addresses: [address] });
        peers.added.on(seed);
        try {
            await peer.commission({ passcode, fabric, nodeId, timeout: Seconds(60),
                caseConnectionTimeout: Seconds(45),
                onAttestationFailure: findings => findings.every(f => f.level !== "error") });
        } finally {
            peers.added.off(seed);
        }
    } else {
        requireState(peer && passcode === undefined);
        await peer.start();
    }
    requireState(peer.peerAddress.nodeId === nodeId && peer.peerAddress.fabricIndex === fabricIndex);
    for (let i = 0; i < 300 && !await peer.act(a => a.network.subscriptionActive); i++) await sleep(100);
    requireState(await peer.act(a => a.network.subscriptionActive));
    const light = [...peer.parts].find(part => part.number === config[role].endpoint);
    requireState(typeof light?.state.onOff?.onOff === "boolean");
    return { peer, light };
}

// The pcap uses wall time. A failed sample invalidates the entire watch,
// even when the SDK catches observer errors or the clock later recovers.
export function watchClock(wall = Date.now, monotonic = () => performance.now()) {
    const started = monotonic();
    const ready_ms = wall();
    requireState(Number.isFinite(started) && Number.isSafeInteger(ready_ms) && ready_ms > 0);
    let last = ready_ms, previous = started, failed = false;
    function stamp() {
        if (failed) return null;
        try {
            const now = wall(), tick = monotonic();
            const elapsed = tick - started;
            if (Number.isSafeInteger(now) && now >= last && tick >= previous &&
                Math.abs(now - ready_ms - elapsed) <= 100 && elapsed <= 90000 && now - ready_ms <= 90000) {
                last = now;
                previous = tick;
                return now;
            }
        } catch {
            // Keep clock exceptions out of Matter event handlers.
        }
        failed = true;
        return null;
    }
    return { ready_ms, stamp };
}

export async function operate(node, config, role, action, passcode, identity) {
    const fabric = identity.fingerprint.slice(0, 16);
    if (action === "watch") {
        const roles = role === "both" ? Object.keys(ids) : [role];
        const sessions = [];
        for (const key of roles) sessions.push(await connect(node, config, key, action, passcode, identity));
        const observers = [];
        try {
            const binding = captureBinding(config);
            const { port } = config;
            let clock;
            const states = sessions.map(({ peer, light }, i) => {
                const state = { role: roles[i], before: light.state.onOff.onOff, interruptions: 0 };
                const status = peer.events.network.subscriptionStatusChanged;
                const observe = active => { if (!active) state.interruptions++; };
                status.on(observe);
                observers.push(() => status.off(observe));
                // Record the first observed transition, even if the second
                // light changes much later. Polling both together loses this.
                const event = light.events.onOff.onOff$Changed;
                const record = value => {
                    if (value === !state.before && state.changed_ms === undefined)
                        state.changed_ms = clock ? clock.stamp() : null;
                };
                event.on(record);
                observers.push(() => event.off(record));
                return state;
            });
            for (const { peer } of sessions) requireState(await peer.act(a => a.network.subscriptionActive));
            requireState(states.every(state => state.interruptions === 0 && state.changed_ms === undefined));
            clock = watchClock();
            const evidence = { role, states, fabric, port, binding, ready_ms: clock.ready_ms };
            console.log(JSON.stringify({ ...evidence, waitingForChange: true }));
            const changed = () => states.every(state => state.changed_ms !== undefined);
            while (!changed()) {
                await sleep(100);
                requireState(clock.stamp() !== null);
            }
            for (const { peer } of sessions) requireState(await peer.act(a => a.network.subscriptionActive));
            for (const [i, state] of states.entries()) {
                state.on = sessions[i].light.state.onOff.onOff;
                requireState(state.on === !state.before && state.interruptions === 0);
            }
            const completed_ms = clock.stamp();
            requireState(completed_ms !== null);
            return { ...evidence, action, subscribed: true, completed_ms };
        } finally {
            for (const stop of observers) stop();
        }
    }
    const { peer, light } = await connect(node, config, role, action, passcode, identity);
    const before = light.state.onOff.onOff;
    if (action === "on" || action === "off") {
        await light.act(a => action === "on" ? a.onOff.on() : a.onOff.off());
        for (let i = 0; i < 300 && light.state.onOff.onOff !== (action === "on"); i++) await sleep(100);
        requireState(light.state.onOff.onOff === (action === "on"));
    }
    requireState(await peer.act(a => a.network.subscriptionActive));
    const on = light.state.onOff.onOff;
    return { role, action, subscribed: true, before, on, fabric,
        transitioned: action === "on" || action === "off" ? before !== on : undefined };
}
