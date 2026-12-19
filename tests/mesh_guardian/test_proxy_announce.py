# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.6: an announcement made in a node's place can always be withdrawn. A second announcement of a
node already announced (kept by proxy_hold, then a recovery attempt) used to fail and drop the record
of the one still published: it stayed announced until the app restarted. Methods taken from
watcher.py by ast, zeroconf replaced by a fake that behaves like 0.154.0 (one registration per name;
ServiceInfo.addresses gives IPv4 only). Fictitious values only."""
import ast
import logging
import os
import socket
import sys
import threading
import types

MG = sys.argv[1]
sys.path.insert(0, MG)


class NonUniqueNameException(Exception):
    pass


class IPVersion:
    All, V4Only, V6Only = 1, 2, 3


class ServiceInfo:
    def __init__(self, type_, name, port=None, addresses=None, server=None, properties=None, host_ttl=None, other_ttl=None):
        self.name, self._raw = name, list(addresses or [])

    @property
    def addresses(self):   # like zeroconf: IPv4 only
        return [a for a in self._raw if len(a) == 4]

    def addresses_by_version(self, version):
        return list(self._raw)


class Zeroconf:
    def __init__(self):
        self.published = {}   # name -> addresses

    def register_service(self, info, allow_name_change=False):
        if info.name in self.published:
            raise NonUniqueNameException(info.name)
        self.published[info.name] = info.addresses_by_version(IPVersion.All)

    def update_service(self, info):
        assert info.name in self.published
        self.published[info.name] = info.addresses_by_version(IPVersion.All)

    def unregister_service(self, info):
        self.published.pop(info.name, None)


sys.modules["zeroconf"] = types.SimpleNamespace(NonUniqueNameException=NonUniqueNameException,
                                                ServiceInfo=ServiceInfo, IPVersion=IPVersion)

src = open(os.path.join(MG, "watcher.py"), encoding="utf-8").read()
tree = ast.parse(src)
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Watch")
want = ("proxy_announce", "proxy_withdraw", "proxy_hold", "_save_holds")
body = [m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name in want]
assert len(body) == len(want), [m.name for m in body]
ns = {"LOG": logging.getLogger("x"), "t": lambda s, **k: s.format(**k) if k else s, "socket": socket, "time": __import__("time"), "FABRIC": "ABCDEF0123456789",
      "T_MATTER": "_matter._tcp.local.", "PROXY_HOST": "mg-", "HOLDS_FILE": "holds", "save_json": lambda *a, **k: None}
exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ClassDef(
    name="W", bases=[], keywords=[], body=body, decorator_list=[])], type_ignores=[])), "watcher_extract", "exec"), ns)


class W(ns["W"]):
    def __init__(self):
        self.lock, self.proxies, self.proxy_holds, self.zc = threading.RLock(), {}, {}, Zeroconf()

    def node_disp(self, node):
        return node


NODE = "000000000000F001"
NAME = f"ABCDEF0123456789-{NODE}._matter._tcp.local."
A1, A2 = "fd00:1:2:3::a", "fd00:1:2:3::b"
raw = lambda ip: socket.inet_pton(socket.AF_INET6, ip)  # noqa: E731

# a first announcement, kept until the node announces itself
w = W()
assert w.proxy_announce("F001", [A1]) is True and w.zc.published == {NAME: [raw(A1)]}
w.proxy_hold("F001", [A1], "Lamp")
# a recovery attempt announces it again: no second registration, the record is kept
assert w.proxy_announce("F001", [A1]) is True
assert NODE in w.proxies and w.zc.published == {NAME: [raw(A1)]}
# the attempt withdraws its announcement at the end: the hold keeps it
w.proxy_withdraw("F001")
assert NODE in w.proxies and NAME in w.zc.published
# the hold ends (check_proxy_holds drops the hold, then withdraws): the announcement goes away
w.proxy_holds.pop(NODE)
w.proxy_withdraw("F001")
assert NODE not in w.proxies and w.zc.published == {}

# new addresses for a node already announced: the same record moves, it is not registered twice
w = W()
assert w.proxy_announce("F001", [A1]) is True
assert w.proxy_announce("F001", [A2]) is True and w.zc.published == {NAME: [raw(A2)]}
w.proxy_withdraw("F001")
assert w.zc.published == {} and w.proxies == {}

# the node announces itself already (name taken by someone else): nothing kept, nothing to withdraw
w = W()
w.zc.published[NAME] = [raw(A1)]
assert w.proxy_announce("F001", [A2]) is False and w.proxies == {}
w.proxy_withdraw("F001")
assert w.zc.published == {NAME: [raw(A1)]}   # the node's own record is not touched

# no usable address: nothing announced
w = W()
assert w.proxy_announce("F001", ["not-an-address"]) is False and w.proxies == {} and w.zc.published == {}
print("OK")
