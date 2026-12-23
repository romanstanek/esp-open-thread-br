// One isolated lwIP instance per router. Its line protocol has no request IDs.
import { spawn } from "node:child_process";
import { isIPv6 } from "node:net";
import { createInterface } from "node:readline";

// MockUdpSocket.send yields before routing, and MockRouter catches listener
// errors. Record the attempted send synchronously, then check again on exit.
export function checkInGuard(accepted) {
    let early = false;
    return {
        observe(socket) {
            const send = socket.send.bind(socket);
            socket.send = async (...args) => {
                if (!accepted()) {
                    early = true;
                    throw new Error("Controller sent before a fresh Check-In");
                }
                return send(...args);
            };
        },
        verify() {
            if (early) throw new Error("Controller sent before a fresh Check-In");
        },
    };
}

export function bridge(binary) {
    const child = spawn(binary, ["dual"], { stdio: ["pipe", "pipe", "ignore"] });
    const pending = [];
    let closing = false, failure, clock = 0;

    function fail() {
        failure ??= new Error("Matter transit process failed");
        for (const request of pending.splice(0)) request.reject(failure);
        child.kill();
    }

    const finished = new Promise(resolve => child.once("close", code => {
        if (!closing || code !== 0 || pending.length) fail();
        resolve();
    }));
    child.on("error", fail);
    child.stdin.on("error", fail);
    const replies = createInterface({ input: child.stdout });
    replies.on("error", fail);
    replies.on("line", line => {
        const request = pending.shift();
        if (!request) return fail();
        // Never expose raw datagrams in assertion output or error messages.
        if (line !== request.expected) request.reject(new Error("Unexpected Matter transit reply"));
        else request.resolve(line);
    });

    function exchange(ms, line, expected) {
        if (failure) throw failure;
        if (closing || !Number.isInteger(ms) || ms < clock || ms > 0xffffffff)
            throw new Error("Invalid Matter transit state or time");
        clock = ms;
        return new Promise((resolve, reject) => {
            pending.push({ expected, resolve, reject });
            child.stdin.write(line + "\n");
        });
    }

    return {
        async forward(packet, ms, expected = true) {
            const copy = { ...packet };
            const { sourceAddress, sourcePort, destAddress, destPort, payload } = copy;
            if (![sourceAddress, destAddress].every(ip => isIPv6(ip) && !ip.includes("%")) ||
                ![sourcePort, destPort].every(p => Number.isInteger(p) && p > 0 && p <= 65535) ||
                !(payload instanceof Uint8Array) || !payload.length || payload.length > 1232 ||
                typeof expected !== "boolean") throw new Error("Invalid Matter transit datagram");
            const frame = [sourceAddress, sourcePort, destAddress, destPort, Buffer.from(payload).toString("hex")].join(" ");
            const line = await exchange(ms, ms + " " + frame, expected ? "PASS " + frame : "DROP");
            if (!expected) return;
            copy.payload = Uint8Array.from(Buffer.from(line.split(" ")[5], "hex"));
            return copy;
        },
        async grant(ms) {
            await exchange(ms, "GRANT " + ms, "GRANTED");
        },
        async renumber() {
            await exchange(clock, "RENUMBER", "RENUMBER");
        },
        async down() {
            await exchange(clock, "DOWN", "DOWN");
        },
        async up() {
            await exchange(clock, "UP", "UP");
        },
        async close() {
            if (!closing) {
                closing = true;
                child.stdin.end();
            }
            await finished;
            if (failure) throw failure;
        },
    };
}
