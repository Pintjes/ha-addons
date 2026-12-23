# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.27: the role read from the state bitmap a border router announces. Thread interface active with the
role bits at zero: an older Thread stack that does not announce its role, never "detached" (the interface is
active only while attached). Its partition counts and its page shows no warning. Made-up values only."""
import os
import sys
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
for name in ("websocket", "zeroconf", "paho", "paho.mqtt", "paho.mqtt.client"):
    try:
        __import__(name)
    except ImportError:
        sys.modules[name] = types.ModuleType(name)
        for attr in ("IPVersion", "ServiceBrowser", "ServiceInfo", "Zeroconf", "DNSIncoming", "RecordUpdateListener"):
            setattr(sys.modules[name], attr, type(attr, (), {"All": None}))
if not hasattr(sys.modules["paho"], "mqtt"):
    sys.modules["paho"].mqtt = sys.modules["paho.mqtt"]
    sys.modules["paho.mqtt"].client = sys.modules["paho.mqtt.client"]

import i18n  # noqa: E402
import watcher  # noqa: E402


def bitmap(role, interface):
    return role << 9 | interface << 3 | 0b001


for role, interface, expected in (
        (0, 0, ("detached", "not_initialized")),    # Thread off
        (0, 1, ("detached", "inactive")),           # Thread on, attached to nothing
        (0, 2, ("not_announced", "active")),        # attached, role not said
        (1, 2, ("child", "active")), (2, 2, ("router", "active")), (3, 2, ("leader", "active"))):
    assert watcher.thread_state(bitmap(role, interface)) == expected, (role, interface)

# removed by the user before 2.41.27, announced as it was then: still ignored
w = types.SimpleNamespace(br_forgotten={"k": {"role": "detached", "seen": 1000.0, "ignore": True}},
                          _br_unforget=lambda key: w.br_forgotten.pop(key))
assert watcher.Watch._br_still_forgotten(w, "k", "not_announced", 1010.0) is True
assert watcher.Watch._br_still_forgotten(w, "k", "router", 1020.0) is False     # its Thread turned on again

assert i18n.CODES_EN["not_announced"] and i18n.FR["not_announced"]
page = open(os.path.join(MG, "web", "index.html"), encoding="utf-8").read()
assert page.count("not_announced:") == 2                                        # both languages of the page

print("OK")
