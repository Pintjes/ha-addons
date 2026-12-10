# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.6: an old value whose time is not given is shown as a cached value, in facts; no text of the
page says that nobody knows when (EN and FR)."""
import re
import sys

MG = sys.argv[1]
page = open(MG + "/web/index.html", encoding="utf-8").read()

for key, en, fr in (("old_unknown", "Old value (Matter Server cache)", "Valeur ancienne (cache du Matter Server)"),
                    ("old_short_unknown", "cached", "en cache")):
    vals = re.findall(key + r':"([^"]*)"', page)
    assert vals == [en, fr], (key, vals)
texts = " ".join(re.findall(r'\b\w+:"([^"]*)"', page)).lower()   # the texts shown (EN and FR), not the comments
for bad in ("nobody knows", "on ne sait pas", "age unknown", "âge inconnu"):
    assert bad not in texts, bad
print("OK")
