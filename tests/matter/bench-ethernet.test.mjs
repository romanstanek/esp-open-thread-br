import assert from "node:assert/strict";
import { test } from "node:test";
import { checkEthernet } from "./bench-ethernet.mjs";

const cfg = { controller: "fd11::2", interface: "en7",
    always_on: { address: "fd22::3" }, sleepy: { address: "fd22::4" } };
const entry = { family: "IPv6", address: "FD11:0::2", mac: "02:11:22:33:44:5a" };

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
                return "  interface: en7\n";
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
        "interface: " + (args.at(-1) === cfg.sleepy.address ? "en0" : "en7")), /Unexpected controller route/);
});
