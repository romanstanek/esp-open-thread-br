// Physical controller only. Keep addresses and interface identity out of logs.
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { ipv6Key } from "./bench-config.mjs";

const helper = fileURLToPath(new URL("./matter-publisher", import.meta.url));

// As in watch-failover.py, accept an OMR /64 or the exact peer's cached
// host route. A default route can survive RIO expiry on the same Ethernet.
// A cached host route alone cannot establish how the route was learned.
function wiredRoute(output, name, address, local) {
    const fields = {};
    for (const line of output.split("\n")) {
        const field = /^\s*(interface|gateway|destination|mask|flags):\s*(.*)$/.exec(line);
        if (!field) continue;
        if (Object.hasOwn(fields, field[1])) return false;
        fields[field[1]] = field[2].trim();
    }
    if (fields.interface !== name || !/^<[A-Z0-9_, ]+>$/.test(fields.flags)) return false;
    const flags = fields.flags.slice(1, -1).split(",").map(flag => flag.trim());
    if (!flags.includes("UP") || !flags.includes("GATEWAY") ||
        flags.includes("REJECT") || flags.includes("BLACKHOLE") || flags.includes("LOCAL")) return false;
    const [gateway, scope, extra] = (fields.gateway ?? "").split("%");
    const hop = ipv6Key(gateway);
    if (scope !== name || extra !== undefined || !/^fe[89ab]/.test(hop) || local.has(hop)) return false;
    const peer = ipv6Key(address), destination = ipv6Key(fields.destination);
    if (!peer || !destination || local.has(peer)) return false;
    if (flags.includes("HOST")) return destination === peer && !Object.hasOwn(fields, "mask");
    return destination === peer.slice(0, 16).padEnd(32, "0") &&
        ipv6Key(fields.mask) === "ffffffffffffffff0000000000000000";
}

export function controllerAddresses(cfg, interfacesOf) {
    const host = ipv6Key(cfg.controller);
    const owners = Object.entries(interfacesOf()).filter(([, addresses]) =>
        addresses.some(a => a.family === "IPv6" && !a.internal && ipv6Key(a.address) === host));
    if (owners.length !== 1 || owners[0][0] !== cfg.interface) throw new Error("Invalid wired identity");
    return owners[0][1];
}

// Keep the adapter fixed while allowing an OMR next hop to change.
export function wiredPath(cfg, role, interfacesOf, run = execFileSync) {
    let original;
    return () => {
        original = checkEthernet(cfg, role, controllerAddresses(cfg, interfacesOf), run, original);
    };
}

export function checkEthernet(cfg, role, addresses, run = execFileSync, original) {
    const host = new URL("http://[" + cfg.controller + "]/").hostname;
    const matches = addresses.filter(a => a.family === "IPv6" && !a.internal &&
        !a.address.includes("%") && new URL("http://[" + a.address + "]/").hostname === host);
    const mac = matches[0]?.mac;
    if (matches.length !== 1 || typeof mac !== "string" || !/^(?:[a-f0-9]{2}:){5}[a-f0-9]{2}$/i.test(mac) ||
        mac === "00:00:00:00:00:00" || (parseInt(mac.slice(0, 2), 16) & 1)) throw new Error("Invalid wired identity");
    if (original && original !== mac.toLowerCase()) throw new Error("Invalid wired identity");
    const input = mac.replaceAll(":", "").toUpperCase() + " " + cfg.controller + "\n";
    run(helper, ["--check-wired", cfg.interface], { input, timeout: 3000, stdio: ["pipe", "ignore", "ignore"] });
    // The inventory is already scoped to this link. Node can expose a zone
    // separately from the address, while route always prints it inline.
    const local = new Set(addresses.filter(a => a.family === "IPv6")
        .map(a => ipv6Key(a.address.split("%", 1)[0])));
    for (const key of role === "both" ? ["always_on", "sleepy"] : [role]) {
        const route = run("/sbin/route", ["-n", "get", "-inet6", cfg[key].address],
            { encoding: "utf8", timeout: 3000, stdio: ["ignore", "pipe", "ignore"] });
        if (!wiredRoute(route, cfg.interface, cfg[key].address, local)) throw new Error("Unexpected controller route");
    }
    return mac.toLowerCase();
}
