// Independent in-memory IP links. Only discovery has a synthetic path.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { ServerNode, ControllerBehavior, FabricId, Seconds, Logger, LogLevel } from "@matter/main";
import { OnOffLightDevice } from "@matter/main/devices/on-off-light";
import { NetworkSimulator, MockNetwork, Environment, Network, MockStorageService, Crypto, Entropy } from "@matter/general";
import { NodeJsCrypto } from "@matter/nodejs";

Logger.defaultLogLevel = LogLevel.ERROR;
setTimeout(() => {
    console.error("Matter integration exceeded 45 seconds");
    process.exit(1);
}, 45000).unref();
const reports = process.argv[2] === "reports";
const matter = process.argv[2] === "matter";
let now = 0, passed = 0, dropped = 0, firstAfterGap;
const host = "fd5a:33b4:1701:1::2";
const lamp = "fd5a:33b4:1701:2::3";
const nodes = [], nets = [];
const interrupted = new Set();
let retried = false;
let outage;

function router() {
    const bridge = spawn(fileURLToPath(new URL("../build-host/matter-transit", import.meta.url)),
        matter ? ["matter"] : reports ? ["reports"] : [], { stdio: ["pipe", "pipe", "inherit"] });
    const finished = new Promise(resolve => bridge.on("close", resolve));
    const pending = [];
    const counts = { wired: 0, thread: 0 };
    createInterface({ input: bridge.stdout }).on("line", line => {
        const { packet, dest, frame, time } = pending.shift();
        if (time && !firstAfterGap) firstAfterGap = packet.sourceAddress;
        if (line === "DROP") {
            assert.ok(!matter && (!reports || !counts.wired) && time && packet.sourceAddress === lamp,
                `unexpected drop from UDP port ${packet.sourcePort} to ${packet.destPort} at ${time}ms`);
            dropped++;
            return;
        }
        assert.ok(line === "PASS " + frame, "packet changed during transit");
        if (packet.sourceAddress === host) {
            counts.wired++;
            if (time === 61000) interrupted.add(frame);
            if (time === 62000 && interrupted.has(frame)) retried = true;
        } else counts.thread++;
        passed++;
        // Lose exactly one datagram after lwIP output, then move both paths.
        // Require the SDK to send the same bytes through the survivor.
        if (outage && packet.sourceAddress === outage.source) {
            if (!outage.frame) {
                assert.ok(counts === outage.failed.counts);
                outage.frame = frame;
                active = returning = outage.survivor;
                return;
            }
            if (outage.frame === frame && counts === outage.survivor.counts) outage.recovered = true;
        }
        dest.router({ ...packet, payload: Uint8Array.from(Buffer.from(line.split(" ")[5], "hex")) });
    });
    return {
        counts,
        send(packet, dest) {
            const { sourceAddress, sourcePort, destAddress, destPort, payload } = packet;
            const frame = [sourceAddress, sourcePort, destAddress, destPort, Buffer.from(payload).toString("hex")].join(" ");
            pending.push({ packet, dest, frame, time: now });
            bridge.stdin.write(now + " " + frame + "\n");
        },
        idle() { return pending.length === 0; },
        async close() {
            bridge.stdin.end();
            assert.equal(await finished, 0);
            assert.equal(pending.length, 0);
        },
    };
}

const primary = router();
let secondary = matter ? router() : undefined;
let active = primary, returning = secondary ?? primary;

function route(net, packet, local) {
    local(packet);
    for (const dest of nets) {
        if (dest === net || packet.kind !== "udp") continue;
        if (packet.destPort === 5353) {
            dest.router(packet);
        } else if (dest.shouldReceive(packet.destAddress)) {
            (packet.sourceAddress === host ? active : returning).send(packet, dest);
        }
    }
}

async function setup(id, ip, controller) {
    const env = new Environment(id);
    const net = new MockNetwork(new NetworkSimulator(), "00:11:22:33:44:0" + (nets.length + 1), [ip]);
    const crypto = new NodeJsCrypto();
    env.set(Crypto, crypto);
    env.set(Entropy, crypto);
    env.set(Network, net);
    new MockStorageService(env);
    net.simulator.router.intercept((packet, local) => route(net, packet, local));
    nets.push(net);
    const config = { environment: env, id, network: { port: controller ? 5550 : 5540, ipv4: false, tcp: false, ble: false } };
    if (controller) Object.assign(config, { commissioning: { enabled: false }, controller: { adminFabricId: FabricId(1) } });
    const root = controller ? ServerNode.RootEndpoint.with(ControllerBehavior) : ServerNode.RootEndpoint;
    const node = await ServerNode.create(root, config);
    nodes.push(node);
    if (!controller) await node.add(OnOffLightDevice);
    await node.start();
    return node;
}

async function until(condition) {
    for (let i = 0; i < 100; i++) {
        if (await condition()) return;
        await sleep(50);
    }
    assert.fail("Matter state did not converge");
}

