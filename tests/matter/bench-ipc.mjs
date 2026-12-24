// Test-only entry point. No Node.js network transport is installed.
import { main } from "./bench-cli.mjs";
import { checkInGuard } from "./bench-bridge.mjs";
import { AsyncLocalStorage } from "node:async_hooks";
import assert from "node:assert/strict";
if (!process.send) throw new Error("Requires an isolated fixture");
if (process.argv[5] === "--interrupt-promotion") {
    assert.deepEqual(process.argv.slice(3), ["both", "renumber", "--interrupt-promotion"]);
    process.argv.pop();
    const { default: fs } = await import("node:fs");
    const { join } = await import("node:path");
    const { syncBuiltinESMExports } = await import("node:module");
    const root = fs.realpathSync(process.argv[2]);
    const rename = fs.renameSync;
    fs.renameSync = (source, destination) => {
        rename(source, destination);
        if (source === join(root, ".renumber-pending", "openbr-controller") &&
            destination === join(root, "openbr-controller")) process.exit(73);
    };
    syncBuiltinESMExports();
}
const loseClose = process.argv[5] === "--lose-close";
const resolveLocal = process.argv[5] === "--lit-resolve";
const restoredWake = process.argv[5] === "--lit-restored";
const controlWake = process.argv[5] === "--lit-control";
const guardedWake = controlWake || restoredWake || resolveLocal || ["--lit-expiry", "--lit-cold"].includes(process.argv[5]);
const requireCheckIn = guardedWake || loseClose || process.argv[5] === "--check-in";
const closing = new AsyncLocalStorage();
let marked = 0, accepted = 0;
const order = checkInGuard(() => accepted === 1);
if (requireCheckIn) {
    if (loseClose) assert.deepEqual(process.argv.slice(3), ["sleepy", "status", "--lose-close"]);
    if (controlWake) {
        assert.equal(process.argv[3], "sleepy");
        assert.ok(["on", "off"].includes(process.argv[4]));
    } else if (guardedWake) assert.deepEqual(process.argv.slice(3, 5), ["sleepy", restoredWake ? "off" : "on"]);
    process.argv.pop(); // The production CLI accepts no fault flags.
    if (!loseClose && process.argv[3] === "sleepy" && process.argv[4] === "status")
        process.argv.push("--require-check-in");
}
const publication = Promise.withResolvers();
const publish = resolveLocal || restoredWake;
// Exercise a slow cold start beyond the fixture's former one-second wake timer.
if (controlWake && process.argv[4] === "off") await new Promise(resolve => setTimeout(resolve, 1400));
await main(() => ({ fake0: [{ family: "IPv6", address: "fd5a:33b4:1701:1::2" }] }), async cfg => {
    const { MockNetwork, NetworkSimulator } = await import("@matter/general");
    let registered = false, listening = false, notified = false;
    function ready() {
        if (guardedWake && registered && listening && !notified) {
            notified = true;
            if (publish) publication.promise.then(() => process.send("listening"));
            else process.send("listening");
        }
    }
    if (requireCheckIn) {
        // Observe only the SDK's accepted Check-In callback in this child.
        // A matching wire header or an ignored replay is insufficient.
        const { FabricIcd } = await import("@matter/main/protocol");
        const add = FabricIcd.prototype.addPeer;
        FabricIcd.prototype.addPeer = function (peer, handler) {
            const result = add.call(this, peer, event => {
                if (event.peerNodeId === 12n) {
                    ++accepted;
                    if (guardedWake) process.send("accepted");
                }
                return handler(event);
            });
            if (peer.peerNodeId === 12n) registered = true;
            ready();
            return result;
        };
    }
    if (loseClose) {
        // Tag the real send without inspecting ciphertext or capturing other
        // exchanges that may be running concurrently in this one-shot child.
        const { SecureChannelMessenger } = await import("@matter/main/protocol");
        const send = SecureChannelMessenger.prototype.sendCloseSession;
        SecureChannelMessenger.prototype.sendCloseSession = function (...args) {
            return closing.run(true, () => send.apply(this, args));
        };
    }
    const sim = new NetworkSimulator();
    const net = new MockNetwork(sim, "00:11:22:33:44:01", [cfg.controller]);
    const groupCommand = ["group-on", "group-off"].includes(process.argv[4]);
    if (guardedWake || groupCommand) {
        const create = net.createUdpSocket.bind(net);
        net.createUdpSocket = async options => {
            const socket = await create(options);
            if (guardedWake) order.observe(socket);
            if (socket.port === cfg.port) {
                const onData = socket.onData.bind(socket);
                socket.onData = listener => {
                    const subscription = onData(listener);
                    listening = true;
                    if (groupCommand) process.send("group-listening");
                    else ready();
                    return subscription;
                };
            }
            return socket;
        };
    }
    sim.router.add(packet => {
        if (closing.getStore()) {
            assert.equal(++marked, 1);
            assert.equal(packet.destAddress, cfg.sleepy.address);
            assert.equal(packet.destPort, 5540);
            process.send({ ...packet, loseClose: true });
        } else process.send(packet);
    });
    process.on("message", packet => net.router(packet));
    return net;
}, publish ? publication.resolve : undefined);
assert.equal(marked, loseClose ? 1 : 0);
if (requireCheckIn) assert.ok(accepted > 0, "No accepted Check-In for the registered light");
if (guardedWake) {
    order.verify();
    assert.equal(accepted, 1);
}
process.disconnect();
