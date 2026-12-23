// One dedicated test fabric. Never export keys or replace existing groups.
import { randomBytes } from "node:crypto";
import { OnOff } from "@matter/main/clusters/on-off";
import { isDeepEqual } from "@matter/general";

export const groupId = 0x1234;
const groupKeySetId = 1;

function check(condition) {
    if (!condition) throw new Error("Unexpected bench group state");
}

function mapping(fabricIndex) {
    return { groupId, groupKeySetId, fabricIndex };
}

function checkMap(map, index) {
    check(map.length === 1 && map[0].fabricIndex === index &&
        map[0].groupId === groupId && map[0].groupKeySetId === groupKeySetId);
}

// The local GroupKeyManagement server persists both attributes and restores
// the fabric's operational keys on startup. A derived address alone proves
// nothing about the availability of a saved key.
export async function groupAddress(node, fabric) {
    const { groupKeyMap, groupKeySets } = node.stateOf("groupKeyManagement");
    checkMap(groupKeyMap, fabric.fabricIndex);
    const [key] = groupKeySets;
    check(groupKeySets.length === 1 && key.fabricIndex === fabric.fabricIndex &&
        key.groupKeySetId === groupKeySetId && key.groupKeySecurityPolicy === 0 &&
        key.epochKey0?.byteLength === 16 && key.epochKey1 === null && key.epochKey2 === null);
    const groups = fabric.groups;
    check(groups.keySets.size === 2 && groups.keySets.forId(0) &&
        groups.groupKeyIdMap.size === 1 && groups.groupKeyIdMap.get(groupId) === groupKeySetId &&
        groups.currentKeyForGroup(groupId).keySetId === groupKeySetId);
    const address = groups.multicastAddressFor(groupId);
    check(/^ff35:40:/.test(address));
    return address;
}

async function inspect({ peer, light }, fabric, expectedEpoch, expectedAcl) {
    check(peer.peerAddress.fabricIndex === fabric.fabricIndex && peer.endpoints.for(light.number) === light);
    const { groupKeyManagement, accessControl, operationalCredentials } = peer.behaviors.supported;
    const { groups } = light.behaviors.supported;
    check(groupKeyManagement && accessControl && operationalCredentials && groups &&
        typeof light.state.onOff?.onOff === "boolean");
    // Matter.js otherwise injects cached data versions into client reads.
    const fresh = { fabricFilter: true, includeKnownVersions: true };
    const readIndex = async () => (await peer.getStateOf(operationalCredentials, ["currentFabricIndex"], fresh)).currentFabricIndex;
    const index = await readIndex();
    check(Number.isInteger(index) && index >= 1 && index <= 254);
    const keys = fn => peer.act(a => fn(a.get(groupKeyManagement)));
    const endpoint = fn => light.act(a => fn(a.get(groups)));
    const readMap = () => peer.getStateOf(groupKeyManagement, ["groupKeyMap", "groupTable"], fresh);
    const readAcl = async () => (await peer.getStateOf(accessControl, ["acl"], fresh)).acl;
    const grant = { privilege: 3, authMode: 3, subjects: [BigInt(groupId)], fabricIndex: index,
        targets: [{ cluster: OnOff.Cluster.id, endpoint: light.number, deviceType: null }] };

    async function checkEpoch(epoch) {
        // KeySetRead masks key material. Epoch metadata cannot establish that
        // a device still has the right key, so require actual reports too.
        const { groupKeySet: saved } = await keys(k => k.keySetRead({ groupKeySetId }));
        check(saved.groupKeySetId === groupKeySetId && saved.groupKeySecurityPolicy === 0 &&
            saved.epochStartTime0 != null && BigInt(saved.epochStartTime0) === BigInt(epoch) &&
            saved.epochStartTime1 === null && saved.epochStartTime2 === null);
    }

    function checkMembership({ groupKeyMap, groupTable }) {
        checkMap(groupKeyMap, index);
        const [entry] = groupTable;
        check(groupTable.length === 1 && entry.fabricIndex === index && entry.groupId === groupId &&
            entry.endpoints.length === 1 && entry.endpoints[0] === light.number);
    }

    async function checkEmptyMap() {
        const { groupKeyMap, groupTable } = await readMap();
        check(!groupKeyMap.length && !groupTable.length);
    }

    async function checkKeys(installed) {
        const { groupKeySetIds: ids } = await keys(k => k.keySetReadAllIndices());
        check(ids.includes(0) && (installed ? ids.length === 2 && ids.includes(groupKeySetId) : ids.length === 1));
    }

    const acl = await readAcl();
    check(acl.length && acl.every(e => e.fabricIndex === index));
    if (expectedEpoch !== undefined) {
        checkMembership(await readMap());
        await checkKeys(true);
        check(isDeepEqual(acl.filter(e => e.authMode === 3), [grant]));
        if (expectedAcl) check(isDeepEqual(acl, expectedAcl));
        await checkEpoch(expectedEpoch);
        return;
    }
    check(acl.every(e => e.authMode !== 3));
    await checkEmptyMap();
    await checkKeys(false);

    // These reads can detect drift, but writes are not conditional. This
    // test needs exclusive access to the fabric throughout enrollment.
    return async (groupKeySet, checkPath) => {
        check(await readIndex() === index && isDeepEqual(acl, await readAcl()));
        await checkEmptyMap();
        await checkKeys(false);
        checkPath();
        await keys(k => k.keySetWrite({ groupKeySet }));
        await checkEpoch(groupKeySet.epochStartTime0);
        await checkKeys(true);
        await checkEmptyMap();
        checkPath();
        await peer.setStateOf(groupKeyManagement, { groupKeyMap: [mapping(index)] });
        checkPath();
        const result = await endpoint(g => g.addGroup({ groupId, groupName: "bench" }));
        check(result.status === 0 && result.groupId === groupId);
        checkMembership(await readMap());
        check(isDeepEqual(acl, await readAcl()));
        const updated = [...acl, grant];
        checkPath();
        await peer.setStateOf(accessControl, { acl: updated });
        check(isDeepEqual(await readAcl(), updated));
        return updated;
    };
}

