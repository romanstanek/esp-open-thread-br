import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, linkSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync,
    symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { validateRenumber } from "./bench-config.mjs";
import { bindingOf, lockWorkspace, privateStore, stageRenumber } from "./bench-store.mjs";

const old = {
    interface: "en0", controller: "fd00:1::2", port: 5550,
    always_on: { address: "fd00:2::3", endpoint: 1 },
    sleepy: { address: "fd00:2::4", endpoint: 2 },
};
const next = { ...old, always_on: { ...old.always_on, address: "fd00:3::5" },
    sleepy: { ...old.sleepy, address: "fd00:3::6" } };
const saved = { binding: bindingOf(old), fingerprint: "a".repeat(64) };
const put = (path, value) => writeFileSync(path, JSON.stringify(value), { mode: 0o600 });
const read = path => JSON.parse(readFileSync(path, "utf8"));

function workspace(t) {
    const root = mkdtempSync(join(tmpdir(), "openbr-store-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const path = name => join(root, name);
    mkdirSync(path("openbr-controller"), { mode: 0o700 });
    put(path("openbr-controller/state"), "original");
    put(path("binding.json"), saved);
    put(path("network.json"), old);
    put(path("network-next.json"), next);
    return { root, path, stage: () => stageRenumber(root, old, next, saved) };
}

test("requires a new shared /64 and the original controller and endpoints", () => {
    validateRenumber(old, next);
    for (const change of [{ controller: "fd00:1::7" }, { interface: "en1" }, { port: 5551 },
        { sleepy: old.sleepy }, { always_on: old.always_on }, old,
        { sleepy: { ...next.sleepy, endpoint: 3 } }, { always_on: { ...next.always_on, endpoint: 3 } }])
        assert.throws(() => validateRenumber(old, { ...next, ...change }));
});

test("promotion keeps a separate original and updates both group receipts", t => {
    const { root, path, stage } = workspace(t);
    put(path("group-started.json"), saved);
    put(path("group-ready.json"), { ...saved, address: "group" });
    const candidate = stage();
    put(join(candidate.path, "openbr-controller/state"), "verified");
    assert.equal(read(path("openbr-controller/state")), "original");
    candidate.promote();
    privateStore(root);
    const archive = path(readdirSync(root).find(name => name.startsWith(".renumber-previous-")));
    assert.equal(read(join(archive, "openbr-controller/state")), "original");
    assert.deepEqual(read(join(archive, "network-previous.json")), old);
    assert.deepEqual(read(join(archive, "binding.json")), saved);
    assert.throws(() => lockWorkspace(archive));
    assert.equal(read(path("openbr-controller/state")), "verified");
    assert.deepEqual(read(path("network.json")), next);
    assert.equal(read(path("group-ready.json")).address, "group");
    for (const file of ["binding.json", "group-started.json", "group-ready.json"])
        assert.equal(read(path(file)).binding, bindingOf(next));
    assert.ok(!existsSync(path("network-next.json")) && !existsSync(candidate.path));
});

test("every interrupted promotion stays quarantined until explicit forward recovery", t => {
    const moduleUrl = JSON.stringify(new URL("./bench-store.mjs", import.meta.url).href);
    const child = (root, script, ...args) => {
        const result = spawnSync(process.execPath, ["--input-type=module", "-e", script, ...args],
            { cwd: root, timeout: 10000 });
        assert.ifError(result.error);
        assert.ok(!result.stdout.length && !result.stderr.length, "workspace process emitted unexpected output");
        return result.status;
    };
    // Fault only the child, after preflight, using the real filesystem for
    // every rename. Normal exit releases the transient workspace lock so a
    // fresh process must observe the pending marker itself, even when only the proof remains.
    const interrupt = `
        import fs from "node:fs";
        import { syncBuiltinESMExports } from "node:module";
        import { lockWorkspace, stageRenumber } from ${moduleUrl};
        const root = process.cwd();
        const verify = lockWorkspace(root);
        const read = file => JSON.parse(fs.readFileSync(file, "utf8"));
        const trial = stageRenumber(root, read("network.json"), read("network-next.json"), read("binding.json"));
        fs.writeFileSync(trial.path + "/openbr-controller/state", JSON.stringify("verified"));
        const move = fs.renameSync;
        let remaining = Number(process.argv[1]);
        fs.renameSync = (...args) => {
            if (remaining === 0) process.exit(73);
            move(...args);
            if (--remaining === 0) process.exit(73);
        };
        syncBuiltinESMExports();
        verify();
        trial.promote();
    `;
    const restart = `
        import { lockWorkspace, privateStore } from ${moduleUrl};
        privateStore(process.cwd());
        try { lockWorkspace(process.cwd()); }
        catch (error) { if (error.message === "Invalid controller workspace") process.exit(74); throw error; }
    `;
    const repair = `
        import { finishRenumber } from ${moduleUrl};
        try { await finishRenumber(process.cwd()); }
        catch { process.exit(75); }
    `;
    // Each archive/install pair and then archiving the proposal can be
    // interrupted. The final rename of pending to proof commits the result.
    for (const grouped of [true, false]) {
        const groups = grouped ? ["group-started.json", "group-ready.json"] : [];
        const files = ["openbr-controller/state", "network.json", "binding.json", ...groups, "network-next.json"];
        const steps = grouped ? 11 : 7;
        for (let step = 0; step <= steps; ++step) {
            const { root, path } = workspace(t);
            if (grouped) {
                put(path("group-started.json"), saved);
                put(path("group-ready.json"), { ...saved, address: "group" });
            }
            const credentials = "openbr-controller/credentials";
            put(path(credentials), "synthetic-credential-marker");
            const originalBytes = readFileSync(path(credentials));
            const originals = files.map(name => readFileSync(path(name)));
            assert.equal(child(root, interrupt, String(step)), 73);
            const archives = readdirSync(root).filter(name => name.startsWith(".renumber-previous-"));
            assert.equal(archives.length, 1);
            const archive = path(archives[0]), pending = path(".renumber-pending");
            assert.ok(existsSync(pending) && !existsSync(path(".bench-running")));
            if (step === 2) {
                assert.equal(read(path("openbr-controller/state")), "verified");
                assert.deepEqual(read(path("network.json")), old); // genuinely mixed
            }
            const journal = readFileSync(join(pending, "promotion.json"));
            if (step === steps) assert.deepEqual(readdirSync(pending), ["promotion.json"]);
            for (const dir of [root, pending, archive]) assert.equal(child(dir, restart), 74);
            assert.ok(!existsSync(path(".bench-running")));
            privateStore(root); // includes candidate, archive, receipts and both SDK copies
            for (const dir of [step === 0 ? root : archive, step < 2 ? pending : root]) {
                const copy = join(dir, credentials);
                const stat = lstatSync(copy);
                assert.ok(stat.isFile() && stat.nlink === 1 && !(stat.mode & 0o077));
                assert.ok(readFileSync(copy).equals(originalBytes), "credential copy changed");
            }
            for (const [i, name] of files.entries()) {
                const original = step > 2 * i ?
                    join(archive, name === "network.json" ? "network-previous.json" : name) : path(name);
                assert.ok(readFileSync(original).equals(originals[i]), "original file changed during interruption");
            }
            assert.equal(child(root, repair), 0, `recovery after rename ${step} of ${steps}`);
            assert.ok(!existsSync(pending) && !existsSync(path("network-next.json")));
            assert.ok(!existsSync(path(".bench-running")));
            assert.equal(child(root, restart), 0);
            assert.equal(child(root, repair), 75); // A committed promotion cannot be replayed.
            privateStore(root);
            assert.deepEqual(readdirSync(root).filter(name => name.startsWith(".renumber-previous-")), archives);
            assert.deepEqual(readdirSync(join(archive, "proof")), ["promotion.json"]);
            assert.ok(readFileSync(join(archive, "proof/promotion.json")).equals(journal));
            for (const [i, name] of files.entries()) {
                const original = join(archive, name === "network.json" ? "network-previous.json" : name);
                assert.ok(readFileSync(original).equals(originals[i]), "recovery changed the archived original");
            }
            for (const dir of [root, archive])
                assert.ok(readFileSync(join(dir, credentials)).equals(originalBytes), "recovery changed credentials");
            assert.equal(read(path("openbr-controller/state")), "verified");
            assert.deepEqual(read(path("network.json")), next);
            assert.deepEqual(read(path("binding.json")), { ...saved, binding: bindingOf(next) });
            for (const file of ["group-started.json", "group-ready.json"]) {
                assert.equal(existsSync(path(file)), grouped);
                if (grouped)
                    assert.deepEqual(read(path(file)), { ...read(join(archive, file)), binding: bindingOf(next) });
            }
        }
    }
});

test("rejects a busy store, incomplete group or stale receipt before staging", t => {
    const { path, stage } = workspace(t);
    put(path("openbr-controller/matter.lock"), true);
    assert.throws(stage);
    rmSync(path("openbr-controller/matter.lock"));
    put(path("group-started.json"), saved);
    assert.throws(stage);
    put(path("group-ready.json"), { ...saved, binding: "wrong" });
    assert.throws(stage);
    assert.ok(!existsSync(path(".renumber-pending")));
});

test("rejects changes and unexpected files before any rename and blocks restart", t => {
    const { root, path, stage } = workspace(t);
    const candidate = stage();
    assert.throws(() => lockWorkspace(candidate.path));
    assert.ok(!existsSync(join(candidate.path, "network.json")));
    put(path("network-next.json"), old);
    assert.throws(candidate.promote);
    put(path("network-next.json"), next);
    put(join(candidate.path, "unexpected"), true);
    assert.throws(candidate.promote);
    assert.deepEqual(read(path("network.json")), old);
    assert.throws(() => lockWorkspace(root));
});

test("excludes concurrent users and linked files", t => {
    const { root, path } = workspace(t);
    lockWorkspace(root);
    assert.throws(() => lockWorkspace(root));
    for (const link of [symlinkSync, linkSync]) {
        link(path("binding.json"), path("alias"));
        assert.throws(() => privateStore(root));
        rmSync(path("alias"));
    }
});

test("a change to the original SDK while staging prevents creating a journal", t => {
    const { path, stage } = workspace(t);
    const candidate = stage();
    put(path("openbr-controller/state"), "advanced");
    assert.throws(() => candidate.promote());
    assert.equal(read(path("openbr-controller/state")), "advanced");
    assert.ok(!existsSync(join(candidate.path, "promotion.json")));
});
