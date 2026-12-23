// Used behind BenchNetwork only for an explicit physical group command.
// The SDK's private dgram socket does not expose the multicast hop limit.
import { createSocket } from "node:dgram";
import { isIPv6 } from "node:net";
import { networkInterfaces } from "node:os";
import { ChannelType, MAX_UDP_MESSAGE_SIZE } from "@matter/general";
import { NodeJsNetwork } from "@matter/nodejs";

const literal = ip => typeof ip === "string" && isIPv6(ip) && !ip.includes("%");
const canonical = ip => new URL("http://[" + ip + "]/").hostname;

export class GroupNetwork extends NodeJsNetwork {
    async createUdpSocket({ type, listeningAddress, listeningPort, netInterface, reuseAddress }) {
        if (type !== "udp6" || reuseAddress || !literal(listeningAddress) ||
            !Number.isInteger(listeningPort) || listeningPort < 0 || listeningPort > 65535 ||
            typeof netInterface !== "string" || !/^[a-zA-Z0-9_.-]+$/.test(netInterface) ||
            !networkInterfaces()[netInterface]?.some(entry =>
                literal(entry.address) && canonical(entry.address) === canonical(listeningAddress))) {
            throw new Error("Invalid group socket binding");
        }
        const socket = createSocket({ type: "udp6", ipv6Only: true, reuseAddr: false });
        const close = () => new Promise(resolve => socket.close(resolve));
        await new Promise((resolve, reject) => {
            socket.once("error", reject);
            socket.bind({ address: listeningAddress, port: listeningPort, exclusive: true }, () => {
                socket.off("error", reject);
                resolve();
            });
        });
        let failed = false;
        socket.on("error", () => { failed = true; });
        try {
            socket.setMulticastInterface(`::%${netInterface}`);
            socket.setMulticastTTL(8);
        } catch (error) {
            await close();
            throw error;
        }
        return {
            port: socket.address().port, maxPayloadSize: MAX_UDP_MESSAGE_SIZE,
            supports: (kind, ip) => kind === ChannelType.UDP && (ip === undefined || literal(ip)),
            onData(listener) {
                const handle = (data, remote) => listener(netInterface, remote.address, remote.port, data);
                socket.on("message", handle);
                return { async close() { socket.off("message", handle); } };
            },
            async send(ip, port, data) {
                if (failed || !literal(ip) || port !== 5540 || data.byteLength > MAX_UDP_MESSAGE_SIZE)
                    throw new Error("Invalid group transport send");
                await new Promise((resolve, reject) => {
                    socket.send(data, port, ip, error => error ? reject(error) : resolve());
                });
            },
            close,
        };
    }
}
