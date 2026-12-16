# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.22: how long ago a neighbor heard a device is counted from the neighbor table itself (0/53/7). Any
other Thread value of that node used to refresh it: a border router unplugged for hours seemed heard now.
Made-up values only."""
import sys
import threading
import time
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
sys.modules.setdefault("websocket", types.ModuleType("websocket"))
import matterlive  # noqa: E402

EXT, NID = 0x1122334455667788, "000000000000F001"
live = matterlive.MatterLive.__new__(matterlive.MatterLive)
live.lock, live.fresh, live.stamps, live._fresh_saved = threading.RLock(), {}, {}, time.time()
live.nodes, live.contacts = {}, {}
live.note_contact = lambda *a, **k: None
clock = [time.time() - 7200]
matterlive.time = types.SimpleNamespace(time=lambda: clock[0])


def report(path, value):
    live._event({"event": "attribute_updated", "data": [int(NID, 16), path, value]})


report("0/53/7", [{"0": EXT, "1": 10, "5": 3}])
assert round(live.last_heard(EXT)) == 10
clock[0] += 7200
report("0/53/22", 1234)                              # another Thread value, two hours later
assert round(live.last_heard(EXT)) == 7210, live.last_heard(EXT)
live._set_node({"node_id": int(NID, 16), "available": True, "attributes": {"0/53/7": [{"0": EXT, "1": 10, "5": 3}]}})
assert round(live.last_heard(EXT)) == 7210           # the cache of the Matter Server has no date
live.set_attribute(NID, "0/53/7", [{"0": EXT, "1": 4, "5": 3}])   # read again now
assert round(live.last_heard(EXT)) == 4
print("OK")