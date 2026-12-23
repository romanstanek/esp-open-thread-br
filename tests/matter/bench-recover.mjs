// Explicit forward completion only. Never print storage paths or SDK data.
import { resolve } from "node:path";
import { finishRenumber } from "./bench-store.mjs";

process.umask(0o077);
try {
    if (process.argv.length !== 3 || !process.argv[2]) throw new Error();
    finishRenumber(resolve(process.argv[2]));
    console.log("Completed verified controller promotion offline");
} catch {
    console.error("Cannot complete controller promotion. Preserve the private workspace for inspection.");
    process.exitCode = 1;
}
