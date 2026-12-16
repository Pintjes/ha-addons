# Mesh Guardian — Home Assistant add-on
# Author: Pintjes — https://github.com/Pintjes/ha-addons
# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Radio quality of the Thread mesh, read from the Matter Server.

Every Thread node exposes (Thread Network Diagnostics cluster, endpoint 0):
- 0/53/1  routing role (2 sleepy end device, 3 end device, 4 REED, 5 router, 6 leader)
- 0/53/4  extended PAN id of its Thread network
- 0/53/7  neighbor table: extended address (0), age (1), RLOC16 (2), LQI (5),
          average RSSI (6), last RSSI (7), frame error rate (8), is child (13)
- 0/53/14..21 counters: detached, child, router, leader, attach attempts,
          partition changes, better partition, parent changes (since the last
          reboot of the node)
and (General Diagnostics) 0/51/0 network interfaces (hardware address = Thread
extended address), 0/51/2 uptime.

The module reads all of this periodically (get_nodes: values cached by the
Matter Server, no radio traffic), works out who is neighbor / parent of whom,
finds weak links and computes the instability of every node (detaches, parent
and partition changes) as the difference between two surveys.
"""

import base64
import json
import logging
import threading
import time
from datetime import datetime

from i18n import t, tn
from store import load_json, save_json
from advice import weak_link
from nodetable import counter_deltas, ext_of, find_parents, hop_links, is_thread, routes_to_br

LOG = logging.getLogger("mg.radio")

ROLE = {0: "unspecified", 1: "unassigned", 2: "sleepy_end_device", 3: "end_device", 4: "reed",
        5: "router", 6: "leader"}
COUNTERS = {"14": "detached", "15": "child", "16": "router", "17": "leader", "18": "attach_attempts",
            "19": "partition_changes", "20": "better_partition", "21": "parent_changes"}
LEADER_FIRST_S = 30     # first search of the leader after the start (before it: unknown, never the cache)
EPISODE_MIN_NODES = 5  # detaches of at least this many nodes in one survey interval:
EPISODE_SHARE = 0.2     # (or this share of the nodes) are one network episode
HISTORY_FILE = "/data/radio_history.json"
HISTORY_KEEP_S = 27 * 3600   # reference() looks 26 h back at most: the file is written again at every survey
TOPOLOGY_FILE = "/share/mesh_guardian/topology.json"


def _g(d, key, default=None):
    """Field of a Matter struct: numeric key ("6") or name."""
    if not isinstance(d, dict):
        return default
    if key in d:
        return d[key]
    return default


def clean_table(entries):
    """Entries of a Thread table (neighbors 0/53/7, routes 0/53/8) as the Matter specification
    gives them: every field a number or a flag. An odd entry is left out, not the whole survey."""
    return [e for e in entries if isinstance(e, dict)
            and all(v is None or isinstance(v, (int, bool)) for v in e.values())]


def ext_from_b64(value):
    try:
        raw = base64.b64decode(value)
        return int.from_bytes(raw, "big") if len(raw) == 8 else None
    except Exception:  # noqa: BLE001
        return None


def valid_xpan(value):
    """An extended PAN id as the Matter Server gives it (0/53/4): a positive integer, never null."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def node_networks(nodes):
    """Extended PAN ids (0/53/4) of the Thread nodes, in the get_nodes format."""
    out = set()
    for node in nodes or []:
        attrs = node.get("attributes") if isinstance(node, dict) else None
        if isinstance(attrs, dict) and valid_xpan(attrs.get("0/53/4")):
            out.add(attrs["0/53/4"])
    return out


