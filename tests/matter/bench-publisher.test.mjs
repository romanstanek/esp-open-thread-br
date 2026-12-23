// macOS LocalOnly fixture. The controller owns only a simulated UDP socket.
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { config } from "@matter/nodejs/config";

const dir = mkdtempSync(join(tmpdir(), "openbr-publisher-"));
Object.assign(config, { defaultStoragePath: dir, installNetwork: false, loadConfigFile: false,
    loadProcessArgv: false, loadProcessEnv: false });
const { Environment, Network, NetworkSimulator, MockNetwork, Logger } = await import("@matter/general");
const { BenchNetwork, loadFabric, openController } = await import("./bench.mjs");
const { advertise, publicationLine } = await import("./bench-publisher.mjs");
Logger.log = () => {};
const cfg = { controller: "fd11::2", interface: "fake0", port: 5550,
    always_on: { address: "fd22::3", endpoint: 1 }, sleepy: { address: "fd22::4", endpoint: 1 } };
const mac = "02:11:22:33:44:5a";
const example = { globalId: 0xfedcba9876543210n, nodeId: 0xabcdn };
assert.equal(publicationLine(example, mac, cfg),
    "FEDCBA9876543210-000000000000ABCD 02112233445A fd11::2 5550\n");
for (const bad of ["", "01:00:00:00:00:00", "00:00:00:00:00:00"])
    assert.throws(() => publicationLine(example, bad, cfg));

const env = Environment.default;
const net = new MockNetwork(new NetworkSimulator(), mac, [cfg.controller]);
const network = new BenchNetwork(net, cfg, "sleepy");
env.set(Network, network);
const start = fabric => advertise(fabric, network, cfg, { localOnly: true });
let node, stop;
try {
    await assert.rejects(start(example));
    node = await openController(env, cfg);
    const { fabric } = await loadFabric(node, true);
    assert.ok(network.listening);
    stop = await start(fabric);
    await stop();
    stop = undefined;
    await node.close();
    node = undefined;
    assert.equal(network.listening, false);
    await assert.rejects(start(fabric));
    console.log("PASS controller socket lifetime and operational registration on macOS LocalOnly");
} finally {
    await stop?.();
    await node?.close();
    await env.runtime.close();
    rmSync(dir, { force: true, recursive: true });
}
