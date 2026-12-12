# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Merging of the announcements of one border router (methods extracted from watcher.py, which
cannot be imported here: zeroconf and paho are missing). Made-up values only (documentation
address ranges)."""
import ast
import ipaddress
import logging
import sys

src = open(sys.argv[1] + "/watcher.py", encoding="utf-8").read()
tree = ast.parse(src)
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and any(
    isinstance(m, ast.FunctionDef) and m.name == "_br_twin" for m in n.body))
want = ("_br_addrs", "_br_iids", "_br_distinct", "_br_twin", "_br_twin_now", "_br_replaced", "_br_unmerge",
        "_br_merged", "_br_take_over", "_br_fold_stale")
body = [m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name in want]
assert len(body) == len(want), [m.name for m in body]
mod = ast.Module(body=[ast.ClassDef(name="W", bases=[], keywords=[], body=body, decorator_list=[])], type_ignores=[])
quiet_s = next(n.value.value for n in tree.body if isinstance(n, ast.Assign)
               and getattr(n.targets[0], "id", "") == "BR_MERGE_QUIET_S")
ns = {"LOG": logging.getLogger("x"), "ipaddress": ipaddress, "t": lambda text, **kw: text.format(**kw),
      "BR_MERGE_QUIET_S": quiet_s}
exec(compile(ast.fix_missing_locations(mod), "watcher_extract", "exec"), ns)


class W(ns["W"]):
    def __init__(self):
        self.br, self.br_names, self.cleared, self.saves, self.events = {}, {}, [], 0, []

    def emit(self, kind, text, **data):
        self.events.append((kind, text, data))

    def _save_br_names(self):
        self.saves += 1

    def _clear_br_entity(self, key):
        self.cleared.append(key)

    def _drop_br(self, key):
        self.br.pop(key, None)
        self.br_names.pop(key, None)
        self._clear_br_entity(key)

    def br_label(self, b):
        return b.get("label") or "?"


ROUTER_A = {"addrs": ["192.0.2.10", "2001:db8::a", "fe80::1"], "ext_pan": "abcd", "online": True}
ROUTER_B = {"addrs": ["192.0.2.20", "2001:db8::b", "fe80::2"], "ext_pan": "abcd", "online": True}

# new announcement of the same device: it takes over the card, its name and its history
w = W()
w.br = {"old": dict(ROUTER_A, label="Router A"), "b": dict(ROUTER_B, label="Router B")}
w.br_names = {"old": {"name": "Router A", "detached": [1.0]}, "b": {"name": "Router B", "detached": []}}
new = dict(ROUTER_A, addrs=["192.0.2.10", "fe80::1"])
assert w._br_twin("new", new) == "old" and w._br_twin("new", dict(new, ext_pan="other")) is None
assert w._br_twin("new", {"addrs": ["fe80::1"], "ext_pan": "abcd"}) is None      # link-local only: tells nothing
assert w._br_twin("b", ROUTER_B) is None
w._br_take_over("old", "new")
assert set(w.br) == {"new", "b"} and w.br["new"]["label"] == "Router A"
assert w.br_names["new"] == {"name": "Router A", "detached": [1.0], "replaces": ["old"],
                             "unmerge": {"key": "old", "own": {}}} and w.cleared == ["old"]
# the old announcement, still on the network, is ignored while the new one is online
assert w._br_replaced("old") and not w._br_replaced("new") and not w._br_replaced("b")
w.br["new"]["online"] = False
assert not w._br_replaced("old")                                                   # otherwise it can come back
# ... and if it comes back, it takes the card over in turn, without a loop
w._br_take_over("new", "old")
assert set(w.br) == {"old", "b"} and w.br_names["old"]["replaces"] == ["new"]

# duplicate already there (earlier versions): the offline card is folded into the online one
w = W()
w.br = {"old": dict(ROUTER_A, online=False), "new": dict(ROUTER_A), "b": dict(ROUTER_B, online=False)}
w.br_names = {"old": {"name": "Router A", "detached": [1.0, 2.0]}, "new": {"name": None, "detached": [3.0]}}
assert w._br_fold_stale() and set(w.br) == {"new", "b"}                             # B offline without a twin: stays
assert w.br_names["new"] == {"name": "Router A", "detached": [1.0, 2.0, 3.0], "replaces": ["old"]}
assert w.br["new"]["label"] == "Router A" and not w._br_fold_stale()
# two cards online: nothing is guessed
w = W()
w.br = {"a": dict(ROUTER_A), "b2": dict(ROUTER_A)}
assert not w._br_fold_stale() and len(w.br) == 2

# --- three distinct speakers (same network, same vendor and model): an address in common is not enough
# Hardware-based (EUI-64) interface ids tell the network cards apart; the IPv4 address of speaker A
# (192.0.2.30) was given to speaker B later, A keeps it in memory.
def speaker(inst, iid, ipv4, **kw):
    return dict({"instance": inst, "ext_pan": "abcd", "vendor": "Vendor", "model": "Speaker", "online": True,
                 "addrs": [ipv4, f"2001:db8:1::{iid}", "fe80::1"]}, **kw)


A = speaker("Speaker #AAAA", "b623:a2ff:fe2f:4d34", "192.0.2.30", label="Speaker A")
B = speaker("Speaker #BBBB", "b623:a2ff:fe2f:5a64", "192.0.2.30")          # same IPv4 as A, another card
C = speaker("Speaker #CCCC", "b623:a2ff:fe2f:7b10", "192.0.2.31", label="Speaker C")
w = W()
w.br = {"a": dict(A), "c": dict(C)}
w.br_names = {"a": {"name": "Speaker A", "detached": []}, "c": {"name": "Speaker C", "detached": []}}
assert w._br_distinct(A, B) and not w._br_distinct(A, dict(A, instance="Speaker #A2"))
assert w._br_twin("b", B) is None                       # before: "a" (taken for the same device)
assert w._br_twin("b", dict(B, vendor="Other")) is None and w._br_twin("b", dict(B, model="Hub")) is None
# a restart of A under a new key (same card, same IPv4, other instance name): still the same device
assert w._br_twin("a2", dict(A, instance="Speaker #A2")) == "a"
w._br_take_over("a", "a2", dict(A, instance="Speaker #A2"))
kind, text, data = w.events[-1]
assert kind == "br_merged" and "Speaker #AAAA" in text and "Speaker #A2" in text and "192.0.2.30" in text
assert data["shared"] == ["192.0.2.30", "2001:db8:1::b623:a2ff:fe2f:4d34"]

# keys merged by mistake by an earlier version: B is listed in "replaces" of the entry of A and was
# ignored; its announcement shows it is not A, so it is a border router of its own again, said once
w = W()
w.br = {"a": dict(A, online=True), "c": dict(C)}
w.br_names = {"a": {"name": "Speaker A", "detached": [], "replaces": ["b", "old"]}, "c": {"name": "Speaker C", "detached": []}}
assert not w._br_replaced("b", B) and w.br_names["a"]["replaces"] == ["old"]
assert w.events[-1][0] == "br_split" and "Speaker #BBBB" in w.events[-1][1] and w.saves == 1
assert w._br_twin("b", B) is None                       # so it is added as a new entry, not taken over again
# the old announcement of A itself, still replaced: ignored
assert w._br_replaced("old", dict(A, instance="Speaker #OLD"))
# without the announcement (no way to tell): as before
assert w._br_replaced("old") and not w._br_replaced("zzz", B)

# an IPv4 address alone, taken over by another device (random interface ids, no hardware-based one): not the same
E1 = {"instance": "E1", "ext_pan": "abcd", "online": True, "addrs": ["192.0.2.50", "2001:db8:1::1:2:3:4"]}
E2 = {"instance": "E2", "ext_pan": "abcd", "addrs": ["192.0.2.50", "2001:db8:1::5:6:7:8"]}
w = W()
w.br = {"e1": dict(E1)}
assert w._br_distinct(E1, E2) and w._br_twin("e2", E2) is None
# the same card on another prefix (hardware-based id in common) is the same device; so is a shared IPv6 address
assert not w._br_distinct(dict(A, addrs=["192.0.2.60", "2001:db8:9::b623:a2ff:fe2f:4d34"]), A)
assert not w._br_distinct(E1, dict(E2, addrs=["192.0.2.61", "2001:db8:1::1:2:3:4"]))
# an announcement with the IPv4 address only (nothing to contradict it) is still taken for the same device
assert w._br_twin("e3", {"instance": "E3", "ext_pan": "abcd", "addrs": ["192.0.2.50"]}) == "e1"

# an address shared by several entries online tells nothing (IPv4 only here)
D1 = {"instance": "D1", "ext_pan": "abcd", "online": True, "addrs": ["192.0.2.40"]}
D2 = {"instance": "D2", "ext_pan": "abcd", "online": True, "addrs": ["192.0.2.40"]}
new = {"instance": "D3", "ext_pan": "abcd", "addrs": ["192.0.2.40"]}
w = W()
w.br = {"d1": dict(D1), "d2": dict(D2)}
assert w._br_twin("d3", new) is None
w.br["d2"]["online"] = False                            # only one online: that one
assert w._br_twin("d3", new) == "d1"
w.br["d1"]["online"] = False                            # two offline ones sharing it: nothing is guessed
assert w._br_twin("d3", new) is None

# an offline entry is not folded into an online one that is another device; a real duplicate is, and it is said
w = W()
w.br = {"a": dict(A, online=False), "b": dict(B)}
w.br_names = {"a": {"name": "Speaker A", "detached": []}}
assert not w._br_fold_stale() and set(w.br) == {"a", "b"} and not w.events
w.br = {"a": dict(A, online=False), "a2": dict(A, instance="Speaker #A2")}
assert w._br_fold_stale() and set(w.br) == {"a2"} and w.events[-1][0] == "br_merged"

# --- 2.40.28: a false merge. Two speakers on one network share an IPv4 address for a while (nothing
# else to tell them apart): the new announcement of one is not merged with the other while that one
# was announced in the last BR_MERGE_QUIET_S (it is alive on its own)
assert quiet_s == 120
NOW = 10_000.0
P = {"instance": "Speaker #PPPP", "ext_pan": "abcd", "online": True, "addrs": ["192.0.2.70"], "label": "Speaker P"}
Q = {"instance": "Speaker #QQQQ", "ext_pan": "abcd", "addrs": ["192.0.2.70"]}
w = W()
w.br = {"p": dict(P, mdns_seen=NOW - 30)}
assert w._br_twin("q", Q) == "p"                                   # an address in common, nothing against it
assert w._br_twin_now("q", Q, NOW) is None                         # but P was announced 30 s ago: not merged
assert w._br_twin_now("q", Q, NOW + 200) == "p"                    # silent for longer: as before
w.br["p"].pop("mdns_seen")
assert w._br_twin_now("q", Q, NOW) == "p"                          # never seen in mDNS (restored): as before

# a merge that happened anyway is undone with the name and the history given back
w = W()
w.br = {"p": dict(P, user_name="Kitchen speaker")}
w.br_names = {"p": {"name": "Speaker P", "detached": [5.0], "replaces": ["p0"]},
              "q": {"name": "Speaker Q", "detached": [7.0]}}
w._br_take_over("p", "q", Q)                                       # Q took the entry of P (false merge)
assert set(w.br) == {"q"} and w.br["q"]["label"] == "Speaker P" and w.br_names["q"]["name"] == "Speaker P"
# P announces itself again with an address that shows it is another device: split, and given back
P2 = dict(P, addrs=["192.0.2.70", "2001:db8:2::b623:a2ff:fe2f:1111"])
w.br["q"]["addrs"] = ["192.0.2.70", "2001:db8:2::b623:a2ff:fe2f:2222"]
assert not w._br_replaced("p", P2)
assert w.br_names["p"] == {"name": "Speaker P", "detached": [5.0], "replaces": ["p0"]}, w.br_names["p"]
assert w.br_names["q"] == {"name": "Speaker Q", "detached": [7.0]}, w.br_names["q"]
assert w.br["q"]["label"] == "Speaker Q" and "user_name" not in w.br["q"]
assert w._br_unmerged == {"p"}                                     # its entry comes back without "appeared"
kind, text, _ = w.events[-1]
assert kind == "br_split" and text.startswith("Border router Speaker Q:"), text
assert w._br_twin("p", P2) is None                                 # and it is not taken over again
# a split of a key merged by an earlier version (no record of the merge): nothing to give back
w = W()
w.br = {"a": dict(A, online=True)}
w.br_names = {"a": {"name": "Speaker A", "detached": [], "replaces": ["b"]}}
assert not w._br_replaced("b", B) and w.br_names == {"a": {"name": "Speaker A", "detached": [], "replaces": []}}
assert not hasattr(w, "_br_unmerged")
print("OK")
