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
let now = 0, passed = 0, dropped = 0, firstAfterGap;
const host = "fd5a:33b4:1701:1::2";
const lamp = "fd5a:33b4:1701:2::3";
const nodes = [], nets = [];
const interrupted = new Set();
let retried = false;

function router() {
    const bridge = spawn(fileURLToPath(new URL("../build-host/matter-transit", import.meta.url)),
        reports ? ["reports"] : [], { stdio: ["pipe", "pipe", "inherit"] });
    const finished = new Promise(resolve => bridge.on("close", resolve));
    const pending = [];
    let wiredSeen = false;
    createInterface({ input: bridge.stdout }).on("line", line => {
        const { packet, dest, frame, time } = pending.shift();
        if (time && !firstAfterGap) firstAfterGap = packet.sourceAddress;
        if (line === "DROP") {
            assert.ok((!reports || !wiredSeen) && time && packet.sourceAddress === lamp, "unexpected drop");
            dropped++;
            return;
        }
        assert.ok(line === "PASS " + frame, "packet changed during transit");
        if (packet.sourceAddress === host) {
            wiredSeen = true;
            if (time === 61000) interrupted.add(frame);
            if (time === 62000 && interrupted.has(frame)) retried = true;
        }
        passed++;
        dest.router({ ...packet, payload: Uint8Array.from(Buffer.from(line.split(" ")[5], "hex")) });
    });
    return {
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
let active = primary, returning = primary;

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
    assert.ok(active.idle());
    // Advance only the firmware policy clock. No controller read before the report.
    now = 60000;
    await light.set({ onOff: { onOff: false } });
    await until(() => reports ? !remote.state.onOff.onOff : dropped > 0);
    assert.equal(firstAfterGap, lamp);
    assert.equal(remote.state.onOff.onOff, !reports);
    assert.equal(light.state.onOff.onOff, false);
    console.log("Commissioning and On passed via lwIP. Report after 60s policy gap " +
        (reports ? "received" : "blocked as expected") + " (" + passed + " forwarded).");

    if (!reports) {
        // A fresh controller command also restores the ordinary 30-second path.
        await remote.act(a => a.onOff.on());
        await until(() => light.state.onOff.onOff);
    } else {
        // Move the return path first. Wired commands still use the primary.
        await sleep(600);
        assert.ok(active.idle());
        returning = router();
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
    if (returning !== primary) await returning.close();
    await primary.close();
}
