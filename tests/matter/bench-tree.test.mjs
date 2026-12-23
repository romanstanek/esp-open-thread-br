import assert from "node:assert/strict";
import fs from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { treeDigest } from "./bench-tree.mjs";

function workspace(t) {
    const root = fs.mkdtempSync(join(tmpdir(), "openbr-tree-"));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    return (...parts) => join(root, ...parts);
}
const put = (path, data) => fs.writeFileSync(path, data, { mode: 0o600 });
const mkdir = path => fs.mkdirSync(path, { mode: 0o700 });

test("copied and renamed trees match regardless of insertion order or inode", t => {
    const path = workspace(t);
    const data = Buffer.alloc(131073, 0xff);
    for (const root of ["source", "copy"]) {
        mkdir(path(root));
        const entries = ["a", "a b\n", "β", ".empty"];
        for (const name of root === "source" ? entries : entries.reverse()) {
            if (name === ".empty") mkdir(path(root, name));
            else put(path(root, name), data);
        }
    }
    const expected = treeDigest(path("source"));
    assert.match(expected, /^[a-f0-9]{64}$/);
    assert.equal(treeDigest(path("copy")), expected);
    fs.renameSync(path("source"), path("archive"));
    assert.equal(treeDigest(path("archive")), expected);
    fs.rmdirSync(path("copy/.empty"));
    assert.notEqual(treeDigest(path("copy")), expected);
    mkdir(path("copy/.empty"));
    data[data.length-1] = 0;
    put(path("copy/a"), data);
    assert.notEqual(treeDigest(path("copy")), expected);
});

test("file names, payload lengths, hierarchy and entry types delimit records", t => {
    const path = workspace(t);
    mkdir(path("one"));
    mkdir(path("two"));
    put(path("one/a"), "bc");
    put(path("two/ab"), "c");
    assert.notEqual(treeDigest(path("one")), treeDigest(path("two")));
    put(path("two/ab"), "bc");
    assert.equal(treeDigest(path("one/a")), treeDigest(path("two/ab")));
    assert.notEqual(treeDigest(path("one")), treeDigest(path("two")));
    mkdir(path("empty"));
    put(path("file"), "");
    assert.notEqual(treeDigest(path("empty")), treeDigest(path("file")));
    mkdir(path("one/sub"));
    fs.renameSync(path("one/a"), path("one/sub/a"));
    mkdir(path("two/sub"));
    fs.renameSync(path("two/ab"), path("two/a"));
    assert.notEqual(treeDigest(path("one")), treeDigest(path("two")));
});

test("rejects symlinks, multiply linked files and nonprivate or foreign entries", t => {
    const path = workspace(t);
    mkdir(path("store"));
    put(path("store/data"), "test");
    fs.symlinkSync(path("store"), path("alias"));
    assert.throws(() => treeDigest(path("alias") + "/"));
    fs.symlinkSync(path("store/data"), path("store/link"));
    assert.throws(() => treeDigest(path("store")));
    fs.unlinkSync(path("store/link"));
    fs.linkSync(path("store/data"), path("outside"));
    assert.throws(() => treeDigest(path("store")));
    fs.unlinkSync(path("outside"));
    for (const [name, mode] of [["store", 0o700], ["store/data", 0o600]]) {
        fs.chmodSync(path(name), mode | 0o040);
        assert.throws(() => treeDigest(path("store")));
        fs.chmodSync(path(name), mode);
    }
    treeDigest(path("store"));
    const uid = process.getuid();
    t.mock.method(process, "getuid", () => uid + 1);
    assert.throws(() => treeDigest(path("store")));
});

for (const fault of ["same-size rewrite", "replace", "earlier sibling", "add file"]) {
    test("rejects changes during reads including " + fault, t => {
        const path = workspace(t);
        put(path("a"), "before");
        put(path("b"), "second");
        fs.utimesSync(path("a"), 1, 1);
        const read = fs.readSync;
        let reads = 0, injected = false;
        t.mock.method(fs, "readSync", (...args) => {
            const count = read(...args);
            if (count && ++reads === (fault === "earlier sibling" ? 2 : 1)) {
                injected = true;
                if (fault === "replace") fs.unlinkSync(path("a"));
                put(path(fault === "add file" ? "c" : "a"), "change");
            }
            return count;
        });
        assert.throws(() => treeDigest(path()), /changing controller store/);
        assert.ok(injected);
    });
}
