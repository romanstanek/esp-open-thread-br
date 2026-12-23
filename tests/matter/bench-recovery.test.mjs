import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { bindingOf } from "./bench-store.mjs";

const cli = fileURLToPath(new URL("./bench-recover.mjs", import.meta.url));
const store = new URL("./bench-store.mjs", import.meta.url).href;
const before = {
    interface: "en0", controller: "fd00:1::2", port: 5550,
    always_on: { address: "fd00:2::3", endpoint: 1 },
    sleepy: { address: "fd00:2::4", endpoint: 2 },
};
const after = { ...before, always_on: { address: "fd00:3::5", endpoint: 1 },
    sleepy: { address: "fd00:3::6", endpoint: 2 } };
const saved = { binding: bindingOf(before), fingerprint: "b".repeat(64) };
const marker = "synthetic-controller-private-marker";
const put = (path, value) => writeFileSync(path, JSON.stringify(value), { mode: 0o600 });
const read = path => JSON.parse(readFileSync(path, "utf8"));

// Stop after installing the new SDK directory, with the old network and
// group receipts still active. The child's exit releases only its own lock.
const interrupt = `
    import fs from "node:fs";
    import { syncBuiltinESMExports } from "node:module";
    import { lockWorkspace, stageRenumber } from ${JSON.stringify(store)};
    const root = process.cwd();
    const verify = lockWorkspace(root);
    const read = path => JSON.parse(fs.readFileSync(path, "utf8"));
    const candidate = stageRenumber(root, read("network.json"), read("network-next.json"), read("binding.json"));
    fs.writeFileSync(candidate.path + "/openbr-controller/state", '"verified"');
    const rename = fs.renameSync;
    let remaining = 2;
    fs.renameSync = (...args) => {
        rename(...args);
        if (!--remaining) {
            if (process.argv[1] === "abrupt") process.kill(process.pid, "SIGKILL");
            process.exit(73);
        }
    };
    syncBuiltinESMExports();
    verify();
    candidate.promote();
`;

function invoke(root, args, status) {
    const result = spawnSync(process.execPath, args, { cwd: root, encoding: "utf8", timeout: 10000 });
    assert.ifError(result.error);
    assert.equal(result.status, status);
    if (status === null) assert.equal(result.signal, "SIGKILL");
    for (const value of [root, marker, saved.fingerprint, "fd00:", ".renumber-previous-"])
        assert.ok(!(result.stdout + result.stderr).includes(value), "controller details in CLI output");
}

function interrupted(t, abrupt = false) {
    const root = mkdtempSync(join(tmpdir(), "openbr-recovery-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const active = name => join(root, name);
    const pending = name => join(root, ".renumber-pending", name);
    mkdirSync(active("openbr-controller"), { mode: 0o700 });
    put(active("openbr-controller/state"), "original");
    put(active("openbr-controller/credentials"), marker);
    put(active("network.json"), before);
    put(active("network-next.json"), after);
    put(active("binding.json"), saved);
    put(active("group-started.json"), saved);
    put(active("group-ready.json"), { ...saved, address: "group" });
    invoke(root, ["--input-type=module", "-e", interrupt, abrupt ? "abrupt" : "exit"], abrupt ? null : 73);
    const archives = readdirSync(root).filter(name => name.startsWith(".renumber-previous-"));
    assert.equal(archives.length, 1);
    const archive = name => join(root, archives[0], name);
    assert.equal(read(active("openbr-controller/state")), "verified");
    assert.equal(read(archive("openbr-controller/state")), "original");
    assert.deepEqual(read(active("network.json")), before);
    assert.ok(existsSync(pending("promotion.json")));
    assert.equal(existsSync(active(".bench-running")), abrupt);
    return { root, active, pending, archive };
}

function snapshot(path) {
    const stat = lstatSync(path);
    const contents = stat.isDirectory()
        ? readdirSync(path).sort().map(name => [name, snapshot(join(path, name))])
        : readFileSync(path);
    return [stat.ino, stat.mode, contents];
}

test("forward recovery completes a healthy interrupted promotion", t => {
    const { root, active, archive } = interrupted(t);
    invoke(root, [cli, root], 0);
    assert.deepEqual(read(active("network.json")), after);
    assert.equal(read(active("openbr-controller/state")), "verified");
    assert.equal(read(archive("openbr-controller/state")), "original");
    for (const name of ["group-started.json", "group-ready.json", "binding.json"]) {
        assert.equal(read(active(name)).binding, bindingOf(after));
        assert.equal(read(archive(name)).binding, saved.binding);
    }
    assert.ok(!existsSync(active(".renumber-pending")) && !existsSync(active(".bench-running")));
});

for (const [name, damage] of [
    ["changed installed SDK", ({ active }) => put(active("openbr-controller/state"), "changed")],
    ["changed archived SDK", ({ archive }) => put(archive("openbr-controller/credentials"), "changed")],
    ["missing journal", ({ pending }) => rmSync(pending("promotion.json"))],
    ["stale journal from another promotion", ({ pending }, t) =>
        put(pending("promotion.json"), read(interrupted(t).pending("promotion.json")))],
    ["busy workspace", ({ active }) => mkdirSync(active(".bench-running"), { mode: 0o700 })],
    ["changed original group", ({ active }) => put(active("group-ready.json"), { ...saved, address: "different" })],
    ["changed pending group", ({ pending }) => put(pending("group-started.json"), saved)],
    ["locked installed SDK", ({ active }) => put(active("openbr-controller/matter.lock"), true)],
    ["busy archived SDK", ({ archive }) => put(archive("openbr-controller/matter.pid"), 123)],
]) {
    test("recovery preserves quarantine with " + name, t => {
        const workspace = interrupted(t);
        damage(workspace, t);
        const prior = snapshot(workspace.root);
        invoke(workspace.root, [cli, workspace.root], 1);
        assert.deepEqual(snapshot(workspace.root), prior);
    });
}

test("a second interruption during explicit recovery still finishes forward", t => {
    const { root, active, archive } = interrupted(t);
    const stopAgain = `
        import fs from "node:fs";
        import { syncBuiltinESMExports } from "node:module";
        import { finishRenumber } from ${JSON.stringify(store)};
        const rename = fs.renameSync;
        fs.renameSync = (...args) => {
            rename(...args);
            process.exit(71);
        };
        syncBuiltinESMExports();
        finishRenumber(process.cwd());
    `;
    invoke(root, ["--input-type=module", "-e", stopAgain], 71);
    assert.ok(!existsSync(active("network.json")));
    assert.ok(!existsSync(active(".bench-running")));
    assert.deepEqual(read(archive("network-previous.json")), before);
    invoke(root, [cli, root], 0);
    assert.deepEqual(read(active("network.json")), after);
    assert.deepEqual(read(archive("network-previous.json")), before);
});

test("an abruptly terminated child leaves a lock that repair must not break", t => {
    const { root } = interrupted(t, true);
    const prior = snapshot(root);
    invoke(root, [cli, root], 1);
    assert.deepEqual(snapshot(root), prior);
});
