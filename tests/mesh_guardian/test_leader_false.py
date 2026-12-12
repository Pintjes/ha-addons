# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.40.23: resolve_leader does not declare a router the leader because its route table has an entry for
the leader without an extended address (the router asked is then taken for the leader): it reads the role of
that router again and, if it is not the leader, asks the next router. Made-up values only."""
import base64
import sys
import threading
import types

sys.path.insert(0, sys.argv[1])
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import matterlive as M  # noqa: E402


def ext_attr(ext):
    return {"0/51/0": [{"7": 4, "4": base64.b64encode(ext.to_bytes(8, "big")).decode()}]}


EXT = {"B1": 0x1000, "B2": 0x2000, "LD": 0x3000}      # far apart (the match tolerates 4096 only)
EXT = {k: v * 0x100000 for k, v in EXT.items()}
RID = 12


def live(role_b1, reads_fail=False):
    lv = M.MatterLive.__new__(M.MatterLive)
    lv.lock = threading.RLock()
    lv.nodes = {
        # B1: its route table has no extended address for the leader's router id: "I am the leader"
        "00000000000000B1": {"available": True, "attributes": dict(ext_attr(EXT["B1"]), **{
            "0/53/1": 6, "0/53/8": [{"2": RID, "0": 0}]})},
        # B2: a normal router, with a route to the leader whose extended address is known
        "00000000000000B2": {"available": True, "attributes": dict(ext_attr(EXT["B2"]), **{
            "0/53/1": 5, "0/53/8": [{"2": RID, "0": EXT["LD"]}]})},
    }
    answers = {("00000000000000B1", "0/53/13"): RID, ("00000000000000B2", "0/53/13"): RID,
               ("00000000000000B1", "0/53/8"): [{"2": RID, "0": 0}],
               ("00000000000000B2", "0/53/8"): [{"2": RID, "0": EXT["LD"]}],
               ("00000000000000B1", "0/53/1"): role_b1, ("00000000000000B2", "0/53/1"): 5}

    def read(nid, path):
        if reads_fail and path == "0/53/1":
            raise OSError("no answer")
        return answers[(nid, path)]

    lv._read = read
    return lv


NAMES = {EXT["B1"]: "node:B1", EXT["B2"]: "node:B2", EXT["LD"]: "node:LD"}
# B1 claims to be the leader but reads as a router: not the leader, the next router tells who it is
assert live(5).resolve_leader(NAMES) == "node:LD"
# B1 is the leader indeed (role 6 read again): it is returned
assert live(6).resolve_leader(NAMES) == "node:B1"
# the role cannot be read again: no leader declared from it, the next router answers
assert live(6, reads_fail=True).resolve_leader(NAMES) == "node:LD"
print("OK")
