# © 2026 Pintjes. All rights reserved. See LICENSE.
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

# 2.41.5: the page sends JSON (the server refuses anything else with 415), on this button and on every POST
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import tempfile  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

page = open(os.path.join(MG, "web", "index.html"), encoding="utf-8").read()
call = re.search(r'fetch\("api/rename_nodes", \{[^}]*\}[^)]*\)', page)
assert call and '"Content-Type": "application/json"' in call.group(0) and 'body: "{}"' in call.group(0), call
for m in re.finditer(r'fetch\("api/\w+", \{method: "POST"[^\n]*', page):
    assert '"Content-Type": "application/json"' in m.group(0), m.group(0)

import pairing  # noqa: E402

pairing.FILE = os.path.join(tempfile.mkdtemp(), "codes.json")
import webui  # noqa: E402

webui.Pairing = lambda: pairing.Pairing(pairing.FILE)
webui.ALLOWED = {"127.0.0.1"}
h4 = H()
watch = types.SimpleNamespace(labels=sync(h4))
ui = webui.WebUI(watch, types.SimpleNamespace(cache_t=1))
srv = ThreadingHTTPServer(("127.0.0.1", 0), ui._handler())
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/api/rename_nodes"


def post(headers, data):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method="POST")) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


assert post({}, b"") == (415, {"error": "JSON expected"})        # the request of 2.41.3 and 2.41.4
assert h4.written == []
status, res = post({"Content-Type": "application/json"}, b"{}")   # the request of the page now
assert status == 200 and res["ok"] and "2 nodes renamed" in res["text"], (status, res)
assert sorted(h4.written) == [0xF001, 0xF002] and ui.table.cache_t == 0
srv.shutdown()
print("OK")
