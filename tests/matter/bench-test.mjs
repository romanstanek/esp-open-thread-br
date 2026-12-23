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
const cfg = { interface: "fake0", controller: "fd11::2", port: 5550,
    always_on: { address: "fd22::3", endpoint: 1 }, sleepy: { address: "fd22::4", endpoint: 1 } };
const sim = new NetworkSimulator();
const env = Environment.default;
const devices = {};
writeFileSync(join(dir, "network.json"), JSON.stringify(cfg));
let child;
sim.router.add(packet => {
    if (packet.destAddress === cfg.controller && child?.connected) child.send(packet);
});

async function command(role, action, expectFailure = false, pin) {
    child = fork(new URL("./bench-ipc.mjs", import.meta.url), [dir, role, action],
        { silent: true, serialization: "advanced" });
    const done = once(child, "close");
    child.on("message", packet => {
        assert.equal(packet.sourceAddress, cfg.controller);
        assert.equal(packet.sourcePort, cfg.port);
        assert.equal(packet.destAddress, cfg[role].address);
        assert.equal(packet.destPort, 5540);
        assert.ok(packet.payload.byteLength <= 1232);
        sim.router(packet);
    });
    let errors = "";
    child.stderr.on("data", data => errors += data);
    const output = [];
    createInterface({ input: child.stdout }).on("line", line => {
        const event = JSON.parse(line);
        if (event.waitingForChange) {
            assert.equal(action, "watch");
            void [...devices[role].parts][0].set({ onOff: { onOff: false } });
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
        assert.equal(result.on, action === "on" || action === "status");
        if (action === "watch" || action === "off") assert.equal(result.before, true);
        if (action === "on" && role === "always_on") assert.equal(result.before, false);
        if (action === "pair" && role === "always_on") {
            await command("sleepy", "on", true);
        }
        assert.equal([...devices[role].parts][0].state.onOff.onOff, result.on);
        if (action === "pair") await command(role, action, true);
        if (action === "status") await [...devices.sleepy.parts][0].set({ onOff: { onOff: false } });
        console.log("PASS", role, action);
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
    rmSync(dir, { recursive: true, force: true });
    clearTimeout(watchdog);
}
