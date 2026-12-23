// Physical controller only. Keep addresses and interface identity out of logs.
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { ipv6Key } from "./bench-config.mjs";

const helper = fileURLToPath(new URL("./matter-publisher", import.meta.url));

// As in watch-failover.py, accept an OMR /64 or the exact peer's cached
// host route. A default route can survive RIO expiry on the same Ethernet.
// A cached host route alone cannot establish how the route was learned.
function wiredRoute(output, name, address) {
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
        flags.includes("REJECT") || flags.includes("BLACKHOLE")) return false;
    const [gateway, scope, extra] = (fields.gateway ?? "").split("%");
    if (scope !== name || extra !== undefined || !/^fe[89ab]/.test(ipv6Key(gateway))) return false;
    const peer = ipv6Key(address), destination = ipv6Key(fields.destination);
    if (!peer || !destination) return false;
    if (flags.includes("HOST")) return destination === peer && !Object.hasOwn(fields, "mask");
    return destination === peer.slice(0, 16).padEnd(32, "0") &&
        ipv6Key(fields.mask) === "ffffffffffffffff0000000000000000";
}

export function checkEthernet(cfg, role, addresses, run = execFileSync) {
    const host = new URL("http://[" + cfg.controller + "]/").hostname;
    const matches = addresses.filter(a => a.family === "IPv6" && !a.internal &&
        !a.address.includes("%") && new URL("http://[" + a.address + "]/").hostname === host);
    const mac = matches[0]?.mac;
    if (matches.length !== 1 || typeof mac !== "string" || !/^(?:[a-f0-9]{2}:){5}[a-f0-9]{2}$/i.test(mac) ||
        mac === "00:00:00:00:00:00" || (parseInt(mac.slice(0, 2), 16) & 1)) throw new Error("Invalid wired identity");
    const input = mac.replaceAll(":", "").toUpperCase() + " " + cfg.controller + "\n";
    run(helper, ["--check-wired", cfg.interface], { input, timeout: 3000, stdio: ["pipe", "ignore", "ignore"] });
    for (const key of role === "both" ? ["always_on", "sleepy"] : [role]) {
        const route = run("/sbin/route", ["-n", "get", "-inet6", cfg[key].address],
            { encoding: "utf8", timeout: 3000, stdio: ["ignore", "pipe", "ignore"] });
        if (!wiredRoute(route, cfg.interface, cfg[key].address)) throw new Error("Unexpected controller route");
    }
}
