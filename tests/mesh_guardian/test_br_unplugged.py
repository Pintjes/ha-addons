# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.22: a border router unplugged (no goodbye) is reported offline after BR_SILENT_S, although its
announcement stays in the memory of zeroconf for 75 minutes.

Real mDNS on the loopback interface: another process announces a made-up border router with the TTL of
real ones (4500 s), then it is killed. The probe loop of watcher.py runs as it is, with short delays.
Needs zeroconf (installed by the CI, same version as the add-on). Made-up values only."""
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import types

MG = sys.argv[1]
TYPE = "_meshcop._udp.local."
NAME = f"Demo Hub {os.getpid()}.{TYPE}"

ANNOUNCE = """
import sys, time
from zeroconf import ServiceInfo, Zeroconf
z = Zeroconf(interfaces=["127.0.0.1"])
sb = ((2 << 9) | (2 << 3)).to_bytes(4, "big")        # router, Thread interface active
z.register_service(ServiceInfo(sys.argv[1], sys.argv[2], port=49152, addresses=[bytes([192, 0, 2, 7])],
    properties={"id": bytes(range(16)), "nn": "Demo net", "xp": bytes(range(8)), "sb": sb, "pt": b"\\1\\2\\3\\4",
                "vn": "Demo", "mn": "Hub"}, server="demo-hub.local.", host_ttl=4500, other_ttl=4500))
print("announced", flush=True)
time.sleep(600)
"""

try:
    import zeroconf
except ImportError:
    if os.environ.get("CI"):
        raise
    print("skipped: zeroconf is not installed")
    print("OK")
    sys.exit(0)

paho = {n: types.ModuleType(n) for n in ("paho", "paho.mqtt", "paho.mqtt.client")}
paho["paho"].mqtt, paho["paho.mqtt"].client = paho["paho.mqtt"], paho["paho.mqtt.client"]
sys.modules.update(paho)
sys.modules.setdefault("websocket", types.ModuleType("websocket"))
sys.path.insert(0, MG)
import watcher  # noqa: E402

tmp = tempfile.mkdtemp()
for const in ("KNOWN_FILE", "BR_NAMES_FILE", "BR_FORGOTTEN_FILE", "LEADER_FILE", "PREFIXES_FILE", "NETWORKS_FILE"):
    setattr(watcher, const, os.path.join(tmp, const + ".json"))
watcher.LOG_TO_FILE = False
watcher.LOG.setLevel(logging.ERROR)
watcher.BR_SILENT_S = 8
watcher.STARTUP_QUIET = 0


class Stop(threading.Event):
    """The long waits of the probe loop last 1 s here."""
    def wait(self, timeout=None):
        return super().wait(1 if timeout and timeout >= 10 else timeout)


def announce():
    p = subprocess.Popen([sys.executable, "-c", ANNOUNCE, TYPE, NAME], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "announced"
    return p


def until(test, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.1)
    return False


w = watcher.Watch()
w.start = time.time() - 3600
w.stop = Stop()
events = []
w.emit = lambda kind, text, **k: events.append(kind)
w.zc = zeroconf.Zeroconf(interfaces=["127.0.0.1"])
if hasattr(watcher, "Answers"):
    w.answers = watcher.Answers(w.zc, TYPE)
w.browsers = {TYPE: zeroconf.ServiceBrowser(w.zc, TYPE, handlers=[w.on_change])}
br = lambda: next((b for b in w.br.values() if b["instance"] == NAME[:-len(TYPE) - 1]), None)  # noqa: E731

proc = announce()
try:
    for f in (w.worker, w.prober):
        threading.Thread(target=f, daemon=True).start()
    assert until(br, 10), "never seen"

    # there: stays online for longer than BR_SILENT_S, and its last contact follows its answers
    time.sleep(watcher.BR_SILENT_S + 4)
    assert br()["online"] and "br_offline" not in events, events
    assert time.time() - br()["mdns_seen"] < 5

    # unplugged: no goodbye, its announcement still in memory
    proc.kill()
    proc.wait()
    cut = time.time()
    assert until(lambda: not br()["online"], watcher.BR_SILENT_S + 15), "still online: answered from the memory of zeroconf"
    assert time.time() - cut > watcher.BR_SILENT_S - 4, "offline too soon"
    assert w.zc.get_service_info(TYPE, NAME, timeout=100), "its announcement should still be in memory"
    assert events.count("br_offline") == 1, events

    # its announcement given again from memory (a new browser does it every 5 min): still offline
    again = zeroconf.ServiceBrowser(w.zc, TYPE, handlers=[w.on_change])
    time.sleep(5)
    again.cancel()
    assert not br()["online"] and "br_back" not in events, events

    # plugged in again: back at its first packet
    proc = announce()
    assert until(lambda: br()["online"], 15), "not back"
    assert events.count("br_back") == 1 and events.count("br_offline") == 1, events
finally:
    proc.kill()
    w.stop.set()
    w.zc.close()
print("OK")