class Radio:
    def __init__(self, watch, healer, options):
        self.w = watch
        self.h = healer
        self.interval = int(options.get("radio_interval", 30)) * 60
        self.last = None          # last survey
        self.advisor = None       # radio advice (advice.py), plugged in by watcher
        self.live = None          # live copy of the Matter Server cache (matterlive.py)
        # leader found by asking a router: a stable key ("node:<hex>", "br:<key>" or the text of a
        # router that is not a Matter node), never its name (named when shown, see leader_label)
        self.leader_key, self.leader_t, self.leader_partitions = None, 0, None
        self._survey_lock = threading.Lock()
        self.history = []         # counter snapshots: [{"t": ts, "nodes": {hex: {counters, uptime}}}]
        self.ok = None
        self._no_net_said = False   # "network of the nodes not known" said once per start
        self._load()

    def _load(self):
        data = load_json(HISTORY_FILE, [])
        self.history = data if isinstance(data, list) else []

    def _save(self):
        cutoff = time.time() - HISTORY_KEEP_S
        self.history = [h for h in self.history if h["t"] >= cutoff]
        try:
            save_json(HISTORY_FILE, self.history)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot save the radio history: {err}", err=err))

    def reset(self):
        """Forget the counter history: the 24h columns start again from the next survey."""
        self.history = []
        self._save()

    # ------------------------------------------------------------------ noms
    def _names(self):
        """Extended address -> name (Matter nodes, and border routers via their "xa" TXT record)."""
        names = {}
        with self.w.lock:
            for b in self.w.br.values():
                if b.get("xa") is not None:
                    names[b["xa"]] = self.w.br_display(b)
        return names

    @staticmethod
    def _match(ext, table):
        """The Matter Server may round 64-bit integers (JSON): allow a small tolerance."""
        if ext is None:
            return None
        if ext in table:
            return table[ext]
        for k, v in table.items():
            if abs(k - ext) <= 4096:
                return v
        return None

    # ------------------------------------------------------------------ survey
    def survey(self):
        with self._survey_lock:
            return self._survey()

    def reference(self, now=None, min_age=3600, max_age=26 * 3600):
        """Snapshot of about 24h ago (or the oldest one at least 1h old)."""
        now = now or time.time()
        ref = None
        for h in self.history:
            if now - h["t"] >= min_age:
                ref = h
                if now - h["t"] <= max_age:
                    break
        return ref

    def _own_value(self, nid, counter, when):
        """True when the counter of this node was already its own value at that time (reported
        or read), not one of the Matter Server cache, which can be days old: a difference
        with such a value would count all those days."""
        if not self.live:
            return True
        num = next(k for k, v in COUNTERS.items() if v == counter)
        known = self.live.known_since(nid, "0/53/" + num)
        return known is not None and when >= known

    def own_detaches(self, ref):
        """Detaches per node since `ref`, without the survey intervals where many nodes
        detached together (one network episode: border router restart, storm...)."""
        snaps = [h for h in self.history if h["t"] >= ref["t"]]
        own = {}
        for prev, cur in zip(snaps, snaps[1:]):
            deltas = {}
            for nid, c in cur["nodes"].items():
                p = prev["nodes"].get(nid)
                if not p:
                    continue
                got, _ = counter_deltas({"detached": (c.get("c") or {}).get("detached")}, p.get("c"),
                                        lambda k, nid=nid, at=prev["t"]: self._own_value(nid, k, at),
                                        c.get("r"), p.get("r"))
                d = got["detached"]
                if d:
                    deltas[nid] = d
            if len(deltas) >= max(EPISODE_MIN_NODES, EPISODE_SHARE * len(cur["nodes"])):
                continue
            for nid, d in deltas.items():
                own[nid] = own.get(nid, 0) + d
        return own

    def _survey(self):
        if self.live and self.live.connected:
            nodes = self.live.snapshot()   # same values, already received: no request at all
        else:
            nodes = self.h.matter_command("get_nodes", {}, timeout=120)
        if not isinstance(nodes, list):
            raise RuntimeError("unexpected get_nodes answer")
        now = time.time()
        meta = {}
        with self.h.lock:
            for k, n in self.h.nodes.items():
                meta[k] = (n.get("name", k), n.get("area", "?"), n.get("battery", False), n.get("model", "?"),
                           n.get("floor", "?"))
        ext_names = self._names()
        info = {}
        raw = {}
        skipped = []
        for node in nodes:
            try:
                nid = f"{int(node.get('node_id', 0)):016X}"
                attrs = node.get("attributes") or {}
                if not isinstance(attrs, dict):
                    raise TypeError("attributes")
                if attrs.get("0/53/1") is None and not is_thread(attrs):
                    continue  # not Thread (Wi-Fi, or not interviewed yet)
                # a Thread node without the Thread diagnostics cluster (some locks) is kept: no role,
                # no neighbors, no counters, but its restarts and uptime count
                nbs = attrs.get("0/53/7") or []
                itfs = attrs.get("0/51/0") or []
                routes = attrs.get("0/53/8") or []
                if not isinstance(nbs, list) or not isinstance(itfs, list) or not isinstance(routes, list):
                    raise TypeError("neighbors / interfaces / routes")
                nbs = clean_table(nbs)
                attrs = dict(attrs, **{"0/53/7": nbs, "0/53/8": clean_table(routes)})
            except (AttributeError, TypeError, ValueError):
                # one node described oddly (interview cut short, other firmware): left out of this
                # survey, the others are surveyed
                skipped.append(str(node.get("node_id") if isinstance(node, dict) else "?"))
                continue
            name, area, battery, model, floor = meta.get(nid, (f"0x{nid.lstrip('0')}", "?", False, "?", "?"))
            ext = None
            for itf in itfs:
                if _g(itf, "7") == 4 or _g(itf, "0") == attrs.get("0/53/2"):
                    ext = ext_from_b64(_g(itf, "4"))
            info[nid] = {
                "name": name, "area": area, "floor": floor, "battery": battery, "model": model,
                "available": node.get("available"),
                "role": None if attrs.get("0/53/1") is None else ROLE.get(attrs.get("0/53/1"), str(attrs.get("0/53/1"))),
                "ext": ext, "uptime": attrs.get("0/51/2"), "ext_pan": attrs.get("0/53/4"),
                "reboots": attrs.get("0/51/1"), "boot": attrs.get("0/51/4"),
                "counters": {v: attrs.get(f"0/53/{k}") for k, v in COUNTERS.items()},
                "neighbors": nbs,
            }
            raw[nid] = {"name": name, "attrs": attrs}
            if ext is not None:
                ext_names[ext] = name
        if skipped:
            LOG.debug("radio survey: nodes left out (odd description): %s", ", ".join(skipped))
        # liens
        links = {}
        parents = {}
        heard = 0
        for nid, n in info.items():
            for nb in n["neighbors"]:
                try:   # one odd entry of a table: that entry only is left out
                    peer = self._match(_g(nb, "0"), ext_names) or f"unknown {(_g(nb, '2') or 0):04x}"
                    rssi = _g(nb, "6")
                    lqi = _g(nb, "5")
                    if rssi is None:
                        continue
                    heard += 1
                    # LQI 0 = neighbor only overheard, no link established: ignored
                    if not (lqi or _g(nb, "13")):
                        continue
                    key = tuple(sorted((n["name"], peer)))
                    cur = links.get(key)
                    if cur is None or rssi < cur["rssi"]:
                        links[key] = {"a": key[0], "b": key[1], "rssi": rssi, "lqi": lqi,
                                      "errors_pct": round((_g(nb, "8") or 0) / 100, 1) if _g(nb, "8") else 0}
                except (TypeError, ValueError):
                    continue
        try:
            found, rlocs = find_parents(raw, ext_names)
        except Exception as err:  # noqa: BLE001 - the survey goes on without the parents
            LOG.warning(t("Radio survey: parents not found ({err})", err=err))
            found, rlocs = {}, {}
        try:   # routers: the link they send through (first hop to the border router), as in the table
            with self.w.lock:
                br_exts = [b["xa"] for b in self.w.br.values() if b.get("xa") is not None]
            best = hop_links(raw, routes_to_br(raw, ext_names, br_exts, rlocs, found), found, rlocs)
        except Exception as err:  # noqa: BLE001
            LOG.debug("router links: %s", err)
            best = {}
        for nid, (parent, rssi, lqi, key) in found.items():
            parents[info[nid]["name"]] = {"parent": parent, "rssi": rssi, "lqi": lqi, "key": str(key)}
        # weak links: only the links in use (child -> parent, router -> its first hop)
        used = [{"a": info[nid]["name"], "b": p[0], "rssi": p[1], "lqi": p[2]} for nid, p in found.items()]
        used += [{"a": info[nid]["name"], "b": l[0], "rssi": l[1], "lqi": l[2]} for nid, l in best.items()
                 if nid not in found]
        weak = sorted((l for l in used if weak_link(l["rssi"], l["lqi"])),
                      key=lambda l: l["rssi"] if l["rssi"] is not None else 0)
        # instability: difference with the survey of ~24h ago (or the oldest available)
        snapshot = {nid: {"c": n["counters"], "u": n["uptime"], "r": n["reboots"]} for nid, n in info.items()}
        self.history.append({"t": now, "nodes": snapshot})
        self._save()
        ref = self.reference(now)
        unstable = []
        span_h = round((now - ref["t"]) / 3600, 1) if ref else 0
        own = self.own_detaches(ref) if ref else {}
        if ref:
            for nid, n in info.items():
                old = ref["nodes"].get(nid)
                if not old:
                    continue
                # reboot counter (the cached uptime can be stale); a software update is not instability
                names = ("detached", "parent_changes", "partition_changes", "attach_attempts")
                d, reboots = counter_deltas({k: n["counters"].get(k) for k in names}, old["c"],
                                            lambda k, nid=nid: self._own_value(nid, k, ref["t"]),
                                            n.get("reboots"), old.get("r"))
                d = {k: v for k, v in d.items() if v is not None}
                rebooted = reboots > 0
                if reboots and n.get("boot") == 5:
                    reboots -= 1
                score = d.get("detached", 0) * 3 + d.get("partition_changes", 0) * 2 + d.get("parent_changes", 0)
                if score or reboots:
                    unstable.append({"name": n["name"], "area": n["area"], "role": n["role"],
                                     "detaches": d.get("detached", 0), "own_detaches": own.get(nid, 0),
                                     "parent_changes": d.get("parent_changes", 0),
                                     "partition_changes": d.get("partition_changes", 0),
                                     "rebooted": rebooted, "reboots": reboots, "score": score})
        unstable.sort(key=lambda x: -x["score"])
        roles = {}
        for n in info.values():
            if n["role"]:
                roles[n["role"]] = roles.get(n["role"], 0) + 1
        self.last = {
            "t": now, "thread_nodes": len(info), "roles": roles, "links": len(links),
            "weak_links": weak, "parents": parents, "unstable": unstable, "period_h": span_h,
            "leaders": sorted(n["name"] for n in info.values() if n["role"] == "leader"),
            "names": sorted({n["name"] for n in info.values() if n.get("name")}),
        }
        self.ok = True
        if self.advisor:
            try:
                self.advisor.update(info, parents, unstable)
            except Exception as err:  # noqa: BLE001
                LOG.warning(t("Cannot compute radio advice: {err}", err=err))
        try:
            with open(TOPOLOGY_FILE, "w") as f:
                json.dump({"date": datetime.now().isoformat(timespec="seconds"),
                           "nodes": {k: {kk: vv for kk, vv in v.items() if kk != "neighbors"} | {"ext": hex(v["ext"]) if v["ext"] else None}
                                     for k, v in info.items()},
                           "links": list(links.values()), "parents": parents}, f, ensure_ascii=False, indent=1)
        except Exception:  # noqa: BLE001
            pass
        worst = weak[0] if weak else None
        # a node only listed for a reboot (score 0) is not "the most unstable"
        top = unstable[0] if unstable and unstable[0]["score"] > 0 else None
        # Thread networks used by the Home Assistant nodes (border router filter)
        nets = {n["ext_pan"] for n in info.values() if valid_xpan(n.get("ext_pan"))}
        if nets:
            self.w.set_ha_networks(nets)
        else:
            self._no_network(len(info))
        self.w.emit("radio_survey",
                    t("Radio survey: {n} nodes, {weak}",
                      n=len(info), weak=tn("{n} weak link", "{n} weak links", len(weak)))
                    + (t(" (worst: {a} ↔ {b} {rssi}dBm)", a=worst["a"], b=worst["b"], rssi="?" if worst["rssi"] is None else worst["rssi"]) if worst else "")
                    + (t(", most unstable: {name} ({d})", name=top["name"],
                         d=tn("{n} detach", "{n} detaches", top["detaches"])) if top else ""),
                    weak=len(weak), links=len(links), unstable=len(unstable))
        self.w.dirty = True

    def leader_label(self, key):
        """Name of a leader key, with the names known now: a leader found before Home Assistant
        gave the names is named once they are there, and its key (what a change is measured on)
        stays the same."""
        if key.startswith("node:"):
            nid = key[5:]
            with self.h.lock:
                return (self.h.nodes.get(nid) or {}).get("name") or f"0x{nid.lstrip('0') or '0'}"
        if key.startswith("br:"):
            with self.w.lock:
                b = self.w.br.get(key[3:])
                return self.w.br_label(b) if b else key[3:]
        return key[5:] if key.startswith("name:") else key

    @property
    def leader_name(self):
        """Name of the leader found by asking a router, or None (named now, from its key)."""
        return self.leader_label(self.leader_key) if self.leader_key else None

    def mesh_leaders(self):
        """(key, name) of the Thread leader when no border router is: the leader found by asking a
        router (check_leader), else a leader role read by this add-on less than 2 h ago, never a
        role of the Matter Server cache, else the last survey. The key is stable (node id), the
        name is the one known now. Nothing fresh: "unknown" upstream, and no leader change is
        reported from "unknown"."""
        if self.leader_key and time.time() - self.leader_t < 2400:
            return [(self.leader_key, self.leader_label(self.leader_key))]
        if self.live and self.live.connected:
            return sorted(((f"node:{k}", self.leader_label(f"node:{k}")) for k in self.live.leaders()),
                          key=lambda x: x[1])
        return [(f"name:{n}", n) for n in sorted((self.last or {}).get("leaders", []))]

    def mesh_leader(self):
        """Names of the Thread leader (see mesh_leaders)."""
        return [name for _, name in self.mesh_leaders()]

    def check_leader(self):
        """When no border router is leader, ask the mesh who is (after a partition change,
        and every 30 minutes)."""
        s = self.w.summary()
        if not s["partitions"] or s["leaders_count"]:
            self.leader_key = None   # no network, or a border router is leader (known from mDNS)
            return
        parts = tuple(s["partition_ids"])
        if self.leader_key and parts == self.leader_partitions and time.time() - self.leader_t < 1800:
            return
        # extended address -> stable key (named when shown: the names of Home Assistant can come later)
        with self.w.lock:
            keys = {b["xa"]: f"br:{k}" for k, b in self.w.br.items() if b.get("xa") is not None}
        for n in self.live.snapshot():
            ext = ext_of(n["attributes"])
            if ext is not None:
                keys[ext] = f"node:{n['node_id']:016X}"
        key = self.live.resolve_leader(keys)
        if key:
            self.leader_key, self.leader_t, self.leader_partitions = key, time.time(), parts
            self.w.dirty = True

    def run_leader(self):
        time.sleep(LEADER_FIRST_S)
        while not self.w.stop.is_set():
            if self.live and self.live.connected:
                try:
                    self.check_leader()
                except Exception as err:  # noqa: BLE001
                    LOG.debug("leader: %s", err)
            if self.w.stop.wait(60):
                return

    def _no_network(self, n):
        """No Thread node gave its extended PAN id: said once, the reason the border routers of
        other networks are shown (or the network Home Assistant prefers is the reference)."""
        if getattr(self, "_no_net_said", False):
            return
        self._no_net_said = True
        LOG.warning(t("None of the {n} Thread nodes gives its extended PAN ID",
                      n=n))

    def early_networks(self, wait_s=90):
        """At start, the Thread network of the nodes from the Matter Server cache (0/53/4), as soon as
        it is connected: the border routers of other networks are left aside from the start, without
        waiting for the first radio survey. The survey keeps it up to date."""
        end = time.time() + wait_s
        while not (self.live and self.live.connected) and time.time() < end:
            if self.w.stop.wait(5):
                return
        if self.live and self.live.connected:
            nets = node_networks(self.live.snapshot())
            if nets:
                self.w.set_ha_networks(nets)

    def run(self):
        t0 = time.time()
        try:
            self.early_networks()
        except Exception as err:  # noqa: BLE001
            LOG.debug("early networks: %s", err)
        time.sleep(max(0, 90 - (time.time() - t0)))
        # first survey once the Thread tables were read again (see Quality.startup_tables)
        q = getattr(self.w, "quality", None)
        while q is not None and not q.tables_ready:
            if self.w.stop.wait(10):
                return
        while True:
            try:
                self.survey()
            except Exception as err:  # noqa: BLE001
                self.ok = False
                LOG.warning(t("Radio survey failed: {err}", err=err))
            try:
                self.w.br_thread_refresh()
                self.w.prune_gone()
            except Exception as err:  # noqa: BLE001
                LOG.warning(t("Cleanup failed: {err}", err=err))
            if self.w.stop.wait(self.interval):
                return

    def summary(self):
        r = self.last or {}
        return {
            "weak_links": len(r.get("weak_links", [])),
            "weak_links_list": [f"{l['a']} ↔ {l['b']}: {'?' if l['rssi'] is None else l['rssi']}dBm, LQI {'?' if l['lqi'] is None else l['lqi']}"
                                for l in r.get("weak_links", [])[:25]],
            "parents": {k: f"{v['parent']} ({'?' if v['rssi'] is None else v['rssi']}dBm)" for k, v in list(r.get("parents", {}).items())[:60]},
            "unstable": len(r.get("unstable", [])),
            "unstable_list": [t("{name} ({area}, {role}): {d} detaches, {p} parent changes, {q} partition changes",
                                name=u["name"], area=u["area"], role=t(u["role"]) if u["role"] else "?", d=u["detaches"],
                                p=u["parent_changes"], q=u["partition_changes"])
                              + (t(" [rebooted]") if u["rebooted"] else "")
                              for u in r.get("unstable", [])[:15]],
            "period_h": r.get("period_h", 0),
            "roles": {t(k): v for k, v in r.get("roles", {}).items()},
            "thread_nodes": r.get("thread_nodes", 0),
            "survey_time": datetime.fromtimestamp(r["t"]).strftime("%H:%M") if r.get("t") else None,
            "ok": self.ok,
        }
