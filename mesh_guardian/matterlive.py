# Mesh Guardian — Home Assistant add-on
# Author: Pintjes — https://github.com/Pintjes/ha-addons
# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Live copy of the Matter Server node cache.

One WebSocket connection with "start_listening": the Matter Server sends the
full list of nodes once, then every attribute report of every node
(attribute_updated) as it arrives. Nothing is sent to the nodes: these are the
reports the Matter Server receives anyway through its own subscriptions.

This keeps current values (neighbor tables, counters, roles) without polling,
and gives the time of the last report of every node.
"""

import base64
import json
import logging
import threading
import time
import uuid

import websocket  # websocket-client

from i18n import t
from nodetable import ext_of
from store import gone_keys, load_json, save_json

LOG = logging.getLogger("mg.live")
CONTACTS_FILE = "/data/last_contact.json"
SOURCES_FILE = "/data/contact_sources.json"
FRESH_FILE = "/data/fresh_values.json"
FRESH_PATHS = ("0/53/1", "0/53/7", "0/53/8", "0/51/0")   # role, tables, addresses: kept across a restart


def node_hex(node_id):
    return f"{int(node_id):016X}"


FRESH_KEEP_S = 2 * 3600   # a value read from a node wins over the Matter Server cache this long
FRESH_SAVE_S = 900        # the values read are written to the disk at most this often (and when the add-on stops)
LEADER_FRESH_S = 2 * 3600  # a leader role read by this add-on counts this long (roles are read hourly)
STAMPS_FILE = "/data/value_times.json"
STAMP_KEEP_S = 7 * 86400  # times kept across a restart
# values whose age is shown: role, tables, addresses, uptime, counters, Wi-Fi signal
STAMP_PATHS = FRESH_PATHS + ("0/51/2", "0/53/14", "0/53/19", "0/53/21", "0/54/4")
FIRST = "#first"          # suffix: first time the node gave that value (never forgotten)
RHYTHM_MIN_GAP_S = 30     # shorter silences are bursts of traffic, not the rhythm of the node
RHYTHM_KEEP = 40          # silences kept per node
RHYTHM_MIN_SAMPLES = 8    # silences needed before the rhythm is trusted
HEARD_BY_S = 900          # heard_by: an older hearing says nothing of the node now


class MatterLive:
    def __init__(self, watch, healer):
        self.w = watch
        self.h = healer
        self.lock = threading.RLock()
        self.nodes = {}       # node hex -> {"available", "attributes", "last": ts, "radio": ts, "table": ts of 0/53/7}
        self.connected = False
        self.since = None     # time of the current connection
        self.lost_t = None    # last time an open link to the Matter Server dropped (restart of the server)
        self._up_before = set()   # nodes available when the link dropped
        self.restart = None   # last restart of the Matter Server seen: {"t", "cause", "nodes": [hex]}
        self.contacts = {}    # node hex -> time of the last contact, kept in /data
        self._saved = 0
        self.t0 = time.time()   # start of the add-on: silences across a restart are not the node's
        try:
            self.contacts = {k: float(v) for k, v in (load_json(CONTACTS_FILE, {}) or {}).items()}
        except Exception:  # noqa: BLE001 - a value of an unexpected type
            self.contacts = {}
        self.fresh = {}       # (node hex, path) -> (time, value) read directly from the node
        self._fresh_saved = 0
        self._fresh_new = False   # values read since the last write
        try:
            now = time.time()
            for key, (t0, value) in (load_json(FRESH_FILE, {}) or {}).items():
                nid, path = key.split("|", 1)
                if now - t0 < FRESH_KEEP_S:
                    self.fresh[(nid, path)] = (t0, value)
        except Exception:  # noqa: BLE001
            self.fresh = {}
        # (node hex, path) -> when the node last gave that value (reported or read). No entry:
        # the value comes from the Matter Server cache and its age is not known
        self.stamps = {(k, p): t0 for (k, p), (t0, _) in self.fresh.items()}
        try:
            now = time.time()
            for key, t0 in (load_json(STAMPS_FILE, {}) or {}).items():
                nid, path = key.split("|", 1)
                if path.endswith(FIRST):
                    self.stamps[(nid, path)] = t0
                elif now - t0 < STAMP_KEEP_S:
                    self.stamps[(nid, path)] = max(t0, self.stamps.get((nid, path), 0))
        except Exception:  # noqa: BLE001
            pass
        self.sources = {}     # node hex -> {"src", "active": ts, "gap": s, "since": ts}
        try:
            self.sources = load_json(SOURCES_FILE, {}) or {}
            for s in self.sources.values():
                s["active"] = None   # the add-on was stopped: that gap is not the node's
        except Exception:  # noqa: BLE001
            self.sources = {}

    def _save_contacts(self):
        try:
            with self.lock:
                data = dict(self.contacts)
            save_json(CONTACTS_FILE, data)
        except (OSError, TypeError, ValueError) as err:
            LOG.warning(t("Cannot write {file}: {err}", file=CONTACTS_FILE, err=err))

    def reset_contacts(self):
        with self.lock:
            self.contacts = {}
            self.sources = {}
            for n in self.nodes.values():
                n["last"] = None
            self._save_contacts()
            self._save_sources()

    def prune(self, ids):
        """Forget the contacts and sources of nodes that no longer exist (ids: set of int node ids)."""
        with self.lock:
            gone = gone_keys(list(self.contacts), ids)
            for k in gone:
                del self.contacts[k]
            src = gone_keys(list(self.sources), ids)
            for k in src:
                del self.sources[k]
            if gone:
                self._save_contacts()
            if src:
                self._save_sources()
        return len(gone) + len(src)

    def node_ids(self):
        with self.lock:
            return {int(k, 16) for k in self.nodes}

    def note_contact(self, nid, now=None, src="report"):
        """The node answered or reported something: remember when (survives restarts).
        src: report, event, read, ping or passive. For each node the longest gap between
        two contacts that are not passive is kept: it tells whether passive contact is
        needed to keep "Last contact" fresh."""
        now = now or time.time()
        with self.lock:
            s = self.sources.setdefault(nid, {"src": None, "active": None, "gap": 0, "since": now})
            s["src"] = src
            # rhythm of the node: its silences of 30 s or more between two contacts (any source)
            prev = self.contacts.get(nid)
            if prev and prev >= self.t0 and now - prev >= RHYTHM_MIN_GAP_S:
                s["gaps"] = (s.get("gaps") or [])[-(RHYTHM_KEEP - 1):] + [round(now - prev)]
            if src != "passive":
                if s["active"]:
                    s["gap"] = max(s["gap"], now - s["active"])
                s["active"] = now
            self.contacts[nid] = now
            if nid in self.nodes:
                self.nodes[nid]["last"] = now
            if now - self._saved >= 300:
                self._saved = now
                self._save_contacts()
                self._save_sources()

    def _save_sources(self):
        try:
            with self.lock:
                data = {k: dict(v) for k, v in self.sources.items()}
            save_json(SOURCES_FILE, data)
        except (OSError, TypeError, ValueError) as err:
            LOG.warning(t("Cannot write {file}: {err}", file=SOURCES_FILE, err=err))

    def rhythm(self, nid):
        """(usual silence between two signs of life in s, or None while unknown; seconds since
        the last contact). The usual silence is a high percentile of the silences seen, so a
        few outages do not count; with passive contact it is close to the liveness interval
        of the Matter subscription."""
        with self.lock:
            gaps = sorted((self.sources.get(nid) or {}).get("gaps") or [])
            last = self.contacts.get(nid)
        usual = gaps[int(len(gaps) * 0.8)] if len(gaps) >= RHYTHM_MIN_SAMPLES else None
        return usual, (time.time() - last if last else None)

    def source(self, nid):
        """(source of the last contact, longest gap in s between two non-passive contacts,
        seconds since the last non-passive contact, observed since)."""
        with self.lock:
            s = self.sources.get(nid)
            if not s:
                return None, None, None, None
            since_active = time.time() - s["active"] if s.get("active") else None
            gap = max(s.get("gap") or 0, since_active or 0)
            return s.get("src"), round(gap), round(since_active) if since_active is not None else None, s.get("since")

    # ------------------------------------------------------------ cache
    def _set_node(self, data):
        nid = node_hex(data.get("node_id", 0))
        with self.lock:
            old = self.nodes.get(nid, {})
            attrs = dict(data.get("attributes") or {})
            # a value read directly from the node is newer than the cache of the Matter Server,
            # which can hold an old one for hours: keep it until the node reports that attribute
            for (k, path), (t0, value) in list(getattr(self, "fresh", {}).items()):
                if k == nid and time.time() - t0 < FRESH_KEEP_S:
                    attrs[path] = value
            self.nodes[nid] = {"available": data.get("available"), "attributes": attrs,
                               "last": old.get("last") or self.contacts.get(nid), "radio": old.get("radio"), "table": old.get("table"),
                               "date_commissioned": data.get("date_commissioned")}

    def _event(self, msg):
        ev, data = msg.get("event"), msg.get("data")
        now = time.time()
        if ev == "attribute_updated" and isinstance(data, list) and len(data) == 3:
            nid = node_hex(data[0])
            with self.lock:
                n = self.nodes.setdefault(nid, {"available": None, "attributes": {}, "last": None, "radio": None})
                n["attributes"][data[1]] = data[2]
                getattr(self, "fresh", {}).pop((nid, data[1]), None)   # a real report: it is the current value
                self._mark(nid, data[1], now)
                if str(data[1]).startswith("0/53/"):
                    n["radio"] = now
            self.note_contact(nid, now, src="report")
        elif ev in ("node_added", "node_updated") and isinstance(data, dict):
            self._set_node(data)
            self.note_contact(node_hex(data.get("node_id", 0)), now, src="report")
        elif ev == "node_event" and isinstance(data, dict) and data.get("node_id") is not None:
            self.note_contact(node_hex(data["node_id"]), now, src="event")
        elif ev == "node_removed":
            with self.lock:
                self.nodes.pop(node_hex(data or 0), None)
                for key in [k for k in self.stamps if k[0] == node_hex(data or 0)]:
                    del self.stamps[key]
                if self.contacts.pop(node_hex(data or 0), None) is not None:
                    self._save_contacts()

    def set_attribute(self, nid, path, value):
        """Value read directly from a node (kept in the live copy)."""
        with self.lock:
            if nid in self.nodes:
                self.nodes[nid]["attributes"][path] = value
            self.fresh[(nid, path)] = (time.time(), value)
            self._mark(nid, path, time.time())
            self._fresh_new = True
        self.save_due()

    def save_due(self):
        """Write the values read when the last write is old enough. Also called every minute: the reads come in
        batches, the last ones of a batch would otherwise wait for the next batch."""
        if self._fresh_new and time.time() - self._fresh_saved >= FRESH_SAVE_S:
            self.save_fresh()

    def save_fresh(self):
        """Values read from the nodes (role, tables, addresses), kept across a restart: without
        them the Matter Server cache, which can be hours old, comes back (battery nodes are
        not read again at start)."""
        now = time.time()
        with self.lock:
            self._fresh_saved, self._fresh_new = now, False
            data = {f"{k}|{p}": v for (k, p), v in self.fresh.items()
                    if p in FRESH_PATHS and now - v[0] < FRESH_KEEP_S}
            times = {f"{k}|{p}": round(t0) for (k, p), t0 in self.stamps.items()
                     if k in self.nodes and (p.endswith(FIRST) or (p in STAMP_PATHS and now - t0 < STAMP_KEEP_S))}
        for name, content in ((FRESH_FILE, data), (STAMPS_FILE, times)):
            try:
                save_json(name, content)
            except (OSError, TypeError, ValueError) as err:
                LOG.warning(t("Cannot write {file}: {err}", file=name, err=err))

    def _mark(self, nid, path, now):
        """The node gave this value now. The first time is kept too: a difference with an
        older value (24h counters) only means something from then on."""
        self.stamps[(nid, path)] = now
        if path == "0/53/7" and nid in self.nodes:
            self.nodes[nid]["table"] = now   # age of the neighbor table itself, not of any other value
        self.stamps.setdefault((nid, path + FIRST), now)

    def known_since(self, nid, path):
        """Since when the value of this attribute is known to be the node's own, or None."""
        with self.lock:
            return self.stamps.get((nid, path + FIRST))

    def stamp(self, nid, path):
        """When the node last gave this value, or None: age not known (Matter Server cache)."""
        with self.lock:
            return self.stamps.get((nid, path))

    def addresses(self):
        """node hex -> IPv6 addresses (16 bytes) the node reports (General Diagnostics)."""
        out = {}
        with self.lock:
            for k, n in self.nodes.items():
                for itf in n["attributes"].get("0/51/0") or []:
                    if not isinstance(itf, dict):
                        continue
                    for addr in itf.get("6") or []:
                        try:
                            raw = base64.b64decode(addr)
                        except Exception:  # noqa: BLE001
                            continue
                        if len(raw) == 16 and raw[0] != 0xFE:   # link-local addresses are not routed
                            out.setdefault(k, set()).add(raw)
        return out

    def snapshot(self):
        """Nodes in the get_nodes format (for the radio survey and the table)."""
        with self.lock:
            return [{"node_id": int(k, 16), "available": n["available"], "attributes": dict(n["attributes"]),
                     "last": n["last"], "radio": n["radio"], "date_commissioned": n.get("date_commissioned")} for k, n in self.nodes.items()]

    def leaders(self, now=None):
        """Hex ids of the available nodes whose Thread role is leader, as read by this add-on
        within LEADER_FRESH_S (cheap: no copy). Never from the Matter Server cache: it does not
        follow role changes, a node that was leader long ago stays leader there (false leader
        change at start)."""
        now = time.time() if now is None else now
        with self.lock:
            out = []
            for k, n in self.nodes.items():
                read = self.fresh.get((k, "0/53/1"))
                if read and read[1] == 6 and now - read[0] < LEADER_FRESH_S and n.get("available") is not False:
                    out.append(k)
            return out

    def last_heard(self, ext):
        """Seconds since a node last heard the device with this extended address (neighbor
        tables: time of the report minus the age of the entry), or None if unknown."""
        now, best = time.time(), None
        with self.lock:
            for n in self.nodes.values():
                if not n.get("table"):
                    continue
                for nb in n["attributes"].get("0/53/7") or []:
                    if not isinstance(nb, dict) or nb.get("0") is None or abs(nb["0"] - ext) > 4096:
                        continue
                    ago = now - (n["table"] - (nb.get("1") or 0))
                    best = ago if best is None else min(best, ago)
        return best

    def check_heard(self, ext, max_nodes=2):
        """Read now the neighbor table of up to two mains-powered routers that know this
        device (a small read, only when its presence is in doubt). Returns the seconds
        since one of them last heard it, or None."""
        with self.lock:
            cands = []
            for k, n in self.nodes.items():
                a = n["attributes"]
                if n.get("available") is False or a.get("0/53/1") not in (5, 6):
                    continue
                for nb in a.get("0/53/7") or []:
                    if isinstance(nb, dict) and nb.get("0") is not None and abs(nb["0"] - ext) <= 4096:
                        cands.append((nb.get("6") if nb.get("6") is not None else -127, k))
        best = None
        for _, k in sorted(cands, reverse=True)[:max_nodes]:
            try:
                res = self.h.matter_command("read_attribute", {"node_id": int(k, 16), "attribute_path": "0/53/7"},
                                            timeout=30)
            except Exception as err:  # noqa: BLE001
                LOG.debug("read neighbor table of %s: %s", k, err)
                continue
            table = res.get("0/53/7") if isinstance(res, dict) else res
            if not isinstance(table, list):
                continue
            now = time.time()
            with self.lock:
                if k in self.nodes:
                    self.nodes[k]["attributes"]["0/53/7"] = table
                    self.nodes[k]["radio"] = now
                    self._mark(k, "0/53/7", now)
            for nb in table:
                if isinstance(nb, dict) and nb.get("0") is not None and abs(nb["0"] - ext) <= 4096:
                    age = nb.get("1") or 0
                    best = age if best is None else min(best, age)
            if best is not None and best <= 120:
                break
        return best

    def heard_by(self, ext, max_nodes=3, recent=HEARD_BY_S):
        """Who hears the device with this extended address on the radio: the neighbor tables
        of up to max_nodes routers that list it are read now (the others as last received).
        Returns [(node hex, seconds since heard, rssi)], the most recent first, heard within `recent` s. A device heard
        a few seconds ago is alive on the radio, whatever its IP address does."""
        def entry(table):
            for nb in table or []:
                if isinstance(nb, dict) and nb.get("0") is not None and abs(nb["0"] - ext) <= 4096:
                    return nb
            return None
        with self.lock:
            cands = []
            for k, n in self.nodes.items():
                a = n["attributes"]
                if n.get("available") is False or a.get("0/53/1") not in (5, 6):
                    continue
                nb = entry(a.get("0/53/7"))
                if nb is not None:
                    cands.append((nb.get("6") if nb.get("6") is not None else -127, k))
        out, asked = {}, 0
        for _, k in sorted(cands, reverse=True):
            if asked < max_nodes:   # counted on the reads, not on the hearings kept: never more traffic than that
                asked += 1
                try:
                    res = self.h.matter_command("read_attribute", {"node_id": int(k, 16), "attribute_path": "0/53/7"},
                                                timeout=30)
                    table = res.get("0/53/7") if isinstance(res, dict) else res
                    if isinstance(table, list):
                        with self.lock:
                            if k in self.nodes:
                                self.nodes[k]["attributes"]["0/53/7"] = table
                                self.nodes[k]["radio"] = time.time()
                                self._mark(k, "0/53/7", time.time())
                except Exception as err:  # noqa: BLE001
                    LOG.debug("read neighbor table of %s: %s", k, err)
            with self.lock:
                n = self.nodes.get(k) or {}
                nb = entry(n.get("attributes", {}).get("0/53/7"))
                at = n.get("table")
            if nb is None or not at:
                continue
            rssi = nb.get("6") if nb.get("6") is not None else nb.get("7")
            ago = max(0, time.time() - (at - (nb.get("1") or 0)))
            if ago <= recent:
                out[k] = (k, ago, rssi)
        return sorted(out.values(), key=lambda x: x[1])

    def _read(self, nid_hex, path):
        res = self.h.matter_command("read_attribute", {"node_id": int(nid_hex, 16), "attribute_path": path}, timeout=30)
        return res.get(path) if isinstance(res, dict) else res

    def resolve_leader(self, names):
        """Find the Thread leader by asking a router: Leader Router ID (0/53/13), then its
        extended address in the router's route table (0/53/8). The Matter Server does not
        forward role changes, so the cached roles cannot tell it. Two small reads.
        names: extended address -> what to return for it (radio.py: a stable key of the Matter
        node or border router); a router that is none of them: "router N (0x....)"."""
        with self.lock:
            routers = [k for k, n in self.nodes.items()
                       if n.get("available") is not False and n["attributes"].get("0/53/1") in (5, 6)
                       and n["attributes"].get("0/53/8")]
        for k in routers[:10]:
            try:
                rid = self._read(k, "0/53/13")
                routes = self._read(k, "0/53/8")
            except Exception as err:  # noqa: BLE001
                LOG.debug("leader read on %s: %s", k, err)
                continue
            if not isinstance(rid, int) or not isinstance(routes, list):
                continue
            if not any(isinstance(rt, dict) and rt.get("2") == rid for rt in routes):
                # no route to the leader: the router asked is the leader itself
                try:
                    role = self._read(k, "0/53/1")
                except Exception:  # noqa: BLE001
                    role = None
                if role == 6:
                    with self.lock:
                        own = self.nodes.get(k, {}).get("attributes", {})
                        if k in self.nodes:
                            self.nodes[k]["attributes"]["0/53/1"] = 6
                    ext = ext_of(own)
                    for e, name in names.items():
                        if ext is not None and abs(e - ext) <= 4096:
                            return name
                continue
            with self.lock:
                if k in self.nodes:
                    self.nodes[k]["attributes"]["0/53/8"] = routes
            for rt in routes:
                if isinstance(rt, dict) and rt.get("2") == rid:
                    ext = rt.get("0")
                    if not ext:   # the router asked is the leader itself: its role says so, read it again
                        try:
                            role = self._read(k, "0/53/1")
                        except Exception:  # noqa: BLE001
                            role = None
                        if role != 6:
                            break   # not the leader (a stale route table): ask the next router
                        with self.lock:
                            own = self.nodes.get(k, {}).get("attributes", {})
                            if k in self.nodes:
                                self.nodes[k]["attributes"]["0/53/1"] = 6
                        ext = ext_of(own)
                    for e, name in names.items():
                        if ext is not None and abs(e - ext) <= 4096:
                            return name
                    return f"router {rid} (0x{rid << 10:04x})"
        return None

    def resync(self):
        """Full reload with get_nodes (used when the live link is down)."""
        nodes = self.h.matter_command("get_nodes", {}, timeout=120)
        if isinstance(nodes, list):
            for n in nodes:
                self._set_node(n)

    # ------------------------------------------------------------ loop
    def _listen(self, url):
        ws = websocket.create_connection(url, timeout=15)
        try:
            ws.recv()  # server info
            mid = uuid.uuid4().hex[:8]
            ws.send(json.dumps({"message_id": mid, "command": "start_listening"}))
            ws.settimeout(60)
            while not self.w.stop.is_set():
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    ws.ping()
                    continue
                if not raw:
                    raise ConnectionError("closed")
                msg = json.loads(raw)
                if msg.get("message_id") == mid:
                    if "error_code" in msg:
                        raise RuntimeError(f"{msg.get('error_code')} {msg.get('details')}")
                    with self.lock:
                        self.nodes = {}
                    for n in msg.get("result") or []:
                        self._set_node(n)
                    with self.lock:
                        # back after a drop: the nodes the restart took down (available before,
                        # not yet now: a restarted Matter Server waits for each node's first report)
                        down = [k for k in self._up_before if not (self.nodes.get(k) or {}).get("available")]
                        if self.lost_t and down:
                            self.restart = {"t": self.lost_t, "cause": "matter", "nodes": down}
                        self._up_before = set()
                    self.connected, self.since = True, time.time()
                    LOG.info(t("Live link to the Matter Server: {n} nodes", n=len(self.nodes)))
                elif "event" in msg:
                    if msg["event"] == "server_shutdown":
                        raise ConnectionError("server shutdown")
                    self._event(msg)
        finally:
            if self.connected:
                self.lost_t = time.time()
                with self.lock:
                    self._up_before = {k for k, n in self.nodes.items() if n.get("available")}
            self.connected = False
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    def run(self):
        time.sleep(20)
        delay = 5
        while not self.w.stop.is_set():
            for url in list(self.h.urls):
                before = self.since
                try:
                    self._listen(url)
                    delay = 5
                except Exception as err:  # noqa: BLE001
                    LOG.debug("Live link %s: %s", url, err)
                    if self.since != before:   # it was connected, then dropped: try again soon, not in 2 min
                        delay = 5
                if self.w.stop.is_set():
                    return
            if self.w.stop.wait(delay):
                return
            delay = min(delay * 2, 120)
