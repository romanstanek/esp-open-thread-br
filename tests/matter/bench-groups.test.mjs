// Synthetic enrollment races. No network, controller store or physical devices.
import assert from "node:assert/strict";
import { test } from "node:test";
import { enrollGroup, groupId, verifyGroupMembers } from "./bench-groups.mjs";

function fixture() {
    const events = [];
    const local = { groupKeySets: [], groupKeyMap: [], groupTable: [] };
    const keySets = new Map([[0, {}]]);
    keySets.forId = id => keySets.get(id);
    const groupKeyIdMap = new Map();
    const address = "ff35:40:fd00:0:0:1:100:1234";
    const fabric = { fabricIndex: 1, groups: {
        keySets, groupKeyIdMap, multicastAddressFor: () => address,
        currentKeyForGroup: id => ({ keySetId: groupKeyIdMap.get(id) }),
    } };
    const node = {
        stateOf: () => local,
        async setStateOf(_, patch) {
            events.push("local");
            Object.assign(local, patch);
            keySets.set(1, local.groupKeySets[0]);
            groupKeyIdMap.set(groupId, 1);
        },
    };
    function member(index) {
        const state = {
            currentFabricIndex: index, groupKeyMap: [], groupTable: [], ids: [0],
            acl: [{ authMode: 2, fabricIndex: index, privilege: 5, subjects: [5n], targets: null }],
        };
        const writes = [];
        function wrote(field) {
            events.push(`${index}:${field}`);
            writes.push(field);
            state.after?.(field);
        }
        const keys = {
            keySetReadAllIndices: () => ({ groupKeySetIds: [...state.ids] }),
            keySetWrite({ groupKeySet }) {
                state.ids.push(1);
                state.epoch = groupKeySet.epochStartTime0;
                wrote("key");
            },
            keySetRead: () => ({ groupKeySet: {
                groupKeySetId: 1, groupKeySecurityPolicy: 0,
                epochStartTime0: state.epoch, epochStartTime1: null, epochStartTime2: null,
            } }),
        };
        const groups = { addGroup({ groupId }) {
            state.groupTable.push({ groupId, fabricIndex: index, endpoints: [index] });
            wrote("member");
            return { status: 0, groupId };
        } };
        const light = { number: index, state: { onOff: { onOff: false } },
            behaviors: { supported: { groups } }, act: fn => fn({ get: () => groups }) };
        const peer = {
            peerAddress: { fabricIndex: 1, nodeId: BigInt(index) },
            behaviors: { supported: { groupKeyManagement: keys, accessControl: {}, operationalCredentials: {} } },
            endpoints: { for: n => n === index ? light : undefined },
            act: fn => fn({ get: () => keys }),
            async getStateOf(_, fields, options) {
                assert.deepEqual(options, { fabricFilter: true, includeKnownVersions: true });
                return Object.fromEntries(fields.map(field => [field, structuredClone(state[field])]));
            },
            async setStateOf(_, patch) {
                Object.assign(state, structuredClone(patch));
                wrote(Object.keys(patch)[0]);
            },
        };
        return { peer, light, state, writes };
    }
    const members = [member(2), member(7)];
    return { members, fabric, address, events, run: (checkPath = () => {}) => enrollGroup(node, fabric, members, checkPath) };
}

test("path loss before each enrollment write stops that write and all remaining writes", async () => {
    const writes = ["local", "2:key", "2:groupKeyMap", "2:member", "2:acl",
        "7:key", "7:groupKeyMap", "7:member", "7:acl"];
    for (const [stop, blocked] of writes.entries()) {
        const { run, events } = fixture();
        let checks = 0;
        const failure = new Error("wired path lost");
        await assert.rejects(run(() => {
            events.push("check");
            if (checks++ === stop) throw failure;
        }), error => error === failure);
        assert.deepEqual(events, [...writes.slice(0, stop).flatMap(write => ["check", write]), "check"], blocked);
    }
});

test("enrollment preserves CASE entries and uses each device's fabric index", async () => {
    const { members, fabric, address, run } = fixture();
    const originals = members.map(m => structuredClone(m.state.acl[0]));
    assert.equal(await run(), address);
    for (const [i, { state, light }] of members.entries()) {
        assert.deepEqual(state.acl[0], originals[i]);
        assert.equal(state.acl[1].fabricIndex, state.currentFabricIndex);
        assert.equal(state.acl[1].targets[0].endpoint, light.number);
        assert.equal(state.groupKeyMap[0].fabricIndex, state.currentFabricIndex);
    }
    await verifyGroupMembers(fabric, members);
});

test("a second peer changed during the first install receives no writes", async () => {
    for (const change of [s => s.ids.push(1), s => s.groupKeyMap.push({}), s => s.groupTable.push({}),
        s => s.currentFabricIndex++, s => s.acl.push({})]) {
        const { members: [a, b], run } = fixture();
        a.state.after = field => { if (field === "acl") change(b.state); };
        await assert.rejects(run(), /Unexpected bench group state/);
        assert.deepEqual(b.writes, []);
    }
});

test("new entries before map and ACL replacement survive", async () => {
    for (const [stage, field] of [["key", "groupKeyMap"], ["member", "acl"]]) {
        const { members: [a], run } = fixture();
        const entry = { fabricIndex: 2 };
        a.state.after = step => { if (step === stage) a.state[field].push(entry); };
        await assert.rejects(run(), /Unexpected bench group state/);
        assert.ok(!a.writes.includes(field));
        assert.ok(a.state[field].includes(entry));
    }
});

test("final verification catches first peer drift during second install", async () => {
    for (const change of [s => s.groupTable.pop(), s => s.epoch++, s => s.acl.shift()]) {
        const { members: [a, b], run } = fixture();
        b.state.after = field => { if (field === "acl") change(a.state); };
        await assert.rejects(run(), /Unexpected bench group state/);
        assert.ok(b.writes.includes("acl"));
    }
});
