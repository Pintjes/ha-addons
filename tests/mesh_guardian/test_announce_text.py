# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.24: the log lines about an announcement made in the place of a node follow the language of the
log, and a node without an area in Home Assistant is named "Name", never "Name (?)". Made-up values only."""
import os
import re
import sys
import types

MG = sys.argv[1]
sys.path.insert(0, MG)
try:
    import websocket  # noqa: F401
except ImportError:
    sys.modules["websocket"] = types.ModuleType("websocket")

import i18n  # noqa: E402
import healer  # noqa: E402

# the name of a node: the area only when Home Assistant gives one
NODE = "00000000000000A1"
for area, want in (("?", "Lamp demo"), ("", "Lamp demo"), (None, "Lamp demo"), ("Hall", "Lamp demo (Hall)")):
    h = types.SimpleNamespace(nodes={NODE: {"name": "Lamp demo", "area": area}})
    assert healer.Healer.label(h, "A1") == want, (area, healer.Healer.label(h, "A1"))
assert healer.Healer.label(types.SimpleNamespace(nodes={}), "A1") is None

# every log line of proxy_announce goes through t(), and each text has its French
src = open(os.path.join(MG, "watcher.py"), encoding="utf-8").read()
body = src[src.index("    def proxy_announce("):src.index("    def proxy_withdraw(")]
lines = [x.strip() for x in body.splitlines() if "LOG." in x]
assert len(lines) == 5 and all(re.match(r'LOG\.(info|warning)\(t\("', x) for x in lines), lines
texts = [re.match(r'LOG\.\w+\(t\("([^"]+)"', x).group(1) for x in lines]
old = i18n._LANG
try:
    i18n._LANG = "fr"
    for text in texts:
        fr = i18n.t(text, node="Lamp demo [0xA1]", ips="fd00:aaaa:bbbb:1::5", err="x")
        assert fr != text and "Lamp demo [0xA1]" in fr and "{" not in fr, (text, fr)
    i18n._LANG = "en"
    assert i18n.t(texts[-1], node="N", ips="I") == "Announced in the place of N on I"
finally:
    i18n._LANG = old
print("OK")
