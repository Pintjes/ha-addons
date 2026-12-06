"""2.40.30: a weak first hop kept by Thread (the router hears other routers well).
(a) Each direction of the link is kept apart (nodetable.hop_links): what the router hears, what its hop
    hears of it; the advice says which one is weak, as measured, and says so when it is not given.
(b) The cost through the other routers is said only when it is computed and not lower.
(c) Where to look: at the receiver of the weak direction; never "add a router", never unplugging.
(d) The node panel does not repeat the short text (advice_more).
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
r = advice_of(dict(base))
det = r["advice_detail"]
poor = t("{a} hears {b} poorly ({signal})", a="Hub demo #0001", b="Lamp demo", signal="LQI 1")
well = t("{a} hears {b} well ({signal})", a="Lamp demo", b="Hub demo #0001", signal="LQI 3, -76 dBm")
assert r["advice_level"] == "low" and poor in det and well in det and det.index(poor) < det.index(well), det
assert t("this path costs {d}, the one through {alt} as much: Thread keeps it", d=4, alt="Plug demo") in det, det
assert "Hub demo #0001 (Wi-Fi" not in det and "near Hub demo #0001" in det, "look at the receiver of the weak direction"
for word in ("Add a router", "unplug", "power", "probably"):
    assert word not in det, (word, det)
# (d) the panel: the short text once
assert not r["advice_more"].startswith(r["advice"]) and r["advice_more"].startswith(poor), r["advice_more"]
# a higher cost through the other routers
det = advice_of(dict(base, hop_alt_cost=5))["advice_detail"]
assert t("this path costs {d}, the one through {alt} {c}: Thread keeps the lowest", d=4, c=5, alt="Plug demo") in det
# a lower one (tables read at different times): nothing concluded from the cost
det = advice_of(dict(base, hop_alt_cost=2))["advice_detail"]
assert "costs" not in det and t("Thread keeps this path") in det, det
# not computed: said
det = advice_of(dict(base, hop_alt_cost=None))["advice_detail"]
assert t("Thread keeps this path (the cost through the other routers is not known)") in det
# one direction not given: said, never guessed
det = advice_of(dict(base, best_dirs={"lqi_in": None, "rssi_in": None, "lqi_out": 1, "rssi_out": None}))["advice_detail"]
assert t("what {a} hears from {b} is not given by the nodes", a="Lamp demo", b="Hub demo #0001") in det, det
# none given: one sentence, both ends to look at
det = advice_of(dict(base, best_dirs=None))["advice_detail"]
assert t("which direction is weak is not given by the nodes") in det and "Lamp demo and Hub demo #0001" in det, det

# ---- (c) where to look, from the signal of the weak direction
noisy = dict(dirs, rssi_out=-60)
det = advice_of(dict(base, best_dirs=noisy))["advice_detail"]
assert "strong signal with a low quality" in det and "near Hub demo #0001" in det, det
far = {"lqi_in": 1, "rssi_in": -95, "lqi_out": 3, "rssi_out": None}
det = advice_of(dict(base, best_dirs=far, best_rssi=-95))["advice_detail"]
assert t("low signal: bring {a} and {b} closer or clear the way between them", a="Lamp demo", b="Hub demo #0001") in det
# trouble (outages): high, and the short text says where to look
r = advice_of(dict(base, outages_24h=2))
assert r["advice_level"] == "high" and r["advice"] == t("Weak link with {peer}, kept by Thread: check near {x}",
                                                         peer="Hub demo #0001", x="Hub demo #0001"), r["advice"]
assert "if outages" not in r["advice_detail"]

# ---- (e) radio score: kept link not weak, a weak link without other routers still weak
rows = [dict(base, hop_alts=["Plug demo"]), dict(base, name="Bulb demo", hop_alts=[]),
        dict(base, name="Spot demo", hop_alts=None)]
q = types.SimpleNamespace(w=types.SimpleNamespace(table=types.SimpleNamespace(cache={"rows": rows})))
assert quality.Quality._links(q) == (3, 2), quality.Quality._links(q)

# ---- texts in French, page
src = open(MG + "/i18n.py", encoding="utf-8").read()
for fr in ("gardé par Thread : rien à faire tant qu'il fonctionne", "entend mal {b}", "le sens faible n'est pas donné",
           "celui par {alt} autant : Thread le garde"):
    assert fr in src, fr
page = open(MG + "/web/index.html", encoding="utf-8").read()
assert page.count("thr_lqi:") == 2 and "adviceMore(r)" in page and 'L(low ? "w_info" : "w_warn")' in page
print("OK")
