# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.40.28: a recovery attempt that finds the node already alive and sends nothing withdraws the action
noted at its start: the return that follows is counted on its own, not "after the recovery attempt".
Another action (a ping from the page, an automatic ping) is not withdrawn. Made-up values only."""
import sys
import threading
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import healer as H  # noqa: E402

NID = "000000000000F001"
h = H.Healer.__new__(H.Healer)
h.lock = threading.Lock()
h.nodes = {NID: {"name": "Plug demo", "action_t": None, "action": None}}

h.note_action("F001", "attempt")
assert h.nodes[NID]["action"] == "attempt" and h.nodes[NID]["action_t"]
h.clear_action("F001", "attempt")
assert h.nodes[NID]["action"] is None and h.nodes[NID]["action_t"] is None
# only the action of the attempt is withdrawn
h.note_action(NID, "manual")
h.clear_action(NID, "attempt")
assert h.nodes[NID]["action"] == "manual"
h.clear_action("FFFF", "attempt")   # unknown node: nothing happens
print("OK")
