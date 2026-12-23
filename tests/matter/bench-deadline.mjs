// The process watchdog is independent of the watch's 90-second evidence
// limit. Give a slow setup its own budget and leave time for clean shutdown.
export function processDeadline(fail) {
    let phase = "setup";
    function arm(expected, ms) {
        return setTimeout(() => {
            if (phase !== expected) return;
            phase = "closed";
            fail();
        }, ms);
    }
    let timer = arm("setup", 180_000);
    return {
        ready() {
            if (phase !== "setup") return;
            phase = "watch";
            clearTimeout(timer);
            timer = arm("watch", 90_000 + 30_000);
        },
        close() {
            phase = "closed";
            clearTimeout(timer);
        },
    };
}
