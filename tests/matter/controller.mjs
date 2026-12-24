// Independent in-memory IP links. Only discovery has a synthetic path.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { ServerNode, ControllerBehavior, FabricId, Seconds, Logger, LogLevel } from "@matter/main";
import { OnOffLightDevice } from "@matter/main/devices/on-off-light";
import { FabricAuthority } from "@matter/main/protocol";
import { NetworkSimulator, MockNetwork, Environment, Network, MockStorageService, Crypto, Entropy } from "@matter/general";
import { NodeJsCrypto } from "@matter/nodejs";

Logger.defaultLogLevel = LogLevel.ERROR;
setTimeout(() => {
    console.error("Matter integration exceeded 45 seconds");
    process.exit(1);
}, 45000).unref();
const reports = process.argv[2] === "reports";
const matter = process.argv[2] === "matter";
const queued = process.argv[2] === "delayed";
const unresolved = ["unanswered", "unconfirmed"].includes(process.argv[2]);
const rebind = process.argv[2] === "rebind";
const restart = rebind || process.argv[2] === "restart";
const groupMode = process.argv[2] === "group";
let multicast;
const dual = groupMode || restart || queued || unresolved || process.argv[2] === "dual";
let controllerStorage;
let controllerPort = 5550;
let blocked;
const originalFrames = new Map();
let intercept, expiry;
const traffic = [];
let now = 0, passed = 0, dropped = 0, firstAfterGap;
const host = "fd5a:33b4:1701:1::2";
const lamp = "fd5a:33b4:1701:2::3";
const nodes = [], nets = [];
const interrupted = new Set();
let retried = false;
let outage;

