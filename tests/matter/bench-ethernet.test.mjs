import assert from "node:assert/strict";
import { test } from "node:test";
import { checkEthernet, wiredPath } from "./bench-ethernet.mjs";

const cfg = { controller: "fd11::2", interface: "en7",
    always_on: { address: "fd22::3" }, sleepy: { address: "fd22::4" } };
const entry = { family: "IPv6", address: "FD11:0::2", mac: "02:11:22:33:44:5a" };
const route = (name, flags = "UP,GATEWAY,DONE,PRCLONING") =>
    `destination: fd22::\n       mask: ffff:ffff:ffff:ffff::\n    gateway: fe80::1%${name}\n` +
    `  interface: ${name}\n      flags: <${flags}>\n`;
const cached = `destination: FD22:0::4
    gateway: fe80::2%en7
  interface: en7
      flags: <UP,GATEWAY,HOST,DONE,WASCLONED,IFSCOPE,IFREF>
`;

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
                return args.at(-1) === cfg.sleepy.address ? cached : route("en7");
            }
        });
        assert.deepEqual(calls.slice(1).map(args => args.at(-1)), role === "both" ?
            ["fd22::3", "fd22::4"] : [cfg[role].address]);
    }
});

test("wired path rechecks controller address ownership and pins the original adapter", () => {
    for (const changed of [
        { en7: [{ ...entry, address: "fd11::9" }] },
        { en0: [entry] },
        { en7: [entry], en0: [{ ...entry, address: cfg.controller, mac: "02:11:22:33:44:5b" }] },
        { en7: [{ ...entry, mac: "02:11:22:33:44:5b" }] },
    ]) {
        let inventory = { en7: [entry] };
        const check = wiredPath(cfg, "both", () => inventory, () => route("en7"));
        check();
        inventory = changed;
        assert.throws(check);
    }
});

test("wired path permits gateway failover and checks both peer routes again", () => {
    let gateway = "fe80::1";
    const lookups = [];
    const check = wiredPath(cfg, "both", () => ({ en7: [{ ...entry }] }), (file, args) => {
        if (file !== "/sbin/route") return;
        lookups.push(args.at(-1));
        return route("en7").replace("fe80::1", gateway);
    });
    check();
    lookups.length = 0;
    gateway = "fe80::2";
    check();
    assert.deepEqual(lookups, [cfg.always_on.address, cfg.sleepy.address]);
    gateway = "fd11::1";
    assert.throws(check, /Unexpected controller route/);
});

test("wired paths reject local delivery and a next hop owned by the controller", () => {
    for (const address of ["FE80:0::2", "fe80::2%en7", "fe80::2%11"]) {
        let inventory = { en7: [entry], en0: [{ ...entry, address: "fe80::2%en0" }] };
        const check = wiredPath(cfg, "both", () => inventory, (_, args) =>
            args.at(-1) === cfg.sleepy.address ? cached : route("en7"));
        check(); // Link-local addresses on other links are independent.
        inventory = { en7: [entry, { ...entry, address }] };
        assert.throws(check, /Unexpected controller route/);
    }
    for (const [bad, addresses] of [
        [cached.replace("HOST,", "HOST,LOCAL,"), [entry]],
        [route("en7"), [entry, { ...entry, address: "fe80::1" }]],
        [cached, [entry, { ...entry, address: cfg.sleepy.address }]],
    ]) {
        assert.throws(() => checkEthernet(cfg, "sleepy", addresses, () => bad), /Unexpected controller route/);
    }
});

test("the wired interface alone cannot authorize a fallback or a wrong-scope route", () => {
    const prefix = route("en7");
    for (const bad of [
        prefix.replace("fd22::", "default"), prefix.replace("fd22::", "::"),
        prefix.replace("fd22::", "fd33::"), prefix.replace("fd22::", "fd22::1"),
        prefix.replace("ffff:", ""), prefix.replace("GATEWAY,", ""),
        prefix.replace("%en7", "%en0"), prefix.replace("%en7", ""),
        prefix.replace("fe80::1", "fd11::1"), prefix.replace("fe80::1", "not-an-ip"),
        prefix + "gateway: fe80::1%en7\n", prefix + "mask: ::\n",
        cached.replace("FD22:0::4", "fd22::3"), cached.replace("HOST,", ""),
        cached + "mask: ffff:ffff:ffff:ffff::\n",
    ]) {
        assert.throws(() => checkEthernet(cfg, "both", [entry], (_, args) =>
            args.at(-1) === cfg.sleepy.address ? bad : prefix), /Unexpected controller route/);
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
    for (const bad of [route("en7", "UP,GATEWAY,REJECT,DONE"), route("en7", "UP,GATEWAY,BLACKHOLE"),
        route("en7", "GATEWAY,DONE"), "  interface: en7\n", route("en7") + route("en7", "UP,REJECT")]) {
        for (const role of ["sleepy", "both"]) {
            assert.throws(() => checkEthernet(cfg, role, [entry], (_, args) =>
                args.at(-1) === cfg.sleepy.address ? bad : route("en7")), /Unexpected controller route/);
        }
    }
});
