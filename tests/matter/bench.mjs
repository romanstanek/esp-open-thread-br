// Direct-address controller. No BLE, Thread provisioning or DNS-SD traffic.
import { createHash } from "node:crypto";
import { isIPv6 } from "node:net";
import { setTimeout as sleep } from "node:timers/promises";
import { ServerNode, ControllerBehavior, IcdClient, NodeId, Seconds } from "@matter/main";
import { IcdManagementClient } from "@matter/main/behaviors/icd-management";
import { OnOff } from "@matter/main/clusters/on-off";
import { IcdManagement } from "@matter/main/clusters/icd-management";
import { FabricAuthority, PeerSet, Read, SessionManager } from "@matter/main/protocol";
import { Network, ipv6ToBytes } from "@matter/general";
import { validateRenumber } from "./bench-config.mjs";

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

// Preserve message boundaries and order without saving any UDP payload.
function datagrams() {
    const hash = createHash("sha256");
    let count = 0;
    return {
        add(data) {
            const length = Buffer.alloc(2);
            length.writeUInt16BE(data.byteLength);
            hash.update(length).update(data);
            ++count;
        },
        finish: () => ({ count, sha256: hash.digest("hex") }),
    };
}

export function commandTrace(config, role) {
    const started_ms = Date.now();
    const outbound = datagrams(), inbound = datagrams();
    return {
        outbound, inbound,
        finish: () => ({ started_ms, completed_ms: Date.now(), binding: captureBinding(config),
            port: config.port, endpoint: config[role].endpoint,
            outbound: outbound.finish(), inbound: inbound.finish() }),
    };
}

export function groupTrace(config) {
    const started_ms = Date.now();
    const peers = Object.keys(ids).map(role => ({
        role, address: normalized(config[role].address), inbound: datagrams(), outbound: datagrams(),
    }));
    function direction(key) {
        return { add(data, ip) { peers.find(p => p.address === normalized(ip))[key].add(data); } };
    }
    let group_sha256;
    return {
        inbound: direction("inbound"), outbound: direction("outbound"),
        group(data) { group_sha256 = createHash("sha256").update(data).digest("hex"); },
        finish() {
            requireState(group_sha256);
            return { started_ms, completed_ms: Date.now(), port: config.port, group_sha256,
                unicast: peers.map(p => ({ role: p.role, inbound: p.inbound.finish(), outbound: p.outbound.finish() })) };
        },
    };
}

// In the pinned SDK FabricIcd.processCheckIn returns true even for a
// recognized replay. Only a fresh accepted message calls noteCheckIn on
// the registered peer's wakefulness. Observe just that restored instance.
export function checkInWitness() {
    let accepted, early = false, sent = false;
    return {
        observe(fabric) {
            const wake = fabric.icd.wakefulnessFor(ids.sleepy);
            requireState(wake?.requiresAwait && typeof wake.noteCheckIn === "function");
            const original = wake.noteCheckIn;
            wake.noteCheckIn = function (...args) {
                accepted ??= Date.now();
                return original.apply(this, args);
            };
            return () => { wake.noteCheckIn = original; };
        },
        beforeSend() {
            if (accepted === undefined) early = true;
            requireState(!early);
            sent = true;
        },
        finish() {
            requireState(!early && sent && accepted !== undefined);
            return { check_in_accepted_ms: accepted, check_in_before_send: true };
        },
    };
}