export async function verifyGroupMembers(fabric, members) {
    check(members.length === 2 && members[0].peer.peerAddress.nodeId !== members[1].peer.peerAddress.nodeId);
    const { keySets, groupKeyIdMap } = fabric.groups;
    check(keySets.size === 2 && keySets.forId(0) && groupKeyIdMap.size === 1 &&
        groupKeyIdMap.get(groupId) === groupKeySetId);
    const epoch = keySets.forId(groupKeySetId)?.epochStartTime0;
    check(epoch != null && epoch > 0);
    for (const member of members) await inspect(member, fabric, epoch);
}

export async function enrollGroup(node, fabric, members, checkPath) {
    check(members.length === 2 && members[0].peer.peerAddress.nodeId !== members[1].peer.peerAddress.nodeId);
    const local = node.stateOf("groupKeyManagement");
    check(!local.groupKeyMap.length && !local.groupKeySets.length && !local.groupTable.length &&
        !fabric.groups.groupKeyIdMap.size && fabric.groups.keySets.size === 1 && fabric.groups.keySets.forId(0));
    // Complete both preflights before the first write. A partial enrollment
    // must be inspected, never retried with a new key over the old records.
    const installers = [];
    for (const member of members) installers.push(await inspect(member, fabric));
    const groupKeySet = {
        groupKeySetId, groupKeySecurityPolicy: 0, epochKey0: new Uint8Array(randomBytes(16)),
        epochStartTime0: BigInt(Date.now() - 60000) * 1000n,
        epochKey1: null, epochKey2: null, epochStartTime1: null, epochStartTime2: null,
    };
    const { fabricIndex } = fabric;
    checkPath();
    await node.setStateOf("groupKeyManagement", {
        groupKeySets: [{ ...groupKeySet, fabricIndex }], groupKeyMap: [mapping(fabricIndex)],
    });
    const address = await groupAddress(node, fabric);
    const expected = [];
    for (const install of installers) expected.push(await install(groupKeySet, checkPath));
    // While the second device was being configured, the first may have
    // lost its membership or ACL. Verify both before issuing a receipt.
    for (const [i, member] of members.entries())
        await inspect(member, fabric, groupKeySet.epochStartTime0, expected[i]);
    return address;
}
