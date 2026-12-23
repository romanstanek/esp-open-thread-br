// No platform interfaces or DNS-SD. Drive the process protocol independently
// of whether this host has the macOS publisher installed.
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { test } from "node:test";
import { config } from "@matter/nodejs/config";

Object.assign(config, { installNetwork: false, initializeStorage: false, loadConfigFile: false,
    loadProcessArgv: false, loadProcessEnv: false, trapUnhandledErrors: false });
const { BenchNetwork } = await import("./bench.mjs");
const { supervise } = await import("./bench-publisher.mjs");

async function fixture() {
    const cfg = { interface: "fake0", controller: "fd11::2", port: 5550, sleepy: { address: "fd22::4" } };
    let sends = 0;
    const network = new BenchNetwork({
        getIpMac: () => ({ ipV6: ["fd11::5"] }),
        createUdpSocket: () => ({ port: cfg.port, supports() {}, async close() {}, async send() { sends++; } }),
    }, cfg, "sleepy");
    assert.equal(await network.getIpMac(cfg.interface), undefined);
    const socket = await network.createUdpSocket({ type: "udp6", listeningAddress: cfg.controller, listeningPort: cfg.port });
    const child = Object.assign(new EventEmitter(), {
        stdin: new PassThrough(), stdout: new PassThrough(), exitCode: null, signalCode: null,
        kill(signal) {
            this.signalCode = signal;
            queueMicrotask(() => this.emit("close", null, signal));
        },
        exit(code) {
            this.exitCode = code;
            this.emit("exit", code);
            this.emit("close", code);
        },
    });
    const start = supervise(child, network, "synthetic\n");
    assert.equal(child.stdin.read().toString(), "synthetic\n");
    const send = () => socket.send(cfg.sleepy.address, 5540, new Uint8Array([1]));
    return { start, child, socket, send, sends: () => sends };
}

test("split readiness, wait for actual exit, idempotent withdrawal", async () => {
    const { child, start, send, sends } = await fixture();
    child.stdout.write("REA");
    await assert.rejects(send());
    child.stdout.write("DY\n");
    const stop = await start;
    await send();
    assert.equal(sends(), 1);
    const closing = stop();
    assert.equal(closing, stop());
    assert.ok(child.stdin.writableEnded);
    let done = false;
    closing.then(() => { done = true; });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(done, false);
    child.exit(0);
    await closing;
});

test("failure before readiness and immediate exit alongside READY never permit startup", async () => {
    for (const fault of [c => c.emit("error", new Error()), c => c.stdout.write("INVALID\n"),
        c => c.stdout.end(), c => { c.stdout.write("READY\n"); c.exit(0); }]) {
        const { child, start } = await fixture();
        fault(child);
        await assert.rejects(start);
    }
});

test("publisher or socket loss after readiness stops actuation and invalidates withdrawal", async () => {
    for (const fault of [
        c => c.exit(0), c => c.exit(1), c => c.stdout.write("READY\n"), c => c.stdin.emit("error", new Error()),
        c => c.stdout.end(), (c, socket) => socket.close(),
    ]) {
        const { child, socket, start, send, sends } = await fixture();
        child.stdout.write("READY\n");
        const stop = await start;
        await fault(child, socket);
        await new Promise(resolve => setImmediate(resolve));
        await assert.rejects(send());
        assert.equal(sends(), 0);
        await assert.rejects(stop());
        await assert.rejects(stop());
        await assert.rejects(send());
    }
});

test("failed and stalled withdrawals cannot report success", async t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    for (const stall of [false, true]) {
        const { child, start } = await fixture();
        child.stdout.write("READY\n");
        const stop = await start;
        const closing = stop();
        if (stall) {
            t.mock.timers.tick(3000);
            assert.equal(child.signalCode, "SIGKILL");
        } else child.exit(1);
        await assert.rejects(closing);
    }
    const { child, start } = await fixture();
    t.mock.timers.tick(15000);
    assert.equal(child.signalCode, "SIGKILL");
    await assert.rejects(start);
});
