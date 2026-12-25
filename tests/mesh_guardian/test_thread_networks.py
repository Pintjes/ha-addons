# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.40.26: border routers of another Thread network (a second network, empty or not, seen on the LAN).
(a) The network of the nodes is known at once: from the Matter Server cache (0/53/4) at start, and kept
    in /data from one start to the next; else the network Home Assistant prefers is the reference.
(b) Two different networks are never two partitions of one, and the leader of another network is never
    taken as the leader: even while no reference network is known (no false "partitioned", no cap).
(c) A border router that announces no network: shown, not counted (unless none of them announces one).
(d) The advice for a router with a weak link to a border router names the two devices.
Methods taken from watcher.py by ast; radio and advice imported. Made-up values only."""
import ast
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

from i18n import t  # noqa: E402
import advice  # noqa: E402
import radio  # noqa: E402
from nodetable import part_key  # noqa: E402

src = open(os.path.join(MG, "watcher.py"), encoding="utf-8").read()
cls = next(n for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and n.name == "Watch")
want = ("br_network", "same_network", "ref_networks", "br_relevant", "counted_brs", "filter_state", "set_ha_networks",
        "_load_networks", "_save_networks", "set_preferred", "summary", "_settle", "_names_loaded")
body = [m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name in want]
assert len(body) == len(want), [m.name for m in body]
store, logs = {}, []
NF = os.path.join(tempfile.mkdtemp(), "thread_networks.json")
ns = {"time": time, "t": t, "SETTLE_S": 30, "part_key": part_key, "NETWORKS_FILE": NF, "ALL_NETWORKS": False, "now_iso": lambda: "x",
      "LOG": types.SimpleNamespace(info=lambda m, *a: logs.append(m), warning=lambda m, *a: logs.append(m)),
      "load_json": lambda f, d=None: store.get(f, d), "save_json": lambda f, v, **k: store.__setitem__(f, dict(v))}
exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ClassDef(
    name="W", bases=[], keywords=[], body=body, decorator_list=[])], type_ignores=[])), "watcher_extrait", "exec"), ns)

NET_A, NET_B = 0x1111222233334444, 0x5555666677778888     # made-up extended PAN ids
HUB, SPEAKER, BRIDGE = "k-hub", "k-speaker", "k-bridge"


def br(xp, role, part, online=True):
    return {"online": online, "role": role, "partition": part, "interface": "active", "omr": None,
            "ext_pan": f"{xp:016x}" if xp else "", "network": {NET_A: "Net A", NET_B: "Net B"}.get(xp)}


def watch(nets=None):
    w = ns["W"]()
    w.lock = threading.RLock()
    w.ha_networks, w._nets_said, w.preferred = set(nets or ()), False, None
    w.br = {HUB: br(NET_A, "router", "p-a"), SPEAKER: br(NET_B, "leader", "p-b")}
    w.br_label = lambda b: "Hub demo" if b["ext_pan"] == f"{NET_A:016x}" else "Speaker demo"
    w.matter, w.cast, w.pending = {}, {}, {}
    w.bursts_count = w.events_count = 0
    w.last_event, w.leader_saved, w.quiet = None, None, False
    w.omr_episodes_24h = lambda: 0
    w._settled, w._unsettled, w._short_detaches = None, None, []
    w._own_nodes, w._not_thread, w._save_leader = lambda: set(), lambda k: False, lambda: None
    w.healer = None
    w.radio = types.SimpleNamespace(mesh_leaders=lambda: [("node:000000000000F001", "Bulb demo")])
    return w


# (b) no reference network known, two networks seen: no partition across them, no border router leader
w = watch()
s = w.summary()
assert s["partitions"] == 1 and s["partitioned"] == "OFF" and s["leaders_count"] == 0, s
assert s["leader"] == "Bulb demo", s["leader"]           # asked to the nodes, not the speaker of the other network
assert s["br_total"] == 2 and s["br_other_networks"] == 0  # both shown: nothing tells which one is the nodes'
assert w.filter_state()["source"] is None and w.filter_state()["networks"] == 2
# before 2.40.26: the speaker of the other network was the leader and its partition a second one
# a real partition inside one network still counts, the other network apart
w.br["k-hub2"] = br(NET_A, "router", "p-a2")
w._settled = None   # held SETTLE_S (not waited here)
s = w.summary()
assert s["partitions"] == 2 and s["partitioned"] == "ON", s
del w.br["k-hub2"]
# 2.41.21: a detached border router is in no partition, the id it still announces is not a second one
for nets in (None, {NET_A}):
    w = watch(nets)
    w.br["k-hub2"] = br(NET_A, "detached", "p-old")
    s = w.summary()
    assert s["partitions"] == 1 and s["partitioned"] == "OFF", s
    w.br["k-hub2"] = br(NET_A, "router", "p-a2")     # attached again in another partition: counted
    w._settled = None
    s = w.summary()
    assert s["partitions"] == 2 and s["partitioned"] == "ON", s

# 2.41.23: a partition id announced in the other byte order is the same partition (made-up ids)
assert part_key("a1b2c3d4") == part_key("d4c3b2a1") and part_key("a1b2c3d4") != part_key("a1b2c3d5")
# 2.41.28: the same characters in any order are the same partition; one character more or less is not
assert part_key("a1b2c3d4") == part_key("1a2b3c4d") == part_key("4d3c2b1a")
assert part_key("a1b2c3d4") != part_key("a1b2c3dd") and part_key("a1b2c3d4") != part_key("a1b2c3")
assert part_key("p-a") == "p-a" and part_key("") == "" and part_key(None) is None
for nets in (None, {NET_A}):
    w = watch(nets)
    w.br[HUB] = br(NET_A, "leader", "a1b2c3d4")
    w.br["k-hub2"] = br(NET_A, "router", "d4c3b2a1")
    s = w.summary()
    assert s["partitions"] == 1 and s["partitioned"] == "OFF", s
    if not nets:
        continue
    # only a really different id is a short detach, never the other byte order
    w.br["k-hub3"] = br(NET_A, "router", "0badcafe")
    s = w.summary()                                  # not settled yet: the published state is kept
    assert s["partitions"] == 1 and list(w._unsettled["brs"]) == ["k-hub3"], w._unsettled
    w._settled = None
    assert w.summary()["partitions"] == 2            # a really different id still counts

# (a) the network of the nodes known: the other network is hidden and counted nowhere
w = watch()
w.set_ha_networks({NET_A})
assert store[NF] == {"nodes": [f"{NET_A:016x}"]}                       # kept in /data
assert logs and "other networks ignored" in logs[-1] or "autres réseaux" in logs[-1], logs
s = w.summary()
assert (s["br_total"], s["br_other_networks"], s["partitions"], s["leaders_count"]) == (1, 1, 1, 0), s
assert s["leader"] == "Bulb demo" and s["partitioned"] == "OFF"
f = w.filter_state()
assert f["source"] == "nodes" and f["hidden"] == 1 and f["names"] == ["Net A"], f
# the same network again: not written again, not said again
n = len(logs)
w.set_ha_networks({NET_A})
assert len(logs) == n
# after a restart: known at once from /data, and said once in the log
w2 = watch()
w2._load_networks()
assert w2.ha_networks == {NET_A} and not w2.br_relevant(w2.br[SPEAKER])
w2.set_ha_networks({NET_A})
assert len(logs) == n + 1                                               # the "Thread network:" line, once per start
# nothing valid (null, not a number, a flag): nothing changed
w2.set_ha_networks({None, True, "x", 0})
assert w2.ha_networks == {NET_A}

# fallback: the network Home Assistant prefers, while the nodes' one is not known
w = watch()
w.set_preferred([{"preferred": False, "extended_pan_id": f"{NET_B:016x}"},
                 {"preferred": True, "extended_pan_id": f"{NET_A:016x}", "network_name": "Net A"}])
assert w.ref_networks() == ({NET_A}, "preferred")
s = w.summary()
assert (s["br_total"], s["partitions"], s["leaders_count"]) == (1, 1, 0), s
w.ha_networks = {NET_B}                                                 # the nodes win over the preferred one
assert w.ref_networks() == ({NET_B}, "nodes")
w._settled = None
s = w.summary()
assert s["leaders_count"] == 1 and s["leader"] == "Speaker demo", s
w.set_preferred([{"preferred": True, "extended_pan_id": "not hex"}])
assert w.preferred["ext_pan"] is None

# (c) a border router that announces no network
w = watch({NET_A})
w.br[BRIDGE] = br(None, "leader", "p-x")
s = w.summary()
assert s["br_total"] == 2 and s["leaders_count"] == 0 and s["partitions"] == 1, s   # shown, not counted
assert w.filter_state()["no_network"] == 1
w = watch()
w.br = {HUB: br(None, "router", "p-a"), BRIDGE: br(None, "leader", "p-a")}         # none announces one: as before
s = w.summary()
assert s["leaders_count"] == 1 and s["partitions"] == 1 and w.filter_state()["no_network"] == 0, s

# (a) radio: the network read from the Matter Server cache at start, a warning when no node gives it
got = []
r = radio.Radio.__new__(radio.Radio)
r.w = types.SimpleNamespace(stop=threading.Event(), set_ha_networks=got.append)
nodes = [{"node_id": 0xF001, "attributes": {"0/53/1": 5, "0/53/4": NET_A}},
         {"node_id": 0xF002, "attributes": {"0/53/1": 3, "0/53/4": None}},
         {"node_id": 0xF003, "attributes": {"0/54/4": -40}}]
r.live = types.SimpleNamespace(connected=True, snapshot=lambda: nodes)
r.early_networks(wait_s=0)
assert got == [{NET_A}], got
assert radio.node_networks([{"attributes": {"0/53/4": True}}, {"attributes": {"0/53/4": "1"}}, None]) == set()
said = []
radio.LOG = types.SimpleNamespace(warning=lambda m, *a: said.append(m), info=lambda *a: None, debug=lambda *a: None)
r._no_network(3)
r._no_network(3)
assert len(said) == 1 and "3" in said[0], said

# (d) a router whose only weak link is a border router: "near {area}" like any other (2.41.3: one text)
row = {"id": "0xF004", "name": "Lamp demo", "area": "Hall", "network": "thread", "available": True, "battery": False,
       "role": "router", "parent": None, "best_link": "Hub demo #0001", "best_rssi": -77, "best_lqi": 1}
ctx = {"now": 5000.0, "tried": {}, "forced": {}, "weak_since": {}, "unstable": {}, "history": lambda rid: [],
       "gave_up": set(), "ghosts": [], "omr_changes": 0}
advice.advise([row], [{"name": "Hub demo #0001", "online": True}], ctx)
assert row["advice"] == t("Add a router near {area}", area="Hall"), row["advice"]
# the other end is a node of the same area: near that area, as before
peer = {"id": "0xF005", "name": "Plug demo", "area": "Hall", "network": "thread", "available": True, "battery": False,
        "role": "router", "parent": None, "best_link": None}
row = dict(row, best_link="Plug demo", advice=None)
advice.advise([row, peer], [], dict(ctx, weak_since={}))
assert row["advice"] == t("Add a router near {area}", area="Hall"), row["advice"]
print("OK")
