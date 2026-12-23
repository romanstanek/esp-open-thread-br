// Direct-address controller. No BLE, Thread provisioning or DNS-SD traffic.
import { createHash } from "node:crypto";
import { setTimeout as sleep } from "node:timers/promises";
import { ServerNode, ControllerBehavior, NodeId, Seconds } from "@matter/main";
import { FabricAuthority, PeerSet } from "@matter/main/protocol";
import { Network } from "@matter/general";

const ids = { always_on: NodeId(11n), sleepy: NodeId(12n) };
const normalized = ip => new URL("http://[" + ip + "]/").hostname;
function requireState(condition) {
    if (!condition) throw new Error("Unexpected bench state");
}

// The SDK initializes mDNS even with scans disabled. Terminate that transport
// locally and open only the specified point-to-point UDP socket.
export class BenchNetwork extends Network {
    constructor(base, config, role) {
        super();
        this.base = base;
        this.config = config;
        this.target = normalized(config[role].address);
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
            this.target === normalized(ip);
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

export async function operate(node, config, role, action, passcode, { fabric, fingerprint }) {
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
    const before = light.state.onOff.onOff;
    if (action === "on" || action === "off") {
        await light.act(a => action === "on" ? a.onOff.on() : a.onOff.off());
        for (let i = 0; i < 300 && light.state.onOff.onOff !== (action === "on"); i++) await sleep(100);
        requireState(light.state.onOff.onOff === (action === "on"));
    }
    if (action === "watch") {
        // Wait for an independently triggered change without a command or read.
        console.log(JSON.stringify({ role, waitingForChange: true, before }));
        for (let i = 0; i < 900 && light.state.onOff.onOff === before; i++) await sleep(100);
        requireState(light.state.onOff.onOff === !before);
    }
    requireState(await peer.act(a => a.network.subscriptionActive));
    return { role, action, subscribed: true,
        before, on: light.state.onOff.onOff,
        fabric: fingerprint.slice(0, 16) };
}
