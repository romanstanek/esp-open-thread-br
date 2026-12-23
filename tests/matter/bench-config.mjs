// Offline validation only. Keep credentials outside the network configuration.
import { isIPv6 } from "node:net";

function requireValid(condition) {
    if (!condition) throw new Error("Invalid Matter bench configuration");
}

// A pipe can stay open while the setup deadline expires. Keep the
// event loop available and retain at most eight digits plus CRLF.
export async function pairingInput(stream) {
    requireValid(!stream.isTTY);
    let input = "";
    for await (const chunk of stream) {
        requireValid(chunk.length <= 10 - input.length);
        input += chunk.toString("latin1");
    }
    requireValid(/^[0-9]{1,8}(?:\r?\n)?$/.test(input));
    const code = Number(input);
    requireValid(code > 0 && code <= 99999998);
    return code;
}

const fields = ["interface", "controller", "port", "always_on", "sleepy"];
const peerFields = ["address", "endpoint"];

function shape(value, keys) {
    requireValid(value !== null && typeof value === "object" && !Array.isArray(value) &&
        Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key)));
}

export function ipv6Key(address) {
    if (typeof address !== "string" || address.includes("%") || !isIPv6(address)) return undefined;
    // URL normalizes dotted tails and hex casing without resolving the host.
    const normalized = new URL(`http://[${address}]/`).hostname.slice(1, -1);
    const [head, tail = ""] = normalized.split("::");
    const words = part => part ? part.split(":").map(word => word.padStart(4, "0")).join("") : "";
    const right = words(tail);
    return words(head).padEnd(32 - right.length, "0") + right;
}

function addressKey(address) {
    const key = ipv6Key(address);
    // Match the forwarding policy's exclusion of subnet-router anycast.
    requireValid(key?.startsWith("fd") && key.slice(16) !== "0000000000000000");
    return key;
}

// Ports and endpoint IDs are the only numeric fields. JSON.parse can round a
// fractional literal to a valid ID before Number.isInteger sees it. Check the
// original digits too, allowing exact integer spellings such as 1.0 and 10e-1.
function exactNumber(key, value, context) {
    if (typeof value === "number") {
        const [mantissa, exponent = "0"] = context.source.toLowerCase().split("e");
        const [whole, fraction = ""] = mantissa.split(".");
        const places = fraction.length - Number(exponent);
        if (places > 0) requireValid(/^0+$/.test((whole + fraction).slice(-places)));
    }
    return value;
}

export function parseConfig(text) {
    requireValid(typeof text === "string");
    let config;
    try {
        config = JSON.parse(text, exactNumber);
    } catch {
        // JSON.parse may include the offending input in the exception.
        requireValid(false);
    }
    shape(config, fields);
    for (const peer of [config.always_on, config.sleepy]) {
        shape(peer, peerFields);
        requireValid(Number.isInteger(peer.endpoint) && peer.endpoint >= 1 && peer.endpoint <= 65534);
    }
    // JSON.parse retains only the last duplicate. Count object separators in
    // the original valid JSON, skipping strings (including escaped quotes).
    const separators = text.replace(/"(?:[^"\\]|\\.)*"/g, "").match(/:/g);
    requireValid(separators?.length === fields.length + 2 * peerFields.length);
    requireValid(typeof config.interface === "string" && /^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$/.test(config.interface));
    requireValid(Number.isInteger(config.port) && config.port >= 1024 && config.port <= 65535 &&
        config.port !== 5353 && config.port !== 5540);
    const controller = addressKey(config.controller);
    const awake = addressKey(config.always_on.address);
    const sleepy = addressKey(config.sleepy.address);
    requireValid(awake !== sleepy && awake.slice(0, 16) === sleepy.slice(0, 16) &&
        controller.slice(0, 16) !== awake.slice(0, 16));
    return config;
}

// Readdress only the two existing peers. The controller binding and the
// commissioned endpoints are part of the original trial's identity.
export function validateRenumber(previous, next) {
    for (const cfg of [previous, next]) parseConfig(JSON.stringify(cfg));
    requireValid(previous.interface === next.interface && previous.controller === next.controller &&
        previous.port === next.port && previous.always_on.endpoint === next.always_on.endpoint &&
        previous.sleepy.endpoint === next.sleepy.endpoint &&
        addressKey(previous.always_on.address).slice(0, 16) !== addressKey(next.always_on.address).slice(0, 16));
}
