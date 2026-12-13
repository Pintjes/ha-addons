# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.15: every address a node had is remembered (file), and the alive test of a recovery attempt
pings the ones the Matter Server no longer knows. Fake Matter Server and ping, made-up values only."""
import base64
import ipaddress
import os
import sys
import tempfile
import threading
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import reattach  # noqa: E402

TMP = tempfile.mkdtemp()
reattach.ADDRS_FILE = os.path.join(TMP, "addrs.json")
reattach.RESETS_FILE = os.path.join(TMP, "resets.json")
reattach.ATTEMPTS_FILE = os.path.join(TMP, "attempts.json")
NID = "00000000000000AB"
NOW, OLD, MESH = "fd00:aaaa:bbbb:1::ab", "fd00:cccc:dddd:1::ab", "fd00:1111:2222:0:a1b2:c3d4:e5f6:7"


def b64(ip):
    return base64.b64encode(ipaddress.IPv6Address(ip).packed).decode()


# the addresses of an interface: routable ones only (no link-local, no RLOC)
attrs = {"0/51/0": [{"7": 4, "6": [b64(NOW), b64(MESH), b64("fe80::1"), b64("fd00:1111:2222:0:0:ff:fe00:9400")]}]}
assert reattach.addrs_of(attrs) == [NOW, MESH], reattach.addrs_of(attrs)
assert reattach.addrs_of({}) == [] and reattach._norm("FD00:AAAA:BBBB:1:0:0:0:AB%eth0") == NOW


class Watch:
    def __init__(self):
        self.lock, self.stop, self.events = threading.RLock(), threading.Event(), []
        self.matter = {NID: {"online": True, "addrs": [NOW]}}


class Live:
    connected = True

    def __init__(self, attributes):
        self.lock = threading.Lock()
        self.nodes = {NID: {"available": False, "attributes": attributes}}

    def heard_by(self, ext):
        return []


def make(ping):
    h = types.SimpleNamespace(lock=threading.Lock(), nodes={NID: {"name": "Plug demo", "available": False}},
                              matter_command=lambda command, args=None, timeout=60, timing=None: ping)
    r = reattach.Reattach(Watch(), h)
    return r


# remembered over the changes of prefix, the most recent first, kept in the file
r = make({})
r.live = Live({"0/51/0": [{"7": 4, "6": [b64(OLD), b64(MESH)]}]})
r.remember_all(now=1000.0)
r.live.nodes[NID]["attributes"] = attrs
r.remember_all(now=100000.0)
assert set(r.known_addrs(NID)[:2]) == {NOW, MESH} and r.known_addrs(NID)[2] == OLD, r.known_addrs(NID)
assert make({}).known_addrs(NID)[2] == OLD and len(make({}).known_addrs(NID)) == 3   # read again from the file
assert not r.remember(NID, [NOW], now=100001.0)                         # nothing new: the file is not written again
# an address not seen for ADDRS_KEEP_S is forgotten, and ADDRS_KEEP at most are kept
r.remember(NID, [NOW], now=1000.0 + reattach.ADDRS_KEEP_S + 5)
assert OLD not in r.known_addrs(NID)
r.remember(NID, [f"fd00:9::{i:x}" for i in range(1, 40)], now=5e6)
assert len(r.known_addrs(NID)) == reattach.ADDRS_KEEP

# the alive test: the Matter Server pings what it knows, the older addresses are pinged from here
pinged = []
reattach.ping6 = lambda ip, timeout=2: (pinged.append(ip), ip == OLD)[1]
os.remove(reattach.ADDRS_FILE)
r = make({NOW: False})
r.live = Live(attrs)
r.remember(NID, [OLD, MESH], now=1000.0)
r.remember(NID, [NOW], now=2000.0)
a = r._alive(NID, 0xAB, 0x1A2B3C4D5E6F7081)
assert sorted(pinged) == sorted([MESH, OLD]), pinged                  # not the one the Matter Server pinged
assert a["ok"] == [OLD] and a["ko"] == sorted([NOW, MESH]), a         # an older address answers
# no raw socket here: the older addresses are left out, not counted as silent
pinged.clear()
reattach.ping6 = lambda ip, timeout=2: None
a = r._alive(NID, 0xAB, 0x1A2B3C4D5E6F7081)
assert a["ok"] == [] and a["ko"] == [NOW], a
print("OK")
