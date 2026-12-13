# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.17: readings asked of Thread Anchor during a recovery attempt. (a) A node nobody hears in the mesh:
one radio scan of the border router says whether it is on the air. (b) A sleepy node that does not answer
the diagnostic: its parent gives its current addresses. Fake Thread Anchor, made-up values only."""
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

import anchor as A  # noqa: E402
import reattach  # noqa: E402

TMP = tempfile.mkdtemp()
for name in ("ADDRS_FILE", "RESETS_FILE", "ATTEMPTS_FILE", "AUTO_SENT_FILE"):
    setattr(reattach, name, os.path.join(TMP, name.lower() + ".json"))
reattach.ping6 = lambda ip, timeout=2: False
NID, EXT = "00000000000000AB", 0x1A2B3C4D5E6F7081
MLEID, OMR, OLD = "fd00:1111:2222:0:a1b2:c3d4:e5f6:7", "fd00:aaaa:bbbb:1::ab", "fd00:cccc:dddd:1::ab"

# ---- the two outputs of ot-ctl, as OpenThread prints them
SCAN = """| J | Network Name     | Extended PAN     | PAN  | MAC Address      | Ch | dBm | LQI |
+---+------------------+------------------+------+------------------+----+-----+-----+
| 0 | Home             | 0011223344556677 | 1a2b | 1a2b3c4d5e6f7081 | 11 | -71 |   3 |
| 0 | Home             | 0011223344556677 | 1a2b | 99aabbccddeeff00 | 11 | -88 |   1 |
Done"""
found = reattach.parse_discover(SCAN)
assert found == {EXT: {"dbm": -71, "lqi": 3, "pan": "1a2b", "xpan": "0011223344556677"},
                 0x99AABBCCDDEEFF00: {"dbm": -88, "lqi": 1, "pan": "1a2b", "xpan": "0011223344556677"}}, found
assert reattach.parse_discover("Done") == {} and reattach.parse_discover(None) == {}
# 2.41.19: the table of a newer OpenThread, without the first column
NEWER = """| Network Name     | Extended PAN     | PAN  | MAC Address      | Ch | dBm | LQI |
+------------------+------------------+------+------------------+----+-----+-----+
| Home             | 0011223344556677 | 1a2b | 1a2b3c4d5e6f7081 | 11 | -71 | 255 |\r
| Home             | 0011223344556677 | 1a2b | 99aabbccddeeff00 | 11 | -99 | 127 |\r
Done"""
assert reattach.parse_discover(NEWER) == {EXT: {"dbm": -71, "lqi": 255, "pan": "1a2b", "xpan": "0011223344556677"},
                                          0x99AABBCCDDEEFF00: {"dbm": -99, "lqi": 127, "pan": "1a2b", "xpan": "0011223344556677"}}
KIDS = f"""child-rloc16: 0x6c02
    {MLEID}
    {OMR}
child-rloc16: 0x6c03
    fd00:1111:2222:0:9999:8888:7777:6
    fd00:aaaa:bbbb:1::cd
Done"""
assert reattach.parse_childip6(KIDS) == {0x6C02: [MLEID, OMR], 0x6C03: ["fd00:1111:2222:0:9999:8888:7777:6", "fd00:aaaa:bbbb:1::cd"]}

# ---- the request sent to Thread Anchor, and what an older Thread Anchor gets (nothing)


class Mq:
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload, **kw):
        self.sent.append((topic, payload))


w = types.SimpleNamespace(mqtt=Mq(), stop=threading.Event())
an = A.Anchor(w)
an.available = True
an.state = {"version": "0.1.22", "wanted": "fd00:aaaa:bbbb:1::/64", "favored": "fd00:aaaa:bbbb:1::/64"}
assert not an.can_read() and an.read("discover", timeout=0.1) is None and w.mqtt.sent == []      # too old: nothing is asked
an.state["version"] = "0.1.23"


def answer():
    """Thread Anchor answers the last request."""
    import json   # noqa: PLC0415
    topic, payload = w.mqtt.sent[-1]
    req = json.loads(payload)
    assert topic == A.READ_REQUEST_TOPIC and req["what"] in ("discover", "childip6"), (topic, req)
    out = SCAN if req["what"] == "discover" else KIDS
    cmd = "discover 11" if req["what"] == "discover" else "meshdiag childip6 " + req["rloc16"]
    an.on_diag(A.READ_RESULT_TOPIC + req["id"], json.dumps({"id": req["id"], "what": req["what"], "state": "ok",
               "commands": [{"cmd": "channel", "output": "11\r\nDone", "error": None}, {"cmd": cmd, "output": out, "error": None}]}))


class Pub(Mq):
    def publish(self, topic, payload, **kw):
        super().publish(topic, payload)
        threading.Timer(0.05, answer).start()


w.mqtt = Pub()
res = an.read("discover", timeout=3)
assert res and res["discover 11"] == SCAN, res

# ---- (a) the radio scan of a recovery attempt
h = types.SimpleNamespace(lock=threading.Lock(), nodes={NID: {"name": "Plug demo", "available": False, "battery": False}})
r = reattach.Reattach(types.SimpleNamespace(anchor=an, events=[], stop=w.stop, matter={},
                                            emit=lambda kind, text, **data: r.w.events.append((kind, text, data))), h)
air = r.radio_scan(EXT)
assert air == {"dbm": -71, "lqi": 3, "pan": "1a2b", "xpan": "0011223344556677", "seen": 2}, air
assert r.radio_scan(0x1111111111111111) == {"seen": 2} and r.radio_scan(None) is None
assert r._off_mesh(NID, "Plug demo", EXT, "alive test") is True
assert r.results[NID]["result"] == "off_mesh" and r.results[NID]["text"] == "Plug demo: on the air, out of the mesh. Recovery attempt not possible."
assert r.attempts[NID]["kind"] == "offmesh" and r.w.events[0][0] == "recover_radio" and r.w.events[0][2]["dbm"] == -71
said = r._off_mesh(NID, "Plug demo", 0x1111111111111111, "alive test")
assert said == "radio scan: not seen among 2 devices", said

# ---- (b) the addresses of a sleepy node, given by its parent
an.children = {EXT: {"rloc16": 0x6C02, "parent": 0x6C00, "rssi": None, "lqi": None, "t": None}}
assert r.child_addrs(EXT, MLEID) == [MLEID, OMR]
assert "0x6c00" in w.mqtt.sent[-1][1]                                   # the router of the child was asked
assert r.child_addrs(EXT, "fd00:1111:2222:0::dead") == []               # not among the children of that router
assert r.child_addrs(0x2222222222222222, MLEID) is None                 # its parent is not known: nothing is asked
# in the diagnostic: only for a node on battery that did not answer, and its address on the prefix of the network is kept
h.nodes[NID]["battery"] = True
r.live = types.SimpleNamespace(lock=threading.Lock(), nodes={}, connected=True)
r._hearing = lambda nid, ext, recent: None
r._cached = lambda nid: {}
reattach.mleid_of = lambda attrs: MLEID
an.diag = lambda rloc, ext, mleid=None: {"error": "no answer to the network diagnostic", "ping": {"ok": False}}
d = r._thread_diag(NID, "Sensor demo", EXT)
assert d["omr"] == [OMR] and d["result"] == "omr" and MLEID in d["text"], d
h.nodes[NID]["battery"] = False                                          # a mains node: its parent is not asked
n = len(w.mqtt.sent)
d = r._thread_diag(NID, "Plug demo", EXT)
assert d["omr"] == [] and len(w.mqtt.sent) == n, d
print("OK")
