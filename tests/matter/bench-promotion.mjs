// Only local storage. The controller creates this journal after both
// subscriptions, SDK shutdown and the final interface check have passed.
import { existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { join } from "node:path";
import { treeDigest } from "./bench-tree.mjs";

const marker = "promotion.json";
const group = ["group-started.json", "group-ready.json"];

function check(ok) {
    if (!ok) throw new Error("Inconsistent promotion");
}

function identity(path) {
    const { dev, ino, birthtimeNs } = lstatSync(path, { bigint: true });
    return [dev, ino, birthtimeNs].join(":");
}

// No path supplied by a journal can select an arbitrary rename.
function plan(root, archive, groups) {
    const pending = join(root, ".renumber-pending");
    const files = ["openbr-controller", "network.json", "binding.json", ...(groups ? group : [])];
    const moves = [];
    for (const name of files) {
        const active = join(root, name);
        moves.push([active, join(archive, name === "network.json" ? "network-previous.json" : name)]);
        moves.push([join(pending, name === "network.json" ? "network-candidate.json" : name), active]);
    }
    moves.push([join(root, "network-next.json"), join(archive, "network-next.json")]);
    return moves;
}

export function preparePromotion(root, groups) {
    const pending = join(root, ".renumber-pending");
    const name = ".renumber-previous-" + randomUUID();
    const archive = join(root, name);
    mkdirSync(archive, { mode: 0o700 });
    const entries = plan(root, archive, groups).map(([path]) => [identity(path), treeDigest(path)]);
    const journal = { version: 1, name, groups, directories: [root, pending, archive].map(identity), entries };
    writeFileSync(join(pending, marker), JSON.stringify(journal), { mode: 0o600, flag: "wx", flush: true });
}

export function resumePromotion(root, verifyLock) {
    const pending = join(root, ".renumber-pending");
    const raw = readFileSync(join(pending, marker), "utf8");
    const { version, name, groups, directories, entries } = JSON.parse(raw);
    check(version === 1 && typeof groups === "boolean" && typeof name === "string" &&
        /^\.renumber-previous-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(name));
    check(JSON.stringify({ version, name, groups, directories, entries }) === raw);
    const archive = join(root, name);
    check(JSON.stringify([root, pending, archive].map(identity)) === JSON.stringify(directories));
    const moves = plan(root, archive, groups);
    check(Array.isArray(entries) && entries.length === moves.length);
    if (!groups) check(group.every(file => !existsSync(join(root, file))));
    const paths = new Set(moves.flat());
    for (const dir of [pending, archive]) {
        for (const file of readdirSync(dir)) {
            check((dir === pending && file === marker) || paths.has(join(dir, file)));
        }
    }

    // Each rename moves a distinct original inode into a vacant slot.
    // The on-disk identities determine the exact committed prefix, even if
    // the process exited between rename and the next JS instruction.
    const actual = new Map();
    for (const path of paths) {
        if (existsSync(path)) actual.set(path, identity(path));
    }
    check(actual.size === moves.length);
    let step = 0;
    while (step < moves.length && actual.get(moves[step][1]) === entries[step][0]) ++step;
    for (const [i, move] of moves.entries()) {
        const path = move[Number(i < step)];
        const entry = entries[i];
        check(Array.isArray(entry) && entry.length === 2 && typeof entry[0] === "string" &&
            actual.get(path) === entry[0] && treeDigest(path) === entry[1]);
        if (i < 2) {
            check(lstatSync(path).isDirectory());
            check(!["matter.lock", "matter.pid"].some(file => existsSync(join(path, file))));
        }
    }

    for (let i = step; i < moves.length; ++i) {
        const [from, to] = moves[i];
        verifyLock();
        check(identity(from) === entries[i][0] && !existsSync(to));
        renameSync(from, to);
    }
    verifyLock();
    // Publish the completed workspace and preserve the journal in one move.
    const proof = join(archive, "proof");
    check(!existsSync(proof));
    renameSync(pending, proof);
}
