// Controller workspace operations only. Never change the source SDK
// directory while a candidate is proving its two CASE sessions.
import { cpSync, existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, realpathSync, renameSync,
    rmdirSync, writeFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { basename, join } from "node:path";
import { parseConfig, validateRenumber } from "./bench-config.mjs";

function check(ok) {
    if (!ok) throw new Error("Invalid controller workspace");
}

function privateStat(path) {
    const stat = lstatSync(path);
    check(stat.uid === process.getuid() && !(stat.mode & 0o077));
    return stat;
}

export function privateStore(path) {
    const stat = privateStat(path);
    if (stat.isDirectory()) {
        for (const name of readdirSync(path)) privateStore(join(path, name));
    } else {
        check(stat.isFile() && stat.nlink === 1);
    }
}

export function bindingOf(cfg) {
    return JSON.stringify([cfg.controller, cfg.interface, cfg.port,
        ...["always_on", "sleepy"].flatMap(key => [cfg[key].address, cfg[key].endpoint])]);
}

// SDK locking covers one storage path. This additional exclusion covers
// both the original and the staged path during copy and promotion.
export function lockWorkspace(root) {
    check(privateStat(root).isDirectory());
    check(!/^\.renumber-(pending$|previous-)/.test(basename(realpathSync(root))));
    const lock = join(root, ".bench-running");
    mkdirSync(lock, { mode: 0o700 });
    const owner = privateStat(lock);
    function verifyLock() {
        const current = privateStat(lock);
        check(current.isDirectory() && current.dev === owner.dev && current.ino === owner.ino);
    }
    process.once("exit", () => { try { verifyLock(); rmdirSync(lock); } catch {} });
    check(!existsSync(join(root, ".renumber-pending")));
    return verifyLock;
}

export function stageRenumber(root, previous, next, saved) {
    validateRenumber(previous, next);
    const original = name => join(root, name);
    const pending = original(".renumber-pending");
    const staged = name => join(pending, name === "network.json" ? "network-candidate.json" : name);
    const store = "openbr-controller";
    check(saved.binding === bindingOf(previous) && /^[0-9a-f]{64}$/.test(saved.fingerprint));
    check(lstatSync(original(store)).isDirectory() &&
        !["matter.lock", "matter.pid"].some(name => existsSync(join(original(store), name))));
    const binding = bindingOf(next);
    const files = [store, "network.json", "binding.json"];
    const updates = { "network.json": next, "binding.json": { ...saved, binding } };
    const snapshot = new Map();
    function remember(name) {
        const raw = readFileSync(original(name), "utf8");
        snapshot.set(name, raw);
        return raw;
    }
    check(bindingOf(parseConfig(remember("network.json"))) === saved.binding &&
        bindingOf(parseConfig(remember("network-next.json"))) === binding &&
        JSON.stringify(JSON.parse(remember("binding.json"))) === JSON.stringify(saved));
    const started = existsSync(original("group-started.json"));
    check(started === existsSync(original("group-ready.json")));
    if (started) {
        for (const name of ["group-started.json", "group-ready.json"]) {
            const receipt = JSON.parse(remember(name));
            check(receipt.fingerprint === saved.fingerprint && receipt.binding === saved.binding);
            updates[name] = { ...receipt, binding };
            files.push(name);
        }
    }
    const expected = Object.entries(updates).map(([name, value]) => [name, JSON.stringify(value)]);
    mkdirSync(pending, { mode: 0o700 });
    cpSync(original(store), staged(store), { recursive: true, force: false, errorOnExist: true });
    for (const [name, value] of expected)
        writeFileSync(staged(name), value, { mode: 0o600, flag: "wx" });
    privateStore(pending);
    return {
        path: pending,
        // Leave the pending directory in place on any error, including
        // interruption between renames. A mixed store must never run.
        promote() {
            privateStore(root);
            check(readdirSync(pending).length === files.length && lstatSync(staged(store)).isDirectory());
            for (const [name, value] of expected) check(readFileSync(staged(name), "utf8") === value);
            for (const [name, value] of snapshot) check(readFileSync(original(name), "utf8") === value);
            for (const name of ["group-started.json", "group-ready.json"])
                check(existsSync(original(name)) === started);
            for (const path of [original(store), staged(store)])
                check(!["matter.lock", "matter.pid"].some(name => existsSync(join(path, name))));
            const archive = original(".renumber-previous-" + randomUUID());
            mkdirSync(archive, { mode: 0o700 });
            for (const name of files) {
                renameSync(original(name), join(archive, name === "network.json" ? "network-previous.json" : name));
                renameSync(staged(name), original(name));
            }
            renameSync(original("network-next.json"), join(archive, "network-next.json"));
            rmdirSync(pending);
        },
    };
}