function router() {
    const bridge = spawn(fileURLToPath(new URL("../build-host/matter-transit", import.meta.url)),
        dual ? ["dual"] : matter ? ["matter"] : reports ? ["reports"] : [], { stdio: ["pipe", "pipe", "inherit"] });
    const finished = new Promise(resolve => bridge.on("close", resolve));
    const pending = [];
    let grantedPort = 5550;
    const counts = { wired: 0, thread: 0 };
    createInterface({ input: bridge.stdout }).on("line", line => {
        const { packet, dest, frame, time, grant, negative } = pending.shift();
        if (negative) {
            assert.equal(line, "DROP");
            negative();
            return;
        }
        if (grant) {
            assert.equal(line, "GRANTED");
            grantedPort = controllerPort;
            grant();
            return;
        }
        if (time && !firstAfterGap) firstAfterGap = packet.sourceAddress;
        if (line === "DROP") {
            if (rebind && grantedPort === 5551 && packet.destAddress === host && packet.destPort === 5550) {
                assert.equal(packet.sourcePort, 5540);
                return;
            }
            if (blocked && packet.sourceAddress === host && packet.sourcePort === 5551) {
                assert.equal(counts, active.counts);
                blocked.add(frame);
                return;
            }
            if (expiry) {
                assert.equal(counts, expiry.router.counts);
                assert.equal(packet.sourceAddress, expiry.source);
                assert.equal(packet.destAddress, expiry.destination);
                assert.equal(time, expiry.deadline);
                expiry.frames.add(frame);
                dropped++;
                return;
            }
            assert.ok(!dual && !matter && (!reports || !counts.wired) && time && packet.sourceAddress === lamp,
                `unexpected drop from UDP port ${packet.sourcePort} to ${packet.destPort} at ${time}ms`);
            dropped++;
            return;
        }
        assert.ok(line === "PASS " + frame, "packet changed during transit");
        if (dual) {
            const wired = packet.sourceAddress === host;
            assert.equal(counts, (wired ? active : returning).counts);
            assert.equal(packet.sourcePort, wired ? grantedPort : 5540);
            assert.equal(packet.destPort, wired ? 5540 : grantedPort);
            if (rebind && !wired && packet.destPort !== controllerPort) return; // Closed controller socket.
            if (rebind && grantedPort === 5550) {
                originalFrames.set(wired ? packet.destAddress + "/out" : packet.sourceAddress + "/in", frame);
            }
            traffic.push({ ip: wired ? packet.destAddress : packet.sourceAddress, wired });
        }
        if (packet.sourceAddress === host) {
            counts.wired++;
            if (time === 61000) interrupted.add(frame);
            if (time === 62000 && interrupted.has(frame)) retried = true;
        } else counts.thread++;
        passed++;
        // Lose exactly one datagram after lwIP output, then move both paths.
        // Require the SDK to send the same bytes through the survivor.
        if (outage && packet.sourceAddress === outage.source &&
            (!outage.destination || packet.destAddress === outage.destination)) {
            if (!outage.frame) {
                assert.ok(counts === outage.failed.counts);
                outage.frame = frame;
                active = returning = outage.survivor;
                return;
            }
            if (outage.frame === frame && counts === outage.survivor.counts) outage.recovered = true;
        }
        if (expiry && counts === expiry.router.counts) {
            assert.ok(time > expiry.deadline, "traffic passed before explicit renewal");
        }
        if (expiry?.frames.has(frame)) {
            assert.equal(counts, expiry.router.counts);
            expiry.recovered = true;
        }
        const deliver = () => dest.router({ ...packet, payload: Uint8Array.from(Buffer.from(line.split(" ")[5], "hex")) });
        if (!intercept?.({ packet, frame, deliver, counts })) deliver();
    });
    return {
        counts,
        grant() {
            return new Promise(grant => {
                pending.push({ grant });
                bridge.stdin.write(`GRANT ${now} ${controllerPort}\n`);
            });
        },
        deny(frame) {
            return new Promise(negative => {
                pending.push({ negative });
                bridge.stdin.write(now + " " + frame + "\n");
            });
        },
        send(packet, dest) {
            if (unresolved) now = Math.floor(performance.now());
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
let secondary = matter || dual ? router() : undefined;
let active = primary, returning = secondary ?? primary;

function route(net, packet, local) {
    local(packet);
    if (groupMode && packet.kind === "udp" && packet.destPort === 5540 && packet.destAddress.startsWith("ff")) {
        assert.equal(packet.sourceAddress, host);
        multicast(packet, nets.filter(dest => dest !== net && dest.shouldReceive(packet.destAddress)));
        return;
    }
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
    const net = new MockNetwork(new NetworkSimulator(), "00:11:22:33:44:0" + (controller ? 1 : nets.length + 1), [ip]);
    const crypto = new NodeJsCrypto();
    env.set(Crypto, crypto);
    env.set(Entropy, crypto);
    env.set(Network, net);
    if (restart && controller) {
        if (controllerStorage) new MockStorageService(env, namespace => controllerStorage.store(namespace).clone());
        else controllerStorage = new MockStorageService(env);
    } else new MockStorageService(env);
    net.simulator.router.intercept((packet, local) => route(net, packet, local));
    nets.push(net);
    const config = { environment: env, id, network: { port: controller ? controllerPort : 5540, ipv4: false, tcp: false, ble: false } };
    if (controller) Object.assign(config, { commissioning: { enabled: false }, controller: { adminFabricId: FabricId(1) } });
    else if (dual) config.commissioning = { discriminator: ip === lamp ? 101 : 202 };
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

async function commission(ctl, id, ip) {
    const dev = await setup(id, ip, false);
    const { passcode, discriminator } = dev.state.commissioning;
    const peer = await ctl.peers.commission({ passcode, discriminator, timeout: Seconds(15) });
    assert.ok(dev.lifecycle.isCommissioned && passed > 0);
    await until(() => peer.act(a => a.network.subscriptionActive));
    const [remote] = peer.parts;
    const [light] = dev.parts;
    assert.equal(light.state.onOff.onOff, false);
    return { dev, peer, remote, light, ip };
}

async function twoLights(ctl) {
    const left = await commission(ctl, "lamp", lamp);
    const right = await commission(ctl, "lamp2", "fd5a:33b4:1701:2::4");
    assert.notEqual(left.peer, right.peer);
    await sleep(600);

    if (groupMode) {
        const { groups } = await import("./group.mjs");
        await groups({
            ctl, left, right, until, sleep, traffic,
            listen(fn) { multicast = fn; },
            switchPaths() {
                assert.ok(primary.idle() && secondary.idle());
                [active, returning] = [secondary, primary];
            },
        });
        assert.equal(dropped, 0);
        return;
    }

    if (queued || unresolved) {
        const paths = {
            use(out, back) { active = out; returning = back; },
            intercept(fn) { intercept = fn; },
        };
        const trial = { left, right, primary, secondary, paths, until, sleep, traffic, host };
        if (queued) await (await import("./delayed.mjs")).delayed(trial);
        else await (await import("./resolution.mjs")).resolution(trial, process.argv[2] === "unconfirmed");
        assert.equal(dropped, 0);
        return;
    }

    async function change(target, other, command, gap = 60000) {
        assert.ok(primary.idle() && secondary.idle());
        assert.equal(target.light.state.onOff.onOff, !command);
        assert.equal(target.remote.state.onOff.onOff, !command);
        const unchanged = other.light.state.onOff.onOff;
        assert.equal(other.remote.state.onOff.onOff, unchanged);
        const otherChanges = [];
        const record = value => otherChanges.push(value);
        other.light.events.onOff.onOff$Changed.on(record);
        other.remote.events.onOff.onOff$Changed.on(record);
        traffic.length = 0;
        try {
            if (command) {
                await target.remote.act(a => a.onOff.on());
            } else {
                // Advance only policy time. The first datagram for this peer
                // must be an unsolicited report, with no controller refresh.
                now += gap;
                await target.light.set({ onOff: { onOff: false } });
            }
            await until(() => target.light.state.onOff.onOff === command &&
                target.remote.state.onOff.onOff === command);
            await sleep(600);
            const path = traffic.filter(event => event.ip === target.ip);
            assert.equal(path[0]?.wired, command);
            assert.ok(path.some(event => !event.wired));
            assert.deepEqual(otherChanges, []);
            assert.equal(other.light.state.onOff.onOff, unchanged);
            assert.equal(other.remote.state.onOff.onOff, unchanged);
        } finally {
            other.light.events.onOff.onOff$Changed.off(record);
            other.remote.events.onOff.onOff$Changed.off(record);
        }
    }

    if (restart) {
        async function identity(node) {
            const { fabrics } = await node.env.load(FabricAuthority);
            assert.equal(fabrics.length, 1);
            const [{ fabricId, fabricIndex, nodeId, rootCert }] = fabrics;
            const root = Buffer.from(rootCert);
            assert.ok(root.length);
            return { fabricId, fabricIndex, nodeId, root };
        }
        const original = await identity(ctl);
        const devices = [left, right];
        const addresses = devices.map(({ peer }) => peer.peerAddress);
        await change(left, right, true);
        await ctl.close();
        await until(() => primary.idle() && secondary.idle());
        assert.equal(nodes[0], ctl);
        nodes.shift();
        nets.shift();
        await right.light.set({ onOff: { onOff: true } });
        [active, returning] = [secondary, primary];
        traffic.length = 0;
        if (rebind) {
            blocked = new Set();
            controllerPort = 5551;
        }
        const starting = setup("control", host, true);
        if (rebind) {
            await until(() => blocked.size);
            assert.equal(traffic.length, 0);
            await primary.deny([...blocked][0]);
            assert.equal(originalFrames.size, 4);
            // Replay captured SDK payloads with fresh UDP checksums. The
            // negative checks stop at lwIP and never reach a Matter peer.
            for (const router of [primary, secondary]) {
                for (const frame of originalFrames.values()) {
                    await router.deny(frame.replace(" 5550 ", " 5551 "));
                }
            }
            await Promise.all([primary.grant(), secondary.grant()]);
            blocked = undefined;
            for (const router of [primary, secondary]) {
                for (const frame of originalFrames.values()) await router.deny(frame);
            }
            console.log("Both routers refused the new port until regranted and then rejected the old port in both directions.");
        }
        const fresh = await starting;
        const current = await identity(fresh);
        assert.ok(current.root.equals(original.root), "fabric root changed");
        for (const key of ["fabricId", "fabricIndex", "nodeId"]) assert.ok(current[key] === original[key]);
        assert.equal([...fresh.peers].length, 2);
        for (const [index, target] of devices.entries()) {
            const peer = fresh.peers.get(addresses[index]);
            assert.ok(peer && peer !== target.peer);
            await until(() => peer.act(a => a.network.subscriptionActive));
            target.peer = peer;
            [target.remote] = peer.parts;
            assert.ok(target.dev.lifecycle.isCommissioned);
            await until(() => target.remote.state.onOff.onOff === true);
            const path = traffic.filter(event => event.ip === target.ip);
            assert.ok(path.some(event => event.wired) && path.some(event => !event.wired));
        }
        await sleep(600);
        await change(left, right, false);
        await change(right, left, false);
        for (const { peer } of devices) assert.ok(await peer.act(a => a.network.subscriptionActive));
        await change(right, left, true);
        await change(left, right, true);
        for (const { peer } of devices) assert.ok(await peer.act(a => a.network.subscriptionActive));
        assert.equal(dropped, 0);
        console.log("Controller restart restored both commissioned peers and subscriptions across swapped paths.");
        return;
    }

    for (const [first, second] of [[left, right], [right, left]]) {
        await change(first, second, true);
        await change(second, first, true);
        await change(first, second, false);
        await change(second, first, false);
        for (const { dev, peer } of [first, second]) {
            assert.ok(dev.lifecycle.isCommissioned && await peer.act(a => a.network.subscriptionActive));
        }
        assert.ok(primary.idle() && secondary.idle());
        if (first === left) [active, returning] = [secondary, primary];
    }
    assert.equal(dropped, 0);
    console.log("Two lights commissioned on one controller port. Independent commands and delayed reports passed before and after the path swap with zero drops.");

    // Exercise a lost command to one subscriber and a lost report from the
    // other while both subscriptions remain live under the same grant.
    outage = { source: host, destination: left.ip, failed: secondary, survivor: primary };
    await change(left, right, true);
    assert.ok(outage.recovered);
    outage = undefined;
    await change(right, left, true);
    outage = { source: right.ip, destination: host, failed: primary, survivor: secondary };
    await change(right, left, false, 30000);
    assert.ok(outage.recovered);
    outage = undefined;
    await change(left, right, false, 29000);
    assert.equal(now, 299000);
    for (const { dev, peer } of [left, right]) {
        assert.ok(dev.lifecycle.isCommissioned && await peer.act(a => a.network.subscriptionActive));
    }
    assert.equal(dropped, 0);
    console.log("Both subscriptions survived a command loss and a report loss on different lights through 299 seconds of policy time.");

    // Renew only the wired path. The lamp acts while the response path
    // remains closed. A later grant must pass an actual SDK retry.
    [active, returning] = [primary, secondary];
    now = 300000;
    await active.grant();
    expiry = { router: returning, source: left.ip, destination: host, deadline: now, frames: new Set() };
    let completed = false;
    const on = left.remote.act(a => a.onOff.on()).then(() => { completed = true; });
    await until(() => left.light.state.onOff.onOff && expiry.frames.size);
    assert.equal(completed, false);
    assert.equal(right.light.state.onOff.onOff, false);
    now += 1000;
    await returning.grant();
    await on;
    await until(() => expiry.recovered && left.remote.state.onOff.onOff);
    expiry = undefined;
    await sleep(600);

    // At the next boundary the earlier grant expires first. Swap paths
    // and require an unsolicited report to fail before explicit renewal.
    [active, returning] = [secondary, primary];
    now = 600000;
    expiry = { router: returning, source: right.ip, destination: host, deadline: now, frames: new Set() };
    await right.light.set({ onOff: { onOff: true } });
    await until(() => expiry.frames.size);
    assert.equal(right.remote.state.onOff.onOff, false);
    now += 500;
    await returning.grant();
    await until(() => expiry.recovered && right.remote.state.onOff.onOff);
    expiry = undefined;
    for (const { dev, peer } of [left, right]) {
        assert.ok(dev.lifecycle.isCommissioned && await peer.act(a => a.network.subscriptionActive));
    }
    console.log("Split grants expired at 300s and 600s. Response and unsolicited report retries passed after explicit renewal.");
}

async function singleLight(ctl) {
    const { dev, peer, remote, light } = await commission(ctl, "lamp", lamp);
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
}

try {
    const ctl = await setup("control", host, true);
    if (dual) await twoLights(ctl);
    else await singleLight(ctl);
} finally {
    for (const node of nodes) await node.close();
    if (secondary) await secondary.close();
    await primary.close();
}
