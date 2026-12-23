// Digest a single private controller-store entry while the workspace is
// exclusively locked. Copies and renames keep the same digest.
import { createHash } from "node:crypto";
import fs from "node:fs";

const { O_RDONLY, O_NOFOLLOW, O_NONBLOCK } = fs.constants;
const slash = Buffer.from("/");
const statOptions = { bigint: true };

function check(ok) {
    if (!ok) throw new Error("Unsafe or changing controller store");
}

function unchanged(before, after) {
    for (const key of ["dev", "ino", "uid", "mode", "nlink", "size", "mtimeNs", "ctimeNs"])
        check(before[key] === after[key]);
}

export function treeDigest(path) {
    check(typeof path === "string" && path.length && !path.includes("\0"));
    const root = Buffer.from(path.replace(/\/+$/, ""));
    check(root.length);
    const hash = createHash("sha256");
    const buffer = Buffer.allocUnsafe(65536);
    const entries = [];

    function length(n) {
        const bytes = Buffer.allocUnsafe(8);
        bytes.writeBigUInt64BE(BigInt(n));
        hash.update(bytes);
    }

    function visit(full, relative) {
        const stat = fs.lstatSync(full, statOptions);
        check(stat.uid === BigInt(process.getuid()) && !(stat.mode & 0o077n));
        const directory = stat.isDirectory();
        check(directory || (stat.isFile() && stat.nlink === 1n));
        entries.push([full, stat]);

        // Prefix each record with its type and length-delimited raw name.
        // Empty directories and the root itself are significant.
        hash.update(directory ? "D" : "F");
        length(relative.length);
        hash.update(relative);
        if (directory) {
            const names = fs.readdirSync(full, { encoding: "buffer" }).sort(Buffer.compare);
            for (const name of names) {
                const child = relative.length ? Buffer.concat([relative, slash, name]) : name;
                visit(Buffer.concat([root, slash, child]), child);
            }
            return;
        }

        length(stat.size);
        const fd = fs.openSync(full, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
        try {
            unchanged(stat, fs.fstatSync(fd, statOptions));
            let total = 0n;
            for (;;) {
                const n = fs.readSync(fd, buffer, 0, buffer.length, null);
                if (!n) break;
                total += BigInt(n);
                check(total <= stat.size);
                hash.update(buffer.subarray(0, n));
            }
            check(total === stat.size);
            unchanged(stat, fs.fstatSync(fd, statOptions));
        } finally {
            fs.closeSync(fd);
        }
    }

    visit(root, Buffer.alloc(0));
    // An earlier file may have changed while reading a later sibling.
    for (const [full, stat] of entries) unchanged(stat, fs.lstatSync(full, statOptions));
    return hash.digest("hex");
}