try {
    const ctl = await setup("control", host, true);
    const dev = await setup("lamp", lamp, false);
    const { passcode, discriminator } = dev.state.commissioning;
    const peer = await ctl.peers.commission({ passcode, discriminator, timeout: Seconds(15) });
    assert.ok(dev.lifecycle.isCommissioned && passed > 0);
    await until(() => peer.act(a => a.network.subscriptionActive));
    const [remote] = peer.parts;
    const [light] = dev.parts;
    assert.equal(light.state.onOff.onOff, false);
    await remote.act(a => a.onOff.on());
    await until(() => light.state.onOff.onOff && remote.state.onOff.onOff);
    await sleep(600);
    assert.ok(active.idle() && returning.idle());
    // Advance only the firmware policy clock. No controller read before the report.
    now = 60000;
    await light.set({ onOff: { onOff: false } });
    await until(() => (reports || matter) ? !remote.state.onOff.onOff : dropped > 0);
    assert.equal(firstAfterGap, lamp);
    assert.equal(remote.state.onOff.onOff, !reports && !matter);
    assert.equal(light.state.onOff.onOff, false);
    console.log("Commissioning and On passed via lwIP. Report after 60s policy gap " +
        (reports || matter ? "received" : "blocked as expected") + " (" + passed + " forwarded).");

    if (matter) {
        // Neither process has seen both sides of a conversation. Swap the two
        // directions without moving or re-commissioning either Matter node.
        await sleep(600);
        assert.ok(primary.idle() && secondary.idle());
        assert.ok(primary.counts.wired > 0 && secondary.counts.thread > 0);
        assert.equal(primary.counts.thread, 0);
        assert.equal(secondary.counts.wired, 0);
        const wiredBefore = primary.counts.wired, threadBefore = secondary.counts.thread;
        [active, returning] = [secondary, primary];
        await remote.act(a => a.onOff.on());
        await until(() => light.state.onOff.onOff && remote.state.onOff.onOff);
        await sleep(600);
        assert.ok(primary.idle() && secondary.idle());
        assert.ok(secondary.counts.wired > 0 && primary.counts.thread > 0);
        firstAfterGap = undefined;
        now = 120000;
        await light.set({ onOff: { onOff: false } });
        await until(() => !remote.state.onOff.onOff);
        assert.equal(firstAfterGap, lamp);
        assert.equal(primary.counts.wired, wiredBefore);
        assert.equal(secondary.counts.thread, threadBefore);
        assert.ok(dev.lifecycle.isCommissioned && await peer.act(a => a.network.subscriptionActive));
        assert.equal(dropped, 0);
        console.log("Split paths passed commissioning, On and delayed reports. Swapping directions preserved control and subscription with zero drops.");

        await sleep(600);
        assert.ok(primary.idle() && secondary.idle());
        outage = { source: host, failed: secondary, survivor: primary };
        await remote.act(a => a.onOff.on());
        await until(() => outage.recovered && light.state.onOff.onOff && remote.state.onOff.onOff);
        await sleep(600);
        assert.ok(primary.idle() && secondary.idle());
        outage = { source: lamp, failed: primary, survivor: secondary };
        await light.set({ onOff: { onOff: false } });
        await until(() => outage.recovered && !remote.state.onOff.onOff);
        outage = undefined;
        assert.ok(dev.lifecycle.isCommissioned && await peer.act(a => a.network.subscriptionActive));
        console.log("Injected one command loss and one report loss. Both retried through the opposite router.");
    } else if (!reports) {
        // A fresh controller command also restores the ordinary 30-second path.
        await remote.act(a => a.onOff.on());
        await until(() => light.state.onOff.onOff);
    } else {
        // Move the return path first. Wired commands still use the primary.
        await sleep(600);
        assert.ok(active.idle());
        secondary = router();
        returning = secondary;
        now = 61000;
        await light.set({ onOff: { onOff: true } });
        await until(() => dropped > 0);
        assert.equal(remote.state.onOff.onOff, false);
        const lost = dropped;
        const off = remote.act(a => a.onOff.off());
        await until(() => !light.state.onOff.onOff && dropped > lost);
        // The request reached the device, but the other router lacks its entry.
        active = returning;
        now = 62000;
        const before = passed;
        await off;
        assert.ok(retried, "expected a controller retry on the second path");
        await remote.act(a => a.onOff.on());
        await until(() => light.state.onOff.onOff && remote.state.onOff.onOff);
        assert.ok(passed > before && dev.lifecycle.isCommissioned);
        await sleep(600);
        await light.set({ onOff: { onOff: false } });
        await until(() => !remote.state.onOff.onOff);
        console.log("Asymmetric return path blocked. Controller retried after both paths switched. On and reports recovered without pairing again.");
    }
} finally {
    for (const node of nodes) await node.close();
    if (secondary) await secondary.close();
    await primary.close();
}
