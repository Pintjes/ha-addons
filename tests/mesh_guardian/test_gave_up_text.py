# © 2026 Pintjes. All rights reserved. See LICENSE.
"""When the pings of a node are used up, the event says "no answer" only if none was answered; a node that
answered at least one and is still unavailable in Home Assistant is "still unavailable". Made-up values."""
import os
import sys
import tempfile
import threading
import time
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import healer as H  # noqa: E402

NID = "00000000000000AB"


class Watch:
    def __init__(self):
        self.lock, self.stop, self.events = threading.RLock(), threading.Event(), []
        self.matter, self.live, self.table, self.dirty = {}, None, None, False

    def emit(self, kind, text, **data):
        self.events.append((kind, text))


def healer(folder, answers):
    """A node unavailable for an hour; 'answers': the result of each ping, in order."""
    h = H.Healer(Watch(), {"ping_after": 60, "ping_retry": 300, "ping_max_attempts": 3})
    h.state_file, h.outages_file = os.path.join(folder, "state.json"), os.path.join(folder, "outages.json")
    h.enabled, h.check_routing, h.backfill, h._backfilled = True, lambda: None, lambda d: None, True
    h.fetch_ha_nodes = lambda: [{"node": NID, "name": "Spot demo", "area": "Hall", "state": "unavailable",
                                 "since": time.time() - 3600}]
    h.matter_command = lambda *a, **k: {"fd00:aaaa::ab": answers.pop(0)}
    return h


def run(h, cycles):
    for _ in range(cycles):
        h.cycle()
        h.nodes[NID]["last_ping"] = time.time() - 400   # the wait between two pings is over


def last_text(h):
    return [text for kind, text in h.w.events if kind == "ping_gave_up"]


for answers, expected in (([False] * 3, "Spot demo: no answer after 3 pings"),
                          ([True] * 3, "Spot demo: still unavailable after 3 pings"),
                          ([True, False, False], "Spot demo: still unavailable after 3 pings")):
    h = healer(tempfile.mkdtemp(), list(answers))
    run(h, 4)
    assert last_text(h) == [expected], (answers, h.w.events)

# an answer given before a restart still counts
folder = tempfile.mkdtemp()
h = healer(folder, [True])
run(h, 1)
h._save_state()
again = healer(folder, [False, False])
again._load_state()
run(again, 3)
assert last_text(again) == ["Spot demo: still unavailable after 3 pings"], again.w.events

print("OK")
