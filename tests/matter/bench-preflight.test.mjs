import assert from "node:assert/strict";
import { test } from "node:test";
import { chmodSync, mkdirSync, mkdtempSync, readdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { preflight, prepared } from "./bench-preflight.mjs";
import { bindingOf } from "./bench-store.mjs";

const cfg = { interface: "en7", controller: "fd11::2", port: 5566,
    always_on: { address: "fd22::3", endpoint: 1 }, sleepy: { address: "fd22::4", endpoint: 2 } };
const inventory = () => ({ en7: [{ family: "IPv6", address: cfg.controller, mac: "02:11:22:33:44:55" }] });
const route = "destination: fd22::\nmask: ffff:ffff:ffff:ffff::\ngateway: fe80::1%en7\n" +
    "interface: en7\nflags: <UP,GATEWAY>\n";

function workspace(t) {
    const root = mkdtempSync(join(tmpdir(), "openbr-check-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const put = (name, data) => writeFileSync(join(root, name), JSON.stringify(data), { mode: 0o600 });
    put("network.json", cfg);
    return { root, put };
}

test("both light routes checked without initializing a controller or acquiring a lock", t => {
    const { root, put } = workspace(t);
    const calls = [];
    const run = (file, args) => {
        assert.ok(!readdirSync(root).includes(".bench-running"));
        calls.push(args);
        return route;
    };
    assert.deepEqual(preflight(root, inventory, run), { binding: "new" });
    assert.deepEqual(calls, [["--check-wired", "en7"], ...[cfg.always_on, cfg.sleepy].map(peer =>
        ["-n", "get", "-inet6", peer.address])]);
    assert.deepEqual(readdirSync(root), ["network.json"]);
    put("binding.json", { binding: bindingOf(cfg), fingerprint: "a".repeat(64) });
    assert.equal(preflight(root, inventory, run).failed, "saved binding");
    mkdirSync(join(root, "openbr-controller"), { mode: 0o700 });
    assert.deepEqual(preflight(root, inventory, run), { binding: "existing" });
    put("network.json", { ...cfg, port: 5567 });
    assert.equal(preflight(root, inventory, run).failed, "saved binding");
});

test("second route failure and helper exceptions reveal no addresses or command output", t => {
    const { root } = workspace(t);
    for (const failure of [() => route.replace("fd22::", "default"), () => { throw Error(cfg.controller); }]) {
        const result = preflight(root, inventory, (_, args) => args.at(-1) === cfg.sleepy.address ? failure() : route);
        assert.deepEqual(result, { failed: "wired interface and routes to both lights" });
    }
});

test("busy, unsafe and malformed workspaces fail before inspecting the adapter", t => {
    const { root, put } = workspace(t);
    let inspected = false;
    const check = stage => assert.deepEqual(preflight(root, () => { inspected = true; }), { failed: stage });
    for (const name of [".bench-running", ".renumber-pending", "config.json"]) {
        put(name, {});
        check("workspace availability");
        rmSync(join(root, name));
    }
    put("network.json", { private: "redact" });
    check("network configuration");
    chmodSync(join(root, "network.json"), 0o644);
    check("private directory");
    chmodSync(join(root, "network.json"), 0o600);
    symlinkSync("network.json", join(root, "alias"));
    check("private directory");
    assert.equal(inspected, false);
});

test("missing and mismatched direct controller packages fail", t => {
    const { root, put } = workspace(t);
    const names = ["@matter/general", "@matter/main", "@matter/nodejs"];
    put("package.json", { dependencies: Object.fromEntries(names.map(name => [name, "1.0.0"])) });
    assert.equal(prepared(root), false);
    for (const name of names) {
        mkdirSync(join(root, "node_modules", name), { recursive: true });
        put(join("node_modules", name, "package.json"), { name, version: "1.0.0" });
    }
    assert.equal(prepared(root), true);
    put("node_modules/@matter/general/package.json", { name: "@matter/general", version: "2.0.0" });
    assert.equal(prepared(root), false);
});