// The SDK initializes mDNS even with scans disabled. Terminate that transport
// locally. The bound socket permits peer unicast and, only after an
// explicit grant, a single datagram to the fabric-derived group.
export class BenchNetwork extends Network {
    #both;
    #group;
    #attempted = false;
    #sent = 0;
    #bound = new Set();
    #publication;
    observePublication(observer) {
        requireState(this.listening && !this.#publication);
        this.#publication = observer;
        return () => { this.#publication = undefined; };
    }
    checkPublication() { this.#publication?.check(); }
    get listening() { return this.#bound.size > 0; }
    constructor(base, config, role, trace, witness, checkPath) {
        super();
        this.checkPath = checkPath;
        this.trace = trace;
        this.witness = witness;
        this.base = base;
        this.config = config;
        this.#both = role === "both";
        const roles = this.#both ? Object.keys(ids) : [role];
        this.targets = new Set(roles.map(key => normalized(config[key].address)));
    }
    get groupSent() { return this.#sent; }
    async allowGroup(address) {
        requireState(this.#both && !this.#group && typeof address === "string" &&
            isIPv6(address) && !address.includes("%"));
        // Matter.js Groups.multicastAddress: ff35:0040, fd, fabric ID,
        // a reserved zero byte and a non-universal application group ID.
        const canonical = normalized(address).slice(1, -1);
        const bytes = ipv6ToBytes(canonical);
        const id = bytes[14] * 256 + bytes[15];
        requireState(canonical.startsWith("ff35:40:") && bytes[4] === 0xfd &&
            bytes.slice(5, 13).some(Boolean) && bytes[13] === 0 && id > 0 && id <= 0xfeff);
        this.#group = canonical;
    }
    async getNetInterfaces() {
        return (await this.base.getNetInterfaces()).filter(i => i.name === this.config.interface);
    }
    async getIpMac(name) {
        if (name !== this.config.interface) return;
        const info = await this.base.getIpMac(name);
        if (info?.ipV6?.some(ip => isIPv6(ip) && !ip.includes("%") &&
            normalized(ip) === normalized(this.config.controller)))
            return { mac: info.mac, ipV4: [], ipV6: [this.config.controller] };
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
        const options = { ...opts, reuseAddress: false };
        if (this.#both) options.netInterface = this.config.interface;
        const socket = await this.base.createUdpSocket(options);
        if (socket.port === port) this.#bound.add(socket);
        const trace = this.trace;
        const allowed = (ip, service) => service === 5540 && typeof ip === "string" &&
            isIPv6(ip) && !ip.includes("%") && !/^ff/i.test(ip) && this.targets.has(normalized(ip));
        const network = this;
        return {
            port: socket.port, maxPayloadSize: socket.maxPayloadSize,
            supports: socket.supports.bind(socket),
            async close() {
                if (network.#bound.delete(socket) && !network.listening) network.#publication?.fail();
                await socket.close();
            },
            addMembership() {}, dropMembership() {},
            onData: listener => socket.onData((iface, ip, service, data) => {
                if (!allowed(ip, service)) return;
                trace?.inbound.add(data, ip);
                listener(iface, ip, service, data);
            }),
            async send(ip, service, data) {
                network.witness?.beforeSend();
                network.checkPublication();
                if (!allowed(ip, service)) {
                    requireState(network.#group && !network.#attempted && service === 5540 &&
                        typeof ip === "string" && isIPv6(ip) && !ip.includes("%") &&
                        normalized(ip).slice(1, -1) === network.#group);
                    // Consume before yielding, including a send with uncertain outcome.
                    network.#attempted = true;
                    trace?.group(data);
                    await socket.send(network.#group, service, data);
                    network.#sent++;
                    return;
                }
                trace?.outbound.add(data, ip);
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

// Include the SDK call itself in the deadline, even if a peer never responds.
async function beforeDeadline(operation, deadline) {
    let timer;
    try {
        return await Promise.race([operation, new Promise((_, reject) => {
            timer = setTimeout(() => reject(new Error("ICD timeout")), Math.max(0, deadline - performance.now()));
        })]);
    } finally {
        clearTimeout(timer);
    }
}

// A Thread sleepy child need not be a Matter long-idle ICD. Only LIT
// operation requires the SDK's restored Check-In receive path here.
export async function requireLitRegistration(peer, fabric, restored, timeoutMs = 30000) {
    if (!peer.maybeFeaturesOf(IcdManagementClient)?.longIdleTimeSupport) return;
    const mode = peer.maybeStateOf(IcdManagementClient)?.operatingMode;
    if (mode === IcdManagement.OperatingMode.Sit) return;
    requireState(mode === IcdManagement.OperatingMode.Lit && IcdClient.litSupported(peer) &&
        peer.behaviors.has(IcdClient) && restored !== false);
    // Subscription activation triggers asynchronous auto-registration.
    // Closing the controller before it commits can abandon the operation.
    const deadline = performance.now() + timeoutMs;
    for (;;) {
        const registered = await beforeDeadline(peer.act(a => {
            requireState(a.network.subscriptionActive);
            return a.get(IcdClient).isRegistered;
        }), deadline);
        if (registered && fabric.icd.wakefulnessFor(peer.peerAddress.nodeId)?.requiresAwait) return;
        const remaining = deadline - performance.now();
        requireState(remaining > 0);
        await sleep(Math.min(remaining, 100));
    }
}

// Force-closing transport can leave a subscription on the device. While
// that subscription exists a sleeping ICD may skip the next Check-In.
export async function closeLitSessions(node, { fabric }, role, timeoutMs = 5000) {
    const roles = role === "both" ? Object.keys(ids) : [role];
    const deadline = performance.now() + timeoutMs;
    for (const key of roles) {
        const nodeId = ids[key];
        if (!fabric.icd.wakefulnessFor(nodeId)?.requiresAwait) continue;
        const manager = node.env.get(SessionManager);
        const sessions = [...manager.sessionsFor({ fabricIndex: fabric.fabricIndex, nodeId })];
        await beforeDeadline(Promise.all(sessions.map(session => session.initiateClose())), deadline);
        while (sessions.some(session => !session.isClosed)) {
            requireState(performance.now() < deadline);
            await sleep(25);
        }
    }
}

// A composed device may place the configured light below another endpoint.
// Use the reported node-wide index and never create or substitute an endpoint.
export function onOffEndpoint(peer, number) {
    const light = peer.endpoints.for(number);
    requireState(typeof light.state.onOff?.onOff === "boolean");
    return light;
}

// A joint watch permits both IP addresses on one socket. Check the SDK's
// individual peer binding too, using get() so a missing record stays missing.
function requirePeerBinding(node, peer, config, role, fabric) {
    const { nodeId, fabricIndex } = peer.peerAddress;
    requireState(nodeId === ids[role] && fabricIndex === fabric.fabricIndex);
    const address = node.env.get(PeerSet).get({ nodeId, fabricIndex })?.descriptor?.operationalAddress;
    requireState(address?.type === "udp" && address.port === 5540 &&
        typeof address.ip === "string" && isIPv6(address.ip) && !address.ip.includes("%") &&
        normalized(address.ip) === normalized(config[role].address));
}

// Run only on the disposable trial controller. The SDK persists changes
// to observable peer descriptors, even when a later subscription fails.
export async function renumber(node, previous, cfg, identity, transport) {
    validateRenumber(previous, cfg);
    requireState(transport === "ipc" || transport === "node-udp6");
    const { fabric, fingerprint } = identity;
    const network = node.env.get(Network);
    const peers = node.env.get(PeerSet);
    const roles = Object.keys(ids);
    requireState(network instanceof BenchNetwork && network.listening &&
        network.config === cfg && network.targets.size === roles.length &&
        node.peers.commissioned.length === roles.length);
    // Check both old records synchronously before replacing either. Never
    // construct a new client or let the first connection seed the second.
    const entries = roles.map(role => {
        const address = { fabricIndex: fabric.fabricIndex, nodeId: ids[role] };
        const peer = node.peers.get(address), record = peers.get(address);
        requireState(peer?.lifecycle.isCommissioned && peer.lifecycle.shouldBeOffline &&
            !peer.lifecycle.isOnline && record?.sessions.size === 0 &&
            network.targets.has(normalized(cfg[role].address)));
        requirePeerBinding(node, peer, previous, role, fabric);
        return { role, peer, record };
    });
    for (const { role, record } of entries)
        record.descriptor.operationalAddress = { type: "udp", ip: cfg[role].address, port: 5540 };

    for (const { role, peer } of entries)
        requireState((await connect(node, cfg, role, "status", undefined, identity)).peer === peer);
    for (const { peer } of entries) requireState(await peer.act(a => a.network.subscriptionActive));
    // A persisted descriptor is only a hint. Require a live, authenticated
    // channel to each replacement address after both subscriptions succeed.
    for (const { role, peer, record } of entries) {
        requirePeerBinding(node, peer, cfg, role, fabric);
        requireState(peers.get(peer.peerAddress) === record && record.hasSession);
        const session = record.newestSession();
        const remote = session?.channel.networkAddress;
        requireState(session?.isSecure && session.isPase === false && session.peerIs(peer.peerAddress) &&
            session.channel.transportChannel.type === "udp" && remote?.port === 5540 &&
            typeof remote.ip === "string" && !remote.ip.includes("%") && isIPv6(remote.ip) &&
            normalized(remote.ip) === normalized(cfg[role].address));
    }
    requireState(network.listening);
    network.checkPublication();
    return { role: "both", action: "renumber", transport, fabric: fingerprint.slice(0, 16),
        binding: captureBinding(cfg), subscribed: true };
}

async function connect(node, config, role, action, passcode, { fabric }) {
    requireState(Object.hasOwn(ids, role) && ["pair", "status", "on", "off", "watch"].includes(action));
    const nodeId = ids[role];
    const address = { type: "udp", ip: config[role].address, port: 5540 };
    const { fabricIndex } = fabric;
    let peer = node.peers.get({ fabricIndex, nodeId });
    let restored;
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
            node.env.get(Network).checkPath();
            await peer.commission({ passcode, fabric, nodeId, timeout: Seconds(60),
                caseConnectionTimeout: Seconds(45),
                onAttestationFailure: findings => findings.every(f => f.level !== "error") });
        } finally {
            peers.added.off(seed);
        }
    } else {
        requireState(peer && passcode === undefined);
        requirePeerBinding(node, peer, config, role, fabric);
        // Snapshot before peer.start() can initiate a fresh registration.
        restored = fabric.icd.wakefulnessFor(nodeId) !== undefined;
        await peer.start();
    }
    // A missed CloseSession can suppress Check-In until the light abandons
    // the prior subscription. Allow a longer, read-only recovery observation
    // without queuing delayed actuation or shortening the watch window.
    const recovery = action === "status" && restored && fabric.icd.wakefulnessFor(nodeId)?.requiresAwait;
    const polls = recovery ? 1500 : 300;
    for (let i = 0; i < polls && !await peer.act(a => a.network.subscriptionActive); i++) {
        node.env.get(Network).checkPublication?.();
        await sleep(100);
    }
    requireState(await peer.act(a => a.network.subscriptionActive));
    await requireLitRegistration(peer, fabric, restored);
    requirePeerBinding(node, peer, config, role, fabric);
    return { peer, light: onOffEndpoint(peer, config[role].endpoint) };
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

// The SDK can keep a sleepy subscription active after its CASE session
// closes. Observe the actual peer too. Overlapping replacements are fine,
// but a later connection cannot repair an interval with no usable session.
function observeSession(node, peer, interrupted, observers) {
    const peers = node.env.get(PeerSet);
    const current = peers.get(peer.peerAddress);
    const check = () => requireState(current?.hasSession && peers.get(peer.peerAddress) === current);
    check();
    const removed = () => { if (!current.hasSession) interrupted(); };
    current.sessions.deleted.on(removed);
    observers.push(() => current.sessions.deleted.off(removed));
    return check;
}

// Require the attribute on the wire. getStateOf can fill an empty response
// from local state, even when version filters have been disabled.
export async function readOnOff(peer, endpoint) {
    const cluster = OnOff.Cluster;
    const request = Read({ fabricFilter: true }, Read.Attribute({ endpoint, cluster, attributes: "onOff" }));
    let value;
    for await (const chunk of peer.interaction.read({ ...request, includeKnownVersions: true })) {
        for await (const report of chunk) {
            requireState(value === undefined && report.kind === "attr-value" &&
                (report.path.nodeId === undefined || report.path.nodeId === peer.peerAddress.nodeId) &&
                report.path.endpointId === endpoint && report.path.clusterId === cluster.id &&
                report.path.attributeId === cluster.attributes.onOff.id && typeof report.value === "boolean");
            value = report.value;
        }
    }
    requireState(value !== undefined);
    return value;
}

export async function operate(node, config, role, action, passcode, identity, transport, onWatchReady, onInvoke) {
    requireState(transport === "ipc" || transport === "node-udp6");
    const fabric = identity.fingerprint.slice(0, 16);
    if (action === "watch") {
        const roles = role === "both" ? Object.keys(ids) : [role];
        const sessions = [];
        const started_ms = Date.now(), setupStart = performance.now();
        // Leave a margin at each boundary so the passive capture can order
        // both setup exchanges against whole-millisecond controller stamps.
        await sleep(5);
        for (const key of roles) sessions.push(await connect(node, config, key, action, passcode, identity));
        const observers = [];
        try {
            const binding = captureBinding(config);
            const { port } = config;
            let clock;
            const checks = [];
            let reversed = false;
            const states = sessions.map(({ peer, light }, i) => {
                const state = { role: roles[i], endpoint: config[roles[i]].endpoint,
                    before: light.state.onOff.onOff, interruptions: 0 };
                checks.push(observeSession(node, peer, () => state.interruptions++, observers));
                const status = peer.events.network.subscriptionStatusChanged;
                const observe = active => { if (!active) state.interruptions++; };
                status.on(observe);
                observers.push(() => status.off(observe));
                // Record the first observed transition, even if the second
                // light changes much later. Polling both together loses this.
                const event = light.events.onOff.onOff$Changed;
                const record = value => {
                    if (state.changed_ms !== undefined && value === state.before) reversed = true;
                    if (value === !state.before && state.changed_ms === undefined)
                        state.changed_ms = clock ? clock.stamp() : null;
                };
                event.on(record);
                observers.push(() => event.off(record));
                return state;
            });
            await sleep(5);
            for (const { peer } of sessions) requireState(await peer.act(a => a.network.subscriptionActive));
            for (const check of checks) check();
            requireState(states.every(state => state.interruptions === 0 && state.changed_ms === undefined));
            clock = watchClock();
            const elapsed = clock.ready_ms - started_ms;
            requireState(Number.isSafeInteger(started_ms) && started_ms > 0 && elapsed > 0 && elapsed < 180000 &&
                Math.abs(elapsed - (performance.now() - setupStart)) <= 100);
            const evidence = { transport, role, states, fabric, port, binding, started_ms, ready_ms: clock.ready_ms };
            node.env.get(Network).checkPublication?.();
            onWatchReady?.();
            console.log(JSON.stringify({ ...evidence, waitingForChange: true }));
            const changed = () => states.every(state => state.changed_ms !== undefined);
            while (!changed()) {
                await sleep(100);
                node.env.get(Network).checkPublication?.();
                requireState(clock.stamp() !== null && states.every(state => !state.interruptions));
            }
            for (const { peer } of sessions) requireState(await peer.act(a => a.network.subscriptionActive));
            for (const [i, state] of states.entries()) {
                checks[i]();
                requirePeerBinding(node, sessions[i].peer, config, roles[i], identity.fabric);
                state.on = sessions[i].light.state.onOff.onOff;
                requireState(state.on === !state.before && state.interruptions === 0);
            }
            const completed_ms = clock.stamp();
            requireState(completed_ms !== null && !reversed);
            return { ...evidence, action, subscribed: true, completed_ms };
        } finally {
            for (const stop of observers) stop();
        }
    }
    const { peer, light } = await connect(node, config, role, action, passcode, identity);
    const observers = [];
    let interrupted = false;
    try {
        const check = observeSession(node, peer, () => { interrupted = true; }, observers);
        const status = peer.events.network.subscriptionStatusChanged;
        const observe = active => { if (!active) interrupted = true; };
        status.on(observe);
        observers.push(() => status.off(observe));
        let before = light.state.onOff.onOff;
        const actuating = action === "on" || action === "off";
        const target = action === "on";
        const network = node.env.get(Network);
        if (actuating) {
            network.checkPath();
            await light.act(a => {
                check();
                requireState(!interrupted);
                // A report can arrive while the endpoint action is queued.
                before = light.state.onOff.onOff;
                requireState(typeof before === "boolean");
                onInvoke?.();
                return target ? a.onOff.on() : a.onOff.off();
            });
            for (let i = 0; i < 300 && !interrupted && light.state.onOff.onOff !== target; i++) await sleep(100);
            requireState(light.state.onOff.onOff === target);
        }
        check();
        requireState(!interrupted);
        network.checkPath();
        const on = await readOnOff(peer, config[role].endpoint);
        requireState(await peer.act(a => a.network.subscriptionActive));
        requirePeerBinding(node, peer, config, role, identity.fabric);
        check();
        requireState(!interrupted && light.state.onOff.onOff === on && (!actuating || on === target));
        return { transport, role, action, subscribed: true, before, on, fabric,
            transitioned: actuating ? before !== on : undefined };
    } finally {
        for (const stop of observers) stop();
    }
}

// No state report by the deadline leaves the remote outcome unknown.
export class GroupReportTimeout extends Error {}

// Use fresh unicast subscriptions as witnesses. A successful group send has
// no command response and cannot establish that either light acted.
export async function operateGroup(node, config, action, identity, transport, network, expectedAddress, onInvoke) {
    requireState(["enroll-group", "group-on", "group-off", "group-status"].includes(action));
    const { groupId, enrollGroup, groupAddress, verifyGroupMembers } = await import("./bench-groups.mjs");
    const { Invoke, InvokeResult, PeerAddress } = await import("@matter/main/protocol");
    const { fabric } = identity;
    const members = [], observers = [];
    const inspecting = action === "group-status";
    const enrolling = action === "enroll-group", target = action === "group-on";
    let group, deadline;
    if (!enrolling) {
        group = await groupAddress(node, fabric);
        requireState(group === expectedAddress);
    }
    const started_ms = Date.now();
    try {
        for (const role of Object.keys(ids)) {
            const { peer, light } = await connect(node, config, role, "watch", undefined, identity);
            const before = light.state.onOff.onOff;
            requireState(enrolling || inspecting || before !== target);
            const member = { role, peer, light, before, changes: [], interrupted: false };
            member.checkSession = observeSession(node, peer, () => { member.interrupted = true; }, observers);
            const status = peer.events.network.subscriptionStatusChanged;
            const change = light.events.onOff.onOff$Changed;
            const monitor = active => { if (!active) member.interrupted = true; };
            const record = value => member.changes.push({
                afterSend: network.groupSent === 1 && performance.now() <= deadline, value, time: Date.now(),
            });
            status.on(monitor);
            change.on(record);
            observers.push(() => { status.off(monitor); change.off(record); });
            members.push(member);
        }
        async function checkMembers() {
            for (const m of members) {
                requireState(await m.peer.act(a => a.network.subscriptionActive));
                requirePeerBinding(node, m.peer, config, m.role, fabric);
            }
            for (const m of members) m.checkSession();
            requireState(members.every(m => !m.interrupted));
        }
        await checkMembers();
        let invoked_ms;
        if (enrolling) {
            group = await enrollGroup(node, fabric, members, network.checkPath);
        } else if (inspecting) {
            // Read the restored membership without enabling a group send.
            await verifyGroupMembers(fabric, members);
            for (const m of members) {
                network.checkPath();
                requireState(await readOnOff(m.peer, config[m.role].endpoint) === m.before);
            }
            requireState(network.groupSent === 0);
        } else {
            await verifyGroupMembers(fabric, members);
            const remote = await node.peers.forAddress(PeerAddress({
                fabricIndex: fabric.fabricIndex, nodeId: NodeId.fromGroupId(groupId),
            }));
            const command = Invoke.WildcardCommandRequest({ cluster: OnOff.Cluster, command: target ? "on" : "off" });
            await network.allowGroup(group);
            await checkMembers();
            requireState(members.every(m => !m.changes.length && m.light.state.onOff.onOff === m.before));
            network.checkPath();
            invoked_ms = Date.now();
            deadline = performance.now() + 30000;
            onInvoke?.();
            const response = await InvokeResult.responseOfSingleCommand(remote.interaction.invoke(Invoke({ commands: [command] })));
            requireState(response === undefined && performance.now() <= deadline);
            while (members.some(m => !m.changes.length)) {
                network.checkPublication();
                requireState(members.every(m => !m.interrupted));
                if (performance.now() >= deadline) {
                    const observed = members.filter(m => m.changes.length === 1 &&
                        m.changes[0].afterSend && m.changes[0].value === target).length;
                    throw new GroupReportTimeout(`${observed}/${members.length} changes observed`);
                }
                await sleep(100);
            }
            requireState(network.groupSent === 1);
        }
        await checkMembers();
        const states = members.map(({ role, light, before, changes }) => {
            const on = light.state.onOff.onOff;
            requireState(enrolling || inspecting ? !changes.length && before === on :
                changes.length === 1 && changes[0].afterSend && changes[0].value === target && on === target);
            return { role, endpoint: config[role].endpoint, before, on };
        });
        return { transport, role: "both", action, group, states, subscribed: true,
            fabric: identity.fingerprint.slice(0, 16), binding: captureBinding(config),
            started_ms, invoked_ms, changed_ms: enrolling || inspecting ? undefined : members.map(m => m.changes[0].time),
            completed_ms: Date.now() };
    } finally {
        for (const off of observers) off();
    }
}
