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
const lostClose = immediate || process.argv[2] === "--lost-close";
const watchdog = setTimeout(() => process.exit(2), lostClose ? 210000 : process.argv[2] === "--commands" ? 120000 : 60000);
const litTransit = process.argv[2] === "--lit-transit";
const expiry = process.argv[2] === "--lit-expiry";
const lit = lostClose || litTransit || expiry || process.argv[2] === "--lit";
const nested = !lit && process.argv[2] !== "--commands";
const cfg = { interface: "fake0", controller: "fd5a:33b4:1701:1::2", port: 5550,
    always_on: { address: "fd5a:33b4:1701:2::3", endpoint: nested ? 2 : 1 }, sleepy: { address: "fd5a:33b4:1701:2::4", endpoint: 1 } };
const transit = expiry ? (await import("./bench-handoff.mjs")).litExpiry(cfg)
    : (litTransit || process.argv[2] === "--transit") ? (await import("./bench-handoff.mjs")).handoff() : undefined;
const sim = new NetworkSimulator();
const env = Environment.default;
const devices = {}, lights = {};
writeFileSync(join(dir, "network.json"), JSON.stringify(cfg));
let child;
const commands = process.argv[2] === "--commands";
const events = [];
function observe(packet) {
    if (commands) events.push([Date.now(), packet.sourceAddress, packet.sourcePort, packet.destAddress,
        packet.destPort, Buffer.from(packet.payload).toString("hex")]);
}
const drops = new Map();
let watch, missedClose = 0, offlineReports = 0;
function shouldDrop(packet) {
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
    if (!child?.connected) {
        if (missedClose && packet.sourceAddress === cfg.sleepy.address) offlineReports++;
        return;
    }
    observe(packet);
    const receiver = child;
    if (transit) transit.route(packet, false, shouldDrop, result => {
        if (receiver.connected) receiver.send(result);
    });
    else if (!shouldDrop(packet)) receiver.send(packet);
});

