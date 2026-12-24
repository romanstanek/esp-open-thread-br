"""Synthetic console replies for a 40-probe Ethernet cable pull and reconnect."""
from pathlib import Path
from runpy import run_path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
sys.path.insert(0, str(HERE))

_survivor = run_path(str(HERE / "power_survivor.py"))
_cable = run_path(str(HERE / "cable_fixture.py"))
from handoff_peers import BOARDS as LABELS

ConsoleBase = _survivor["Console"]
boot_line = _survivor["boot_line"]
BASE, S, MS = _survivor["BASE"], _survivor["S"], _survivor["MS"]
REQUESTS, REPLIES = _cable["REQUESTS"], _cable["REPLIES"]
INACTIVE_NS = BASE + 10 * S
READY_NS = BASE + 26 * S
PROFILES = tuple(LABELS.values())


def forwarded(path, now, asymmetric):
    requests = replies = 0
    for seq, (ingress, egress) in enumerate(zip(REQUESTS, REPLIES)):
        if BASE + seq * S > now:
            break
        if ingress == path and egress != "-":
            requests += 1
        if asymmetric and seq >= 30:
            egress = "B"
        if egress == path:
            replies += 1
    return requests, replies


class Console(ConsoleBase):
    def __init__(self, root, boards, images, *, asymmetric=False):
        self.asymmetric = asymmetric
        boards = tuple(boards)
        if (len(boards) != 2 or boards[0] == boards[1] or
                any(board not in PROFILES for board in boards)):
            raise ValueError("expected two distinct board profiles")
        if not isinstance(images, dict) or set(images) != set(PROFILES):
            raise ValueError("expected candidate image hashes for all four boards")
        super().__init__(root, boards, images)
        self.boards = boards
        self.images = images
        self.t = -3 * S

    def exchange(self, board, command):
        if board not in self.boards:
            raise ValueError("board is outside the selected pair")
        key = next(label for label, name in LABELS.items() if name == board)
        leader = board == self.boards[0]
        self.lab.t = 100 + self.t / S
        self.lab.fleet.roles[key] = "leader" if leader else "router"
        self.t += 100 * MS
        now = self.time_ns()
        path = "A" if leader else "B"
        ready = board == self.boards[1] or not INACTIVE_NS <= now < READY_NS
        requests, replies = forwarded(path, now, self.asymmetric)
        self.lab.fleet.counts[key] = requests, replies, 0
        self.lab.fleet.enabled.add(key)
        if command == "lab boot":
            return "Next boot: automatic, OMR=auto RIO=auto (requires matching dataset)"
        if command == "ot br omrconfig":
            return "auto\nDone"
        if command in ("ot br routeprf", "ot br rioprf"):
            return "med\nDone"
        if command == "ot br state":
            return ("running" if ready else "stopped") + "\nDone"
        if command == "lab health":
            sample = self.lab.health_reads[key] + 1
            text = self.lab.health(key)
            text = text.replace("mle_leader=0", f"mle_leader={int(leader)}")
            return (text.replace(f"ip_tx_ok={sample} ", f"ip_tx_ok={requests} ")
                        .replace(f"ip_rx_ok={sample} ", f"ip_rx_ok={replies} "))
        if command != "lab status":
            raise ValueError("unexpected console command")
        text = self.lab.fleet.exchange(key, command)
        text = text.replace("fd11::", "fd02:1234::").replace("fd22::", "fd01:abcd::")
        text = text.replace(str("swmp".index(key) + 1) * 64, self.images[board])
        if self.capable[board]:
            text = text.replace("partition=17\n", "partition=17\n" + boot_line(board))
        text = text.replace("thread_router ", "withdrawal_ra=none cleanup=none\nthread_router ", 1)
        if not ready:
            text = text.replace(
                "routes ready ethernet=fd02:1234::/64 thread=fd01:abcd::/64\n",
                "automatic routes inactive\n")
        if (text.count("withdrawal_ra=none cleanup=none") != 1 or
                text.count("Route update failures=0") != 1):
            raise ValueError("ambiguous cable console status")
        return ("boot_restore=armed started_ms=1 finished_ms=501 role_waits=0 link_waits=0 "
                "role_retries=0 link_retries=0\n" + text)
