# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.18: Thread Anchor is recommended in the notes of the page only when the border router of Home
Assistant is online among other border routers and Thread Anchor is not installed. Made-up values only."""
import sys

MG = sys.argv[1]
sys.path.insert(0, MG)

import advice  # noqa: E402
import i18n  # noqa: E402

i18n.set_language("en")
HINT = "Thread Anchor recommended: several border routers on this network"


def notes(brs, anchor):
    ctx = {"now": 1000.0, "tried": {}, "forced": {}, "weak_since": {}, "unstable": {}, "history": lambda rid: [],
           "gave_up": set(), "ghosts": [], "omr_changes": 0, "usb_links": None, "omr_fixed_off": None,
           "anchor": anchor, "omr_fixed": None}
    return [text for _, text in advice.advise([], brs, ctx)]


def br(name, ha=False, online=True):
    return {"id": name, "name": name, "ha": ha, "online": online, "detached_24h": 0, "role": "router"}


absent = {"installed": False, "available": None}
assert HINT in notes([br("Home Assistant", ha=True), br("Speaker")], absent)
assert ("info", HINT) in advice.advise([], [br("Home Assistant", ha=True), br("Speaker")], {
    "now": 1000.0, "tried": {}, "forced": {}, "weak_since": {}, "unstable": {}, "history": lambda rid: [], "gave_up": set(),
    "ghosts": [], "omr_changes": 0, "usb_links": None, "omr_fixed_off": None, "anchor": absent, "omr_fixed": None})
# not when Thread Anchor is installed, nor without the border router of Home Assistant, nor when it is alone
assert HINT not in notes([br("Home Assistant", ha=True), br("Speaker")], {"installed": True})
assert HINT not in notes([br("Speaker"), br("Hub")], absent)
assert HINT not in notes([br("Home Assistant", ha=True)], absent)
assert HINT not in notes([br("Home Assistant", ha=True), br("Speaker", online=False)], absent)
assert HINT not in notes([br("Home Assistant", ha=True), br("Speaker")], None)          # state of Thread Anchor not known
assert "'Thread Anchor recommandée : plusieurs border routers sur ce réseau'" in open(MG + "/i18n.py", encoding="utf-8").read()
print("OK")
