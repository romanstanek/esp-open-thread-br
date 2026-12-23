// One explicit action per process. Never log SDK exceptions or pairing material.
import { config } from "@matter/nodejs/config";
import { execFileSync } from "node:child_process";
import { readdirSync, existsSync, lstatSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { networkInterfaces } from "node:os";
import { join, resolve } from "node:path";
import { parseConfig } from "./bench-config.mjs";

process.umask(0o077);
let stage = "arguments";
function check(condition) {
    if (!condition) throw new Error();
}
function fail() {
    console.error("Matter bench failed during " + stage + ". Check device and saved fabric before retrying.");
    process.exit(1);
}
process.on("uncaughtException", fail);
process.on("unhandledRejection", fail);

function privateStore(path) {
    const stat = lstatSync(path);
    check(stat.uid === process.getuid() && !(stat.mode & 0o077));
    if (stat.isDirectory()) {
        for (const name of readdirSync(path)) privateStore(join(path, name));
    } else {
        check(stat.isFile() && stat.nlink === 1);
    }
}

function checkWiredRoute(cfg, role) {
    const ip = cfg[role].address;
    const route = execFileSync("/sbin/route", ["-n", "get", "-inet6", ip],
        { encoding: "utf8", timeout: 3000, stdio: ["ignore", "pipe", "pipe"] });
    check(/^\s*interface:\s+(\S+)\s*$/m.exec(route)?.[1] === cfg.interface);
}

export async function main(interfacesOf = networkInterfaces, createNetwork, onLocalPublication) {
    const [directory, role, action] = process.argv.slice(2);
    const group = ["enroll-group", "group-on", "group-off"].includes(action);
    const publish = !createNetwork && process.argv.length === 6 && process.argv[5] === "--advertise";
    check((process.argv.length === 5 || (publish && action !== "pair")) && (role === "both" ? group || action === "watch" :
        ["always_on", "sleepy"].includes(role) && ["pair", "status", "on", "off", "watch"].includes(action)));
    stage = "private workspace validation";
    const dir = resolve(directory);
    privateStore(dir);
    process.chdir(realpathSync(dir));
    check(!existsSync("config.json"));
    const cfg = parseConfig(readFileSync("network.json", "utf8"));
    stage = "controller interface validation";
    const host = new URL("http://[" + cfg.controller + "]/").hostname;
    const interfaces = Object.entries(interfacesOf()).filter(([, addresses]) =>
        addresses.some(a => a.family === "IPv6" && !a.internal && !a.address.includes("%") &&
            new URL("http://[" + a.address + "]/").hostname === host));
    check(interfaces.length === 1 && interfaces[0][0] === cfg.interface);
    if (!createNetwork) {
        for (const key of role === "both" ? ["always_on", "sleepy"] : [role]) checkWiredRoute(cfg, key);
    }
    stage = "saved endpoint validation";
    const binding = JSON.stringify([cfg.controller, cfg.interface, cfg.port,
        ...["always_on", "sleepy"].flatMap(key => [cfg[key].address, cfg[key].endpoint])]);
    const bound = existsSync("binding.json");
    const saved = bound ? JSON.parse(readFileSync("binding.json", "utf8")) : undefined;
    if (bound) check(saved.binding === binding && existsSync("openbr-controller"));
    else check(action === "pair" && !existsSync("openbr-controller"));
    const enrolling = action === "enroll-group";
    let receipt;
    if (group) {
        if (enrolling) check(!existsSync("group-started.json") && !existsSync("group-ready.json"));
        else {
            receipt = JSON.parse(readFileSync("group-ready.json", "utf8"));
            check(receipt.fingerprint === saved.fingerprint && receipt.binding === binding);
        }
    }
    let passcode;
    if (action === "pair") {
        stage = "pairing input";
        check(!process.stdin.isTTY);
        const input = readFileSync(0, "utf8");
        check(/^[0-9]{1,8}\r?\n?$/.test(input));
        passcode = Number(input);
        check(passcode > 0 && passcode <= 99999998);
    }
    stage = "controller initialization";
    Object.assign(config, { defaultStoragePath: process.cwd(), loadProcessArgv: false,
        loadProcessEnv: false, loadConfigFile: false, installNetwork: false, trapUnhandledErrors: false });
    const { Logger, Environment } = await import("@matter/main");
    Logger.logPayloads = false;
    Logger.log = () => {};
    if (action === "pair") {
        const { isValidPasscode } = await import("@matter/main/types");
        check(isValidPasscode(passcode));
    }
    const { Network } = await import("@matter/general");
    const { NodeJsNetwork } = await import("@matter/nodejs");
    const { BenchNetwork, commandTrace, groupTrace, openController, loadFabric, operate, operateGroup, closeLitSessions } = await import("./bench.mjs");
    const env = Environment.default;
    env.vars.set("storage.lock", true);
    // Derive provenance from the selected adapter, never from trial input.
    const transport = createNetwork ? "ipc" : "node-udp6";
    const trace = action === "watch" || enrolling ? undefined : group ? groupTrace(cfg) : commandTrace(cfg, role);
    const Adapter = group && !enrolling && !createNetwork ?
        (await import("./bench-wired.mjs")).GroupNetwork : NodeJsNetwork;
    const network = new BenchNetwork(createNetwork ? await createNetwork(cfg) : new Adapter(), cfg, role, trace);
    env.set(Network, network);
    let node, result;
    try {
        node = await openController(env, cfg);
        stage = "saved endpoint validation";
        const identity = await loadFabric(node, !bound);
        if (bound) check(identity.fingerprint === saved.fingerprint);
        else writeFileSync("binding.json", JSON.stringify({ binding, fingerprint: identity.fingerprint }),
            { flag: "wx" });
        let withdraw;
        if (publish || (createNetwork && onLocalPublication)) {
            stage = "operational registration";
            const { advertise } = await import("./bench-publisher.mjs");
            withdraw = await advertise(identity.fabric, network, cfg, { localOnly: !!createNetwork });
        }
        stage = action;
        try {
            if (createNetwork && onLocalPublication) onLocalPublication();
            if (group) {
                // Remote enrollment spans multiple writes. Never repeat a partial attempt automatically.
                if (enrolling) writeFileSync("group-started.json", JSON.stringify(saved), { flag: "wx" });
                result = await operateGroup(node, cfg, action, identity, transport, network, receipt?.address);
            } else result = await operate(node, cfg, role, action, passcode, identity, transport);
        } finally {
            try {
                await closeLitSessions(node, identity, role);
            } finally {
                if (withdraw) {
                    stage = "operational withdrawal";
                    await withdraw();
                    stage = action;
                }
            }
        }
        stage = "storage shutdown";
    } finally {
        await node?.close();
        await env.runtime.close();
    }
    if (enrolling) writeFileSync("group-ready.json", JSON.stringify({ binding, fingerprint: saved.fingerprint,
        address: result.group }), { flag: "wx" });
    if (trace) Object.assign(result, trace.finish());
    console.log(JSON.stringify(result));
}
if (import.meta.main) {
    const deadline = setTimeout(fail, 180000);
    await main().catch(fail);
    clearTimeout(deadline);
}
