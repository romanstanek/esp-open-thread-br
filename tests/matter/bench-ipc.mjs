// Test-only entry point. No Node.js network transport is installed.
import { main } from "./bench-cli.mjs";
if (!process.send) throw new Error("Requires an isolated fixture");
await main(() => ({ fake0: [{ family: "IPv6", address: "fd5a:33b4:1701:1::2" }] }), async cfg => {
    const { MockNetwork, NetworkSimulator } = await import("@matter/general");
    const sim = new NetworkSimulator();
    const net = new MockNetwork(sim, "00:11:22:33:44:01", [cfg.controller]);
    sim.router.add(packet => process.send(packet));
    process.on("message", packet => net.router(packet));
    return net;
});
process.disconnect();
