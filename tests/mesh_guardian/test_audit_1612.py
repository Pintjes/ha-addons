# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.22, audit of 16/12: one check per fix.
1 a ping that did not leave is not counted; 2 an old hearing is not a sign of life; 3 two nodes, or two border
routers, with the same name are told apart; 4 the history files are written less; 5 opening the page reads only the
old values; 6 the announcements made in the place of a node come back after a restart; 7 a node in doubt is asked,
never read from memory; 8 the cause of a parent change; 9 the report; 10 and 11 the page.
zeroconf is not needed (replaced). Made-up values only."""
import base64
import json
import logging
import os
import sys
import tempfile
import threading
import time
import types

MG = sys.argv[1]
sys.path.insert(0, MG)


def fake(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


Any = type("Any", (), {"__init__": lambda self, *a, **k: None})
fake("zeroconf", IPVersion=types.SimpleNamespace(All=1), ServiceBrowser=Any, ServiceStateChange=Any, Zeroconf=Any,
     DNSOutgoing=Any, DNSQuestion=Any, RecordUpdateListener=Any)
fake("paho"), fake("paho.mqtt")
sys.modules["paho"].mqtt = sys.modules["paho.mqtt"]
sys.modules["paho.mqtt"].client = fake("paho.mqtt.client")
fake("websocket")
import advice  # noqa: E402
import healer  # noqa: E402
import history  # noqa: E402
import matterlive  # noqa: E402
import nodetable  # noqa: E402
import quality  # noqa: E402
import radio  # noqa: E402
import report  # noqa: E402
import watcher  # noqa: E402

tmp = tempfile.mkdtemp()
for const in ("KNOWN_FILE", "BR_NAMES_FILE", "BR_FORGOTTEN_FILE", "LEADER_FILE", "PREFIXES_FILE", "NETWORKS_FILE", "HOLDS_FILE"):
    setattr(watcher, const, os.path.join(tmp, const + ".json"))
watcher.LOG_TO_FILE = False
for name in ("mg", "mg.healer"):
    logging.getLogger(name).setLevel(logging.CRITICAL)
NS = types.SimpleNamespace


def refuse(*a, **k):
    raise ConnectionError("Matter Server unreachable")


# 1. the Matter Server is out of reach: not one of the 6 pings, no "back after the ping"; another error counts
h = healer.Healer.__new__(healer.Healer)
h.lock, h.session, h.recent, h.pings_sent, h.max_attempts = threading.RLock(), {}, [], 0, 6
h.w = NS(emit=lambda *a, **k: None)
h.nodes = {"01": {"name": "Plug", "area": "Hall", "pings": 2, "available": False}}
h.matter_command = refuse
h.ping("01")
assert h.nodes["01"]["pings"] == 2 and h.pings_sent == 0 and not h.nodes["01"]["action_t"], h.nodes
assert h.nodes["01"]["last_ping"], "tried again after ping_retry, not at every cycle"


def timeout(*a, **k):
    raise TimeoutError("no answer")


h.matter_command = timeout
h.ping("01")
assert h.nodes["01"]["pings"] == 3 and h.pings_sent == 1 and h.nodes["01"]["action"] == "auto"

# 2. heard 5 h ago by a router that does not answer now: not heard; and never more than max_nodes reads
EXT = 0xA000000000000001
live = matterlive.MatterLive.__new__(matterlive.MatterLive)
live.lock, live.stamps, live.fresh = threading.RLock(), {}, {}
reads = []
live.h = NS(matter_command=lambda *a, **k: reads.append(1) or refuse())
live.nodes = {f"{i:016X}": {"available": True, "radio": None, "table": time.time() - 5 * 3600,
                            "attributes": {"0/53/1": 5, "0/53/7": [{"0": EXT, "1": 30, "6": -70}]}} for i in range(9)}
assert live.heard_by(EXT) == [] and len(reads) == 3, reads
live.nodes[f"{1:016X}"]["table"] = time.time() - 60
assert [k for k, _, _ in live.heard_by(EXT)] == [f"{1:016X}"]

# 3. same name: told apart, each with its own link; a name used once is unchanged
n = healer.unique_names({"00000000000000A1": "Plug", "00000000000000A2": "Plug", "00000000000000A3": "Lamp"})
assert n == {"00000000000000A1": "Plug (0xA1)", "00000000000000A2": "Plug (0xA2)", "00000000000000A3": "Lamp"}, n
b64 = lambda x: base64.b64encode(x.to_bytes(8, "big")).decode()  # noqa: E731
rloc = lambda r: base64.b64encode(bytes(8) + bytes.fromhex("000000fffe00") + r.to_bytes(2, "big")).decode()  # noqa: E731
A, B, P1, P2 = EXT, 0xB000000000000002, 0xC000000000100003, 0xD000000000200004


def node(name, ext, r, role, nbs):
    return {"name": name, "attrs": {"0/53/1": role, "0/53/7": nbs, "0/53/8": [],
                                    "0/51/0": [{"7": 4, "4": b64(ext), "6": [rloc(r)]}]}}


thread = {"1": node(n["00000000000000A1"], A, 0x0401, 2, []), "2": node(n["00000000000000A2"], B, 0x0801, 2, []),
          "3": node("R1", P1, 0x0400, 5, [{"0": A, "2": 0x0401, "5": 3, "6": -50, "13": True}, {"0": P2, "2": 0x0800, "5": 3, "6": -60}]),
          "4": node("R2", P2, 0x0800, 5, [{"0": B, "2": 0x0801, "5": 1, "6": -95, "13": True}, {"0": P1, "2": 0x0400, "5": 3, "6": -60}])}
found, _ = nodetable.find_parents(thread, {A: thread["1"]["name"], B: thread["2"]["name"], P1: "R1", P2: "R2"})
assert found["1"][:3] == ("R1", -50, 3) and found["2"][:3] == ("R2", -95, 1), found
w = watcher.Watch()
w.start = time.time() - 3600
w.br = {"k1": {"label": "Speaker", "xa": 0x1111222233334A3F, "online": True}, "k2": {"label": "Speaker", "xa": 0x111122223333797E, "online": True},
        "k3": {"label": "Hub", "xa": 1, "online": True}}
assert [w.br_label(b) for b in w.br.values()] == ["Speaker #4A3F", "Speaker #797E", "Hub"]
src = open(os.path.join(MG, "labels.py"), encoding="utf-8").read()
assert 'fit(n.get("ha_name") or n["name"])' in src      # the name written to the node is the one of Home Assistant

# 4. radio history: 27 h kept, what the 24 h columns need; node history written hourly
r = radio.Radio.__new__(radio.Radio)
written = {}
radio.save_json = lambda f, d, **k: written.__setitem__(f, d)
now = time.time()
r.history = [{"t": now - x * 1800, "nodes": {}} for x in range(8 * 48, -1, -1)]
r._save()
assert 50 <= len(r.history) <= 55 and r.reference(now)["t"] <= now - 24 * 3600
hist = history.History.__new__(history.History)
hist.lock, hist.data, hist.saved, saves = threading.Lock(), {}, now, []
hist.sample, hist.save = lambda: None, lambda: saves.append(1) or setattr(hist, "saved", history.time.time())
clock, ticks = [now], [0]


def wait(_):
    clock[0] += history.STEP_S
    ticks[0] += 1
    return ticks[0] >= 12                                 # 3 hours


history.time = NS(time=lambda: clock[0], sleep=lambda s: None)
hist.w = NS(stop=NS(is_set=lambda: False, wait=wait))
hist.run()
assert 2 <= len(saves) <= 3, saves

# 5. page opened: nothing read when every value is recent, else the old ones only; Refresh: every node
q = quality.Quality.__new__(quality.Quality)
q.lock, q.reread = threading.RLock(), {"running": False, "t": 0, "done": 0, "total": 0}
q.w = NS(storm=None)
ids = [f"{i:016X}" for i in range(1, 5)]
q.h = NS(mass_until=0, lock=threading.RLock(), nodes={k: {"available": True, "battery": False} for k in ids})
q.live = NS(connected=True, lock=threading.RLock(), nodes={k: {"attributes": {"0/53/1": 5}} for k in ids})
todo = []
q._reread = lambda x: todo.append([k for k, _, _ in x])
q.rtt = {k: {"t": now - 600} for k in ids}
assert q.reread_all(old_only=True) is False and todo == []
q.rtt[ids[2]]["t"] = now - 3 * 3600
assert q.reread_all(old_only=True) is True
q.reread["running"] = False
assert q.reread_all() is True                             # Refresh right after: not held back by the opening
time.sleep(.2)
assert todo == [[ids[2]], ids], todo
q.reread["running"] = False
assert q.reread_all() is False                            # at most once every 5 minutes

# 6. announcements in the place of a node: made again after a restart, with their first date
P = "fd00:aaaa:bbbb:1::/64"
w._omr_now, w.favored_omr = lambda: {P}, lambda: P
w.proxy_hold("F001", ["fd00:aaaa:bbbb:1::5"], "Lamp")
w.proxy_hold("F002", ["fd00:aaaa:bbbb:1::6"], "Plug")
w.proxy_holds["000000000000F002"]["since"] -= 25 * 3600
w._save_holds()
first = w.proxy_holds["000000000000F001"]["since"]
w2, made = watcher.Watch(), []
w2._omr_now, w2.favored_omr = lambda: {P}, lambda: P
w2.proxy_announce = lambda node, ips: made.append((node, ips)) or True
assert w2.proxy_holds == {}
w2.restore_proxy_holds()
assert made == [("000000000000F001", ["fd00:aaaa:bbbb:1::5"])]             # not the one of more than 24 h
assert w2.proxy_holds["000000000000F001"]["since"] == first
w3 = watcher.Watch()                                       # the node announces itself since: nothing to do
w3._omr_now, w3.favored_omr, w3.proxy_announce = w2._omr_now, w2.favored_omr, lambda *a: made.append(a)
w3.matter["000000000000F001"] = {"online": True, "prefix": P}
w3.restore_proxy_holds()
assert len(made) == 1 and w3.proxy_holds == {}

# 7. a node unavailable in Home Assistant: asked; no answer twice, it is no longer announced. The others are not asked
watcher.FABRIC = "AAAA"
w = watcher.Watch()
w.start, w.emit = time.time() - 3600, lambda *a, **k: None
ids = {k: f"{k:016X}" for k in (1, 2, 3)}
w.matter = {v: {"online": True, "since": 1, "fails": 0, "addrs": [], "prefix": None, "seen": True} for v in ids.values()}
w.healer = NS(lock=threading.RLock(), mass_until=0, nodes={ids[1]: {"available": False}, ids[2]: {"available": False}, ids[3]: {"available": True}},
              label=lambda x: None)
asked, w.stale_prefix = [], lambda x: None
name = lambda k: f"AAAA-{ids[k]}.{watcher.T_MATTER}"  # noqa: E731
w.answers = NS(ask=lambda names, stop, rounds: asked.append(sorted(names)) or {name(2)})
w.probe_one = lambda ty, nm: (ty, nm, None)
assert w.check_nodes() == {ids[1], ids[2]} and w.matter[ids[1]]["online"]
w.check_nodes()
assert asked == [[name(1), name(2)]] * 2
assert not w.matter[ids[1]]["online"] and w.matter[ids[2]]["online"] and w.matter[ids[3]]["online"]
w.healer.mass_until = time.time() + 60                     # everything is down together: nothing asked, nothing read from memory
assert w.check_nodes() == {ids[1], ids[2]} and len(asked) == 2

# 8. the old parent is a border router still there: a spontaneous change, not "disappeared"


def cause(online):
    adv = advice.Advisor.__new__(advice.Advisor)
    adv.prev = {"Sensor": {"parent": "Speaker", "rssi": -60, "since": 0, "key": "1"}}
    adv.uptimes, adv.models, adv.changes, adv.advice, adv.forced, adv.last_t, adv.unstable = {}, {}, [], [], {}, None, {}
    adv.tried, adv.weak_since, got = {}, {}, []
    adv.w = NS(emit=lambda kind, txt, **d: got.append(d.get("cause")), table=None, br={"k": {"online": online}}, br_display=lambda b: "Speaker")
    adv._save = lambda: None
    adv.update({"1": {"name": "Sensor", "battery": True, "model": "M"}}, {"Sensor": {"parent": "Plug", "rssi": -60, "lqi": 3, "key": "2"}}, [])
    return got[0]


assert cause(True) == advice.t("spontaneous change") and cause(False) == advice.t("its old parent disappeared or rebooted")

# 9. the report tells the Thread nodes from the others
txt = report.build({"rows": [{"name": "a", "network": "wifi"}, {"name": "b", "network": "thread"}, {"name": "c"}],
                    "network": {"nodes": 4, "unavailable": 0}}, "x")
assert "- Matter nodes: 4 (0 unavailable), in the table: 3 (Thread 2, other 1)" in txt, txt

# 5, 10, 11. the page
page = open(os.path.join(MG, "web", "index.html"), encoding="utf-8").read()
assert "body: JSON.stringify({all: !!all})" in page and "await reread(true); load(true);" in page and "\nreread().then(" in page
remove = page[page.index('if (a === "remove") {'):page.index('"a_remove_confirm_nocode"')]
assert "let kept = true" not in remove and "catch (e) { return toast(" in remove
panel = page[page.index("async function openNode("):page.index("// panel of a border router")]
assert "openId !== id) return;" in panel[panel.index("} catch (e) {"):]
assert json.dumps({"all": True}) and '.get("all") is True' in open(os.path.join(MG, "webui.py"), encoding="utf-8").read()
print("OK")
