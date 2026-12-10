# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.7: the texts shown (page dictionary, i18n.py, in English and French) state facts only.

No admission of ignorance ("not known", "inconnu", "nobody knows"…), no guess in brackets
("(asleep?)"). Kept: a fact about another component ("unknown to the Matter Server",
"inconnue de Home Assistant"). The dead translations that advised unplugging are gone.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MG = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "..", "mesh_guardian")
sys.path.insert(0, MG)
import i18n  # noqa: E402

with open(os.path.join(MG, "web", "index.html"), encoding="utf-8") as f:
    page = [m.group(1) for m in re.finditer(r'\b\w+:"((?:[^"\\]|\\.)*)"', f.read())]
# English source sentences (a key without a space is a code, e.g. "unknown", never shown as is)
server = [k for k in i18n.FR if " " in k] + list(i18n.FR.values()) + list(i18n.CODES_EN.values())

BAD = re.compile(r"not known|nobody knows|unknown|on ne sait pas|n'est pas connu|pas encore connu|inconnu"
                 r"|\(\w[\w' -]* \?\)|\(\w[\w' -]*\?\)", re.I)
# facts about another component, not an admission of the app
KEPT = re.compile(r"unknown to (the Matter Server|Home Assistant)|inconnues? (du Matter Server|de Home Assistant)", re.I)

bad = []
for text in page + server:
    rest = KEPT.sub("", text)
    if BAD.search(rest):
        bad.append(text)
assert not bad, "admission or guess in a text shown:\n" + "\n".join(bad)

for dead in ("Remove the battery for 10s", "Unplug it for 10s", "Answers now and then: unplug it for 10s",
             "Answers now and then: remove the battery for 10s", "Answers now and then: try the recovery attempt",
             "Network stack stuck: last resort, cut its power for 10s (your call)"):
    assert dead not in i18n.FR, dead

# the confirmations of the page are one short line
for key in ("a_parent_confirm_router", "a_parent_confirm_leader", "a_remove_confirm", "rs_text"):
    with open(os.path.join(MG, "web", "index.html"), encoding="utf-8") as f:
        texts = re.findall(r'(?<![\w$.])' + key + r':"((?:[^"\\]|\\.)*)"', f.read())
    assert len(texts) == 2 and all(len(x) <= 90 for x in texts), (key, texts)
print("OK")
