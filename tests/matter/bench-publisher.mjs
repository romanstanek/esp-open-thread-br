// Scoped operational publication for an already commissioned controller.
// The helper owns no application socket and needs no access to the store.
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { getOperationalDeviceQname } from "@matter/main/protocol";

function check(ok) {
    if (!ok) throw new Error("Operational publication failed");
}

export function publicationLine(fabric, mac, cfg) {
    const name = getOperationalDeviceQname(fabric.globalId, fabric.nodeId);
    const id = /^([A-F0-9]{16}-[A-F0-9]{16})\._matter\._tcp\.local$/.exec(name)?.[1];
    check(id && typeof mac === "string" && /^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$/i.test(mac) &&
        mac !== "00:00:00:00:00:00" && !(parseInt(mac.slice(0, 2), 16) & 1));
    return `${id} ${mac.replaceAll(":", "").toUpperCase()} ${cfg.controller} ${cfg.port}\n`;
}

export async function advertise(fabric, network, cfg, { localOnly = false } = {}) {
    const iface = await network.getIpMac(cfg.interface);
    check(network.listening && iface?.ipV6?.includes(cfg.controller));
    const line = publicationLine(fabric, iface.mac, cfg);
    const helper = fileURLToPath(new URL("./matter-publisher", import.meta.url));
    const child = spawn(helper, localOnly ? ["--local-only"] : ["--interface", cfg.interface],
        { cwd: fileURLToPath(new URL(".", import.meta.url)), env: {}, stdio: ["pipe", "pipe", "ignore"] });
    let failed = false, closing = false;
    const closed = new Promise(resolve => {
        child.once("close", code => {
            if (!closing || code !== 0) failed = true;
            resolve();
        });
    });
    let timer;
    try {
        await new Promise((resolve, reject) => {
            const fail = () => { failed = true; reject(new Error("Operational registration unavailable")); };
            timer = setTimeout(fail, 15000);
            child.once("error", fail);
            child.stdin.once("error", fail);
            child.stdout.once("error", fail);
            child.once("exit", () => { if (!closing) fail(); });
            let output = "";
            child.stdout.on("data", chunk => {
                output += chunk.toString();
                if (!"READY\n".startsWith(output)) fail();
                else if (output === "READY\n") resolve();
            });
            child.stdin.write(line);
        });
    } catch (error) {
        child.kill();
        await closed;
        throw error;
    } finally {
        clearTimeout(timer);
    }
    return async () => {
        closing = true;
        child.stdin.end();
        const timeout = setTimeout(() => child.kill(), 3000);
        await closed;
        clearTimeout(timeout);
        check(!failed);
    };
}
