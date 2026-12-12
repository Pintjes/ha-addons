# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.40.25: names given to the border routers in Home Assistant.
(a) Two devices with the same original name (two speakers named alike in the vendor app) are ambiguous:
    renaming only one of them in Home Assistant must not name both border routers, nor one at random.
(b) The name given in Home Assistant is kept in /data: after a restart the card shows it at once, not the
    vendor name first for the minutes before the device registry is read again.
Methods taken from watcher.py by ast. Made-up values only."""
import ast
import logging
import os
import sys
import threading
import time

MG = sys.argv[1]
sys.path.insert(0, MG)

from i18n import t  # noqa: E402

src = open(os.path.join(MG, "watcher.py"), encoding="utf-8").read()
tree = ast.parse(src)
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Watch")
want = ("refresh_user_names", "br_label", "confirm_label", "br_candidate", "restore_brs", "_saved_contact")
body = [m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name in want]
assert len(body) == len(want), [m.name for m in body]
consts = [n for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
          and n.targets[0].id in ("RENAME_CONFIRM",)]
saves = []
ns = {"LOG": logging.getLogger("x"), "time": time, "t": t}
exec(compile(ast.fix_missing_locations(ast.Module(body=consts + [ast.ClassDef(
    name="W", bases=[], keywords=[], body=body, decorator_list=[])], type_ignores=[])), "watcher_extrait", "exec"), ns)


class W(ns["W"]):
    def __init__(self, names=None):
        self.lock, self.dirty, self.quiet = threading.RLock(), False, True
        self.br, self.br_by_name, self.cast, self.events = {}, {}, {}, []
        self.br_names = names if names is not None else {}

    def _save_br_names(self):
        saves.append({k: dict(v) for k, v in self.br_names.items()})

    def emit(self, kind, text, **data):
        self.events.append(kind)


def speaker(n, ip):
    return {"online": True, "vendor": "Vendor Example", "model": "Speaker Example", "label": "Speaker Alpha",
            "instance": f"Speaker Example #{n}", "addrs": [ip]}


def dev(uid, name_by_user=None, name="Speaker Alpha"):
    return {"id": uid, "name": name, "name_by_user": name_by_user, "identifiers": [["cast", uid]]}


lab = lambda w, k: w.br_label(w.br[k])   # noqa: E731

# (a) two speakers announced with the same name, two devices of that name in Home Assistant
w = W()
w.br = {"k1": speaker("0001", "192.0.2.11"), "k2": speaker("0002", "192.0.2.12")}
w.br_names = {"k1": {"name": "Speaker Alpha", "detached": []}, "k2": {"name": "Speaker Alpha", "detached": []}}
# neither renamed in Home Assistant: the announced name for both
w.refresh_user_names([dev("A"), dev("B")], [])
assert lab(w, "k1") == lab(w, "k2") == "Speaker Alpha"
# only one renamed: which one is unknown, so neither takes it (before: both, or none, by order)
w.refresh_user_names([dev("A", "Garden"), dev("B")], [])
assert lab(w, "k1") == lab(w, "k2") == "Speaker Alpha", (lab(w, "k1"), lab(w, "k2"))
w.refresh_user_names([dev("A"), dev("B", "Garden")], [])
assert lab(w, "k1") == lab(w, "k2") == "Speaker Alpha"
# both renamed differently: still ambiguous
w.refresh_user_names([dev("A", "Garden"), dev("B", "Office")], [])
assert lab(w, "k1") == lab(w, "k2") == "Speaker Alpha"
# both renamed the same way: no doubt about the name
w.refresh_user_names([dev("A", "Upstairs"), dev("B", "Upstairs")], [])
assert lab(w, "k1") == lab(w, "k2") == "Upstairs"
# one device only with that original name: its name is taken, as before
w = W()
w.br = {"k1": speaker("0001", "192.0.2.11")}
w.br_names = {"k1": {"name": "Speaker Alpha", "detached": []}}
assert w.refresh_user_names([dev("A", "Garden"), dev("C", "Other", name="Speaker Beta")], []) and w.dirty
assert lab(w, "k1") == "Garden"

# (b) the name given in Home Assistant is kept in /data, and taken back at once after a restart
assert w.br_names["k1"]["user_name"] == "Garden" and saves[-1]["k1"]["user_name"] == "Garden"
n = len(saves)
w.refresh_user_names([dev("A", "Garden")], [])
assert len(saves) == n   # nothing changed: nothing written
saved = {"k1": dict(w.br_names["k1"], last={"mdns": "Speaker Example #0001", "instance": "Speaker Example #0001",
                                            "addrs": ["192.0.2.11"]})}
w2 = W(saved)   # restart: known border router restored from /data
w2.restore_brs()
assert lab(w2, "k1") == "Garden" and w2.br["k1"]["label"] == "Speaker Alpha"
# a border router announced before being restored: its first announcement takes it back too
w3 = W({"k1": {"name": "Speaker Alpha", "detached": [], "user_name": "Garden"}})
w3.br["k1"] = speaker("0001", "192.0.2.11")
del w3.br["k1"]["label"]
w3.confirm_label("k1", w3.br["k1"])
assert lab(w3, "k1") == "Garden"
# once the registry was read, it decides: a name removed in Home Assistant is removed from /data too
w2.refresh_user_names([dev("A")], [])
assert lab(w2, "k1") == "Speaker Alpha" and "user_name" not in w2.br_names["k1"]
w2.confirm_label("k1", w2.br["k1"])
assert lab(w2, "k1") == "Speaker Alpha"   # not taken back from /data after the registry said no
print("OK")
