import assert from "node:assert/strict";
import { existsSync, linkSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync,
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
