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
    return supervise(child, network, line);
}

// The helper must stay healthy from registration through the last CASE close.
// Keep observing after READY, including when the SDK swallows a failed send.
export async function supervise(child, network, line) {
    let failed = false, closing = false, registered = false, detach;
    const ready = Promise.withResolvers();
    const closed = Promise.withResolvers();
    const fail = () => {
        if (failed) return;
        failed = true;
        ready.resolve();
        if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
    };
    const healthy = () => check(registered && !failed && network.listening &&
        child.exitCode === null && child.signalCode === null && !child.stdout.readableEnded);
    child.on("error", fail);
    child.stdin.on("error", fail);
    child.stdout.on("error", fail);
    child.once("exit", code => { if (!closing || code !== 0) fail(); });
    child.once("close", code => {
        if (!closing || code !== 0) fail();
        closed.resolve();
    });
    child.stdout.once("end", () => { if (!closing) fail(); });
    let output = "";
    child.stdout.on("data", chunk => {
        output += chunk.toString();
        if (!"READY\n".startsWith(output)) fail();
        else if (output === "READY\n") {
            registered = true;
            ready.resolve();
        }
    });
    const timer = setTimeout(fail, 15000);
    try {
        detach = network.observePublication({ check: healthy, fail });
        child.stdin.write(line);
        await ready.promise;
        healthy();
    } catch (error) {
        fail();
        await closed.promise;
        throw error;
    } finally {
        clearTimeout(timer);
    }
    let stopped;
    async function stop() {
        const timeout = setTimeout(fail, 3000);
        try {
            if (!failed) {
                healthy();
                closing = true;
                child.stdin.end();
            }
            await closed.promise;
            check(!failed);
        } catch (error) {
            fail();
            await closed.promise;
            throw error;
        } finally {
            clearTimeout(timeout);
            // Keep a failed publication fenced until the node shuts down.
            if (!failed) detach();
        }
    }
    return () => stopped ??= stop();
}
