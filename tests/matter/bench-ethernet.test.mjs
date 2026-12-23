import assert from "node:assert/strict";
import { test } from "node:test";
import { checkEthernet } from "./bench-ethernet.mjs";

const cfg = { controller: "fd11::2", interface: "en7",
    always_on: { address: "fd22::3" }, sleepy: { address: "fd22::4" } };
const entry = { family: "IPv6", address: "FD11:0::2", mac: "02:11:22:33:44:5a" };
const route = (name, flags = "UP,GATEWAY,HOST,DONE,WASCLONED,IFSCOPE,IFREF") =>
    `  interface: ${name}\n      flags: <${flags}>\n`;

test("physical preflight checks the selected wired ULA and every applicable route", () => {
    for (const role of ["both", "always_on", "sleepy"]) {
        const calls = [];
        checkEthernet(cfg, role, [{ ...entry, address: "fd11::1", mac: null }, entry], (file, args, opts) => {
            calls.push(args);
            if (calls.length === 1) {
                assert.ok(file.endsWith("/matter-publisher"));
                assert.deepEqual(args, ["--check-wired", "en7"]);
                assert.equal(opts.input, "02112233445A fd11::2\n");
            } else {
                assert.equal(file, "/sbin/route");
                return route("en7");
            }
        });
        assert.deepEqual(calls.slice(1).map(args => args.at(-1)), role === "both" ?
            ["fd22::3", "fd22::4"] : [cfg[role].address]);
    }
});

test("reject invalid link identity, helper failure or second peer routed over Wi-Fi", () => {
    for (const rows of [[], [entry, entry], ...["", "00:00:00:00:00:00", "01:00:00:00:00:00"]
        .map(mac => [{ ...entry, mac }])]) {
        assert.throws(() => checkEthernet(cfg, "both", rows, () => assert.fail()), /Invalid wired identity/);
    }
    assert.throws(() => checkEthernet(cfg, "sleepy", [entry], () => { throw new Error("link down"); }), /link down/);
    assert.throws(() => checkEthernet(cfg, "both", [entry], (_, args) =>
        route(args.at(-1) === cfg.sleepy.address ? "en0" : "en7")), /Unexpected controller route/);
});

test("discard routes on the correct interface block control and renumbering before staging", () => {
    for (const bad of [route("en7", "UP,GATEWAY,REJECT,DONE"), route("en7", "UP,BLACKHOLE"),
        route("en7", "GATEWAY,DONE"), "  interface: en7\n", route("en7") + route("en7", "UP,REJECT")]) {
        for (const role of ["sleepy", "both"]) {
            assert.throws(() => checkEthernet(cfg, role, [entry], (_, args) =>
                args.at(-1) === cfg.sleepy.address ? bad : route("en7")), /Unexpected controller route/);
        }
    }
});
