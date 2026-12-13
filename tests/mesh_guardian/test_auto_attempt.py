# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.13: the recovery attempt starts by itself, once per outage, for a mains node the pings gave up
on, as soon as a neighbor hears it again; only with the automatic recovery switched on, never during a
Thread storm or a global outage. Fake Home Assistant and radio, made-up values only."""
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

import reattach  # noqa: E402

TMP = tempfile.mkdtemp()
reattach.AUTO_SENT_FILE = os.path.join(TMP, "auto.json")
reattach.RESETS_FILE = os.path.join(TMP, "resets.json")
reattach.ATTEMPTS_FILE = os.path.join(TMP, "attempts.json")
A, B, C = "00000000000000A1", "00000000000000B2", "00000000000000C3"


class Watch:
    def __init__(self):
        self.lock, self.stop, self.events, self.matter = threading.RLock(), threading.Event(), [], {}

    def emit(self, kind, text, **data):
        self.events.append((kind, text, data))


def make(enabled=True):
    h = types.SimpleNamespace(lock=threading.Lock(), enabled=enabled, storm=None, mass_until=0, nodes={
        A: {"name": "Plug demo", "available": False, "battery": False, "gave_up": True, "since": 1000.0},
        B: {"name": "Sensor demo", "available": False, "battery": True, "gave_up": True, "since": 1000.0},    # on battery
        C: {"name": "Spot demo", "available": False, "battery": False, "gave_up": False, "since": 1000.0}})  # pings still running
    r = reattach.Reattach(Watch(), h)
    r.heard, r.asked, r.answer = set(), [], "pending"
    r._cached = lambda nid: {}
    r._hearing = lambda nid, ext, recent: ("Neighbor demo", 30, -60) if nid in r.heard else None
    r.recover_node = lambda nid: (r.asked.append(nid), {"result": r.answer})[1]
    return h, r


now = time.time()
h, r = make()
assert r.auto_attempt(now) is None and r.asked == []            # nobody hears it: nothing is sent
r.heard = {A, B, C}
assert r.auto_attempt(now) == A and r.asked == [A]              # heard again: one attempt, mains node given up only
assert r.auto_attempt(now + 60) is None and r.asked == [A]      # once for this outage
h.nodes[A]["since"] = 5000.0                                    # another outage of the same node
assert r.auto_attempt(now + 120) == A and r.asked == [A, A]
h2, r2 = make()                                                 # after a restart of the app: the file is read again
r2.heard = {A}
h2.nodes[A]["since"] = 5000.0
assert r2.auto_attempt(now) is None and r2.asked == []

# not with the automatic recovery switched off, nor during a storm or a global outage
for change in ({"enabled": False}, {"storm": types.SimpleNamespace(active=True)}, {"mass_until": now + 300}):
    h, r = make()
    r.heard = {A}
    h.nodes[A]["since"] = 7000.0
    h.__dict__.update(change)
    assert r.auto_attempt(now) is None and r.asked == [], change

# another action is running: tried again at the next pass, not counted as done
h, r = make()
r.heard, r.answer = {A}, "busy"
h.nodes[A]["since"] = 9000.0
assert r.auto_attempt(now) is None and r.asked == [A]
r.answer = "pending"
assert r.auto_attempt(now + 60) == A and r.asked == [A, A]

# at most AUTO_ATTEMPTS_PER_HOUR an hour
h, r = make()
r.heard = set()
for i in range(reattach.AUTO_ATTEMPTS_PER_HOUR + 2):
    nid = f"{0xD00 + i:016X}"
    h.nodes[nid] = {"name": f"n{i}", "available": False, "battery": False, "gave_up": True, "since": 11000.0 + i}
    r.heard.add(nid)
got = [r.auto_attempt(now + i) for i in range(reattach.AUTO_ATTEMPTS_PER_HOUR + 2)]
assert len([x for x in got if x]) == reattach.AUTO_ATTEMPTS_PER_HOUR, got
print("OK")