async function command(role, action, expectFailure = false, pin) {
    const args = [dir, role, action];
    const lose = lostClose && !missedClose && role === "sleepy" && action === "status";
    if (lose) args.push("--lose-close");
    else if (expiry && action === "on") args.push("--lit-expiry");
    else if (lit && role !== "always_on" && action !== "pair") args.push("--check-in");
    child = fork(new URL("./bench-ipc.mjs", import.meta.url), args,
        { silent: true, serialization: "advanced" });
    const done = once(child, "close");
    child.on("message", packet => {
        if (expiry && typeof packet === "string") return transit.signal(packet);
        observe(packet);
        assert.equal(packet.sourceAddress, cfg.controller);
        assert.equal(packet.sourcePort, cfg.port);
        const roles = role === "both" ? Object.keys(devices) : [role];
        assert.ok(roles.some(key => cfg[key].address === packet.destAddress));
        assert.equal(packet.destPort, 5540);
        assert.ok(packet.payload.byteLength <= 1232);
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
    if (input) assert.ok(!errors.includes(input) && !JSON.stringify(output).includes(input));
    if (expectFailure) {
        assert.equal(exit, 1);
        assert.equal(output.length, 0);
        assert.match(errors, /^Matter bench failed during /);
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
        assert.deepEqual(ready.states, result.states.map(({ role, before }) => ({ role, before, interruptions: 0 })));
        for (const state of result.states) {
            assert.ok(Number.isSafeInteger(state.changed_ms));
            assert.ok(ready.ready_ms <= state.changed_ms && state.changed_ms <= result.completed_ms);
            assert.equal(state.on, !state.before);
            assert.equal(state.interruptions, 0);
        }
    }
    return output[0];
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
    if (expiry) {
        const light = lights.sleepy;
        const changes = [];
        light.events.onOff.onOff$Changed.on(on => changes.push(on));
        const before = icd().icdCounter;
        const wake = async () => {
            await dev.act(a => a.icdManagement.enterIdleMode());
            await dev.act(a => a.icdManagement.triggerUserActiveMode());
        };
        const result = await transit.run(() => command("sleepy", "on"), wake, () => {
            assert.equal(activeCount(), 0);
            assert.deepEqual(changes, []);
            assert.equal(light.state.onOff.onOff, false);
        });
        await checkClosed();
        assert.notEqual(icd().icdCounter, before);
        assert.equal(result.fabric, first.fabric);
        assert.ok(result.subscribed && result.transitioned && !result.before && result.on);
        assert.equal(icd().registeredClients.length, 1);
        assert.deepEqual(changes, [true]);
        console.log("PASS expired grants dropped LIT Check-In on both routers, fresh wake restored control once");
        return;
    }
    async function wakeFor(role, action, expectStale = false) {
        const before = icd().icdCounter;
        const pending = command(role, action);
        // A wake can precede the fresh controller's socket and receive path.
        // Repeat the physical-trigger simulation while waiting for Check-In.
        let result;
        while (!(result = await Promise.race([pending, sleep(1000, undefined, { ref: false })]))) {
            await dev.act(a => a.icdManagement.enterIdleMode());
            await dev.act(a => a.icdManagement.triggerUserActiveMode());
        }
        if (!expectStale) await checkClosed();
        assert.notEqual(icd().icdCounter, before);
        assert.equal(icd().registeredClients.length, 1);
        assert.equal(result.fabric, first.fabric);
        return result;
    }
    if (transit) {
        const other = await command("always_on", "pair");
        assert.equal(other.fabric, first.fabric);
        const joint = await wakeFor("both", "watch");
        assert.ok(joint.states.every(state => !state.before && state.on));
        assert.equal(drops.size, 2);
        for (const entry of drops.values()) assert.ok(entry.retried);
        drops.clear();
        const survivor = await wakeFor("sleepy", "off");
        assert.ok(survivor.transitioned && !survivor.on);
        assert.equal(lights.sleepy.state.onOff.onOff, false);
        await transit.restore();
        const restored = await wakeFor("sleepy", "on");
        assert.ok(restored.transitioned && restored.on);
        const awake = await command("always_on", "off");
        assert.ok(awake.transitioned && !awake.on && awake.fabric === first.fabric);
        assert.equal(lights.sleepy.state.onOff.onOff, true);
        assert.equal(lights.always_on.state.onOff.onOff, false);
        await transit.check(watch, cfg, { requireCheckIn: true });
        console.log("PASS LIT Check-In and control on survivor and restored paths");
        return;
    }
    for (const action of ["status", "on", "off"]) {
        const fault = lostClose && action === "status";
        const result = await wakeFor("sleepy", action, fault);
        if (fault) {
            assert.equal(missedClose, 1);
            assert.equal(activeCount(), 1);
            const start = performance.now();
            if (immediate) {
                const recovered = await wakeFor("sleepy", "status");
                assert.ok(recovered.subscribed && !recovered.on);
                console.log("PASS immediate status after lost CloseSession recovered in",
                    Math.round(performance.now() - start), "ms");
            } else {
                // No controller, artificial wake or subscription cancellation during this wait.
                while (activeCount() && performance.now() - start < 180000) await sleep(100);
                assert.equal(activeCount(), 0);
                assert.ok(offlineReports >= 2);
                console.log("PASS lost CloseSession, stale subscription expired after",
                    Math.round(performance.now() - start), "ms with", offlineReports, "offline datagrams");
            }
        }
        assert.ok(result.subscribed);
        assert.equal(result.on, action === "on");
        if (action !== "status") assert.equal(result.transitioned, true);
        assert.equal(lights.sleepy.state.onOff.onOff, result.on);
    }
    console.log("PASS virtual LIT registration, CASE closure, Check-In and fresh-process control");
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
    if (lit) return litRestart(devices.sleepy);
    if (commands) {
        const rows = [];
        for (const action of ["pair", "on", "off", "on", "off"]) {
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
    const joint = await command("both", "watch");
    assert.equal(joint.fabric, identity);
    assert.deepEqual(joint.states.map(state => state.role), Object.keys(devices));
    assert.ok(joint.states.every(state => state.on));
    assert.equal(drops.size, 2);
    for (const entry of drops.values()) assert.ok(entry.retried);
    drops.clear();
    console.log("PASS simultaneous subscriptions, two local changes and two identical datagram retries");
    if (transit) {
        await transit.restore();
        for (const role of Object.keys(devices)) {
            const restored = await command(role, "off");
            assert.equal(restored.fabric, identity);
            assert.ok(restored.before && !restored.on && restored.subscribed);
            assert.equal(lights[role].state.onOff.onOff, false);
        }
        await transit.check(watch, cfg);
    }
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
    for (const dev of Object.values(devices)) await dev.close();
    await env.runtime.close();
    await transit?.close();
    rmSync(dir, { recursive: true, force: true });
    clearTimeout(watchdog);
}
