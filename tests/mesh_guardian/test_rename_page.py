"""2.41.3: the button "Rename nodes" of the page runs the function of the Home Assistant button
(labels.rename) and says what it did; the table counts the nodes waiting for their name. Made-up values only."""
import sys
import threading
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import i18n  # noqa: E402
import labels  # noqa: E402


class W:
    def __init__(self):
        self.stop = threading.Event()
        self.dirty = False
        self.said = []

    def emit(self, kind, text, **kw):
        self.said.append((kind, text))


class H:
    def __init__(self):
        self.lock = threading.Lock()
        self.nodes = {"000000000000F001": {"custom": True, "name": "Lamp", "available": True, "area": "Hall"},
                      "000000000000F002": {"custom": True, "name": "Plug", "available": True, "area": "Hall"}}
        self.written = []

    def matter_command(self, cmd, args=None, timeout=60):
        if cmd == "write_attribute":
            self.written.append(args["node_id"])
            return {}
        return []


def sync(h):
    ls = labels.LabelSync(W(), h, {})
    ls._nodes = lambda: [{"node_id": 0xF001, "attributes": {labels.ATTR: "old"}, "available": True},
                         {"node_id": 0xF002, "attributes": {labels.ATTR: "old"}, "available": True}]
    return ls


labels.time.sleep = lambda s: None   # no pause between two writes in the test
i18n.set_language("en")
h = H()
ls = sync(h)
ls.check()
assert ls.last["to_rename"] == 2, ls.last
said = ls.rename("the page")
assert said == "2 nodes renamed" or "2 nodes renamed" in said, said
assert sorted(h.written) == [0xF001, 0xF002], h.written
assert ls.w.said and ls.w.said[-1][1] == said, ls.w.said   # the same sentence goes to the log and to the toast

# nothing to rename: the sentence says so
h2 = H()
ls2 = sync(h2)
ls2._nodes = lambda: []
assert ls2.rename("the page") == "No node to rename"
assert h2.written == []

# a run already under way: nothing is written twice, no sentence
ls3 = sync(H())
ls3.busy.acquire()
assert ls3.rename("the page") is None
print("OK")
