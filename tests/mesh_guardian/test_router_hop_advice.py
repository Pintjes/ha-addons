"""2.40.27: advice for a router whose first hop to the border router is weak.
(a) It hears other routers well, each with a route to a border router: no "Add a router", a note that
    Thread keeps the path of lowest cost it has.
(b) Level "low" while the node has no trouble (no outage, answers the ping), "high" otherwise; a low
    advice never hides a high one in the short text.
(c) "Add a router" only when it hears no other router well, or gives no neighbor table (as before:
    a real case of a missing router is never hidden).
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
keep = t("Weak link with {peer}, kept by Thread: nothing to do while it works", peer="Hub demo #0001")
# (a) other routers heard well: no router is missing, low while the node is fine
adv, lvl, det = advice_of(dict(base, _alt=["Plug demo"]))
assert adv == keep and lvl == "low" and "Plug demo" in det, (adv, lvl, det)
# (b) the same with outages: high, and where to look (2.40.30; directions not given: both ends)
adv, lvl, _ = advice_of(dict(base, _alt=["Plug demo"], outages_24h=2))
assert adv == t("Weak link with {peer}, kept by Thread: check near {x}", peer="Hub demo #0001",
                x=t("{a} and {b}", a="Lamp demo", b="Hub demo #0001")) and lvl == "high", (adv, lvl)
# (c) no other router heard well: add a router, low while fine, high with trouble
assert advice_of(dict(base, _alt=[]))[:2] == (add, "low")
assert advice_of(dict(base, _alt=[], ping_ok=False))[:2] == (add, "high")
# no neighbor table: as before (add a router)
assert advice_of(dict(base, _alt=None))[0] == add
assert advice_of(dict(base))[0] == add
# a link that is not weak: no advice at all
assert advice_of(dict(base, best_lqi=3, best_rssi=-60, _alt=[]))[0] is None
# a low advice does not hide a high one (restarts) in the short text
row = dict(base, _alt=["Plug demo"], reboots_24h=5, boot_reason="Software watchdog reset", uptime_s=600)
adv, lvl, det = advice_of(row)
assert lvl == "high" and not adv.startswith(keep) and keep in det, (adv, lvl, det)
print("OK")
