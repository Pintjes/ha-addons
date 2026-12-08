"""2.40.27, simplified in 2.41.0: advice for a router whose first hop to the border router is weak.
(a) It hears other routers well, each with a route to a border router: no "Add a router"; while the
    node works, no advice at all (an observation alone is not shown).
(b) With trouble (outage, no ping answer): a short advice saying where to look.
(c) "Add a router" only when it hears no other router well, or gives no neighbor table (as before:
    a real case of a missing router is never hidden): low while the node works, high with trouble.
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
from i18n import t  # noqa: E402

LAMP, PLUG, BULB, HUB = 0xA1, 0xA2, 0xA3, 0xB1      # made-up extended addresses
labels = {LAMP: "Lamp demo", PLUG: "Plug demo", BULB: "Bulb demo", HUB: "Hub demo #0001"}
br_names = {"Hub demo #0001"}
by_name = {"Plug demo": "P", "Bulb demo": "B", "Lamp demo": "L"}
routes = {"P": {"br": "Hub demo #0001"}, "L": {"br": "Hub demo #0001"}}   # the bulb: no route known


def nb(ext, rid, lqi, rssi=-60, child=False):
    return {"0": ext, "2": rid << 10, "5": lqi, "6": rssi, "13": child}


# ---- which routers count as heard well (nodetable.alt_routers)
alt = nodetable.alt_routers
attrs = {"0/53/7": [nb(HUB, 1, 1, -77), nb(PLUG, 2, 3), nb(BULB, 3, 3)]}
assert alt(attrs, "Hub demo #0001", "Lamp demo", labels, br_names, by_name, routes) == ["Plug demo"]   # bulb: no route
assert alt({"0/53/7": [nb(HUB, 1, 1), nb(PLUG, 2, 1)]}, "Hub demo #0001", "Lamp demo", labels, br_names, by_name, routes) == []
assert alt({"0/53/7": [nb(HUB, 1, 1), nb(PLUG, 2, 3, rssi=-95)]}, "Hub demo #0001", "Lamp demo", labels, br_names,
           by_name, routes) == ["Plug demo"], "the link quality decides, as everywhere (advice.weak_link)"
assert alt({"0/53/7": [nb(HUB, 1, 1), dict(nb(PLUG, 2, 3), **{"2": (2 << 10) | 5})]}, "Hub demo #0001", "Lamp demo",
           labels, br_names, by_name, routes) == [], "a child RLOC16 is not a router"
assert alt({"0/53/7": [nb(HUB, 1, 1), nb(PLUG, 2, 3, child=True)]}, "Hub demo #0001", "Lamp demo", labels, br_names,
           by_name, routes) == [], "its child"
assert alt({"0/53/7": [nb(HUB, 1, 1), nb(0xC9, 4, 3)]}, "Hub demo #0001", "Lamp demo", labels, br_names, by_name,
           routes) == [], "unknown router: not counted"
assert alt({}, "Hub demo #0001", "Lamp demo", labels, br_names, by_name, routes) is None
assert alt({"0/53/7": []}, "Hub demo #0001", "Lamp demo", labels, br_names, by_name, routes) is None


# ---- the advice
def advice_of(row):
    ctx = {"now": 5000.0, "tried": {}, "forced": {}, "weak_since": {}, "unstable": {}, "history": lambda rid: [],
           "gave_up": set(), "ghosts": [], "omr_changes": 0}
    advice.advise([row], [{"name": "Hub demo #0001", "online": True}], ctx)
    return row["advice"], row["advice_level"], row["advice_detail"]


base = {"id": "0xF004", "name": "Lamp demo", "area": "Hall", "network": "thread", "available": True, "battery": False,
        "role": "router", "parent": None, "best_link": "Hub demo #0001", "best_rssi": -77, "best_lqi": 1,
        "outages_24h": 0, "ping_ok": True}
add = t("Add a router between {a} and {b}", a="Lamp demo", b="Hub demo #0001")
# (a) other routers heard well, the node works: nothing to say
assert advice_of(dict(base, _alt=["Plug demo"])) == (None, None, None)
# (b) the same with outages: high, where to look (the sentence is in the detail)
adv, lvl, det = advice_of(dict(base, _alt=["Plug demo"], outages_24h=2))
assert adv == t("Weak signal with {peer}", peer="Hub demo #0001") and lvl == "high", (adv, lvl)
assert t("It dropped {n}× in 24 h.", n=2) in det and t("Look for Wi-Fi devices or obstacles near it or near {peer}.",
                                                       peer="Hub demo #0001") in det, det
for word in ("Add a router", "unplug", "LQI", "dBm", "probably"):
    assert word not in det, (word, det)
# no answer to the ping counts as trouble too
assert advice_of(dict(base, _alt=["Plug demo"], ping_ok=False))[:2] == (t("Weak signal with {peer}", peer="Hub demo #0001"), "high")
# (c) no other router heard well: add a router, low while fine, high with trouble
assert advice_of(dict(base, _alt=[]))[:2] == (add, "low")
assert advice_of(dict(base, _alt=[], ping_ok=False))[:2] == (add, "high")
# no neighbor table: as before (add a router)
assert advice_of(dict(base, _alt=None))[0] == add
assert advice_of(dict(base))[0] == add
# a link that is not weak: no advice at all
assert advice_of(dict(base, best_lqi=3, best_rssi=-60, _alt=[]))[0] is None
# the weak hop kept by Thread never hides another advice (restarts)
row = dict(base, _alt=["Plug demo"], reboots_24h=5, boot_reason="Software watchdog reset", uptime_s=600)
adv, lvl, det = advice_of(row)
assert adv == t("Restarts often") and lvl == "high" and "Weak signal" not in det, (adv, lvl, det)
print("OK")
