# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.8: notes about the border routers: facts and figures only, no advice in the sentence.
Made-up values only."""
import sys
import time
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import advice  # noqa: E402
import i18n  # noqa: E402

now = time.time()
ctx = {"now": now, "tried": {}, "forced": {}, "weak_since": {}, "unstable": {}, "history": lambda rid: [],
       "gave_up": set(), "ghosts": [], "omr_changes": 0}
rows = [{"id": "0x0%d" % i, "name": "Node %d" % i, "network": "thread", "available": True,
         "route": {"br": "Hub A"}} for i in range(3)]
brs = [{"name": "Hub A", "online": True, "detached_24h": 4},
       {"name": "Hub B", "online": False},
       {"name": "Hub C", "online": True, "detached_24h": 1, "last_detached": "2026-01-02T08:15:00"}]

for lang, want in (("en", ["Unstable border router: Hub A — 4 disconnections in 24 h · 3 dependent nodes",
                           "Border router offline: Hub B",
                           "Disconnected in 24 h: Hub C — last at 08:15"]),
                   ("fr", ["Border router instable : Hub A — 4 déconnexions en 24 h · 3 nodes dépendantes",
                           "Border router hors ligne : Hub B",
                           "Déconnexion en 24 h : Hub C — dernière à 08:15"])):
    i18n.set_language(lang)
    notes = [txt for _, txt in advice.advise([dict(r) for r in rows], brs, dict(ctx, weak_since={}))]
    for w in want:
        assert w in notes, (lang, w, notes)
    assert not any("check" in n or "vérifier" in n for n in notes), notes   # no advice in the sentence
i18n.set_language("en")
print("OK")
