// Physical controller only. Keep addresses and interface identity out of logs.
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const helper = fileURLToPath(new URL("./matter-publisher", import.meta.url));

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
        // A successful Darwin route lookup can name the wired interface
        // even when packets would be discarded or rejected. Catch this
        // before opening a controller or staging a renumbering attempt.
        const interfaces = [...route.matchAll(/^[ \t]*interface:[ \t]+(\S+)[ \t]*$/gm)];
        const routes = [...route.matchAll(/^[ \t]*flags:[ \t]+<([^<>\r\n]+)>[ \t]*$/gm)];
        const flags = routes[0]?.[1].split(",").map(flag => flag.trim()) ?? [];
        if (interfaces.length !== 1 || interfaces[0][1] !== cfg.interface || routes.length !== 1 ||
            !flags.includes("UP") || flags.includes("REJECT") || flags.includes("BLACKHOLE"))
            throw new Error("Unexpected controller route");
    }
}
