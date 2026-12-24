// One explicit action per process. Never log SDK exceptions or pairing material.
import { config } from "@matter/nodejs/config";
import { processDeadline } from "./bench-deadline.mjs";
import { controllerAddresses, wiredPath } from "./bench-ethernet.mjs";
import { existsSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { networkInterfaces } from "node:os";
import { resolve } from "node:path";
import { privateStore, bindingOf, lockWorkspace, stageRenumber } from "./bench-store.mjs";
import { pairingInput, parseConfig, validateRenumber } from "./bench-config.mjs";

process.umask(0o077);
let stage = "arguments";
let followUp;
function check(condition) {
    if (!condition) throw new Error();
}
function fail() {
    const advice = followUp ? `Command outcome unknown. Run ${followUp} before any further command.`
        : "Check device and saved fabric before retrying.";
    console.error("Matter bench failed during " + stage + ". " + advice);
    process.exit(1);
}
process.on("uncaughtException", fail);
process.on("unhandledRejection", fail);

export async function main(interfacesOf = networkInterfaces, createNetwork, onLocalPublication, onWatchReady) {
    const [directory, role, action] = process.argv.slice(2);
    const moving = action === "renumber";
    const sendingGroup = action === "group-on" || action === "group-off";
    const group = sendingGroup || action === "enroll-group" || action === "group-status";
    const flags = process.argv.slice(5);
    const publish = flags.includes("--advertise");
    const requireCheckIn = flags.includes("--require-check-in");
    check(flags.length === Number(publish) + Number(requireCheckIn));
    if (publish) check(!createNetwork && action !== "pair");
    if (requireCheckIn) check(role === "sleepy" && action === "status");
    check((role === "both" ? moving || group || action === "watch" :
        ["always_on", "sleepy"].includes(role) && ["pair", "status", "on", "off", "watch"].includes(action)));
    stage = "private workspace validation";
    const dir = resolve(directory);
    const verifyLock = lockWorkspace(dir);
    privateStore(dir);
    process.chdir(realpathSync(dir));
    check(!existsSync("config.json"));
    const previous = parseConfig(readFileSync("network.json", "utf8"));
    const cfg = moving ? parseConfig(readFileSync("network-next.json", "utf8")) : previous;
    if (moving) validateRenumber(previous, cfg);
    stage = "controller interface validation";
    const checkPath = createNetwork ? () => controllerAddresses(cfg, interfacesOf) : wiredPath(cfg, role, interfacesOf);
    checkPath();
    stage = "saved endpoint validation";
    const binding = bindingOf(previous);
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
        passcode = await pairingInput(process.stdin);
        stage = "controller interface validation";
        checkPath();
    }
    stage = "staging controller copy";
    const candidate = moving ? stageRenumber(process.cwd(), previous, cfg, saved) : undefined;
    stage = "controller initialization";
    Object.assign(config, { defaultStoragePath: candidate?.path ?? process.cwd(), loadProcessArgv: false,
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
    const { BenchNetwork, GroupReportTimeout, checkInWitness, commandTrace, groupTrace, openController, loadFabric, operate, operateGroup, renumber, closeLitSessions } = await import("./bench.mjs");
    const env = Environment.default;
    env.vars.set("storage.lock", true);
    // Derive provenance from the selected adapter, never from trial input.
    const transport = createNetwork ? "ipc" : "node-udp6";
    const trace = sendingGroup ? groupTrace(cfg) :
        moving || action === "watch" || group ? undefined : commandTrace(cfg, role);
    const Adapter = sendingGroup && !createNetwork ?
        (await import("./bench-wired.mjs")).GroupNetwork : NodeJsNetwork;
    const witness = requireCheckIn ? checkInWitness() : undefined;
    const network = new BenchNetwork(createNetwork ? await createNetwork(cfg) : new Adapter(), cfg, role, trace, witness, checkPath);
    env.set(Network, network);
    let node, result, stopWitness;
    try {
        node = await openController(env, cfg);
        stage = "saved endpoint validation";
        const identity = await loadFabric(node, !bound);
        if (bound) check(identity.fingerprint === saved.fingerprint);
        else writeFileSync("binding.json", JSON.stringify({ binding, fingerprint: identity.fingerprint }),
            { flag: "wx" });
        stopWitness = witness?.observe(identity.fabric);
        stage = "controller interface validation";
        checkPath();
        let withdraw;
        if (publish || (createNetwork && onLocalPublication)) {
            stage = "operational registration";
            const { advertise } = await import("./bench-publisher.mjs");
            withdraw = await advertise(identity.fabric, network, cfg, { localOnly: !!createNetwork });
        }
        stage = action;
        try {
            if (createNetwork && onLocalPublication) onLocalPublication();
            if (moving) result = await renumber(node, previous, cfg, identity, transport);
            else if (group) {
                // Remote enrollment spans multiple writes. Never repeat a partial attempt automatically.
                if (enrolling) writeFileSync("group-started.json", JSON.stringify(saved), { flag: "wx" });
                result = await operateGroup(node, cfg, action, identity, transport, network, receipt?.address,
                    () => { followUp = "both group-status"; });
            } else result = await operate(node, cfg, role, action, passcode, identity, transport,
                onWatchReady, () => { followUp = "status"; });
        } catch (error) {
            if (error instanceof GroupReportTimeout) stage = `group report timeout (${error.message})`;
            throw error;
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
        stopWitness?.();
        await node?.close();
        await env.runtime.close();
    }
    stage = "final controller interface validation";
    checkPath();
    verifyLock();
    if (enrolling) writeFileSync("group-ready.json", JSON.stringify({ binding, fingerprint: saved.fingerprint,
        address: result.group }), { flag: "wx" });
    if (candidate) {
        stage = "promoting verified controller copy";
        check(result?.subscribed === true && result.fabric === saved.fingerprint.slice(0, 16));
        candidate.promote(verifyLock);
    }
    if (trace) Object.assign(result, trace.finish());
    if (witness) Object.assign(result, witness.finish());
    console.log(JSON.stringify(result));
}
if (import.meta.main) {
    const deadline = processDeadline(fail);
    await main(networkInterfaces, undefined, undefined, deadline.ready).catch(fail);
    deadline.close();
}
