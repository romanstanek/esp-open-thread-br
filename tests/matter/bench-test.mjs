// Real Matter.js exchanges on an isolated IP simulator. No physical radios.
import assert from "node:assert/strict";
import { fork } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { mkdtempSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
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

const watchdog = setTimeout(() => process.exit(2), 60000);
const transit = process.argv[2] === "--transit" ? (await import("./bench-handoff.mjs")).handoff() : undefined;
const cfg = { interface: "fake0", controller: "fd5a:33b4:1701:1::2", port: 5550,
    always_on: { address: "fd5a:33b4:1701:2::3", endpoint: 1 }, sleepy: { address: "fd5a:33b4:1701:2::4", endpoint: 1 } };
const sim = new NetworkSimulator();
const env = Environment.default;
const devices = {};
writeFileSync(join(dir, "network.json"), JSON.stringify(cfg));
let child;
const drops = new Map();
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
    if (packet.destAddress !== cfg.controller || !child?.connected) return;
    const receiver = child;
    if (transit) transit.route(packet, false, shouldDrop, result => {
        if (receiver.connected) receiver.send(result);
    });
    else if (!shouldDrop(packet)) receiver.send(packet);
});

async function command(role, action, expectFailure = false, pin) {
    child = fork(new URL("./bench-ipc.mjs", import.meta.url), [dir, role, action],
        { silent: true, serialization: "advanced" });
    const done = once(child, "close");
    child.on("message", packet => {
        assert.equal(packet.sourceAddress, cfg.controller);
        assert.equal(packet.sourcePort, cfg.port);
        const roles = role === "both" ? Object.keys(devices) : [role];
        assert.ok(roles.some(key => cfg[key].address === packet.destAddress));
        assert.equal(packet.destPort, 5540);
        assert.ok(packet.payload.byteLength <= 1232);
        if (transit) transit.route(packet, true, undefined, result => sim.router(result));
        else sim.router(packet);
    });
    let errors = "";
    child.stderr.on("data", data => errors += data);
    const output = [];
    createInterface({ input: child.stdout }).on("line", line => {
        const event = JSON.parse(line);
        if (event.waitingForChange) {
            assert.equal(action, "watch");
            for (const { role: key, before } of event.states) {
                if (role === "both") drops.set(cfg[key].address, {});
                void [...devices[key].parts][0].set({ onOff: { onOff: !before } });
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
    return output[0];
}
try {
    for (const [i, role] of ["always_on", "sleepy"].entries()) {
        const local = new Environment(role);
        const crypto = new NodeJsCrypto();
        local.set(Crypto, crypto);
        local.set(Entropy, crypto);
        local.set(Network, new MockNetwork(sim, "00:11:22:33:44:0" + (i + 2), [cfg[role].address]));
        new MockStorageService(local);
        const dev = await ServerNode.create({ environment: local, id: "light" + i,
            network: { port: 5540, ipv4: false, tcp: false, ble: false } });
        devices[role] = dev;
        await dev.add(OnOffLightDevice);
        await dev.start();
    }
    await command("always_on", "pair", true, 12345678);
    let identity;
    for (const [role, action] of [["always_on", "pair"], ["sleepy", "pair"], ["always_on", "on"],
        ["sleepy", "status"], ["sleepy", "on"], ["always_on", "off"], ["sleepy", "watch"]]) {
        // Change the light after the previous controller process has exited.
        if (action === "status") await [...devices.sleepy.parts][0].set({ onOff: { onOff: true } });
        const result = await command(role, action);
        identity ??= result.fabric;
        assert.equal(result.fabric, identity);
        assert.ok(result.subscribed && devices[role].lifecycle.isCommissioned);
        const state = action === "watch" ? result.states[0] : result;
        assert.equal(state.on, action === "on" || action === "status");
        if (action === "watch" || action === "off") assert.equal(state.before, true);
        if (action === "on" && role === "always_on") assert.equal(result.before, false);
        if (action === "pair" && role === "always_on") {
            await command("sleepy", "on", true);
        }
        assert.equal([...devices[role].parts][0].state.onOff.onOff, state.on);
        if (action === "pair") await command(role, action, true);
        if (action === "status") await [...devices.sleepy.parts][0].set({ onOff: { onOff: false } });
        console.log("PASS", role, action);
    }
    await command("both", "on", true);
    const joint = await command("both", "watch");
    assert.equal(joint.fabric, identity);
    assert.deepEqual(joint.states, Object.keys(devices).map(role =>
        ({ role, before: false, interruptions: 0, on: true })));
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
            assert.equal([...devices[role].parts][0].state.onOff.onOff, false);
        }
        await transit.check();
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
} finally {
    if (child?.connected) child.kill();
    for (const dev of Object.values(devices)) await dev.close();
    await env.runtime.close();
    await transit?.close();
    rmSync(dir, { recursive: true, force: true });
    clearTimeout(watchdog);
}
