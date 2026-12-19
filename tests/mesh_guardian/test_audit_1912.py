# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.24, audit of 19/12: one check per fix.
1 text given by a device where a number is expected is neither counted nor shown; 2 the fabric of Home Assistant is
asked again while it is not known; 3 the 7-day history is asked again after a failed read; 4 a refused connect
command is a refusal, not a silence; 5 the kept announcements are checked under the lock; 6 the obsolete entities
are removed once MQTT is connected; 7 no address in the log of a refused request; 8 the text of a state that cannot
be read; 9 a manual pairing code whose first digit does not fit its length; 10 the writes are counted per file.
zeroconf is not needed (replaced). Made-up values only."""
import inspect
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
import healer  # noqa: E402
import nodetable  # noqa: E402
import pairing  # noqa: E402
import reattach  # noqa: E402
import store  # noqa: E402
import watcher  # noqa: E402
import webui  # noqa: E402

tmp = tempfile.mkdtemp()
for const in ("KNOWN_FILE", "BR_NAMES_FILE", "BR_FORGOTTEN_FILE", "LEADER_FILE", "PREFIXES_FILE", "NETWORKS_FILE", "HOLDS_FILE"):
    setattr(watcher, const, os.path.join(tmp, const + ".json"))
watcher.LOG_TO_FILE = False
for name in ("mg", "mg.healer", "mg.reattach"):
    logging.getLogger(name).setLevel(logging.CRITICAL)
NS = types.SimpleNamespace
TEXT = '<img src=x onerror="alert(1)">'

# 1. text where a number is expected: not a number for the table, never an error
assert nodetable.num(TEXT) is None and nodetable.num([1]) is None and nodetable.num(True) is None
assert nodetable.num(-71) == -71 and nodetable.num(0) == 0
diff, restarts = nodetable.counter_deltas({"detached": TEXT, "parent_changes": 5}, {"detached": 1, "parent_changes": 2},
                                          lambda k: True, TEXT, 3)
assert restarts == 0 and diff == {"detached": None, "parent_changes": 3}, (diff, restarts)
assert nodetable.nb_rssi({"6": TEXT, "7": TEXT}) is None and nodetable.nb_rssi({"6": -70}) == -70
row_src = inspect.getsource(nodetable.NodeTable._other_row) + inspect.getsource(nodetable.NodeTable.build)
assert 'num(a.get("0/54/4"))' in row_src and 'num(a.get("0/51/1"))' in row_src, "raw values of a device in a row"
with open(os.path.join(MG, "web", "index.html"), encoding="utf-8") as f:
    page = f.read()
assert "${v} dBm" not in page and "LQI ${q}" not in page, "signal written without esc()"
assert '${r.reboots ?? "—"}' not in page and "fig(r.reboots)" in page and "const c = fig;" in page

# 2. the fabric: asked again once a minute while unknown; the nodes of other fabrics are then forgotten
asked = []
w = watcher.Watch.__new__(watcher.Watch)
w.lock, w.dirty = threading.RLock(), False
w.matter = {"0000000000000001": {"fabric": "AAAA", "addrs": []}, "0000000000000002": {"fabric": "BBBB", "addrs": []},
            "0000000000000003": {"addrs": []}}
w.healer = NS(fabric_id=lambda: (asked.append(1), None)[1])
watcher.FABRIC = ""
assert w.find_fabric(now=1000) is False and watcher.FABRIC == "" and len(asked) == 1
assert w.find_fabric(now=1030) is False and len(asked) == 1, "not asked more than once a minute"
w.healer = NS(fabric_id=lambda: "AAAA")
assert w.find_fabric(now=1061) is True and watcher.FABRIC == "AAAA"
assert sorted(w.matter) == ["0000000000000001", "0000000000000003"], w.matter   # other fabric gone, unknown kept
w.healer = NS(fabric_id=lambda: 1 / 0)
assert w.find_fabric(now=5000) is True, "known: never asked again"
watcher.FABRIC = ""

# 3. the 7-day history: a failed read is tried again, and only marked as taken over once read (or after 6 tries)
h = healer.Healer.__new__(healer.Healer)
h.lock, h.outages, h.history_done, h.rebuild_history, h.token = threading.RLock(), {}, False, True, "x"
h.nodes, h.enabled, h.success, h.self_recovered, h.failures, h.pings_sent = {}, False, 0, 0, 0, 0
h.last_result, h.recent, h.mass, h.started = "", [], None, time.time()
h.state_file, h.outages_file = os.path.join(tmp, "state.json"), os.path.join(tmp, "outages.json")
h.w = NS(emit=lambda *a, **k: None)
data = [{"probe": "sensor.a", "node": "0a"}]
real = healer.urllib.request.urlopen


def refuse(*a, **k):
    raise OSError("not ready")


class Answer:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        t0 = time.time() - 3 * 86400
        iso = lambda ts: time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(ts))   # noqa: E731
        return json.dumps([[{"entity_id": "sensor.a", "state": "on", "last_changed": iso(t0 - 60)},
                            {"entity_id": "sensor.a", "state": "unavailable", "last_changed": iso(t0)},
                            {"entity_id": "sensor.a", "state": "on", "last_changed": iso(t0 + 600)}]]).encode()


try:
    healer.urllib.request.urlopen = refuse
    assert h.backfill(data) is False and h.history_done is False and not os.path.exists(h.state_file)
    healer.urllib.request.urlopen = lambda *a, **k: Answer()
    assert h.backfill(data) is True and h.history_done is True
    assert len(h.outages.get("0A", [])) == 1 and h.outages["0A"][0][1] - h.outages["0A"][0][0] == 600, h.outages
    h.history_done, h.outages, h._backfill_tries = False, {}, 0
    healer.urllib.request.urlopen = refuse
    for _ in range(healer.BACKFILL_TRIES - 1):
        assert h.backfill(data) is False and not h.history_done
    assert h.backfill(data) is False and h.history_done, "given up after the last try"
finally:
    healer.urllib.request.urlopen = real

# 4. recovery attempt: an error to the connect command is a refusal (fail-safe disarmed), a silence is not
sent, results = [], []
r = reattach.Reattach.__new__(reattach.Reattach)
r.w, r.table = NS(matter={}), None
r._step = lambda nid, step: None
r._recover_result = lambda nid, name, res, text, state="done", kind=None: results.append(res)


def command(error):
    def run(node_id, cluster, name, payload, timeout=90):
        sent.append((name, payload.get("expiryLengthSeconds")))
        if name == "ConnectNetwork":
            raise error
        return {"errorCode": 0}
    return run


r._command = command(RuntimeError("1 INVALID_COMMAND"))
assert r._recover_send(7, "Plug", "Hall", "net") is False and results == ["failed"], results
assert sent[-1] == ("ArmFailSafe", 0), sent   # disarmed at once
sent.clear(), results.clear()
r._command = command(TimeoutError("no answer"))
assert r._recover_send(7, "Plug", "Hall", "net") is True and not results and ("ArmFailSafe", 0) not in sent

# 5. the kept announcements: nodes and border routers read with the lock held
class Lock:
    depth = 0

    def __enter__(self):
        Lock.depth += 1

    def __exit__(self, *a):
        Lock.depth -= 1


w = watcher.Watch.__new__(watcher.Watch)
w.lock, held = Lock(), []
w.proxy_holds = {"0000000000000009": {"since": time.time(), "ips": ["fd00::1"], "name": "Plug"}}
w.matter = {"0000000000000009": {"online": False}}
w.favored_omr = lambda: None
w._omr_now = lambda: (held.append(Lock.depth), set())[1]
w.check_proxy_holds()
assert held == [1], "border routers read without the lock"

# 6. obsolete entities: removed once, and only once MQTT is connected
pub = inspect.getsource(watcher.Watch._publisher)
assert pub.count("self.cleanup_discovery()") == 1 and "self.mqtt.is_connected()" in pub.split("self.cleanup_discovery()")[0]

# 7. a refused request: no address in the log
assert "origin %s" not in inspect.getsource(webui)

# 8. a saved state that cannot be read is said so
assert "Cannot save state" not in inspect.getsource(healer.Healer._load_state)

# 9. manual pairing code: 11 digits never start with 4-7, 21 digits always do
good = pairing.manual_code(0xA00, 12345679)
assert len(good) == 11 and pairing.parse(good)["manual"] == good
bad = "4" + good[1:10]
try:
    pairing.parse(bad + pairing.verhoeff(bad))
    raise AssertionError("11 digits with the long-code flag accepted")
except ValueError as err:
    assert str(err) == "format", err

# 10. writes counted per file
path = os.path.join(tmp, "counted.json")
store.save_json(path, {"a": 1})
store.save_json(path, {"a": 2})
store.note_write(os.path.join(tmp, "events.jsonl"), 10)
files = store.writes()["files"]
assert files["counted.json"] == {"writes": 2, "bytes": 2 * len('{"a": 1}')}, files
assert files["events.jsonl"] == {"writes": 1, "bytes": 10}

print("OK")
