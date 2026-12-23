import assert from "node:assert/strict";
import { test } from "node:test";
import { PassThrough, Readable } from "node:stream";
import { pairingInput, parseConfig, validateRenumber } from "./bench-config.mjs";

test("pairing reads one bounded line without blocking the setup watchdog", async () => {
    const stream = new PassThrough();
    const input = pairingInput(stream);
    stream.write("2020");
    setImmediate(() => stream.end("2021\r\n"));
    assert.equal(await input, 20202021);
    for (const text of ["", "0", "99999999", "20202021\n1", "20202021\r", "20202021\n\n", "²"]) {
        await assert.rejects(pairingInput(Readable.from([Buffer.from(text)])), /Invalid Matter bench/);
    }
    const oversized = new PassThrough();
    oversized.write("12345678901");
    await assert.rejects(pairingInput(oversized), /Invalid Matter bench/);
    await assert.rejects(pairingInput({ isTTY: true }), /Invalid Matter bench/);
});

const base = {
    interface: "en0", controller: "fd00:1::2", port: 5550,
    always_on: { address: "fd00:2::3", endpoint: 1 },
    sleepy: { address: "FD00:0002:0:0:0:0:0:4", endpoint: 1 },
};

function reject(text) {
    assert.throws(() => parseConfig(text), { message: "Invalid Matter bench configuration" });
}

function invalid(change) {
    const config = structuredClone(base);
    change(config);
    reject(JSON.stringify(config));
}

test("preserves input values and accepts boundary ports and endpoint IDs", () => {
    for (const port of [1024, 5550, 65535]) {
        const config = { ...base, port, sleepy: { ...base.sleepy, endpoint: 65534 } };
        assert.deepEqual(parseConfig(JSON.stringify(config, null, 2)), config);
    }
    const config = { ...base, interface: "eth0.23", controller: "fdff:1234:5:6:7:8:9:a" };
    assert.deepEqual(parseConfig(JSON.stringify(config)), config);
});

test("rejects malformed or duplicate fields without disclosing configuration values", () => {
    for (const input of [undefined, base, "", "[]", "null", "42", "{private-marker", '"private-marker"']) {
        reject(input);
    }
    const json = JSON.stringify(base);
    reject(json.replace('"port":', '"port":1234,"port":'));
    reject(json.replace('"endpoint":', '"end\\u0070oint":"private-marker","endpoint":'));
    reject(json.replace('"address":', '"address":"private-marker\\":","address":'));
    reject(json.replace('"port":', '"__proto__":{},"port":'));
    for (const key of Object.keys(base)) invalid(c => delete c[key]);
    for (const key of ["always_on", "sleepy"]) {
        for (const field of ["address", "endpoint"]) invalid(c => delete c[key][field]);
        for (const value of [[], null, "private-marker"]) invalid(c => c[key] = value);
        invalid(c => c[key].passcode = "private-marker");
    }
    invalid(c => c.credentials = "private-marker");
});

test("requires an interface token and integer ports and endpoints", () => {
    for (const value of ["", ".", "-v", " en0", "en0\n", "en0/1", "en0%1", 1, null]) {
        invalid(c => c.interface = value);
    }
    for (const value of [0, 1023, 5353, 5540, 65536, 5550.1, "5550", null, false]) {
        invalid(c => c.port = value);
    }
    for (const key of ["always_on", "sleepy"]) {
        for (const value of [0, -1, 65535, 1.1, "1", null, true]) invalid(c => c[key].endpoint = value);
    }
});

test("fractional JSON values cannot round onto a valid port or physical endpoint", () => {
    const text = JSON.stringify(base);
    reject(text.replace("5550", "5550.0000000000001"));
    for (const literal of ["1.0000000000000001", "0.99999999999999999", "65534.000000000001",
                           "10000000000000001e-16"]) {
        reject(text.replace('"endpoint":1', '"endpoint":' + literal));
        reject(text.replace('"endpoint":1}}', '"endpoint":' + literal + "}}"));
    }
    const exact = text.replace("5550", "5.550E+3").replace('"endpoint":1', '"endpoint":10e-1')
        .replace('"endpoint":1}}', '"endpoint":1.00}}');
    assert.deepEqual(parseConfig(exact), base);
});

test("endpoint numbers are per device but a renumber cannot merge two roles onto one address", () => {
    const next = structuredClone(base);
    next.always_on.address = "fd00:3::3";
    next.sleepy.address = "fd00:3::4";
    assert.doesNotThrow(() => validateRenumber(base, next));
    for (const address of ["FD00:0003:0:0:0:0:0:3", "fd00:3::0.0.0.3"]) {
        next.sleepy.address = address;
        assert.throws(() => validateRenumber(base, next), /Invalid Matter bench/);
        invalid(c => {
            c.sleepy.endpoint = 2;
            c.sleepy.address = address;
            c.always_on.address = next.always_on.address;
        });
    }
});

test("validates unscoped fd ULA hosts and compares exact addresses and /64s", () => {
    for (const value of ["", "fd12:::4", "fd12::2%en0", "fd00:1::2/64", "::1", "::ffff:192.0.2.1",
                         "fc00::4", "fe80::4", "ff35::1", "2001:db8::4", "fd00:1::", 1, null]) {
        invalid(c => c.controller = value);
    }
    invalid(c => c.controller = "FD00:0002::5");
    invalid(c => c.sleepy.address = "fd00:2:0:1::4");
    invalid(c => c.sleepy.address = "FD00:0002:0:0::0003");
    invalid(c => c.sleepy.address = "fd00:2::0.0.0.3");
    invalid(c => c.sleepy.address = "fd00:2::");
    invalid(c => c.always_on.address = "fd00:2::3%en0");
    for (const prefix of ["fc12", "fe80", "ff02", "2001"]) {
        invalid(c => {
            c.always_on.address = prefix + "::1";
            c.sleepy.address = prefix + "::2";
        });
    }
});
