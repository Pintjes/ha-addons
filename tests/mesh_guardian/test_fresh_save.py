# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.25: the values read from the nodes are written to the disk at most every 15 minutes, and when the add-on
stops; what was written is found again after a restart. Made-up values only."""
import inspect
import json
import os
import sys
import tempfile
import types

sys.path.insert(0, sys.argv[1])
sys.modules["websocket"] = types.ModuleType("websocket")
import matterlive  # noqa: E402

tmp = tempfile.mkdtemp()
for const in ("CONTACTS_FILE", "SOURCES_FILE", "FRESH_FILE", "STAMPS_FILE"):
    setattr(matterlive, const, os.path.join(tmp, const + ".json"))
clock = [1_800_000_000.0]
matterlive.time = types.SimpleNamespace(time=lambda: clock[0])
NID, PATH = "0000000000000001", "0/53/1"


def on_disk():
    with open(matterlive.FRESH_FILE, encoding="utf-8") as f:
        return json.load(f)[f"{NID}|{PATH}"][1]


live = matterlive.MatterLive(None, None)
live.nodes[NID] = {"available": True, "attributes": {}}
writes = []
real = matterlive.save_json
matterlive.save_json = lambda path, data, **kw: (writes.append(path), real(path, data, **kw))

# the first value is written at once, then nothing for 15 minutes, although values keep coming
live.set_attribute(NID, PATH, 1)
assert len(writes) == 2 and on_disk() == 1, writes
for _ in range(14):
    clock[0] += 60
    live.set_attribute(NID, PATH, 2)
assert len(writes) == 2 and on_disk() == 1, writes
assert live.nodes[NID]["attributes"][PATH] == 2, "the value in memory is always the last one"
clock[0] += 60
live.set_attribute(NID, PATH, 3)
assert len(writes) == 4 and on_disk() == 3, writes

# the reads stop (end of a batch): the last values are written 15 minutes later without a new read, once
clock[0] += 60
live.set_attribute(NID, PATH, 5)
clock[0] += 600
live.save_due()
assert len(writes) == 4 and on_disk() == 3, writes
clock[0] += 300
live.save_due()
assert len(writes) == 6 and on_disk() == 5, writes
clock[0] += 7000
live.save_due()
assert len(writes) == 6, "nothing new was read: nothing is written"
live.set_attribute(NID, PATH, 3)
assert len(writes) == 8 and on_disk() == 3, writes

# a normal stop writes what is still only in memory, and the next start finds it
clock[0] += 60
live.set_attribute(NID, PATH, 4)
assert on_disk() == 3
live.save_fresh()
again = matterlive.MatterLive(None, None)
assert again.fresh[(NID, PATH)][1] == 4 and again.stamp(NID, PATH) == clock[0]
with open(os.path.join(sys.argv[1], "watcher.py"), encoding="utf-8") as f:
    src = f.read()
assert "self.live.save_fresh()" in src[src.index("while not self.stop.is_set():\n            time.sleep(1)"):], "not saved at stop"
import quality  # noqa: E402
assert "self.live.save_due()" in inspect.getsource(quality.Quality.run_score), "not called every minute"
print("OK")
