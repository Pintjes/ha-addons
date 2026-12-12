# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.3: the hover bubble of an advice (advice_tip) is the technical value alone: a signal, a prefix,
the reason of the last restart; no sentence. None when there is nothing technical to say (no bubble).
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

now = time.time()
ctx = {"now": now, "tried": {}, "forced": {}, "weak_since": {}, "unstable": {}, "history": lambda rid: [],
       "gave_up": set(), "ghosts": [], "omr_changes": 0}


def run(row, others=()):
    rows = [row, *others]
    advice.advise(rows, [], dict(ctx, weak_since={}, tried={}))
    return row


# weak Wi-Fi: the signal alone
r = run({"id": "0x01", "name": "Plug", "area": "Hall", "network": "wifi", "available": True, "rssi": -90, "access_point": "AP"})
assert r["advice"] and r["advice_tip"] == "-90 dBm", r["advice_tip"]
assert r["advice_detail"] and r["advice_detail"] != r["advice_tip"]   # the full detail is still there (node panel)

# offline, nothing proves anything: no advice (the page says only that it is unavailable), no bubble
r = run({"id": "0x02", "name": "Lamp", "area": "Hall", "network": "thread", "available": False, "since": now - 600})
assert r["advice"] is None and r["advice_tip"] is None, (r["advice"], r["advice_tip"])

# restarts of its own (a crash): the reason of the last one
r = run({"id": "0x03", "name": "Sensor", "area": "Hall", "network": "thread", "available": True, "battery": False,
         "reboots_24h": 3, "uptime_s": 600, "boot_reason": "brown_out", "role": "router", "parent": "Hub"})
assert r["advice_tip"] == advice.t("{n}× in 24 h", n=3) + " · " + advice.t("last restart: {reason}", reason="brown_out"), r["advice_tip"]

# no advice: no tip
r = run({"id": "0x04", "name": "Fine", "area": "Hall", "network": "thread", "available": True, "role": "router", "parent": "Hub"})
assert r["advice"] is None and r["advice_tip"] is None

# the page shows the tip, not the detail
page = open(MG + "/web/index.html", encoding="utf-8").read()
assert page.count('title="${esc(r.advice_tip || "")}"') == 3 and 'title="${esc(r.advice_detail' not in page
print("OK")
