"""2.40.20: the speaker_offline event is really sent. cast_gone gave emit() a second "kind" argument, so it
raised: the event was lost and the rest of the active probe pass was skipped. Watch.emit and Watch.cast_gone are
taken from watcher.py by ast, so the real signature of emit is the one under test."""
import ast
import json
import logging
import os
import sys
import threading
import time
import types

MG = sys.argv[1]
sys.path.insert(0, MG)

from i18n import t  # noqa: E402

src = open(os.path.join(MG, "watcher.py"), encoding="utf-8").read()
cls = next(n for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and n.name == "Watch")
body = [m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name in ("emit", "cast_gone")]
assert len(body) == 2, [m.name for m in body]
ns = {"LOG": logging.getLogger("x"), "time": time, "json": json, "os": os, "t": t, "BASE": "mesh_guardian",
      "LOG_TO_FILE": False, "COLORS": {"green": ""}, "RESET": "", "now_iso": lambda: "now",
      "style_for": lambda kind: ("", "green"), "datetime": __import__("datetime").datetime}
exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ClassDef(
    name="W", bases=[], keywords=[], body=body, decorator_list=[])], type_ignores=[])), "watcher_extract", "exec"), ns)

published = []
w = ns["W"]()
w.lock, w.dirty, w.storm, w.last_event, w.events_count = threading.RLock(), False, None, "", 0
w.mqtt = types.SimpleNamespace(publish=lambda topic, payload: published.append((topic, json.loads(payload))))
w.cast = {"a": {"fn": "Speaker A", "kind": "cast", "online": True, "since": 1.0},
          "b": {"fn": "Speaker B", "kind": "airplay", "online": True, "since": 1.0}}
for name, kind in (("a", "cast"), ("b", "airplay")):
    published.clear()
    w.cast_gone(name, "no answer")
    assert len(published) == 1, published
    evt = published[0][1]
    assert evt["type"] == "speaker_offline" and evt["cast_kind"] == kind and evt["reason"] == "no answer", evt
    assert evt["cast"] == w.cast[name]["fn"] and w.cast[name]["online"] is False and w.dirty
    w.cast_gone(name, "again")                    # already offline: said once
    assert len(published) == 1

# no call of emit() in the app passes one of its own arguments again as event data
for f in sorted(os.listdir(MG)):
    if not f.endswith(".py"):
        continue
    for node in ast.walk(ast.parse(open(os.path.join(MG, f), encoding="utf-8").read())):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "emit" \
                and len(node.args) >= 2:
            bad = [k.arg for k in node.keywords if k.arg in ("kind", "text")]
            assert not bad, (f, node.lineno, bad)
print("OK")
