// Real Matter.js exchanges on an isolated IP simulator. No physical radios.
import assert from "node:assert/strict";
import { fork, execFileSync } from "node:child_process";
import { once } from "node:events";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline";
import { mkdtempSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { config } from "@matter/nodejs/config";

process.umask(0o077);
const dir = mkdtempSync(join(tmpdir(), "openbr-bench-"));
Object.assign(config, { defaultStoragePath: dir, loadProcessArgv: false, loadProcessEnv: false,
    loadConfigFile: false, installNetwork: false });
const { Logger, LogLevel, ServerNode } = await import("@matter/main");
const { OnOffLightDevice } = await import("@matter/main/devices/on-off-light");
const { Environment, Network, NetworkSimulator, MockNetwork, MockStorageService, Crypto, Entropy } =
    await import("@matter/general");
const { NodeJsCrypto } = await import("@matter/nodejs");

Logger.level = LogLevel.ERROR;

const immediate = process.argv[2] === "--recover-close";
const lostResponse = process.argv[2] === "--lost-response";
const lostClose = immediate || process.argv[2] === "--lost-close";
const groupOutage = process.argv[2] === "--group-outage";
const groupPartial = process.argv[2] === "--group-partial";
const switchNexus = groupPartial || groupOutage || process.argv[2] === "--group-switch-nexus";
const groupNexus = switchNexus || process.argv[2] === "--group-nexus";
const switchTransit = switchNexus || process.argv[2] === "--group-switch-transit";
const groupTransit = switchTransit || groupNexus || process.argv[2] === "--group-transit";
const groupRecover = process.argv[2] === "--group-recover";
const groupRenumber = groupRecover || process.argv[2] === "--group-renumber";
const groupSwitch = switchTransit || process.argv[2] === "--group-switch";
const groups = groupSwitch || groupRenumber || groupTransit || process.argv[2] === "--groups";
const commands = process.argv[2] === "--commands";
const pairedTransit = process.argv[2] === "--paired-transit";
const litRenumber = process.argv[2] === "--lit-renumber";
const renumberTransit = process.argv[2] === "--renumber-transit";
const renumber = litRenumber || renumberTransit || process.argv[2] === "--renumber";
const watchdog = setTimeout(() => process.exit(2), lostResponse || lostClose || groupPartial ? 210000 : commands || pairedTransit || groups || renumber ? 120000 : 60000);
const symmetric = process.argv[2] === "--lit-symmetric-transit";
const litTransit = symmetric || process.argv[2] === "--lit-transit";
const expiry = process.argv[2] === "--lit-expiry";
const resolveProxy = process.argv[2] === "--lit-proxy";
const resolveLocal = resolveProxy || process.argv[2] === "--lit-resolve";
const cold = resolveLocal || process.argv[2] === "--lit-cold";
const lit = litRenumber || lostClose || litTransit || expiry || cold || process.argv[2] === "--lit";
const nested = !lit && !commands && !lostResponse;
const cfg = { interface: "fake0", controller: "fd5a:33b4:1701:1::2", port: 5550,
    always_on: { address: "fd5a:33b4:1701:2::3", endpoint: nested ? 2 : 1 }, sleepy: { address: "fd5a:33b4:1701:2::4", endpoint: 1 } };
const transit = (renumberTransit || switchTransit) ? (await import("./bench-handoff.mjs")).renumberTransit(cfg)
    : expiry ? (await import("./bench-handoff.mjs")).litExpiry(cfg)
    : (litTransit || pairedTransit || resolveProxy || process.argv[2] === "--transit") ? (await import("./bench-handoff.mjs")).handoff({ symmetric }) : undefined;
const sim = new NetworkSimulator();
const env = Environment.default;
const devices = {}, lights = {};
writeFileSync(join(dir, "network.json"), JSON.stringify(cfg));
let child;
const encryptedOns = new Set();
let groupAddress, groupRadio, groupFrames = 0, waitingForSocket = false;
const events = [];
const requests = new Set(), replies = new Set();
function observe(packet) {
    if (renumber) {
        if (packet.destAddress === cfg.controller) {
            assert.equal(packet.sourcePort, 5540);
            assert.equal(packet.destPort, cfg.port);
            replies.add(packet.sourceAddress);
        } else requests.add(packet.destAddress);
    }
    if (commands || groups || (renumber && !litRenumber)) events.push([Date.now(), packet.sourceAddress, packet.sourcePort, packet.destAddress,
        packet.destPort, Buffer.from(packet.payload).toString("hex")]);
}
const drops = new Map();
const loss = { requests: 0, replies: 0, ons: 0, offs: 0, disconnected: false, mute: false };
let watch, missedClose = 0, offlineReports = 0;
let coldReady;
let coldInbound = 0, coldAccepted = 0;
function shouldDrop(packet) {
    if (loss.mute && packet.sourceAddress === cfg.always_on.address) {
        ++loss.replies;
        return true;
    }
    const entry = drops.get(packet.sourceAddress);
    if (entry && !entry.lost) {
        entry.lost = Buffer.from(packet.payload);
        return true;
    }
    if (entry?.lost.equals(packet.payload)) entry.retried = true;
    return false;
}
sim.router.add(packet => {
    if (packet.destAddress !== cfg.controller) return;
    if (cold && packet.sourceAddress === cfg.sleepy.address) coldInbound++;
    // A new IPC process can exist before it binds UDP. The simulator must
    // drop retries from earlier sessions during that gap, just as UDP does.
    if (waitingForSocket) return;
    if (!child?.connected) {
        if (missedClose && packet.sourceAddress === cfg.sleepy.address) offlineReports++;
        return;
    }
    // Measure renumbered transit on the controller side of the simulated gateways.
    if (!renumberTransit && !switchTransit) observe(packet);
    const receiver = child;
    if (transit) transit.route(packet, false, shouldDrop, result => {
        if (renumberTransit || switchTransit) observe(result);
        if (receiver.connected) receiver.send(result);
    });
    else if (!shouldDrop(packet)) receiver.send(packet);
});

async function command(role, action, expectFailure = false, pin, controlReady) {
    const args = [dir, role, action];
    const lose = lostClose && !missedClose && role === "sleepy" && action === "status";
    const interrupt = groupRecover && action === "renumber";
    if (interrupt) args.push("--interrupt-promotion");
    else if (lose) args.push("--lose-close");
    else if (expiry && action === "on") args.push("--lit-expiry");
    else if (resolveProxy && action === "off") args.push("--lit-restored");
    else if (cold && action === "on") args.push(resolveLocal ? "--lit-resolve" : "--lit-cold");
    else if (controlReady) args.push("--lit-control");
    else if (lit && role !== "always_on" && action !== "pair") args.push("--check-in");
    waitingForSocket = groups && ["group-on", "group-off"].includes(action);
    child = fork(new URL("./bench-ipc.mjs", import.meta.url), args,
        { silent: true, serialization: "advanced" });
    const done = once(child, "close");
    let delivery, deliveryError, messages = 0, lostAt;
    child.on("message", packet => {
        ++messages;
        if (packet === "group-listening") {
            assert.ok(waitingForSocket);
            waitingForSocket = false;
            return;
        }
        if (controlReady && typeof packet === "string") {
            if (packet === "listening") controlReady.resolve();
            else assert.equal(packet, "accepted");
            return;
        }
        if (expiry && typeof packet === "string") return transit.signal(packet);
        if (cold && typeof packet === "string") {
            if (packet === "listening") coldReady.resolve();
            else {
                assert.equal(packet, "accepted");
                coldAccepted++;
            }
            return;
        }
        observe(packet);
        assert.equal(packet.sourceAddress, cfg.controller);
        assert.equal(packet.sourcePort, cfg.port);
        const roles = role === "both" ? Object.keys(devices) : [role];
        assert.equal(packet.destPort, 5540);
        assert.ok(packet.payload.byteLength <= 1232);
        if (groups && packet.destAddress.startsWith("ff")) {
            assert.equal(packet.kind, "udp");
            assert.equal(role, "both");
            assert.ok(action === "group-on" || action === "group-off");
            assert.equal(packet.destAddress, groupAddress);
            assert.equal(++groupFrames, 1);
            // Deliver only through the SDK's enrolled multicast listeners.
            // Calling sim.router as well would deliver the datagram twice.
            const members = roles.map(key => devices[key].env.get(Network))
                .filter(net => net.shouldReceive(packet.destAddress));
            assert.equal(members.length, 2);
            if (groupTransit) {
                const frame = [packet.sourceAddress, packet.sourcePort, groupAddress, 5540,
                    Buffer.from(packet.payload).toString("hex")].join(" ");
                const revoke = switchTransit && action === "group-off" ? "RENUMBER" : "OFF";
                const lines = execFileSync(fileURLToPath(new URL("../build-host/matter-group", import.meta.url)),
                    [groupAddress, "--hops-8"], { encoding: "utf8", timeout: 5000,
                        input: revoke + "\n0 " + frame + "\nON\n3000 " + frame + "\n3001 " + frame + "\n" });
                assert.ok(lines === revoke + "\nDROP\nON\nPASS " + frame + "\nDROP\n", "unexpected lwIP group result");
                packet.payload = Uint8Array.from(Buffer.from(lines.split("\n")[3].split(" ")[5], "hex"));
            }
            if (groupNexus) {
                // Nexus verifies independent UDP receipts. Only deliver
                // bytes returned for the corresponding Thread listener.
                assert.deepEqual(roles, ["always_on", "sleepy"]);
                assert.notEqual(members[0], members[1]);
                const mask = groupOutage && expectFailure === "outage" ? 0 :
                    groupPartial && expectFailure === "awake-only" ? 1 :
                    groupPartial && expectFailure === "sleepy-only" ? 2 : 3;
                if (mask !== 3) {
                    assert.equal(action, mask ? "group-on" : "group-off");
                    lostAt = performance.now();
                }
                const hex = Buffer.from(packet.payload).toString("hex");
                if (groupPartial && action === "group-on") {
                    assert.ok(!encryptedOns.has(hex), "reused group On datagram");
                    encryptedOns.add(hex);
                }
                delivery = groupRadio.transmit(mask, hex).then(receipts => {
                    assert.ok(members.every(net => net.shouldReceive(groupAddress)));
                    for (const [i, net] of members.entries()) {
                        if (!(mask & (1 << i))) {
                            assert.equal(receipts[i], "-");
                            continue;
                        }
                        const payload = Uint8Array.from(Buffer.from(receipts[i], "hex"));
                        net.router({ ...packet, payload });
                    }
                }).catch(error => {
                    deliveryError = error;
                    child.kill();
                });
                return;
            }
            for (const net of members) net.router(packet);
            return;
        }
        assert.ok(roles.some(key => cfg[key].address === packet.destAddress));
        if (loss.disconnected) {
            assert.equal(packet.destAddress, cfg.always_on.address);
            ++loss.requests;
            return;
        }
        if (packet.loseClose) {
            assert.ok(lose && ++missedClose === 1);
            return;
        }
        if (transit) transit.route(packet, true, undefined, result => sim.router(result));
        else sim.router(packet);
    });
    let errors = "";
    child.stderr.on("data", data => errors += data);
    let ready;
    const output = [];
    createInterface({ input: child.stdout }).on("line", line => {
        const event = JSON.parse(line);
        if (event.waitingForChange) {
            assert.equal(action, "watch");
            assert.equal(ready, undefined);
            ready = event;
            for (const { role: key, before } of event.states) {
                if (role === "both") drops.set(cfg[key].address, {});
                void lights[key].set({ onOff: { onOff: !before } });
            }
        } else output.push(event);
    });
    const input = action === "pair" ? String(pin ?? devices[role].state.commissioning.passcode) : "";
    child.stdin.end(input);
    const [exit] = await done;
    await delivery;
    if (deliveryError) throw deliveryError;
    if (input) assert.ok(!errors.includes(input) && !JSON.stringify(output).includes(input));
    if (interrupt) {
        assert.equal(exit, 73, errors);
        assert.equal(output.length, 0);
        return;
    }
    if (expectFailure) {
        assert.equal(exit, 1);
        assert.equal(output.length, 0);
        assert.match(errors, /^Matter bench failed during /);
        if (lostResponse) {
            assert.match(errors, /^Matter bench failed during on\./);
            const warning = /Command outcome unknown\. Run status before any further command\./;
            assert.equal(warning.test(errors), !loss.disconnected);
        }
        if (["outage", "awake-only", "sleepy-only"].includes(expectFailure)) {
            const observed = expectFailure === "outage" ? 0 : 1;
            assert.ok(errors.startsWith(`Matter bench failed during group report timeout (${observed}/2 changes observed).`), errors);
            assert.match(errors, /Command outcome unknown\. Run both group-status before any further command\./);
            assert.ok(delivery && performance.now() - lostAt >= 29000);
        }
        if (expectFailure === "quarantine") {
            assert.match(errors, /^Matter bench failed during private workspace validation\./);
            assert.equal(messages, 0, "quarantined controller emitted traffic or opened sockets");
        }
        return;
    }
    assert.equal(exit, 0, errors);
    assert.equal(output.length, 1);
    assert.equal(output[0].transport, "ipc");
    if (action === "watch") {
        const result = output[0];
        if (role === "both") watch = [ready, result];
        assert.equal(ready.role, role);
        assert.equal(ready.port, cfg.port);
        // Independent packed IPv6 and big-endian port fixture shared with the pcap verifier.
        assert.equal(ready.binding, "27985d8f3d0b83ce634666c03b5256836a7eb2b8c462146d75204fe6c0741068");
        for (const field of ["transport", "fabric", "port", "binding", "started_ms", "ready_ms"])
            assert.equal(result[field], ready[field]);
        assert.ok(Number.isSafeInteger(ready.started_ms) && ready.started_ms > 0 && ready.started_ms < ready.ready_ms);
        assert.ok(Number.isSafeInteger(ready.ready_ms) && ready.ready_ms > 0);
        assert.ok(Number.isSafeInteger(result.completed_ms) && result.completed_ms - ready.ready_ms <= 90000);
        assert.deepEqual(ready.states, result.states.map(({ role, before }) =>
            ({ role, endpoint: cfg[role].endpoint, before, interruptions: 0 })));
        for (const state of result.states) {
            assert.equal(state.endpoint, cfg[state.role].endpoint);
            assert.ok(Number.isSafeInteger(state.changed_ms));
            assert.ok(ready.ready_ms <= state.changed_ms && state.changed_ms <= result.completed_ms);
            assert.equal(state.on, !state.before);
            assert.equal(state.interruptions, 0);
        }
    }
    return output[0];
}
function resolveThroughProxy(instance) {
    const output = execFileSync(process.env.OPENBR_LOOKUP, ["--matter-local", instance],
        { encoding: "utf8", timeout: 10000 });
    const match = /^RESOLVED ([0-9a-fA-F:]+) ([0-9]+)\n?$/.exec(output);
    assert.ok(match, "Expected one simulated Thread DNS-SD result");
    return { type: "udp", ip: new URL("http://[" + match[1] + "]/").hostname.slice(1, -1), port: Number(match[2]) };
}

// A LIT ICD with a server-side subscription suppresses Check-In messages.
// Verify the previous controller actually closed it before each restart.
// The virtual server stays reachable and its idle/wake transitions are driven
// here, so this exercises the protocol and disk store only.
async function litRestart(dev) {
    const { SessionManager } = await import("@matter/main/protocol");
    const first = await command("sleepy", "pair");
    const icd = () => dev.state.icdManagement;
    assert.ok(first.subscribed && !first.on);
    assert.equal(icd().registeredClients.length, 1);
    const activeCount = () => {
        const sessions = dev.env.get(SessionManager).sessions;
        const active = [...sessions].flatMap(session => [...session.subscriptions]);
        return active.length;
    };
    const checkClosed = async () => {
        // A graceful close can still be queued at the firmware bridge.
        const until = performance.now() + 1000;
        while (activeCount() && performance.now() < until) await sleep(10);
        assert.equal(activeCount(), 0);
    };
    await checkClosed();
    if (cold || expiry) {
        const light = lights.sleepy;
        const changes = [];
        light.events.onOff.onOff$Changed.on(on => changes.push(on));
        const before = icd().icdCounter;
        const wake = async () => {
            await dev.act(a => a.icdManagement.enterIdleMode());
            await dev.act(a => a.icdManagement.triggerUserActiveMode());
        };
        const unchanged = (restoring = false) => {
            assert.equal(activeCount(), 0);
            assert.deepEqual(changes, restoring ? [true] : []);
            assert.equal(light.state.onOff.onOff, restoring);
        };
        let result;
        if (cold) {
            // Only forget the address last learned from CASE. Keep the
            // registration, keys, fabric and remote endpoint unchanged.
            const { PeerSet } = await import("@matter/main/protocol");
            async function coldCommand(restoring) {
                const [{ fabricIndex, checkInNodeId: nodeId }] = icd().registeredClients;
                const peer = dev.env.get(PeerSet).get({ fabricIndex, nodeId });
                assert.ok(peer && !peer.sessions.size);
                const { operationalAddress } = peer.descriptor;
                assert.ok(operationalAddress?.type === "udp" && operationalAddress.ip === cfg.controller &&
                    operationalAddress.port === cfg.port);
                if (resolveProxy && !restoring) await transit.cutBeforeWake(cfg);
                const prior = icd().icdCounter;
                coldReady = Promise.withResolvers();
                peer.descriptor.operationalAddress = undefined;
                const pending = command("sleepy", restoring ? "off" : "on");
                await Promise.race([coldReady.promise, pending.then(() => assert.fail("Control before wake"))]);
                const received = coldInbound;
                await wake();
                await sleep(500);
                // A real sender attempt advances the counter even when no
                // address resolves. This rules out a skipped wake or backoff.
                assert.notEqual(icd().icdCounter, prior);
                assert.equal(peer.descriptor.operationalAddress, undefined);
                assert.equal(coldInbound, received);
                assert.equal(coldAccepted, restoring ? 1 : 0);
                unchanged(restoring);
                const missed = icd().icdCounter;
                if (resolveLocal) {
                    // Use the light's registered client identity. Only the
                    // independent LocalOnly resolver supplies an address and port.
                    const { FabricManager, getOperationalDeviceQname } = await import("@matter/main/protocol");
                    const fabric = [...dev.env.get(FabricManager)].find(f => f.fabricIndex === fabricIndex);
                    const instance = getOperationalDeviceQname(fabric.globalId, nodeId).split(".")[0];
                    const resolved = resolveProxy ? resolveThroughProxy(instance) : JSON.parse(execFileSync("python3",
                        [fileURLToPath(new URL("../tests/mac_matter_publisher.py", import.meta.url)), "--resolve"],
                        { input: instance, encoding: "utf8", timeout: 8000 }));
                    assert.equal(resolved.ip, cfg.controller);
                    assert.equal(resolved.port, cfg.port);
                    peer.descriptor.operationalAddress = resolved;
                } else peer.descriptor.operationalAddress = operationalAddress;
                await sleep(100);
                assert.equal(coldInbound, received);
                unchanged(restoring);
                await wake();
                const response = await pending;
                assert.notEqual(icd().icdCounter, missed);
                assert.equal(coldAccepted, restoring ? 2 : 1);
                await checkClosed();
                assert.equal(response.fabric, first.fabric);
                assert.equal(icd().registeredClients.length, 1);
                return response;
            }
            result = await coldCommand(false);
            if (resolveProxy) {
                assert.ok(result.subscribed && result.transitioned && !result.before && result.on);
                assert.deepEqual(changes, [true]);
                await transit.restore();
                const restored = await coldCommand(true);
                assert.ok(restored.subscribed && restored.transitioned && restored.before && !restored.on);
                assert.deepEqual(changes, [true, false]);
                await transit.checkCold();
                console.log("PASS simulated Thread DNS-SD rediscovered the LocalOnly controller on survivor On and restored Off");
                return;
            }
        } else result = await transit.run(() => command("sleepy", "on"), wake, unchanged);
        await checkClosed();
        assert.notEqual(icd().icdCounter, before);
        assert.equal(result.fabric, first.fabric);
        assert.ok(result.subscribed && result.transitioned && !result.before && result.on);
        assert.equal(icd().registeredClients.length, 1);
        assert.deepEqual(changes, [true]);
        if (resolveLocal) console.log("PASS macOS LocalOnly operational SRV and AAAA restored the virtual Check-In destination");
        console.log(cold ? "PASS missing controller address prevented LIT Check-In, restored address and fresh wake enabled one transition"
            : "PASS expired grants dropped LIT Check-In on both routers, fresh wake restored control once");
        return;
    }
    const [{ checkInNodeId, fabricIndex }] = icd().registeredClients;
    async function wakeFor(role, action, expectStale = false) {
        const before = icd().icdCounter;
        const ready = litTransit && role === "sleepy" && ["on", "off"].includes(action)
            ? Promise.withResolvers() : undefined;
        const pending = command(role, action, false, undefined, ready);
        async function wake() {
            await dev.act(a => a.icdManagement.enterIdleMode());
            await dev.act(a => a.icdManagement.triggerUserActiveMode());
        }
        let result;
        if (ready) {
            // One wake per captured command, after UDP and the Check-In handler are ready.
            await Promise.race([ready.promise, pending.then(() => assert.fail("Control before wake"))]);
            await wake();
            result = await pending;
        } else {
            // A stale subscription may suppress Check-In until it expires.
            while (!(result = await Promise.race([pending, sleep(1000, undefined, { ref: false })]))) await wake();
        }
        if (!expectStale) await checkClosed();
        assert.notEqual(icd().icdCounter, before);
        assert.equal(icd().registeredClients.length, 1);
        assert.equal(icd().registeredClients[0].checkInNodeId, checkInNodeId);
        assert.equal(icd().registeredClients[0].fabricIndex, fabricIndex);
        assert.equal(result.fabric, first.fabric);
        return result;
    }
    if (litRenumber) {
        const other = await command("always_on", "pair");
        assert.equal(other.fabric, first.fabric);
        movePeers(nextNetwork());
        requests.clear();
        replies.clear();
        // Both this process and the next require an SDK-accepted Check-In.
        // wakeFor also verifies the device discarded each subscription.
        const result = await wakeFor("both", "renumber");
        assert.ok(result.subscribed && result.action === "renumber" && result.role === "both");
        const expected = new Set([cfg.always_on.address, cfg.sleepy.address]);
        assert.deepEqual(requests, expected);
        assert.deepEqual(replies, expected);
        assert.deepEqual(JSON.parse(readFileSync(join(dir, "network.json"), "utf8")), cfg);
        assert.ok(!lights.sleepy.state.onOff.onOff && !lights.always_on.state.onOff.onOff);
        requests.clear();
        const transition = await wakeFor("sleepy", "on");
        assert.deepEqual(requests, new Set([cfg.sleepy.address]));
        assert.equal(transition.binding, result.binding);
        assert.ok(transition.transitioned && transition.on && lights.sleepy.state.onOff.onOff);
        console.log("PASS registered LIT Check-In after renumber and fresh-process control on the same fabric");
        return;
    }
    if (transit) {
        const other = await command("always_on", "pair");
        assert.equal(other.fabric, first.fabric);
        const joint = await wakeFor("both", "watch");
        assert.ok(joint.states.every(state => !state.before && state.on));
        assert.equal(drops.size, 2);
        for (const entry of drops.values()) assert.ok(entry.retried);
        drops.clear();
        async function control(target) {
            const action = target ? "on" : "off";
            const sleepy = await wakeFor("sleepy", action);
            assert.equal(lights.sleepy.state.onOff.onOff, target);
            assert.equal(lights.always_on.state.onOff.onOff, !target);
            const awake = await command("always_on", action);
            for (const row of [sleepy, awake]) {
                assert.ok(row.transitioned && row.on === target && row.fabric === first.fabric);
                assert.equal(lights[row.role].state.onOff.onOff, target);
            }
            return [sleepy, awake];
        }
        await transit.controlWindow(() => control(false));
        await sleep(5);
        await transit.restore();
        await transit.controlWindow(() => control(true));
        await transit.check(watch, cfg, { requireCheckIn: true });
        console.log("PASS LIT Check-In and control on survivor and restored paths");
        return;
    }
    function checkStatus(result, expected) {
        assert.equal(result.role, "sleepy");
        assert.equal(result.action, "status");
        assert.equal(result.subscribed, true);
        assert.equal(result.before, expected);
        assert.equal(result.on, expected);
        assert.equal(result.check_in_before_send, true);
        assert.ok(Number.isSafeInteger(result.check_in_accepted_ms));
        assert.ok(result.started_ms <= result.check_in_accepted_ms && result.check_in_accepted_ms <= result.completed_ms);
    }
    for (const action of ["status", "on", "off"]) {
        const fault = lostClose && action === "status";
        const result = await wakeFor("sleepy", action, fault);
        if (!fault && action === "status") checkStatus(result, false);
        if (fault) {
            assert.equal(missedClose, 1);
            assert.equal(activeCount(), 1);
            const start = performance.now();
            if (immediate) {
                const recovered = await wakeFor("sleepy", "status");
                checkStatus(recovered, false);
                console.log("PASS immediate status after lost CloseSession recovered in",
                    Math.round(performance.now() - start), "ms");
            } else {
                // No controller, artificial wake or subscription cancellation during this wait.
                while (activeCount() && performance.now() - start < 180000) await sleep(100);
                assert.equal(activeCount(), 0);
                assert.ok(offlineReports >= 2);
                console.log("PASS lost CloseSession, stale subscription expired after",
                    Math.round(performance.now() - start), "ms with", offlineReports, "offline datagrams");
                // Contradict the controller's saved Off only after the stale
                // subscription has expired. Recovery must be read-only.
                const light = lights.sleepy;
                const changes = [];
                const record = value => changes.push(value);
                light.events.onOff.onOff$Changed.on(record);
                try {
                    await light.set({ onOff: { onOff: true } });
                    checkStatus(await wakeFor("sleepy", "status"), true);
                    assert.equal(light.state.onOff.onOff, true);
                    assert.deepEqual(changes, [true]);
                } finally {
                    light.events.onOff.onOff$Changed.off(record);
                }
                await light.set({ onOff: { onOff: false } });
                console.log("PASS fresh Check-In recovered the offline On state without actuation");
            }
        }
        assert.ok(result.subscribed);
        assert.equal(result.on, action === "on");
        if (action !== "status") assert.equal(result.transitioned, true);
        assert.equal(lights.sleepy.state.onOff.onOff, result.on);
    }
    console.log("PASS virtual LIT registration, CASE closure, Check-In and fresh-process control");
}

// Move the existing server sockets and retain the controller's disk store.
// Each command starts a new controller, including the post-move reads.
function nextNetwork() {
    const next = structuredClone(cfg);
    next.always_on.address = "fd5a:33b4:1701:3::3";
    next.sleepy.address = "fd5a:33b4:1701:3::4";
    return next;
}

function movePeers(next) {
    writeFileSync(join(dir, "network-next.json"), JSON.stringify(next));
    for (const role of Object.keys(devices)) {
        const net = devices[role].env.get(Network);
        net.deleteAddr(cfg[role].address);
        net.addAddr(next[role].address);
        assert.ok(!net.shouldReceive(cfg[role].address) && net.shouldReceive(next[role].address));
    }
    Object.assign(cfg, next);
}

async function renumberPeers() {
    const roles = Object.keys(devices);
    const network = join(dir, "network.json");
    const saved = () => JSON.parse(readFileSync(join(dir, "binding.json"), "utf8"));
    let fabric;
    let binding = "27985d8f3d0b83ce634666c03b5256836a7eb2b8c462146d75204fe6c0741068";
    async function exchange(role, action) {
        requests.clear();
        replies.clear();
        const result = await command(role, action);
        const expected = new Set((role === "both" ? roles : [role]).map(key => cfg[key].address));
        assert.deepEqual(requests, expected);
        // The other server may retry a report from the previous process.
        // Every sender must use a current address, including those retries.
        for (const ip of expected) assert.ok(replies.has(ip));
        for (const ip of replies) assert.ok(roles.some(key => ip === cfg[key].address));
        assert.equal(result.role, role);
        assert.equal(result.action, action);
        assert.equal(result.subscribed, true);
        fabric ??= result.fabric;
        assert.equal(result.fabric, fabric);
        assert.equal(result.binding, binding);
        if (role !== "both") {
            assert.equal(result.endpoint, cfg[role].endpoint);
            assert.equal(result.before, action === "off");
            assert.equal(result.on, action === "on");
            if (action === "on" || action === "off") assert.equal(result.transitioned, true);
            assert.equal(lights[role].state.onOff.onOff, result.on);
        }
        return result;
    }
    async function captureCommands(actions) {
        const rows = [];
        events.length = 0;
        for (const action of actions) for (const role of roles) rows.push(await exchange(role, action));
        return { rows, events: events.splice(0) };
    }
    const initial = await captureCommands(["pair", "on", "off"]);
    // Leave both lights on for the stale-state check outside the capture windows.
    for (const role of roles) await exchange(role, "on");
    const original = saved();
    const next = nextNetwork();
    // A file edit alone must fail before sending to either address.
    writeFileSync(network, JSON.stringify(next));
    requests.clear();
    await command("always_on", "status", true);
    assert.equal(requests.size, 0);
    assert.deepEqual(saved(), original);
    writeFileSync(network, JSON.stringify(cfg));
    const nextFile = join(dir, "network-next.json");
    writeFileSync(nextFile, JSON.stringify({ ...next, always_on: { ...next.always_on, endpoint: 1 } }));
    await command("both", "renumber", true);
    assert.equal(requests.size, 0);
    assert.deepEqual(saved(), original);
    assert.deepEqual(JSON.parse(readFileSync(network, "utf8")), cfg);
    if (renumberTransit) await transit.renumber(next);
    movePeers(next);
    binding = "6c6fe50acc5b9e88930a964e6cf80e7a6778e61f87c7fe5f1dbace425a86cae4";
    await exchange("both", "renumber");
    assert.deepEqual(JSON.parse(readFileSync(network, "utf8")), cfg);
    assert.equal(saved().fingerprint, original.fingerprint);
    assert.notEqual(saved().binding, original.binding);
    for (const role of roles) {
        assert.ok(devices[role].lifecycle.isCommissioned && lights[role].state.onOff.onOff);
        // Contradict the last state saved by the controller before reading.
        await lights[role].set({ onOff: { onOff: false } });
    }
    for (const role of roles) await exchange(role, "status");
    const later = await captureCommands(["on", "off"]);
    if (renumberTransit) await transit.check();
    execFileSync("python3", [fileURLToPath(new URL("../tests/bench_renumber.py", import.meta.url))], {
        input: JSON.stringify([initial, later]), stdio: ["pipe", "inherit", "inherit"],
    });
    console.log("PASS both lights moved to a new /64, fresh controllers read and toggled each on the original fabric");
}

async function groupRestart() {
    const evidence = [];
    const roles = Object.keys(devices);
    const path = join(dir, "group-ready.json");
    let fabric, receipt;
    for (const role of roles) {
        const result = await command(role, "pair");
        fabric ??= result.fabric;
        assert.equal(result.fabric, fabric);
        assert.ok(result.subscribed && devices[role].lifecycle.isCommissioned);
        assert.equal(result.on, false);
        assert.equal(lights[role].state.onOff.onOff, false);
    }
    let localChange;
    const changes = roles.map(role => {
        const values = [];
        lights[role].events.onOff.onOff$Changed.on(value => {
            if (role !== localChange) assert.equal(groupFrames, 1, "light changed without a group datagram");
            values.push(value);
        });
        return values;
    });
    async function refuse(action, reason = true) {
        const before = roles.map(role => lights[role].state.onOff.onOff);
        groupFrames = 0;
        for (const values of changes) values.length = 0;
        await command("both", action, reason);
        assert.equal(groupFrames, 0);
        assert.deepEqual(roles.map(role => lights[role].state.onOff.onOff), before);
        assert.deepEqual(changes, [[], []]);
    }
    async function inspectGroup(values) {
        groupFrames = 0;
        for (const list of changes) list.length = 0;
        const status = await command("both", "group-status");
        assert.equal(status.action, "group-status");
        assert.equal(status.fabric, fabric);
        assert.equal(status.group, groupAddress);
        assert.ok(status.subscribed);
        assert.deepEqual(status.states, roles.map((role, i) => ({
            role, endpoint: cfg[role].endpoint, before: values[i], on: values[i],
        })));
        assert.equal(groupFrames, 0);
        assert.deepEqual(changes, [[], []]);
    }
    async function partialOn(index) {
        await inspectGroup([false, false]);
        await command("both", "group-on", index === 0 ? "awake-only" : "sleepy-only");
        assert.equal(groupFrames, 1);
        const mixed = roles.map((_, i) => i === index);
        assert.deepEqual(changes, mixed.map(on => on ? [true] : []));
        assert.deepEqual(roles.map(role => lights[role].state.onOff.onOff), mixed);
        await inspectGroup(mixed);
        await refuse("group-on");
        await refuse("group-off");
        // A separate, explicit unicast restores the test fixture.
        localChange = roles[index];
        try {
            const result = await command(localChange, "off");
            assert.equal(result.fabric, fabric);
            assert.ok(result.subscribed && result.transitioned && result.before && !result.on);
        } finally {
            localChange = undefined;
        }
        assert.equal(groupFrames, 0);
        assert.deepEqual(changes, mixed.map(on => on ? [false] : []));
        await inspectGroup([false, false]);
        console.log("PASS encrypted On reached only " + roles[index] + ", mixed group refused and unicast Off verified");
    }
    await refuse("group-on");
    await refuse("group-status");
    for (const action of ["enroll-group", "group-on", "group-off"]) {
        const before = action === "group-off", on = action === "group-on";
        groupFrames = 0;
        for (const values of changes) values.length = 0;
        for (const role of roles) assert.equal(lights[role].state.onOff.onOff, before);
        events.length = 0;
        const result = await command("both", action);
        if (action !== "enroll-group") {
            const fixture = name => fileURLToPath(new URL("../tests/" + name, import.meta.url));
            const args = [fixture("bench_group_wire.py")];
            if (groupRenumber || (groupSwitch && action === "group-off")) args.push("--renumber");
            const verified = execFileSync("python3", args,
                { input: JSON.stringify({ row: result, events }), encoding: "utf8" });
            const entry = { row: result, result: JSON.parse(verified) };
            if (groupSwitch) entry.events = [...events];
            evidence.push(entry);
            if (action === "group-off") {
                const options = { input: JSON.stringify(evidence), stdio: ["pipe", "inherit", "inherit"] };
                const pair = [fixture("bench_group_pair.py")];
                if (groupSwitch) pair.push("--switch");
                execFileSync("python3", pair, options);
                if (groupSwitch) execFileSync("python3", [fixture("bench_group_switch.py")], options);
            }
        }
        assert.equal(result.role, "both");
        assert.equal(result.action, action);
        assert.equal(result.fabric, fabric);
        assert.equal(result.subscribed, true);
        if (action === "enroll-group") {
            assert.match(result.group, /^ff35:40:/);
            groupAddress = result.group;
        }
        assert.equal(result.group, groupAddress);
        assert.deepEqual(result.states, roles.map(role => ({ role, endpoint: cfg[role].endpoint, before, on })));
        assert.equal(groupFrames, action === "enroll-group" ? 0 : 1);
        for (const [i, role] of roles.entries()) {
            assert.equal(lights[role].state.onOff.onOff, on);
            assert.deepEqual(changes[i], before === on ? [] : [on]);
        }
        if (action === "enroll-group") {
            await refuse(action);
            receipt = JSON.parse(readFileSync(path, "utf8"));
            assert.equal(receipt.address, groupAddress);
            rmSync(path);
            await refuse("group-on");
            await refuse("enroll-group"); // The started marker alone blocks retries.
            const address = groupAddress.replace(/:1234$/, ":1235");
            assert.notEqual(address, groupAddress);
            writeFileSync(path, JSON.stringify({ ...receipt, address }));
            await refuse("group-on");
            writeFileSync(path, JSON.stringify(receipt));
        } else await refuse(action); // Already at target, no second multicast.
        if (groupOutage && action === "group-on") {
            // The first encrypted Off itself encounters the power cut.
            // Do not deliver it locally, or use it again after takeover.
            events.length = 0;
            await command("both", "group-off", "outage");
            assert.equal(groupFrames, 1);
            assert.deepEqual(changes, [[], []]);
            await groupRadio.waitForTakeover();
            for (const role of roles) assert.equal(lights[role].state.onOff.onOff, true);
            groupFrames = 0;
            console.log("PASS one encrypted Off lost at primary failure, report timeout and no delayed actuation");
        } else if (groupNexus && action === "group-on") {
            await groupRadio.transmit(0, Buffer.from("primary-lost").toString("hex"));
        }
        if ((groupRenumber && action === "enroll-group") || (groupSwitch && action === "group-on")) {
            // Move the enrolled devices before On or between On and Off.
            // Keep the original fabric, multicast group and endpoint state.
            assert.deepEqual(JSON.parse(readFileSync(path, "utf8")), receipt);
            assert.equal(result.binding, "27985d8f3d0b83ce634666c03b5256836a7eb2b8c462146d75204fe6c0741068");
            const next = nextNetwork();
            if (switchTransit) await transit.renumber(next);
            movePeers(next);
            const moved = await command("both", "renumber");
            if (groupRecover) {
                await refuse("group-on", "quarantine");
                const recovery = fileURLToPath(new URL("./bench-recover.mjs", import.meta.url));
                execFileSync(process.execPath, [recovery, dir], { stdio: "pipe" });
                for (const role of roles) {
                    const restored = await command(role, "status");
                    assert.equal(restored.fabric, fabric);
                    assert.ok(restored.subscribed && !restored.on);
                }
            } else {
                assert.equal(moved.fabric, fabric);
                assert.equal(moved.binding, "6c6fe50acc5b9e88930a964e6cf80e7a6778e61f87c7fe5f1dbace425a86cae4");
                assert.equal(moved.subscribed, true);
            }
            assert.equal(groupFrames, 0);
            for (const role of roles) {
                assert.ok(devices[role].lifecycle.isCommissioned);
                assert.equal(lights[role].state.onOff.onOff, on);
            }
            const saved = JSON.parse(readFileSync(join(dir, "binding.json"), "utf8"));
            assert.notEqual(saved.binding, receipt.binding);
            assert.equal(saved.fingerprint, receipt.fingerprint);
            assert.deepEqual(JSON.parse(readFileSync(path, "utf8")), { ...receipt, binding: saved.binding });
            assert.deepEqual(JSON.parse(readFileSync(join(dir, "group-started.json"), "utf8")), saved);
            await refuse("enroll-group");
            if (groupOutage) {
                // Both virtual lights must still be On after a fresh
                // subscription and membership read, before any new Off.
                await inspectGroup([true, true]);
                console.log("PASS fresh subscriptions and group membership with both lights still on");
            }
        }
        if (groupNexus) {
            // Use synthetic controls for single-listener windows unless
            // testing partial delivery of an encrypted command.
            if (action === "enroll-group") {
                const { nexus } = await import("./nexus.mjs");
                groupRadio = await nexus(groupAddress, { outage: groupOutage });
                if (groupPartial) await partialOn(0);
                else await groupRadio.transmit(1, Buffer.from("awake-only").toString("hex"));
            } else if (action === "group-off") {
                if (groupPartial) {
                    await partialOn(1);
                    assert.equal(encryptedOns.size, 3);
                } else await groupRadio.transmit(2, Buffer.from("sleepy-only").toString("hex"));
                await groupRadio.close();
                groupRadio = undefined;
            }
        }
    }
    await inspectGroup([false, false]);
    if (process.argv[2] === "--groups") {
        // Model one manual switch. A read must preserve divergent states.
        for (const on of [true, false]) {
            localChange = "always_on";
            await lights.always_on.set({ onOff: { onOff: on } });
            localChange = undefined;
            await inspectGroup([on, false]);
            assert.equal(lights.always_on.state.onOff.onOff, on);
            assert.equal(lights.sleepy.state.onOff.onOff, false);
        }
        console.log("PASS group status preserved mixed states without multicast");
    }
    // Remove the remote membership locally, leaving the controller receipt
    // and the other endpoint intact. A stale receipt cannot authorize a send.
    const { FabricManager } = await import("@matter/main/protocol");
    const { groupId } = await import("./bench-groups.mjs");
    const dev = devices.sleepy;
    const [memberFabric] = dev.env.get(FabricManager);
    const removed = await dev.act(a => a.get(dev.behaviors.supported.groupKeyManagement)
        .removeEndpoint(memberFabric, lights.sleepy.number, groupId));
    assert.equal(removed, true);
    assert.equal(dev.stateOf("groupKeyManagement").groupTable.length, 0);
    assert.equal(devices.always_on.stateOf("groupKeyManagement").groupTable.length, 1);
    await refuse("group-on");
    await refuse("group-status");
    console.log("PASS fresh-process group enrollment, duplicate rejection and multicast On/Off on both lights");
    if (groupRecover) console.log("PASS interrupted promotion, quarantine, offline repair and two fresh subscriptions");
    if (groupRenumber) console.log("PASS retained group controlled both lights after a shared /64 change");
    if (switchTransit) await transit.check();
    if (groupSwitch) console.log("PASS both lights stayed on across a /64 change and accepted group Off without reenrollment");
    console.log("PASS missing or changed receipt, already-at-target and removed member blocked before multicast");
    if (groupTransit) console.log("PASS encrypted group commands through lwIP, disabled grant and duplicate rejected");
    if (groupNexus) console.log("PASS both Nexus peers received encrypted On before primary loss and Off after takeover");
}

async function jointHandoff(identity) {
    const joint = await command("both", "watch");
    assert.equal(joint.fabric, identity);
    assert.deepEqual(joint.states.map(state => state.role), Object.keys(devices));
    assert.ok(joint.states.every(state => state.on));
    assert.equal(drops.size, 2);
    for (const entry of drops.values()) assert.ok(entry.retried);
    drops.clear();
    console.log("PASS simultaneous subscriptions, two local changes and two identical datagram retries");
    if (transit) {
        async function control(target) {
            const rows = [];
            for (const role of Object.keys(devices)) {
                const seen = [];
                const monitors = Object.entries(lights).map(([key, light]) => {
                    const event = light.events.onOff.onOff$Changed;
                    const record = value => seen.push([key, value]);
                    event.on(record);
                    return () => event.off(record);
                });
                try {
                    const result = await command(role, target ? "on" : "off");
                    assert.equal(result.fabric, identity);
                    assert.equal(result.endpoint, cfg[role].endpoint);
                    assert.ok(result.subscribed && result.transitioned && result.before === !target && result.on === target);
                    assert.deepEqual(seen, [[role, target]]);
                    assert.equal(lights[role].state.onOff.onOff, target);
                    rows.push(result);
                } finally {
                    for (const stop of monitors) stop();
                }
            }
            return rows;
        }
        await transit.controlWindow(() => control(false));
        await sleep(5); // Separate the last controller millisecond from the restore marker.
        await transit.restore();
        await transit.controlWindow(() => control(true));
        await transit.check(watch, cfg);
    }
}

// Count actual command invocations. Repeated On commands could otherwise
// masquerade as a single transition. Suppress every reply from the first On
// until that controller exits, including retries and subscription reports.
class ObservedOnOff extends OnOffLightDevice.behaviors.onOff {
    on() {
        ++loss.ons;
        loss.mute = true;
        return super.on();
    }
    off() {
        ++loss.offs;
        return super.off();
    }
}

async function uncertainOn() {
    const role = "always_on";
    const first = await command(role, "pair");
    assert.ok(first.subscribed && !first.on && first.binding && first.fabric);
    const changes = [];
    lights[role].events.onOff.onOff$Changed.on(value => changes.push(value));
    async function confirm(action, expected) {
        const result = await command(role, action);
        assert.ok(result.subscribed && devices[role].lifecycle.isCommissioned);
        assert.equal(result.binding, first.binding);
        assert.equal(result.fabric, first.fabric);
        assert.equal(result.on, expected);
        assert.equal(lights[role].state.onOff.onOff, expected);
        assert.equal(lights.sleepy.state.onOff.onOff, false);
        assert.equal(result.transitioned, action === "status" ? undefined : true);
    }

    // Control case: no datagram from the new process reaches the device.
    loss.disconnected = true;
    await command(role, "on", true);
    loss.disconnected = false;
    assert.ok(loss.requests > 0);
    await confirm("status", false);
    assert.deepEqual([loss.ons, loss.offs], [0, 0]);
    assert.deepEqual(changes, []);
    console.log("PASS connection failed before On dispatch and fresh status confirmed Off");

    await command(role, "on", true);
    loss.mute = false;
    assert.ok(loss.replies > 0);
    assert.deepEqual(changes, [true]);
    await confirm("status", true);
    assert.deepEqual([loss.ons, loss.offs], [1, 0]);
    assert.deepEqual(changes, [true]);
    await confirm("off", false);
    assert.deepEqual([loss.ons, loss.offs], [1, 1]);
    assert.deepEqual(changes, [true, false]);
    console.log("PASS lost replies left On unconfirmed, fresh status confirmed On, explicit Off on same fabric");
}

async function run() {
    for (const [i, role] of ["always_on", "sleepy"].entries()) {
        const local = new Environment(role);
        const crypto = new NodeJsCrypto();
        local.set(Crypto, crypto);
        local.set(Entropy, crypto);
        local.set(Network, new MockNetwork(sim, "00:11:22:33:44:0" + (i + 2), [cfg[role].address]));
        new MockStorageService(local);
        const options = { environment: local, id: "light" + i,
            network: { port: 5540, ipv4: false, tcp: false, ble: false } };
        let dev;
        if (lit && role === "sleepy") {
            const { IcdManagementServer } = await import("@matter/main/behaviors/icd-management");
            const { IcdManagement } = await import("@matter/main/clusters/icd-management");
            const icd = IcdManagementServer.with("CheckInProtocolSupport", "UserActiveModeTrigger",
                "LongIdleTimeSupport", "DynamicSitLitSupport");
            dev = await ServerNode.create(ServerNode.RootEndpoint.with(icd), { ...options,
                icdManagement: { activeModeThreshold: 5000, idleModeDuration: 15, maximumCheckInBackoff: 15,
                    operatingMode: IcdManagement.OperatingMode.Sit } });
            await dev.act(a => a.icdManagement.setOperatingMode(IcdManagement.OperatingMode.Lit));
        } else dev = await ServerNode.create(options);
        devices[role] = dev;
        if (nested && role === "always_on") {
            const { AggregatorEndpoint } = await import("@matter/main/endpoints/aggregator");
            const parent = await dev.add(AggregatorEndpoint);
            lights[role] = await parent.add(OnOffLightDevice);
        } else if (lostResponse && role === "always_on") {
            lights[role] = await dev.add(OnOffLightDevice.with(ObservedOnOff));
        } else lights[role] = await dev.add(OnOffLightDevice);
        await dev.start();
        assert.equal(lights[role].number, cfg[role].endpoint);
        if (nested && role === "always_on") {
            const { onOffEndpoint } = await import("./bench.mjs");
            assert.ok(![...dev.parts].includes(lights[role]));
            assert.equal(onOffEndpoint(dev, 2), lights[role]);
            assert.throws(() => onOffEndpoint(dev, 1)); // Aggregator, no OnOff
            assert.throws(() => onOffEndpoint(dev, 3)); // Missing
            console.log("PASS nested light selected, parent and missing endpoints refused");
        }
    }
    if (lostResponse) return uncertainOn();
    if (lit) return litRestart(devices.sleepy);
    if (renumber) return renumberPeers();
    if (groups) return groupRestart();
    if (commands || pairedTransit) {
        const rows = [];
        const actions = pairedTransit ? ["pair", "on", "off"] : ["pair", "on", "off", "on", "off"];
        for (const action of actions) {
            for (const role of Object.keys(devices)) {
                const other = lights[role === "sleepy" ? "always_on" : "sleepy"];
                const changed = other.events.onOff.onOff$Changed;
                const before = other.state.onOff.onOff, changes = [];
                const record = value => changes.push(value);
                changed.on(record);
                try {
                    const result = await command(role, action);
                    assert.equal(lights[role].state.onOff.onOff, result.on);
                    assert.equal(other.state.onOff.onOff, before);
                    assert.deepEqual(changes, []);
                    rows.push(result);
                } finally {
                    changed.off(record);
                }
            }
        }
        if (pairedTransit) {
            await transit.endCommissioning(rows);
            return jointHandoff(rows[0].fabric);
        }
        execFileSync("python3", [fileURLToPath(new URL("../tests/bench_commands.py", import.meta.url))],
            { input: JSON.stringify({ rows, events }), stdio: ["pipe", "inherit", "inherit"] });
        return;
    }
    await command("always_on", "pair", true, 12345678);
    let identity;
    for (const [role, action] of [["always_on", "pair"], ["sleepy", "pair"], ["always_on", "on"],
        ["sleepy", "status"], ["sleepy", "on"], ["always_on", "off"], ["sleepy", "watch"]]) {
        // Change the light after the previous controller process has exited.
        if (action === "status") await lights.sleepy.set({ onOff: { onOff: true } });
        const result = await command(role, action);
        identity ??= result.fabric;
        assert.equal(result.fabric, identity);
        assert.ok(result.subscribed && devices[role].lifecycle.isCommissioned);
        const state = action === "watch" ? result.states[0] : result;
        assert.equal(state.on, action === "on" || action === "status");
        if (action === "watch" || action === "off") assert.equal(state.before, true);
        if (action === "on" && role === "always_on") assert.equal(result.before, false);
        if (action === "on" || action === "off") {
            assert.equal(result.transitioned, true);
            assert.equal((await command(role, action)).transitioned, false);
        }
        if (action === "pair" && role === "always_on") {
            await command("sleepy", "on", true);
        }
        assert.equal(lights[role].state.onOff.onOff, state.on);
        if (action === "pair") await command(role, action, true);
        if (action === "status") await lights.sleepy.set({ onOff: { onOff: false } });
        console.log("PASS", role, action);
    }
    await command("both", "on", true);
    await jointHandoff(identity);
    const networkFile = join(dir, "network.json");
    writeFileSync(networkFile, JSON.stringify({ ...cfg, port: 5551 }));
    await command("always_on", "on", true);
    writeFileSync(networkFile, JSON.stringify(cfg));
    const link = join(dir, "linked");
    symlinkSync(networkFile, link);
    await command("always_on", "on", true);
    rmSync(link);
    const path = join(dir, "binding.json");
    const saved = JSON.parse(readFileSync(path, "utf8"));
    writeFileSync(path, JSON.stringify({ ...saved, fingerprint: "0".repeat(64) }));
    await command("always_on", "on", true);
    writeFileSync(path, JSON.stringify(saved));
    renameSync(join(dir, "openbr-controller"), join(dir, "missing"));
    await command("always_on", "pair", true);
    console.log("PASS mismatched and missing fabric refused");
}
try {
    await run();
} finally {
    if (child?.connected) child.kill();
    if (groupRadio) await groupRadio.close().catch(() => {}); // Preserve the initiating failure.
    for (const dev of Object.values(devices)) await dev.close();
    await env.runtime.close();
    await transit?.close();
    rmSync(dir, { recursive: true, force: true });
    clearTimeout(watchdog);
}
