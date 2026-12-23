// Matter.js handles commissioning, group security, endpoints and subscriptions.
// Each bridge models a primary and stops at the Thread transmit queue.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { NodeId } from "@matter/main";
import { OnOff } from "@matter/main/clusters/on-off";
import { FabricAuthority, Invoke, InvokeResult, PeerAddress } from "@matter/main/protocol";

export async function groups({ ctl, left, right, until, sleep, traffic, listen, switchPaths }) {
    const [fabric] = (await ctl.env.load(FabricAuthority)).fabrics;
    const { fabricIndex } = fabric;
    const groupId = 0x1234, groupKeySetId = 1;
    const groupKeySet = {
        groupKeySetId, groupKeySecurityPolicy: 0, epochKey0: new Uint8Array(randomBytes(16)),
        epochStartTime0: BigInt(Date.now() - 60000) * 1000n,
        epochKey1: null, epochKey2: null, epochStartTime1: null, epochStartTime2: null,
    };
    await fabric.groups.setFromGroupKeySet(groupKeySet);
    fabric.groups.groupKeyIdMap.set(groupId, groupKeySetId);
    const address = fabric.groups.multicastAddressFor(groupId);
    assert.match(address, /^ff35:40:/);
    const group = await ctl.peers.forAddress(PeerAddress({ fabricIndex, nodeId: NodeId.fromGroupId(groupId) }));

    async function enroll({ peer, remote }) {
        const { groupKeyManagement, accessControl } = peer.behaviors.supported;
        await peer.act(a => a.get(groupKeyManagement).keySetWrite({ groupKeySet }));
        await peer.setStateOf(groupKeyManagement, { groupKeyMap: [{ groupId, groupKeySetId, fabricIndex }] });
        const result = await remote.act(a =>
            a.get(remote.behaviors.supported.groups).addGroup({ groupId, groupName: "bench" }));
        assert.deepEqual(result, { status: 0, groupId });
        // Group authentication, Operate privilege, only this light's OnOff cluster.
        const acl = peer.stateOf(accessControl).acl;
        await peer.setStateOf(accessControl, { acl: [...acl, {
            privilege: 3, authMode: 3, subjects: [BigInt(groupId)], fabricIndex,
            targets: [{ cluster: OnOff.Cluster.id, endpoint: remote.number, deviceType: null }],
        }] });
        await sleep(600);
    }

    function router() {
        const bridge = spawn(fileURLToPath(new URL("../build-host/matter-group", import.meta.url)),
            [address], { stdio: ["pipe", "pipe", "inherit"] });
        const finished = new Promise(resolve => bridge.on("close", resolve));
        const lines = createInterface({ input: bridge.stdout })[Symbol.asyncIterator]();
        return {
            async transact(request) {
                bridge.stdin.write(request + "\n");
                const { value, done } = await lines.next();
                assert.ok(!done);
                return value;
            },
            async close() {
                bridge.stdin.end();
                assert.equal(await finished, 0);
            },
        };
    }
    let radio;
    if (process.env.OPENBR_MLR) {
        const { nexus } = await import("./nexus.mjs");
        radio = await nexus(address);
    }
    const primary = router(), secondary = router();
    let active = primary;
    const frames = [];
    listen((packet, destinations) => frames.push({ packet, destinations }));
    const devices = [left, right];
    const changes = devices.map(({ light }) => {
        const events = [];
        light.events.onOff.onOff$Changed.on(value => events.push(value));
        return events;
    });
    let now = 0;
    async function toggle(members, allowed = true) {
        const before = devices.map(({ light }) => light.state.onOff.onOff);
        changes.forEach(events => events.length = 0);
        traffic.length = 0;
        const command = Invoke.WildcardCommandRequest({ cluster: OnOff.Cluster, command: "toggle" });
        const response = await InvokeResult.responseOfSingleCommand(group.interaction.invoke(Invoke({ commands: [command] })));
        assert.equal(response, undefined);
        await until(() => frames.length > 0);
        assert.equal(frames.length, 1);
        const { packet, destinations } = frames.shift();
        assert.equal(packet.destAddress, address);
        assert.equal(packet.sourcePort, 5550);
        assert.equal(destinations.length, members.length);
        for (const member of members) assert.ok(destinations.some(net => net.shouldReceive(member.ip)));
        const frame = [packet.sourceAddress, packet.sourcePort, address, 5540, Buffer.from(packet.payload).toString("hex")].join(" ");
        now += 3000;
        // Both gateways see the same ingress. An inactive gateway must stay closed.
        const inactive = active === primary ? secondary : primary;
        assert.equal(await inactive.transact(now + " " + frame), "DROP");
        const result = await active.transact(now + " " + frame);
        const mask = allowed ? devices.reduce((bits, device, i) =>
            bits | (members.includes(device) ? 1 << i : 0), 0) : 0;
        if (allowed) {
            assert.ok(result === "PASS " + frame, "group datagram changed or rejected");
            // Duplicate ingress must be suppressed before delivery to either endpoint.
            assert.equal(await active.transact((now + 1) + " " + frame), "DROP");
        } else assert.equal(result, "DROP");
        // The denied datagram is a negative probe at the standby's own Ethernet input.
        const input = allowed ? result.split(" ")[5] : Buffer.from(packet.payload).toString("hex");
        const receipts = radio ? await radio.transmit(mask, input) : undefined;
        for (const [i, device] of devices.entries()) {
            const bytes = receipts ? receipts[i] : mask & (1 << i) ? input : "-";
            if (bytes === "-") continue;
            const dest = destinations.find(net => net.shouldReceive(device.ip));
            assert.ok(dest);
            dest.router({ ...packet, payload: Uint8Array.from(Buffer.from(bytes, "hex")) });
        }
        await sleep(600);
        for (const [i, device] of devices.entries()) {
            const changed = allowed && members.includes(device);
            const expected = changed ? !before[i] : before[i];
            await until(() => device.light.state.onOff.onOff === expected &&
                device.remote.state.onOff.onOff === expected);
            assert.deepEqual(changes[i], changed ? [expected] : []);
            if (changed) {
                const reports = traffic.filter(event => event.ip === device.ip);
                assert.equal(reports[0]?.wired, false);
            }
            assert.ok(await device.peer.act(a => a.network.subscriptionActive));
        }
        assert.equal(frames.length, 0);
    }

    try {
        assert.equal(await secondary.transact("OFF"), "OFF");
        await enroll(left);
        await toggle([left]);
        await enroll(right);
        await toggle(devices);
        assert.equal(await primary.transact("OFF"), "OFF");
        await toggle(devices, false);
        switchPaths();
        active = secondary;
        assert.equal(await secondary.transact("ON"), "ON");
        await toggle(devices);
        const result = await left.remote.act(a =>
            a.get(left.remote.behaviors.supported.groups).removeGroup({ groupId }));
        assert.deepEqual(result, { status: 0, groupId });
        await sleep(600);
        await toggle([right]);
    } finally {
        await Promise.all([primary.close(), secondary.close(), radio?.close()]);
    }
    console.log("Encrypted group Toggle reached only members. Duplicate and revoked traffic dropped. Both subscriptions survived.");
}
