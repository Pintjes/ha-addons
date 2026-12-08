"""2.40.30, simplified in 2.41.0: a weak first hop kept by Thread (the router hears other routers well).
(a) Each direction of the link is kept apart (nodetable.hop_links): what the router hears, what its hop
    hears of it (data kept for the report; the page does not show it any more).
(b) The cost through the other routers is computed only when it is known.
(c) The advice: none while the node works; a short one when it has trouble; never "add a router",
    never unplugging, no technical word.
(e) The radio score does not count that link as weak.
Made-up values only."""
import sys
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import advice  # noqa: E402
import nodetable  # noqa: E402
import quality  # noqa: E402
from i18n import t  # noqa: E402

LAMP, PLUG, HUB = 0xA1, 0xA2, 0xB1          # made-up extended addresses
labels = {LAMP: "Lamp demo", PLUG: "Plug demo", HUB: "Hub demo #0001"}
br_names = {"Hub demo #0001"}

# ---- (a) directions kept apart
lamp = {"name": "Lamp demo", "attrs": {
    "0/53/7": [{"0": HUB, "2": 1 << 10, "5": 3, "6": -76}],                 # the lamp hears the hub well
    "0/53/8": [{"0": HUB, "2": 1, "5": 3, "6": 1, "9": True}],               # the hub hears it with LQI 1
}}
thread = {"L": lamp}
routes = {"L": {"br": "Hub demo #0001", "via": None, "hop_rid": 1, "cost": 4}}
best = nodetable.hop_links(thread, routes, {}, {})
name, rssi, lqi, dirs = best["L"]
assert (name, rssi, lqi) == ("Hub demo #0001", -76, 1), best
assert dirs == {"lqi_in": 3, "rssi_in": -76, "lqi_out": 1, "rssi_out": None}, dirs

# ---- (b) cost through the other routers, as Thread counts it
attrs = {"0/53/8": [{"0": PLUG, "2": 2, "5": 2, "6": 2, "9": True}, {"0": HUB, "2": 1, "5": 3, "6": 1, "9": True}]}
by_name = {"Plug demo": "P"}
assert nodetable.alt_cost(attrs, ["Plug demo"], labels, br_names, by_name, {"P": {"cost": 2}}) == 4
assert nodetable.alt_cost(attrs, ["Plug demo"], labels, br_names, by_name, {}) is None      # its cost unknown
assert nodetable.alt_cost({}, ["Plug demo"], labels, br_names, by_name, {"P": {"cost": 2}}) is None


def advice_of(row):
    ctx = {"now": 5000.0, "tried": {}, "forced": {}, "weak_since": {}, "unstable": {}, "history": lambda rid: [],
           "gave_up": set(), "ghosts": [], "omr_changes": 0}
    advice.advise([row], [{"name": "Hub demo #0001", "online": True}], ctx)
    return row


base = {"id": "0xF004", "name": "Lamp demo", "area": "Hall", "network": "thread", "available": True, "battery": False,
        "role": "router", "parent": None, "best_link": "Hub demo #0001", "best_rssi": -76, "best_lqi": 1,
        "best_dirs": dirs, "route": {"cost": 4}, "hop_alt_cost": 4, "outages_24h": 0, "ping_ok": True,
        "_alt": ["Plug demo"]}
# (c) the node works: no advice at all, whatever the directions
for d in (dirs, None, dict(dirs, rssi_out=-60), {"lqi_in": 1, "rssi_in": -95, "lqi_out": 3, "rssi_out": None}):
    r = advice_of(dict(base, best_dirs=d))
    assert r["advice"] is None and r["advice_detail"] is None and r["advice_more"] is None, r
# trouble (outages): high, short, says where to look
r = advice_of(dict(base, outages_24h=2))
assert r["advice_level"] == "high" and r["advice"] == t("Weak signal with {peer}", peer="Hub demo #0001"), r["advice"]
det = r["advice_detail"]
assert t("Look for Wi-Fi devices or obstacles near it or near {peer}.", peer="Hub demo #0001") in det, det
for word in ("Add a router", "unplug", "LQI", "dBm", "cost", "probably", "Thread keeps"):
    assert word not in det, (word, det)
# the panel does not repeat the short text
assert not (r["advice_more"] or "").startswith(r["advice"]), r["advice_more"]
# ---- (e) radio score: kept link not weak, a weak link without other routers still weak
rows = [dict(base, hop_alts=["Plug demo"]), dict(base, name="Bulb demo", hop_alts=[]),
        dict(base, name="Spot demo", hop_alts=None)]
q = types.SimpleNamespace(w=types.SimpleNamespace(table=types.SimpleNamespace(cache={"rows": rows})))
assert quality.Quality._links(q) == (3, 2), quality.Quality._links(q)

print("OK")
