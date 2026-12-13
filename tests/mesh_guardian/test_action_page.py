# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.7: the shortened confirmations keep their call. The page asks first (router Thread restart,
reset), then sends {id, action} as JSON to api/action; the real handler of webui.py runs the action
and answers what the toast shows. Made-up values only."""
import json
import os
import re
import sys
import tempfile
import threading
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

MG = sys.argv[1]
sys.path.insert(0, MG)
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import i18n  # noqa: E402
import pairing  # noqa: E402

page = open(os.path.join(MG, "web", "index.html"), encoding="utf-8").read()

# the page: the confirmation comes before the call, and the call is JSON {id, action}
run = page[page.index("async function runAction("):page.index("// The user is doing something in the panel")]
ask = run.index('"a_parent_confirm_router"')
call = re.search(r'fetch\("api/action", \{method: "POST", headers: \{"Content-Type": "application/json"\},\s*'
                 r'body: JSON\.stringify\(\{id, action: a\}\)\}\)', run)
assert call and ask < call.start(), "parent: confirmation then JSON call"
reset = page[page.index("async function nodeAction("):page.index("async function openReport(")]
assert re.search(r'fetch\("api/action", \{method: "POST", headers: \{"Content-Type": "application/json"\}, '
                 r'body: JSON\.stringify\(\{id, action\}\)\}\)', reset), "reset: JSON call"
assert 'nodeAction(id, "reset_info")' in reset and 'nodeAction(id, "reset")' in reset
assert 'id="rsok"' in reset and 'data-rs="go" disabled' in reset   # the button waits for the tick
# the texts asked are the short ones, in both languages
for key in ("a_parent_confirm_router", "rs_text", "rs_check", "rs_r_reset"):
    texts = re.findall(r'(?<![\w$.])' + key + r':"((?:[^"\\]|\\.)*)"', page)
    assert len(texts) == 2 and all(len(x) <= 90 for x in texts), (key, texts)

# the server: the real handler, a fake reattach
pairing.FILE = os.path.join(tempfile.mkdtemp(), "codes.json")
import webui  # noqa: E402

i18n.set_language("en")
done = []


class Reattach:
    busy = threading.Lock()

    def run_node(self, nid):
        done.append(("parent", nid))
        return {"result": "restarted", "text": "Plug: Thread restart of a router (trial)"}

    def recover_node(self, nid):
        done.append(("recover", nid))
        return {"result": "pending"}

    def fabrics(self, nid):
        return None, [{"name": "Home Assistant"}, {"name": "Demo hub"}]

    def reset_node(self, nid):
        done.append(("reset", nid))
        return {"result": "reset", "fabrics": ["Home Assistant", "Demo hub"]}


class Pairing:
    marked = []

    def of(self, nid, attrs, present):
        return {"manual": "34970112332"}

    def mark_reset(self, nid):
        self.marked.append(nid)


webui.Pairing = Pairing
webui.ALLOWED = {"127.0.0.1"}
ui = webui.WebUI(types.SimpleNamespace(reattach=Reattach(), healer=types.SimpleNamespace(), emit=lambda *a, **k: None),
                 types.SimpleNamespace(cache_t=1))
ui._node = lambda nid: ({nid}, {}, "Plug", "Hall", "Smart plug")
srv = ThreadingHTTPServer(("127.0.0.1", 0), ui._handler())
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/api/action"


def post(body, headers={"Content-Type": "application/json"}):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


assert post({"id": "0xF003", "action": "parent"}, {})[0] == 415 and done == []    # not JSON: refused
status, res = post({"id": "0xF003", "action": "parent"})
assert status == 200 and res == {"ok": True, "result": "restarted", "text": "Plug: Thread restart of a router (trial)"}, res
assert done == [("parent", "000000000000F003")] and ui.table.cache_t == 0
status, res = post({"id": "0xF003", "action": "reset_info"})
assert status == 200 and res == {"ok": True, "fabrics": ["Home Assistant", "Demo hub"], "manual": "34970112332"}, res
assert len(done) == 1                                                             # asking sends nothing
status, res = post({"id": "0xF003", "action": "reset"})
assert status == 200 and res["ok"] and res["result"] == "reset", res
assert done[-1] == ("reset", "000000000000F003") and Pairing.marked == ["000000000000F003"]
# the red block of an unavailable Thread node carries the recovery attempt: same button, same call
block = page[page.index("// the block on top: unavailable"):page.index("const sub = [r.area, r.model]")]
assert re.search(r'canRecover\(r\)\s*\? `<button class="btn act advact" data-act="recover" data-node="\$\{esc\(r\.id\)\}"', block)
assert '"a_recover_confirm"' in run and "runAction(act)" in page
status, res = post({"id": "0xF003", "action": "recover"})
assert status == 200 and res == {"ok": True, "result": "pending"}, res
assert done[-1] == ("recover", "000000000000F003")
# 2.41.12: the link quality is the level shown (3 good, 2 fair, 1 weak, 0 very weak): 2 is not weak
level = page[page.index("function sigLevel(r)"):page.index("const sigCls")]
assert "if (q != null) return Math.min(3, q);" in level and "q >= 1 ? 1" not in level
assert 'const sigCls = l => l >= 2 ? "ok" : "warn";' in page
assert 'sig:["very weak", "weak", "fair", "good"]' in page and 'sig:["très faible", "faible", "correct", "bon"]' in page
# 2.41.14: the linked apps next to the title, from the list the server gives
assert '<span class="linked" id="linked"></span>' in page and '(D.linked || []).map(' in page
src = open(os.path.join(MG, "nodetable.py"), encoding="utf-8").read()
assert '"linked": linked,' in src and '["Thread Anchor"] if anc and anc.get("installed") else []' in src
srv.shutdown()
print("OK")

# 2.41.20: while the app cannot be reached (gateway page during a restart), the header shows one plain sentence,
# never the browser's own error text
load = page[page.index("async function load(force)"):page.index("// ------------------------------------------------------------ events")]
assert 'catch (e) { throw new Error(L("conn_lost")); }' in load
assert "${L(\"error\")}: ${esc(e.message)}" not in page
assert 'conn_lost:"Connexion interrompue."' in page and 'conn_lost:"Connection lost."' in page
