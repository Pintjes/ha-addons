# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.11: after a restart of Home Assistant, a node still unavailable keeps the start of its outage.
Home Assistant dates the state from its own restart; the outage kept open in the file began earlier.
Fake Home Assistant, made-up values only."""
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

TMP = tempfile.mkdtemp()
NID, OTHER, BACK = "00000000000000AB", "00000000000000AC", "00000000000000AD"


class Watch:
    def __init__(self):
        self.lock, self.stop, self.events = threading.RLock(), threading.Event(), []
        self.matter, self.live, self.table, self.dirty = {}, None, None, False

    def emit(self, kind, text, **data):
        self.events.append((kind, text, data))


now = time.time()
began, restart = now - 46 * 3600, now - 900        # the outage, then the restart of Home Assistant
w = Watch()
h = H.Healer(w, {"ping_after": 60, "ping_retry": 300, "ping_max_attempts": 6})
h.state_file, h.outages_file = os.path.join(TMP, "state.json"), os.path.join(TMP, "outages.json")
h.enabled, h.check_routing, h.backfill, h._backfilled = False, lambda: None, lambda d: None, True
h.outages = {NID: [[began - 9000, began - 8000, False], [began, None, False]],     # still open
             BACK: [[began, None, False]]}                                         # open, but the node is back
h.fetch_ha_nodes = lambda: [
    {"node": NID, "name": "Plug demo", "area": "Office", "state": "unavailable", "since": restart},
    {"node": OTHER, "name": "Spot demo", "area": "Hall", "state": "unavailable", "since": restart},
    {"node": BACK, "name": "Lamp demo", "area": "Hall", "state": "on", "since": restart}]
h.cycle()
assert h.nodes[NID]["since"] == began, h.nodes[NID]            # the start of the outage kept open
assert h.nodes[OTHER]["since"] == restart                      # no outage kept: the date of Home Assistant
assert h.nodes[BACK]["since"] == restart and h.outages[BACK][-1][1] == restart   # back: its outage ends
assert h.outages[NID][-1] == [began, None, False] and len(h.outages[NID]) == 2   # not counted twice
print("OK")
