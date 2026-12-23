// Read-only snapshot before either light is commissioned. No Matter SDK,
// passcode, fabric initialization, workspace lock or peer traffic.
import { existsSync, lstatSync, readFileSync } from "node:fs";
import { networkInterfaces } from "node:os";
import { join } from "node:path";
import { parseConfig } from "./bench-config.mjs";
import { wiredPath } from "./bench-ethernet.mjs";
import { bindingOf, privateStore } from "./bench-store.mjs";

export function preflight(root, interfacesOf = networkInterfaces, run) {
    let stage = "private directory";
    try {
        if (!lstatSync(root).isDirectory()) return { failed: stage };
        privateStore(root);
        const path = name => join(root, name);
        const idle = () => ![".bench-running", ".renumber-pending", "config.json"]
            .some(name => existsSync(path(name)));
        if (!idle()) return { failed: "workspace availability" };
        stage = "network configuration";
        const read = name => readFileSync(path(name), "utf8");
        const cfg = parseConfig(read("network.json"));
        stage = "saved binding";
        const bound = existsSync(path("binding.json"));
        if (bound !== existsSync(path("openbr-controller"))) return { failed: stage };
        if (bound) {
            const saved = JSON.parse(read("binding.json"));
            if (!lstatSync(path("openbr-controller")).isDirectory() ||
                saved.binding !== bindingOf(cfg) || typeof saved.fingerprint !== "string" ||
                !/^[a-f0-9]{64}$/.test(saved.fingerprint)) return { failed: stage };
        }
        stage = "wired interface and routes to both lights";
        wiredPath(cfg, "both", interfacesOf, run)();
        if (!idle()) return { failed: "workspace availability" };
        return { binding: bound ? "existing" : "new" };
    } catch {
        // Neither parser input nor the system route command belongs in a report.
        return { failed: stage };
    }
}

// Compare the installed direct dependencies with the prepared, pinned manifest.
export function prepared(directory) {
    try {
        const manifest = path => JSON.parse(readFileSync(join(directory, path, "package.json"), "utf8"));
        const deps = manifest(".").dependencies;
        return ["@matter/general", "@matter/main", "@matter/nodejs"].every(name => {
            const installed = manifest(join("node_modules", name));
            return installed.name === name && typeof deps[name] === "string" && installed.version === deps[name];
        });
    } catch {
        return false;
    }
}

if (import.meta.main) {
    if (!prepared(import.meta.dirname)) {
        console.error("Controller packages differ from preparation. Run tools/matter-bench.sh prepare.");
        process.exit(2);
    }
    const result = preflight("private/matter-controller");
    if (result.failed) {
        console.error("Matter preflight failed during " + result.failed + ". See docs/matter-controller.md.");
        process.exitCode = 1;
    } else {
        console.log("PASS  Matter wired preflight for both roles (" + result.binding +
            " binding). Peer reachability and fabric identity remain unverified.");
    }
}
