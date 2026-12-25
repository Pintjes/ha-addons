# Mesh Guardian — Home Assistant add-on
# Author: Pintjes — https://github.com/Pintjes/ha-addons
# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Rows of the node table (sidebar page).

Every Thread node of Home Assistant with its radio link to its parent, its
neighbors, its instability over 24h, its outages and its reboots. Radio values
are the current ones of the Matter Server cache (live link, matterlive.py), so
the effect of an action (battery removed, plug moved) shows within seconds of
the next report of the node. Nothing here sends traffic to the nodes.
"""

import base64
import json
import logging
import threading
import time

from i18n import lang, t, tn
from store import load_json, save_json

LOG = logging.getLogger("mg.table")
from advice import advise, lowest, min_known, weak_link  # noqa: E402
from suplog import text_of  # noqa: E402

ROLE = {0: "unspecified", 1: "unassigned", 2: "sleepy_end_device", 3: "end_device", 4: "reed",
        5: "router", 6: "leader"}
BOOT_REASON = {0: "unspecified", 1: "power_on", 2: "brown_out", 3: "software_watchdog",
               4: "hardware_watchdog", 5: "software_update", 6: "software_reset"}
COUNTERS = {"detached": "0/53/14", "partition_changes": "0/53/19", "parent_changes": "0/53/21"}
# signal colors, shared with the page (sent in every answer)
# (link quality 3 and 2 = good and fair, 1 = weak; the RSSI only when it is not known)
THRESHOLDS = {"rssi_good": -80, "rssi_bad": -90, "lqi_good": 3, "lqi_bad": 1}
NEW_PARENT_S = 30 * 60


def part_key(partition):
    """One key for a Thread partition id whatever the order of its characters: some border routers
    announce the 4 bytes in reverse order, and the same partition was counted twice. Two ids of the
    same length made of the same characters are one partition (two random ids: 1 chance in 263,000).
    The id itself is kept as announced; this key only serves to compare."""
    try:
        raw = bytes.fromhex(partition)
    except (ValueError, TypeError):
        return partition
    return "".join(sorted(raw.hex()))


def num(v):
    """A value a device gave where a number is expected: the number, else None. Whatever a device
    sends (text, a list) is never shown nor counted as it is: one faulty or hostile node must not
    break the table nor put text of its own in the page."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def counter_deltas(cur, old, own, cur_reboots, old_reboots):
    """Thread counters (detaches...) given since an older snapshot, the same way for the node table
    and the radio survey. cur, old: {name: value}; own(name): the old value was already the node's
    own (not one of the Matter Server cache, which can be days old). A restart of the node is judged
    on its reboot counter (0/51/1), never on its uptime: the uptime of the Matter Server cache can be
    stale, smaller than the old one without any restart, and then every counter since the boot of
    the node (e.g. 275 detaches over weeks) was counted as the last 24 h.
    Returns ({name: count or None when unknown}, restarts)."""
    cur_reboots, old_reboots = num(cur_reboots), num(old_reboots)
    restarts = max(0, cur_reboots - old_reboots) if cur_reboots is not None and old_reboots is not None else 0
    out = {}
    for name, a in cur.items():
        a, b = num(a), num((old or {}).get(name))
        if a is None or b is None or not own(name):
            out[name] = None
        else:
            # after a restart the counters start from 0: the value now is what came since
            out[name] = a if restarts else max(0, a - b)
    return out, restarts


OLD_S = 2 * 3600   # a value the node gave longer ago than this (or nobody knows when) is old: shown as such, never as current
BACKGROUND_S = 20


def is_ha_br(b):
    """Border router of Home Assistant (OpenThread Border Router add-on: vendor "HomeAssistant",
    model "OpenThreadBorderRouter" in its _meshcop._udp announcement)."""
    txt = f"{b.get('vendor') or ''} {b.get('model') or ''}".lower().replace(" ", "")
    return "homeassistant" in txt or "openthread" in txt


HEARD_RECENT_S = 900   # a node heard by a neighbor this recently is alive (its radio works)
ALIVE_RECENT_S = 3600  # an unavailable node heard within this time is still not "without power"
HEARD_KEEP_S = 24 * 3600   # the last hearing of each node is kept this long (/data/last_heard.json)
HEARD_SAVE_S = 300         # ...and written at most this often


FUZZY_EXT = 4096   # an extended address that went through a float (JSON of some tools) lost its last ~11 bits


def heard_map(thread, live, now, recent=HEARD_RECENT_S):
    """extended address -> {"by", "by_id", "ago_s", "rssi", "rloc16", "child", "ftd", "fuzzy"}: the most recent
    hearing of that node in the neighbor table of an available node (age of the entry + age of the
    table), within `recent`. rloc16 (field 2), child (13) and full Thread device (11) say where it is
    attached now. Read it with heard_of()."""
    out = {}
    for nid, v in thread.items():
        m = v.get("meta") or {}
        if m.get("available") is False or v.get("node", {}).get("available") is False:
            continue
        read = live.stamp(nid, "0/53/7") if live else None
        if read is None:
            continue
        for nb in v["attrs"].get("0/53/7") or []:
            if not isinstance(nb, dict) or nb.get("0") is None or not isinstance(nb.get("1"), (int, float)):
                continue
            try:
                ext = int(nb["0"])
            except (TypeError, ValueError):
                continue
            ago = nb["1"] + max(0, now - read)
            if ago <= recent and (ext not in out or ago < out[ext]["ago_s"]):
                rloc = nb.get("2")
                out[ext] = {"by": v["name"], "by_id": nid, "ago_s": round(ago), "rssi": nb_rssi(nb),
                            "rloc16": int(rloc) if isinstance(rloc, (int, float)) else None,
                            "child": bool(nb.get("13")), "ftd": bool(nb.get("11")), "rx_on": nb.get("10") is not False,
                            "fuzzy": isinstance(nb["0"], float)}
    return out


def heard_of(hm, ext):
    """Entry of heard_map for an extended address (exact, or within FUZZY_EXT for one read as a float)."""
    if ext is None:
        return None
    if ext in hm:
        return hm[ext]
    near = [(abs(k - ext), k) for k, e in hm.items() if e.get("fuzzy") and abs(k - ext) <= FUZZY_EXT]
    return hm[min(near)[1]] if near else None


def nb_rssi(nb):
    """Signal of a neighbor entry: average RSSI (field 6), or the last RSSI (field 7) when
    the average is implausible — some firmwares report e.g. -21dBm for a link heard at -77."""
    avg, last = num(nb.get("6")), num(nb.get("7"))
    if avg is None or avg > RSSI_PLAUSIBLE_MAX:
        return last if last is not None and last <= RSSI_PLAUSIBLE_MAX else None
    return avg


RSSI_PLAUSIBLE_MAX = -30   # dBm: a Thread link stronger than this is a reporting error


def ext_of(attrs):
    """Thread extended address of a node (General Diagnostics network interfaces)."""
    for itf in attrs.get("0/51/0") or []:
        if not isinstance(itf, dict):
            continue
        if itf.get("7") == 4 or (itf.get("0") is not None and itf.get("0") == attrs.get("0/53/2")):
            try:
                raw = base64.b64decode(itf.get("4") or "")
            except Exception:  # noqa: BLE001
                continue
            if len(raw) == 8:
                return int.from_bytes(raw, "big")
    return None


BATTERY_LOW = 20   # % : below this, "change the batteries"


def identity_of(attrs):
    """What a device says of itself, for the node panel (never in the report): serial number
    (optional in Matter), unique id and hardware address (a device may change those two at a
    factory reset), firmware version."""
    hw = None
    for itf in attrs.get("0/51/0") or []:
        raw = itf.get("4") if isinstance(itf, dict) else None
        if raw:
            try:
                hw = ":".join(f"{x:02X}" for x in base64.b64decode(raw))
            except Exception:  # noqa: BLE001 - shown as received
                hw = str(raw)
            break
    version = attrs.get("0/40/10")
    return {"serial": attrs.get("0/40/15") or None, "unique_id": attrs.get("0/40/18") or None, "hw_address": hw,
            "firmware": str(version) if version not in (None, "") else None}


def battery_of(attrs):
    """(percent, level) from the Power Source cluster: BatPercentRemaining (x/47/12, in half
    percent) and BatChargeLevel (x/47/14: 0 ok, 1 warning, 2 critical)."""
    pct = lvl = None
    for k, v in attrs.items():
        parts = k.split("/")
        if len(parts) != 3 or parts[1] != "47":
            continue
        if parts[2] == "12" and isinstance(v, (int, float)):
            pct = round(v / 2)
        elif parts[2] == "14" and isinstance(v, int):
            lvl = v
    return pct, lvl


def is_thread(attrs):
    """Thread interface in General Diagnostics, even without the Thread diagnostics cluster
    (some devices, e.g. locks, do not expose it)."""
    return any(isinstance(i, dict) and i.get("7") == 4 for i in attrs.get("0/51/0") or [])


def is_router_role(role):
    return role in (5, 6)


def rloc_of(attrs):
    """RLOC16 of a node, read from its mesh-local RLOC address (…:0:ff:fe00:RLOC16).

    The address list may still hold an old RLOC address (e.g. a child that became a
    router): when there are several, the one that matches the role of the node is kept."""
    found = []
    for itf in attrs.get("0/51/0") or []:
        if not isinstance(itf, dict) or itf.get("7") != 4:
            continue
        for addr in itf.get("6") or []:
            try:
                raw = base64.b64decode(addr)
            except Exception:  # noqa: BLE001
                continue
            if len(raw) == 16 and raw[8:14] == b"\x00\x00\x00\xff\xfe\x00":
                rloc = int.from_bytes(raw[14:16], "big")
                if rloc < 0xFC00 and rloc not in found:   # 0xFCxx: anycast locators, not a node
                    found.append(rloc)
    if not found:
        return None
    role = attrs.get("0/53/1")
    if role in (2, 3, 4, 5, 6):
        router = is_router_role(role)
        for rloc in found:
            if router == (not rloc & 0x3FF):
                return rloc
    return found[0]


def fed_parent(attrs):
    """Router id of the parent of a full end device (REED, FED), from its route table, or None.
    Such a child keeps radio links with the routers around it, like a router, but routes
    nothing itself: every route has its parent as next hop. A router never has one next hop
    for everything: its own entry has none, and it never routes through itself."""
    if attrs.get("0/53/1") in (2, 3):
        return None   # minimal end devices have no routes
    routes = [rt for rt in attrs.get("0/53/8") or [] if isinstance(rt, dict) and rt.get("2") is not None]
    if len(routes) < 2:
        return None
    hops = [rt.get("3") for rt in routes]
    parent = max(set(hops), key=hops.count)
    if parent in (None, 63):
        return None
    if sum(1 for rt in routes if rt["2"] == parent) != 1:
        return None
    if any(rt.get("3") != parent for rt in routes if rt["2"] != parent):
        return None
    return parent


def parent_unlinked(attrs, rid):
    """True when the route table of a node says it has no link with the router `rid` taken as
    its parent: no link quality either way, link not established, and reached through another
    router. Read in the middle of a parent change: that parent is not shown."""
    for rt in attrs.get("0/53/8") or []:
        if isinstance(rt, dict) and rt.get("2") == rid:
            return not rt.get("5") and not rt.get("6") and not rt.get("9") and rt.get("3") not in (None, 63, rid)
    return False


def router_of(attrs, rloc):
    """True for a router. The reported role and the RLOC16 can each be out of date:
    when they agree (or only one is known) it is that one; when they disagree, the
    neighbor table decides (an end device only has a link with its parent)."""
    role = attrs.get("0/53/1")
    by_role = is_router_role(role) if role in (2, 3, 4, 5, 6) else None
    by_rloc = (not rloc & 0x3FF) if rloc is not None else None
    if by_rloc is not True and fed_parent(attrs) is not None:
        return False   # links with several routers, but everything goes through its parent: a child
    nbs = [nb for nb in attrs.get("0/53/7") or [] if isinstance(nb, dict)]
    if by_rloc is None and nbs:
        # no RLOC16 published: a node with children, or with established links to several
        # routers, is a router whatever its (possibly stale) reported role
        if any(nb.get("13") for nb in nbs):
            return True
        routers = [nb for nb in nbs if nb.get("5") and nb.get("2") is not None and not nb["2"] & 0x3FF]
        if len(routers) >= 2:
            return True
    if by_rloc is False and nbs and role not in (2, 3):   # never for (sleepy) end devices: their table is not refreshed
        # said to be a child, but its (fresh) neighbor table has no link with that parent and
        # established links with several routers: the role and the address are out of date
        prloc = rloc & 0xFC00
        routers = [nb for nb in nbs if nb.get("5") and nb.get("2") is not None and not nb["2"] & 0x3FF]
        if not any(nb.get("2") == prloc for nb in nbs) and len(routers) >= 2:
            return True
    if by_role is None or by_rloc is None or by_role == by_rloc:
        return by_role if by_role is not None else bool(by_rloc)
    links = [nb for nb in attrs.get("0/53/7") or [] if isinstance(nb, dict) and (nb.get("5") or nb.get("13"))]
    return len(links) >= 2


def find_parents(thread, labels, used=None, learned=None):
    """Parent of every child node, with the weakest direction of their link.

    thread: node hex -> {"name", "attrs"}; labels: extended address -> name
    (Matter nodes and border routers). Returns (parents, rlocs):
    parents: node hex -> (parent name, rssi, lqi, stable key of the parent); rlocs: node hex -> RLOC16.
    A link only works as well as its weakest direction: rssi and lqi are the lowest of what
    the child hears from its parent and what the parent hears from the child (one direction
    only when the parent is a border router: it is not a Matter node, its table cannot be read).

    1. RLOC16: a child's RLOC16 is its parent's router RLOC16 plus a child id
       (rloc & 0x03FF != 0), so the parent is the router with rloc & 0xFC00.
       Works when the parent is a border router (not a Matter node).
    2. Otherwise the neighbor entry flagged "is child" in the parent's table.
    3. Otherwise the only neighbor of an end device.
    4. Otherwise what Thread Anchor learned of the child (learned: node hex -> {"rloc16", "parent",
       "rssi", "lqi", "t"}, from thread_anchor/children): its parent router, often a border router
       whose tables cannot be read (no radio traffic of our own). Its link time is "t".
    A router (see router_of) has no parent.
    used, when given, receives for every child the tables its link was taken from, as
    (node hex, attribute path): the link is as old as the oldest of them.
    """
    used = {} if used is None else used
    by_name = {v["name"]: k for k, v in thread.items()}
    rlocs = {nid: rloc_of(v["attrs"]) for nid, v in thread.items()}
    router = {nid: router_of(v["attrs"], rlocs[nid]) for nid, v in thread.items()}
    rloc_ext = {}   # RLOC16 of routers -> extended address, from every table of the mesh
    for v in thread.values():
        for nb in v["attrs"].get("0/53/7") or []:
            if isinstance(nb, dict) and nb.get("2") is not None and nb.get("0") and not (nb["2"] & 0x3FF):
                rloc_ext.setdefault(nb["2"], nb["0"])
        for rt in v["attrs"].get("0/53/8") or []:
            if isinstance(rt, dict) and rt.get("0") and rt.get("1") is not None:
                rloc_ext.setdefault(rt["1"], rt["0"])
    parents = {}
    for nid, v in thread.items():
        nbs = [nb for nb in v["attrs"].get("0/53/7") or [] if isinstance(nb, dict)]
        rloc = rlocs.get(nid)
        fed = fed_parent(v["attrs"]) if not router[nid] else None   # full end device: its route table names its parent
        if fed is not None and parent_unlinked(v["attrs"], fed):
            continue   # its tables contradict each other (parent change under way): no parent shown
        if not router[nid] and (fed is not None or (rloc is not None and rloc & 0x3FF)):
            prloc = fed << 10 if fed is not None else rloc & 0xFC00
            own = [nb for nb in nbs if nb.get("2") == prloc]
            ext = own[0].get("0") if own else rloc_ext.get(prloc)
            name = match(ext, labels) if ext else None
            name = name or f"router {prloc >> 10} (0x{prloc:04x})"
            # link quality: the entry of the parent in the neighbor table (0 included: measured on
            # an established link), and in and out from the route table of a full end device; the
            # route table of a (sleepy) end device is not kept up to date by the node: never used
            rt = next((x for x in v["attrs"].get("0/53/8") or [] if isinstance(x, dict) and x.get("2") == prloc >> 10), {})
            q_own = own[0].get("5") if own else None
            q_rt = lowest(rt.get("5"), rt.get("6")) if v["attrs"].get("0/53/1") not in (2, 3) else None
            parents[nid] = (name, nb_rssi(own[0]) if own else None, min_known(q_own, q_rt), ext or prloc)
            used[nid] = {(nid, "0/53/7"), (nid, "0/51/0")} | ({(nid, "0/53/8")} if fed is not None or q_rt is not None else set())
    for nid, v in thread.items():   # seen from the parent side
        for nb in v["attrs"].get("0/53/7") or []:
            if isinstance(nb, dict) and nb.get("13"):
                child = by_name.get(match(nb.get("0"), labels))
                if not child or router[child]:
                    continue   # router since: stale entry
                cur = parents.get(child)
                if cur is None or cur[0] == v["name"] or cur[0].startswith("router "):
                    # weakest of the two directions (cur: what the child hears from this parent)
                    parents[child] = (v["name"], lowest(nb_rssi(nb), cur[1] if cur else None),
                                      min_known(nb.get("5"), cur[2] if cur else None), ext_of(v["attrs"]) or nid)
                    used[child] = (used.get(child) or set()) | {(nid, "0/53/7")}
    for nid, v in thread.items():   # an end device only keeps its parent in its table
        if nid in parents or v["attrs"].get("0/53/1") not in (2, 3):
            continue
        nbs = [nb for nb in v["attrs"].get("0/53/7") or [] if isinstance(nb, dict) and nb_rssi(nb) is not None]
        if len(nbs) == 1:
            parents[nid] = (match(nbs[0].get("0"), labels) or f"0x{(nbs[0].get('2') or 0):04x}",
                            nb_rssi(nbs[0]), nbs[0].get("5"), nbs[0].get("0"))
            used[nid] = {(nid, "0/53/7")}
    for nid, e in (learned or {}).items():   # what Thread Anchor learned in its searches
        if nid in parents or nid not in thread or router.get(nid) or not e:
            continue
        prloc = e["parent"] if e.get("parent") is not None else e["rloc16"] & 0xFC00
        ext = rloc_ext.get(prloc)
        own = [nb for nb in thread[nid]["attrs"].get("0/53/7") or [] if isinstance(nb, dict) and nb.get("2") == prloc]
        name = (match(ext, labels) if ext else None) or f"router {prloc >> 10} (0x{prloc:04x})"
        # the signal: what Thread Anchor gives, else the child's own entry of that parent when it has one
        rssi = e.get("rssi") if e.get("rssi") is not None else (nb_rssi(own[0]) if own else None)
        lqi = e.get("lqi") if e.get("lqi") is not None else (own[0].get("5") if own else None)
        parents[nid] = (name, rssi, lqi, ext or prloc)
        used[nid] = {("thread_anchor", e.get("t"))}
        if rlocs.get(nid) is None:
            rlocs[nid] = e["rloc16"]
    for nid in [k for k in parents if router[k]]:
        del parents[nid]   # a router has no parent (stale "is child" entry in a neighbor table)
    return parents, rlocs


def alt_routers(attrs, hop, own, labels, br_names, by_name, routes):
    """Routers a router hears well besides its first hop, each with a route to a border router:
    neighbors (0/53/7) with a router RLOC16, not a child, link quality 2 or 3 and not weak, named,
    and either a border router or a node whose route is known. None when the node gives no neighbor
    table: nothing can be said (the advice stays as it was)."""
    nbs = attrs.get("0/53/7")
    if not isinstance(nbs, list) or not nbs:
        return None
    out = set()
    for nb in nbs:
        if not isinstance(nb, dict) or nb.get("2") is None or nb["2"] & 0x3FF or nb.get("13"):
            continue
        if (nb.get("5") or 0) < 2 or weak_link(nb_rssi(nb), nb.get("5")):
            continue
        name = match(nb.get("0"), labels)
        if name and name not in (hop, own) and (name in br_names or by_name.get(name) in routes):
            out.add(name)
    return sorted(out)


LQ_COST = {3: 1, 2: 2, 1: 4}   # Thread: cost of a direct link from its link quality


def link_cost(e):
    """Cost of a direct link, from the link quality in both directions of a route table entry (Thread)."""
    if not e:
        return None
    lq = min(e.get("5") or 0, e.get("6") or 0)
    return LQ_COST.get(lq) if e.get("9") or lq else None


def alt_cost(attrs, alt, labels, br_names, by_name, routes):
    """Lowest cost of a path to a border router through one of the routers `alt` (names), as Thread
    counts it: the direct link to that router (route table of the node) plus its own cost to a
    border router (0 when it is one). None when it cannot be computed for any of them."""
    best = None
    for rt in attrs.get("0/53/8") or []:
        if not isinstance(rt, dict):
            continue
        name = match(rt.get("0"), labels)
        if name not in (alt or ()):
            continue
        first = link_cost(rt)
        rest = 0 if name in br_names else (routes.get(by_name.get(name)) or {}).get("cost")
        if first is None or rest is None:
            continue
        if best is None or first + rest < best:
            best = first + rest
    return best


def hop_links(thread, routes, parents, rlocs, used=None):
    """Link every router really sends through: the first hop of its route to the border
    router. Returns node hex -> (name, rssi, lqi, directions), weakest direction of the link: what
    the router hears from the hop, what the hop hears from it (when the hop is a Matter node),
    and the link quality in and out of its route table. No route known: no link shown.
    The 4th item keeps each direction apart (None: not given by any table): "lqi_in" / "rssi_in",
    what the router hears from the hop (its neighbor table, LinkQualityIn of its route table);
    "lqi_out" / "rssi_out", what the hop hears from it (LinkQualityOut of its route table, which
    the hop announces, and the neighbor table of the hop when it is a Matter node).
    used: as in find_parents, the tables each link was taken from."""
    by_name = {v["name"]: k for k, v in thread.items()}
    out = {}
    used = {} if used is None else used
    for nid, r in routes.items():
        hop = r.get("hop_rid")
        if nid in parents or hop is None or nid not in thread:
            continue
        a = thread[nid]["attrs"]
        name = r.get("via") or r.get("br")
        rssi_in = lqi_in = rssi_out = lqi_out = None
        for nb in a.get("0/53/7") or []:
            if isinstance(nb, dict) and nb.get("2") is not None and nb["2"] >> 10 == hop and not nb["2"] & 0x3FF:
                rssi_in, lqi_in = nb_rssi(nb), nb.get("5")
                break
        for rt in a.get("0/53/8") or []:
            if isinstance(rt, dict) and rt.get("2") == hop:
                lqi_in, lqi_out = lowest(lqi_in, rt.get("5")), lowest(rt.get("6"))
                break
        peer, rloc, ext = by_name.get(name), rlocs.get(nid), ext_of(a)
        for nb in (thread[peer]["attrs"].get("0/53/7") or []) if peer and peer != nid else []:
            if not isinstance(nb, dict):
                continue
            if (rloc is not None and nb.get("2") == rloc) or \
                    (ext is not None and nb.get("0") is not None and abs(nb["0"] - ext) <= 4096):
                rssi_out, lqi_out = nb_rssi(nb), lowest(lqi_out, nb.get("5"))
                used[nid] = {(peer, "0/53/7")}
                break
        rssi, lqi = lowest(rssi_in, rssi_out), lowest(lqi_in, lqi_out)
        if rssi is not None or lqi:
            out[nid] = (name, rssi, lqi, {"lqi_in": lqi_in, "rssi_in": rssi_in, "lqi_out": lqi_out, "rssi_out": rssi_out})
            used[nid] = (used.get(nid) or set()) | {(nid, "0/53/7"), (nid, "0/53/8")}
    return out


def routes_to_br(thread, labels, br_exts, rlocs, parents):
    """Path of every node to the nearest border router, from the route tables (0/53/8).

    Each entry of a router's route table gives, for a destination router, the next
    hop (router id) and the path cost. The nearest border router is the one with the
    lowest cost; its traffic towards Home Assistant most likely leaves the mesh there.
    An end device goes through its parent. Returns node hex -> {"br", "via", "cost"}
    ("via" None: direct link)."""
    id_ext = {}   # router id -> extended address, from every route and neighbor table
    for v in thread.values():
        for rt in v["attrs"].get("0/53/8") or []:
            if isinstance(rt, dict) and rt.get("0") and rt.get("2") is not None:
                id_ext.setdefault(rt["2"], rt["0"])
        for nb in v["attrs"].get("0/53/7") or []:
            if isinstance(nb, dict) and nb.get("0") and nb.get("2") is not None and not nb["2"] & 0x3FF:
                id_ext.setdefault(nb["2"] >> 10, nb["0"])
    br_names = {labels[x] for x in br_exts if x in labels}
    name_of = lambda rid: match(id_ext.get(rid), labels) or f"router {rid}"
    out = {}
    tables = {nid: {rt["2"]: rt for rt in v["attrs"].get("0/53/8") or []
                    if isinstance(rt, dict) and rt.get("2") is not None} for nid, v in thread.items()}
    rid_node = {}   # router id -> node hex (Matter routers)
    for nid, v in thread.items():
        rloc = rlocs.get(nid)
        if rloc is not None and not rloc & 0x3FF:
            rid_node[rloc >> 10] = nid
    for rid, ext in id_ext.items():
        name = match(ext, labels)
        for nid, v in thread.items():
            if v["name"] == name:
                rid_node.setdefault(rid, nid)

    def walk(first, dest, origin):
        """Routers crossed from the next hop `first` to the border router `dest`, following
        the next hop announced by each router. Returns (names, complete). Route tables are
        read at different times: a hop that leads back to the origin or to a router already
        crossed is a loop between an old and a new table, and the rest of the path is unknown."""
        path, hop = [], first
        while hop is not None and len(path) < 12:
            if hop in (63, dest):
                break
            if name_of(hop) == origin or name_of(hop) in path:
                return path, False
            if name_of(hop) in br_names:
                break   # reached a border router (by another router id than expected): the path ends here
            path.append(name_of(hop))
            node = rid_node.get(hop)
            entry = tables.get(node, {}).get(dest) if node else None
            if not entry:
                return path, False   # not a Matter node or no route table: the rest is unknown
            nxt = entry.get("3")
            hop = None if nxt in (None, 63, dest) else nxt
        return path, True

    for nid, v in thread.items():
        if nid in parents:
            continue   # an end device sends through its parent (its own route table is stale)
        table = tables[nid]
        best = None
        for rid, rt in table.items():
            dest = match(rt.get("0") or id_ext.get(rid), labels)
            if dest not in br_names:
                continue
            # PathCost is the cost from the next hop onwards: add the link to the next hop
            options = []
            direct = link_cost(rt)
            if direct is not None:
                options.append((direct, None))
            hop = rt.get("3")
            if hop not in (None, 63, rid) and rt.get("4") is not None:
                first = link_cost(table.get(hop))
                # link quality to the next hop not published: count it as one good hop
                options.append((rt["4"] + (first if first is not None else 1), hop))
            for cost, via in options:
                if cost < 16 and (best is None or cost < best[1]):
                    best = (dest, cost, via, rid)
        if best:
            path, complete = walk(best[2], best[3], v["name"]) if best[2] is not None else ([], True)
            out[nid] = {"br": best[0], "via": name_of(best[2]) if best[2] is not None else None, "cost": best[1],
                        "hop_rid": best[2] if best[2] is not None else best[3],   # router id of the first hop
                        "path": path, "hops": len(path) + 1, "complete": complete}
    by_name = {v["name"]: k for k, v in thread.items()}
    for nid, p in parents.items():   # end devices: their parent, then the parent's path
        if p[0] in br_names:
            out[nid] = {"br": p[0], "via": None, "cost": 0, "parent": p[0], "path": [], "hops": 1, "complete": True}
        elif by_name.get(p[0]) in out:
            r = out[by_name[p[0]]]
            out[nid] = {"br": r["br"], "via": r["via"], "cost": r["cost"], "parent": p[0],
                        "path": [p[0]] + r["path"], "hops": r["hops"] + 1, "complete": r["complete"]}
    return out


def match(ext, table):
    """The Matter Server may round 64-bit integers (JSON): allow a small tolerance."""
    if ext is None:
        return None
    if ext in table:
        return table[ext]
    for k, v in table.items():
        if abs(k - ext) <= 4096:
            return v
    return None


RESTART_GRACE_S = 300    # nodes taken down by a restart: no card of their own during 5 min

class NodeTable:
    def __init__(self, watch, healer, radio, live, advisor):
        self.w, self.h, self.radio, self.live, self.advisor = watch, healer, radio, live, advisor
        self.lock = threading.Lock()
        self.parents = {}     # node hex -> {"parent", "rssi", "since", "prev", "prev_rssi"}
        self.cache = None
        self.cache_t = 0
        self._restart_ids = (None, set())   # restart read in the Supervisor log -> nodes it took down

    # ---------------------------------------------------------- data
    def _nodes(self):
        if self.live.connected:
            return self.live.snapshot()
        nodes = self.h.matter_command("get_nodes", {}, timeout=120)
        if not isinstance(nodes, list):
            raise RuntimeError("unexpected get_nodes answer")
        return [{**n, "last": None, "radio": None} for n in nodes]

    def build(self):
        now = time.time()
        nodes = self._nodes()
        with self.h.lock:
            meta = {k: dict(n) for k, n in self.h.nodes.items()}
        with self.w.lock:
            labels = {b["xa"]: self.w.br_display(b) for b in self.w.br.values() if b.get("xa") is not None}
        thread, other = {}, {}
        for node in nodes:
            attrs = node.get("attributes") or {}
            if attrs.get("0/53/1") is None and not is_thread(attrs):
                net = "wifi" if any(k.startswith("0/54/") for k in attrs) else \
                    "ethernet" if any(k.startswith("0/55/") for k in attrs) else None
                if net:   # Matter over Wi-Fi or Ethernet (not interviewed yet: skipped)
                    nid = f"{int(node['node_id']):016X}"
                    m = meta.get(nid, {})
                    other[nid] = {"node": node, "attrs": attrs, "meta": m, "net": net,
                                  "name": m.get("name") or f"0x{nid.lstrip('0') or '0'}"}
                continue
            nid = f"{int(node['node_id']):016X}"
            m = meta.get(nid, {})
            thread[nid] = {"node": node, "attrs": attrs, "meta": m,
                           "name": m.get("name") or f"0x{nid.lstrip('0') or '0'}"}
            ext = ext_of(attrs)
            if ext is not None:
                labels[ext] = thread[nid]["name"]
        src_p, src_h = {}, {}   # node hex -> tables its link was taken from
        anchor = getattr(self.w, "anchor", None)
        learned = {}
        if anchor is not None and getattr(anchor, "children", None):
            for nid, v in thread.items():
                e = anchor.child(ext_of(v["attrs"]), now)
                if e:
                    learned[nid] = e
        parent_of, rlocs = find_parents(thread, labels, src_p, learned)
        with self.w.lock:
            br_exts = [b["xa"] for b in self.w.br.values() if b.get("xa") is not None]
        try:
            routes = routes_to_br(thread, labels, br_exts, rlocs, parent_of)
        except Exception as err:  # noqa: BLE001 - never break the table for this extra
            LOG.debug("route to border router: %s", err)
            routes = {}
        # a router has no parent: the link shown is the one it really sends through
        best = hop_links(thread, routes, parent_of, rlocs, src_h)
        br_names = {labels[x] for x in br_exts if x in labels}
        by_name_all = {v["name"]: k for k, v in thread.items()}
        named = bool(meta)
        ml = getattr(self.w, "matterlog", None)

        def given(pairs):
            """When the nodes gave these values: the oldest time, None if one is not known."""
            # ("thread_anchor", time): a parent learned by Thread Anchor, given at that time
            times = [path if k == "thread_anchor" else self.live.stamp(k, path) for k, path in pairs]
            return min(times) if times and None not in times else None

        def is_old(when):
            return when is None or now - when > OLD_S
        q = getattr(self, "quality", None)
        leader = None
        if self.radio and self.radio.leader_key and time.time() - self.radio.leader_t < 2400:
            leader = self.radio.leader_name   # Home Assistant names loaded: parent history can start
        ref_snap = (self.radio.reference(now, min_age=3600) or {}) if self.radio else {}
        ref, ref_t = ref_snap.get("nodes", {}), ref_snap.get("t")
        # all hearings, once ("heard" below is another, local list: the candidate parents of a child)
        heard_all = heard_map(thread, self.live, now)
        rows = []
        for nid, v in thread.items():
            a, m = v["attrs"], v["meta"]
            role = a.get("0/53/1")
            rloc = rlocs.get(nid)
            hb = heard_of(heard_all, ext_of(a))
            seen = self.last_heard()
            if hb:
                seen[nid] = (now - hb["ago_s"], {k: hb.get(k) for k in ("by", "by_id", "rssi", "ago_s")})
            elif nid in seen and now - seen[nid][0] <= ALIVE_RECENT_S and m.get("available") is False:
                # not in a fresh neighbor table now (it may be attaching again, with a new RLOC16):
                # heard within the hour all the same, so alive. Its old place is not shown as current
                at, old = seen[nid]
                hb = dict(old, ago_s=round(now - at), rloc16=None, child=False, old=True)
            if hb and hb.get("rloc16") is not None and (rloc is None or m.get("available") is False):
                # where a neighbor that answers sees it now (the cached values of an unavailable
                # node are old): its RLOC16, and a child is not a router
                rloc = hb["rloc16"]
                if hb["child"]:
                    role = 4 if hb["ftd"] else 3 if hb["rx_on"] else 2
            if hb and hb.get("child") and role in (4, 3, 2) and rloc is not None and m.get("available") is False:
                pass   # keep the child role found above (router_of would read the old route table)
            elif role in (2, 3, 4, 5, 6) or rloc is not None:
                if router_of(a, rloc):
                    role = role if role in (5, 6) else 5
                else:
                    role = role if role in (2, 3, 4) else 4
            # the leader found by asking the mesh (cached roles are not updated by the Matter Server)
            if leader is not None:
                if self.radio.leader_key == f"node:{nid}" or v["name"] == leader:
                    role = 6
                elif role == 6:
                    role = 5
            bl = best.get(nid)
            bat = battery_of(a) if m.get("battery") or any(k.split("/")[1:2] == ["47"] for k in a) else (None, None)
            low = (bat[0] is not None and bat[0] < BATTERY_LOW) or bat[1] == 2
            bat_short = t("Change the batteries") if low and m.get("battery") else None
            # parent and its history
            p = parent_of.get(nid)
            hist = self.parents.get(nid)
            if p and named:
                # compared by a stable key (extended address), not by the name shown
                if hist is None:
                    hist = self.parents[nid] = {"key": p[3], "parent": p[0], "rssi": p[1], "since": None,
                                                "prev": None, "prev_rssi": None}
                elif hist["key"] != p[3]:
                    hist.update({"prev": hist["parent"], "prev_rssi": hist["rssi"], "since": now, "key": p[3]})
                hist["parent"], hist["rssi"] = p[0], p[1]
            # a full end device hears routers other than its parent: the best of them is a
            # proof that a better parent exists (advice)
            cand = None
            if p and role in (2, 3, 4):
                heard = [(nb.get("5") or 0, nb_rssi(nb) if nb_rssi(nb) is not None else -200, match(nb.get("0"), labels))
                         for nb in a.get("0/53/7") or [] if isinstance(nb, dict) and nb.get("2") is not None
                         and not nb["2"] & 0x3FF and not nb.get("13")]
                heard = [h for h in heard if h[2] and h[2] != p[0] and h[0] >= 3]
                if heard:
                    q, rssi_c, name_c = max(heard)
                    cand = (name_c, rssi_c if rssi_c > -200 else None, q)
            new_parent = None
            if p and hist and hist.get("since") and now - hist["since"] <= NEW_PARENT_S and hist.get("prev"):
                new_parent = {"before": hist["prev"], "before_rssi": hist["prev_rssi"], "at": hist["since"]}
            # neighbors
            nbs = [nb for nb in a.get("0/53/7") or [] if isinstance(nb, dict) and (nb.get("5") or nb.get("13"))]
            weak = [nb for nb in nbs if weak_link(nb_rssi(nb), nb.get("5"))]
            # a router whose first hop is weak: the other routers it hears well and that have a route
            # to a border router (advice: then no router is missing). None: no neighbor table to
            # read, the advice stays as it was (a real case of a missing router is never hidden)
            alt = alt_routers(a, bl[0], v["name"], labels, br_names, by_name_all, routes) if bl and not p else None
            # cost of the best path through them, as Thread counts it (None: cannot be computed)
            via_alt = alt_cost(a, alt, labels, br_names, by_name_all, routes) if alt else None
            # instability over 24h (difference with the survey of about 24h ago)
            old = ref.get(nid)
            uptime, reboots = a.get("0/51/2"), num(a.get("0/51/1"))

            def own(key, nid=nid):
                # the value of 24h ago must be the node's own too: one taken from the Matter Server
                # cache can be days old, and the difference would count all those days
                known = self.live.known_since(nid, COUNTERS[key])
                return known is not None and ref_t is not None and ref_t >= known
            diff, _ = counter_deltas({key: a.get(path) for key, path in COUNTERS.items()}, (old or {}).get("c"),
                                     own, reboots, (old or {}).get("r"))
            reb_24 = None
            if old and reboots is not None and num(old.get("r")) is not None:
                reb_24 = max(0, reboots - old["r"])
            d24, d7, down7 = self.h.node_outages(nid)
            src = self.live.source(nid)
            up_read = self.quality.uptime(nid) if getattr(self, "quality", None) else None
            if up_read is not None:
                uptime = up_read
            q = getattr(self, "quality", None)
            rtt_last, rtt_avg, rtt_fail = q.response(nid) if q else (None, None, False)
            avail = m.get("available")
            if avail is None:
                avail = v["node"].get("available") is not False
            # when the node gave what is shown: the link (and the route, which starts with it), the
            # counters, the uptime, the response time
            link_t = given(src_p[nid]) if p and nid in src_p else given(src_h[nid]) if bl and nid in src_h else None
            cnt_t = given([(nid, path) for path in COUNTERS.values()])
            rtt_t, up_t = q.read_times(nid) if q else (None, None)
            if up_read is None:
                up_t = self.live.stamp(nid, "0/51/2")
            rows.append({
                "network": "thread",
                "server": ml.node(nid, now) if ml else None,   # what the Matter Server log says of the node (24h)
                "ping_ok": (self.h.nodes.get(nid) or {}).get("last_ping_ok") if self.h else None,
                "link_t": link_t, "link_old": bool(p or bl) and is_old(link_t),
                "counters_t": cnt_t, "counters_old": is_old(cnt_t),
                "uptime_t": up_t, "uptime_old": uptime is not None and is_old(up_t),
                "rtt_t": rtt_t, "rtt_old": rtt_last is not None and is_old(rtt_t),
                "id": f"0x{nid.lstrip('0') or '0'}", "name": v["name"], "area": m.get("area") or "",
                "floor": m.get("floor") or "", "model": m.get("model") or "",
                "battery": bool(m.get("battery")), "available": bool(avail), "added": v["node"].get("date_commissioned"), **identity_of(a),
                "since": m.get("since") if not avail else None,
                "role": ROLE.get(role, str(role)) if role is not None else None,
                # no parent in its own (frozen) tables: the neighbor that has it as a child
                "parent": p[0] if p else hb["by"] if hb and hb.get("child") else None,
                "rssi": p[1] if p else hb["rssi"] if hb and hb.get("child") else None, "lqi": p[2] if p else None,
                "new_parent": new_parent,
                "rloc16": f"0x{rloc:04x}" if rloc is not None else None,
                "best_link": bl[0] if bl else None, "best_rssi": bl[1] if bl else None, "best_lqi": bl[2] if bl else None,
                # each direction of that link apart (None: not given), to say which one is weak
                "best_dirs": bl[3] if bl and len(bl) > 3 else None,
                # routers it hears well besides that hop, with a route to a border router (None: unknown),
                # and the lowest cost of a path through them
                "hop_alts": alt, "hop_alt_cost": via_alt,
                "route": routes.get(nid),
                "neighbors": len(nbs), "weak": len(weak),
                "detaches_24h": diff["detached"], "parent_changes_24h": diff["parent_changes"],
                "partition_changes_24h": diff["partition_changes"],
                "outages_24h": d24, "outages_7d": d7, "downtime_7d_min": int(down7 // 60),
                "reboots": reboots, "reboots_24h": reb_24,
                "boot_reason": BOOT_REASON.get(num(a.get("0/51/4")), num(a.get("0/51/4"))),
                "uptime_h": round(uptime / 3600, 1) if isinstance(uptime, (int, float)) else None,
                "uptime_s": round(uptime) if isinstance(uptime, (int, float)) else None,
                "battery_pct": bat[0], "battery_level": bat[1],
                "advice": None, "advice_level": None, "advice_detail": None, "advice_more": None, "advice_tip": None,   # filled by advise()
                "_bat": bat_short, "_cand": cand, "_alt": alt,
                "contact_src": src[0], "active_gap_max_s": src[1], "since_active_s": src[2], **self._silence(nid, bool(avail)),
                "rtt_ms": rtt_last, "rtt_avg_ms": rtt_avg, "rtt_fail": rtt_fail,
                "last_report": v["node"].get("last"), "last_radio": v["node"].get("radio"),
                "search": self.w.reattach.result_of(nid) if getattr(self.w, "reattach", None) else None,
                "attempt": self.w.reattach.attempt_of(nid) if hasattr(getattr(self.w, "reattach", None), "attempt_of") else None,
                # unavailable and still on an OMR prefix the border routers left: unreachable
                "stale_prefix": self.w.stale_prefix(nid, thread=True) if not avail and hasattr(self.w, "stale_prefix") else None,
                # unavailable but still in the neighbor table of a node that answers: it is alive
                "heard_by": hb if not avail else None,
                # prefix of its own mDNS record (what the Matter Server finds after a reconnection),
                # and an announcement in its place kept until that record is right again
                "announced_prefix": (getattr(self.w, "matter", {}).get(nid) or {}).get("prefix"),
                "held": nid in (getattr(self.w, "proxy_holds", None) or {}),
            })
        for nid, v in other.items():
            rows.append(self._other_row(nid, v))
        for gone in set(self.parents) - set(thread):
            del self.parents[gone]
        self.save_last_heard(now)
        return rows

    MAC_TEMPLATE = ("{% set ns = namespace(s=[], o=[]) %}{% for st in states %}{% set d = device_id(st.entity_id) %}"
                    "{% if d and d not in ns.s %}{% set ns.s = ns.s + [d] %}{% for c in device_attr(d, 'connections') or [] %}"
                    "{% if c[0] == 'mac' %}{% set ns.o = ns.o + [[c[1], device_attr(d, 'name_by_user') or device_attr(d, 'name')]] %}"
                    "{% endif %}{% endfor %}{% endif %}{% endfor %}{{ ns.o | tojson }}")

    def _macs(self):
        """MAC address -> device name, from the Home Assistant device registry (cached 10 min)."""
        now = time.time()
        if now - getattr(self, "_macs_t", 0) > 600:
            self._macs_t = now
            try:
                raw = self.h.render_template(self.MAC_TEMPLATE)
                self._macs_v = {bytes.fromhex(m.replace(":", "").replace("-", "")): n
                                for m, n in json.loads(raw or "[]") if m and n and len(m.replace(":", "").replace("-", "")) == 12}
            except Exception as err:  # noqa: BLE001
                LOG.debug("MAC addresses: %s", err)
                self._macs_v = getattr(self, "_macs_v", {})
        return getattr(self, "_macs_v", {})

    def _silence(self, nid, available):
        """Usual rhythm of the node and, when it has been silent for much longer than usual,
        for how long: an early sign that it lost power, minutes before the Matter Server
        declares it unavailable. Only with passive contact (every packet is seen), and not
        while the silence can come from our side (start, reconnection, mass outage)."""
        usual, since = self.live.rhythm(nid)
        out = {"rhythm_s": usual, "silent_limit_s": None, "silent_s": None}
        if usual is None:
            return out
        limit = out["silent_limit_s"] = round(max(2 * usual, usual + 45))
        q = getattr(self, "quality", None)
        now = time.time()
        listening = now - max(self.live.t0, self.live.since or now)
        if (available and since is not None and since > limit and q and getattr(q, "sniffing", False)
                and self.live.connected and now >= self.h.mass_until and listening > limit):
            out["silent_s"] = round(since)
        return out

    AP_FILE = "/data/ap_names.json"
    HEARD_FILE = "/data/last_heard.json"

    def last_heard(self):
        """node hex -> (time, {"by", "by_id", "rssi"}): the last time a neighbor heard each node. Kept in
        /data (24 h): a restart of the add-on must not forget that an unavailable node was alive."""
        if not hasattr(self, "_last_heard"):
            self._last_heard, self._heard_saved = {}, time.time()
            data = load_json(self.HEARD_FILE, {})
            if isinstance(data, dict):
                for nid, v in data.items():
                    if isinstance(v, list) and len(v) == 2 and isinstance(v[0], (int, float)) and isinstance(v[1], dict) \
                            and time.time() - v[0] < HEARD_KEEP_S:
                        self._last_heard[nid] = (float(v[0]), v[1])
        return self._last_heard

    def save_last_heard(self, now=None, force=False):
        now = time.time() if now is None else now
        if not hasattr(self, "_last_heard") or (not force and now - getattr(self, "_heard_saved", 0) < HEARD_SAVE_S):
            return
        self._heard_saved = now
        keep = {k: [v[0], v[1]] for k, v in self._last_heard.items() if now - v[0] < HEARD_KEEP_S}
        try:
            save_json(self.HEARD_FILE, keep)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot write {file}: {err}", file=self.HEARD_FILE, err=err))

    def _ap_names(self):
        if not hasattr(self, "_ap_names_v"):
            try:
                self._ap_names_v = {k.lower(): v for k, v in (load_json(self.AP_FILE, {}) or {}).items()}
            except (AttributeError, TypeError):
                self._ap_names_v = {}
        return self._ap_names_v

    def set_ap_name(self, bssid, name):
        """Name given in the node panel to an access point (BSSID); empty name: forget it."""
        b = bssid.strip().lower()
        if len(b.replace(":", "")) != 12:
            raise ValueError("bad BSSID")
        names = dict(self._ap_names())
        name = name.strip()[:40]
        if name:
            names[b] = name
        else:
            names.pop(b, None)
        save_json(self.AP_FILE, names, ensure_ascii=False)
        self._ap_names_v = names
        self.cache_t = 0   # next /api/table rebuilds with the new name

    def _access_point(self, bssid):
        """(BSSID text, access point name or None). A BSSID is the MAC of one radio of the
        access point: same bytes 2-5 as the device MAC, last byte a little higher, first
        byte sometimes with the "locally administered" bits set."""
        try:
            b = base64.b64decode(bssid) if isinstance(bssid, str) else bytes(bssid or b"")
        except Exception:  # noqa: BLE001
            return None, None
        if len(b) != 6:
            return None, None
        text = ":".join(f"{x:02x}" for x in b)
        best = None
        for mac, name in self._macs().items():
            if mac[1:5] == b[1:5] and (mac[0] | 0x0E) == (b[0] | 0x0E) and 0 <= b[5] - mac[5] <= 15:
                if best is None or b[5] - mac[5] < best[0]:
                    best = (b[5] - mac[5], name)
        if best:
            return text, best[1]
        return text, self._ap_names().get(text)

    def _other_row(self, nid, v):
        """Row of a Matter node on Wi-Fi or Ethernet: no mesh, its own link only."""
        a, m = v["attrs"], v["meta"]
        wifi = v["net"] == "wifi"
        ch, rssi = num(a.get("0/54/3")), num(a.get("0/54/4"))
        bssid, ap = self._access_point(a.get("0/54/0")) if wifi else (None, None)
        link = (ap or t("Wi-Fi")) + (f" · ch {ch}" if ch else "") if wifi else t("Ethernet")
        uptime, reboots = a.get("0/51/2"), num(a.get("0/51/1"))
        q = getattr(self, "quality", None)
        up_read = q.uptime(nid) if q else None
        if up_read is not None:
            uptime = up_read
        rtt_last, rtt_avg, rtt_fail = q.response(nid) if q else (None, None, False)
        d24, d7, down7 = self.h.node_outages(nid)
        src = self.live.source(nid)
        avail = m.get("available")
        if avail is None:
            avail = v["node"].get("available") is not False
        bat = battery_of(a) if m.get("battery") or any(k.split("/")[1:2] == ["47"] for k in a) else (None, None)
        now = time.time()
        link_t = self.live.stamp(nid, "0/54/4") if wifi else None
        rtt_t, up_t = q.read_times(nid) if q else (None, None)
        if up_read is None:
            up_t = self.live.stamp(nid, "0/51/2")

        def old(when):
            return when is None or now - when > OLD_S
        ml = getattr(self.w, "matterlog", None)
        return {
            "server": ml.node(nid, now) if ml else None,
            "ping_ok": (self.h.nodes.get(nid) or {}).get("last_ping_ok") if self.h else None,
            "link_t": link_t, "link_old": wifi and rssi is not None and old(link_t),
            "counters_t": None, "counters_old": False,
            "uptime_t": up_t, "uptime_old": uptime is not None and old(up_t),
            "rtt_t": rtt_t, "rtt_old": rtt_last is not None and old(rtt_t),
            "network": v["net"], "id": f"0x{nid.lstrip('0') or '0'}", "name": v["name"],
            "area": m.get("area") or "", "floor": m.get("floor") or "", "model": m.get("model") or "",
            "battery": bool(m.get("battery")), "available": bool(avail), "added": v["node"].get("date_commissioned"), **identity_of(a),
            "since": m.get("since") if not avail else None, "role": None,
            "parent": link, "rssi": rssi if wifi else None, "lqi": None, "new_parent": None,
            "rloc16": None, "best_link": None, "best_rssi": None, "best_lqi": None, "best_dirs": None,
            "hop_alts": None, "hop_alt_cost": None, "route": None,
            "neighbors": None, "weak": None,
            "detaches_24h": None, "parent_changes_24h": None,
            "partition_changes_24h": None,
            "outages_24h": d24, "outages_7d": d7, "downtime_7d_min": int(down7 // 60),
            "reboots": reboots, "reboots_24h": None,
            "boot_reason": BOOT_REASON.get(num(a.get("0/51/4")), num(a.get("0/51/4"))),
            "uptime_h": round(uptime / 3600, 1) if isinstance(uptime, (int, float)) else None,
            "uptime_s": round(uptime) if isinstance(uptime, (int, float)) else None,
            "battery_pct": bat[0], "battery_level": bat[1],
            "advice": None, "advice_level": None, "advice_detail": None, "advice_more": None, "advice_tip": None,
            "contact_src": src[0], "active_gap_max_s": src[1], "since_active_s": src[2], **self._silence(nid, bool(avail)),
            "rtt_ms": rtt_last, "rtt_avg_ms": rtt_avg, "rtt_fail": rtt_fail,
            "last_report": v["node"].get("last"), "last_radio": None,
            "bssid": bssid, "access_point": ap, "channel": ch if wifi else None,
        }

    def header(self):
        s = self.w.summary()
        with self.w.lock:
            brs = []
            for key, b in self.w.br.items():
                if not self.w.br_relevant(b):
                    continue
                st = self.w.br_stats(key)
                brs.append({"name": self.w.br_label(b), "key": key[:16], "role": b.get("role") if b["online"] else "offline",
                            "online": bool(b["online"]), "partition": b.get("partition"), "omr": b.get("omr"),
                            "primary": bool(b.get("bbr_primary")) and bool(b["online"]),
                            # Home Assistant's preferred border router (its credentials go to the phone apps)
                            "preferred": bool(self.w.is_preferred(b)) if hasattr(self.w, "is_preferred") else False,
                            "_seen": b.get("mdns_seen") or b.get("last_seen") or 0,
                            "last_contact": self.w.br_contact(b)[0], "contact_src": self.w.br_contact(b)[1],
                            "detached_24h": st["detached_24h"], "last_detached": st["last_detached"],
                            "same_subnet": self.h.same_subnet(b.get("addrs")),
                            # for the border router panel
                            "id": key, "vendor": b.get("vendor"), "model": b.get("model"), "network_name": b.get("network"),
                            "ext_pan": b.get("ext_pan"), "interface": b.get("interface"), "since": b.get("since"),
                            "ext_address": f"{b['xa']:016x}" if isinstance(b.get("xa"), int) else None,
                            "addresses": b.get("addrs") or [], "mdns_seen": b.get("mdns_seen"),
                            "thread_seen": b.get("thread_seen"),
                            "detaches": sorted(self.w.br_names.get(key, {}).get("detached", []))[-15:]})
        # one primary per partition: when two border routers say they are, the one heard last is
        # right; the other one's announcement is older than the change (it may be gone)
        latest = {}
        for x in brs:
            if x["primary"]:
                latest[part_key(x["partition"])] = max(latest.get(part_key(x["partition"]), 0), x["_seen"])
        for x in brs:
            x["primary"] = x["primary"] and x["_seen"] == latest.get(part_key(x["partition"]))
            del x["_seen"]
        brs.sort(key=lambda x: (not x["online"], x["name"].lower()))
        # USB/IP Link: latency of the link that carries the radio, shown on the border router of
        # Home Assistant (OpenThread Border Router add-on, the only one whose radio can be remote)
        links = getattr(self.w, "usb_links", None) or {}
        usb = {"avg_ms": links.get("latency_avg_ms"), "max_ms": links.get("latency_max_ms"),
               "last_ms": links.get("latency_ms"), "server": links.get("server")} if links.get("devices") else None
        for x in brs:
            x["ha"] = is_ha_br(x)   # the page shows the OMR prefix of Thread Anchor in its card
            x["usb_latency"] = usb if usb and x["ha"] else None
        with self.h.lock:
            unavailable = sum(1 for n in self.h.nodes.values() if not n["available"])
            total = len(self.h.nodes)
        storm = self.w.storm.summary() if getattr(self.w, "storm", None) else {}
        q = getattr(self, "quality", None)
        anchor = getattr(self.w, "anchor", None)
        try:
            anc = anchor.public() if anchor else None
        except Exception as err:  # noqa: BLE001 - the page without this card rather than no page
            LOG.warning("anchor: %s", err)
            anc = None
        # which network the list shows, and why (page: under the title of the border routers)
        filt = self.w.filter_state() if hasattr(self.w, "filter_state") else None
        # the other apps of the repository whose state is read (page: marks next to the title)
        linked = (["Thread Anchor"] if anc and anc.get("installed") else []) + (
            ["USB/IP Link"] if getattr(self.w, "usb_links", None) is not None else [])
        return {"quality": q.summary() if q else None, "border_routers": brs, "br_filter": filt, "anchor": anc,
                "linked": linked,
                "network": {"partitions": s["partitions"], "omr": s["omr_list"], "leader": s["leader"],
                            "omr_changes_24h": s.get("omr_changes_24h"),
                            "unavailable": unavailable, "nodes": total, "storm": storm.get("state") == "ON",
                            "routing_problem": self.h.routing.get("details") if self.h.routing.get("problem") else None,
                            "auto_recovery": self.h.enabled,
                            # nodes back over 24 h: just after an action on them, or on their own
                            "returns_24h": self._returns_24h()}}

    def _returns_24h(self):
        try:
            d = self.h.last_24h()
        except Exception:  # noqa: BLE001
            return None
        return {"after": d.get("recovered_by_ping", 0), "own": d.get("back_on_their_own", 0),
                "auto": d.get("back_after_auto", 0), "manual": d.get("back_after_manual", 0),
                "attempt": d.get("back_after_attempt", 0)}

    def _restart_note(self, rows, now):
        """After a restart of the Matter Server (or of Home Assistant), the nodes it took down
        are one fact, not one card each: they are marked (row "after_restart", no card) and a
        single note tells what happened. Past RESTART_GRACE_S, a node still unavailable gets its
        own card again."""
        cands = [x for x in (getattr(self.h, "mass", None), getattr(self.live, "restart", None)) if x]
        m = max(cands, key=lambda x: x["t"]) if cands else None
        if m and now - m["t"] > 86400:
            m = None
        # the restart as the Supervisor wrote it (when, why): a fact, where the rest is deduced
        sup = getattr(self.w, "suplog", None)
        fact = sup.last(now) if sup else None
        if fact and m and not fact["t"] - 120 <= m["t"] <= fact["up"] + 300:
            if m["t"] > fact["up"]:
                fact = None      # nodes dropped together later, without a restart
            else:
                m = None         # an older outage
        if m and not fact and not m.get("cause") and sup and sup.rules_out(m["t"]):
            m = None             # nodes dropped together and nothing restarted: each keeps its own card
        if not m and not fact:
            return []
        ids = {f"0x{k.lstrip('0') or '0'}" for k in m["nodes"]} if m else set()
        if fact:
            # also the nodes it took down when the add-on was not there to see them drop
            if self._restart_ids[0] != fact["t"]:
                self._restart_ids = (fact["t"], set())
            if now - fact["up"] < RESTART_GRACE_S:
                ids |= {r["id"] for r in rows if not r.get("available") and r.get("since")
                        and fact["t"] - 120 <= r["since"] <= fact["up"] + 300}
            ids = self._restart_ids[1] | ids
            self._restart_ids = (fact["t"], ids)
            m = {"t": fact["t"]}
            who = text_of(fact, time.strftime("%H:%M", time.localtime(fact["t"])))
        else:
            at = time.strftime("%H:%M", time.localtime(m["t"]))
            who = {"matter": t("The Matter Server restarted at {t}", t=at),
                   "ha": t("Home Assistant restarted at {t}", t=at)}.get(
                m.get("cause"), t("Home Assistant or the Matter Server restarted at {t}", t=at))
        if not ids:
            return []
        waiting = [r for r in rows if r["id"] in ids and not r.get("available")]
        if waiting and now - m["t"] < RESTART_GRACE_S:
            for r in waiting:
                r["after_restart"] = True
            return [("warn", who + t(": ") + tn("{n} node out of {total} is reconnecting, nothing to do",
                                              "{n} of {total} nodes are reconnecting, nothing to do",
                                              len(waiting), total=len(ids)))]
        if waiting:
            return [("info", who + t(": ") + tn("{n} node out of {total} did not come back", "{n} of {total} nodes did not come back",
                                              len(waiting), total=len(ids)))]
        return [("info", who + t(": ") + tn("the node came back", "all {total} nodes came back", len(ids), total=len(ids)))]

    def _advise(self, rows):
        """Advice of every row, from what is known right now (advice.py). Returns the notes
        about the network itself."""
        adv, hist, h = self.advisor, getattr(self.w, "history", None), self.h
        try:
            with h.lock:
                gave_up = {f"0x{k.lstrip('0') or '0'}" for k, n in h.nodes.items() if n.get("gave_up")}

            def points(rid):
                if not hist:
                    return []
                with hist.lock:
                    return list(hist.data.get(f"{int(rid, 16):016X}", []))
            anchor = getattr(self.w, "anchor", None)
            ctx = {"now": time.time(), "tried": adv.tried if adv else {}, "forced": adv.forced if adv else {},
                   "weak_since": adv.weak_since if adv else self.__dict__.setdefault("_weak_since", {}),
                   "unstable": adv.unstable if adv else {}, "history": points, "gave_up": gave_up,
                   "ghosts": ["0x" + (k.lstrip("0") or "0") for k in getattr(self.w, "ghosts", [])],
                   "omr_changes": self.w.omr_episodes_24h() if hasattr(self.w, "omr_episodes_24h") else 0,
                   "usb_links": getattr(self.w, "usb_links", None),
                   "omr_fixed_off": getattr(self.w, "omr_fixed_off", None),
                   "anchor": anchor.public() if anchor else None,
                   "omr_fixed": anchor.omr() if anchor else None}
            notes = advise(rows, self.header()["border_routers"], ctx)
            if not getattr(self.w, "advice_on", True):
                # option "advice" off: nothing for the available nodes (an unavailable node keeps
                # what to do about it, the notes about the network stay)
                for r in rows:
                    if r.get("available"):
                        r["advice"] = r["advice_level"] = r["advice_detail"] = r["advice_more"] = r["advice_tip"] = None
            return self._restart_note(rows, ctx["now"]) + notes
        except Exception as err:  # noqa: BLE001 - never break the table for the advice
            LOG.warning("advice: %s", err)
            for r in rows:
                r.pop("_bat", None)
                r.pop("_cand", None)
                r.pop("_alt", None)
            return []

    def get(self, force=False):
        """Answer of /api/table. Cached a few seconds (several open pages share it)."""
        with self.lock:
            fresh = time.time() - self.cache_t < (2 if force else 10)
            if not fresh or self.cache is None:
                if force and not self.live.connected:
                    self.live.resync()
                rows = self.build()
                self.cache = {"rows": rows, "notes": self._advise(rows)}
                self.cache_t = time.time()
            out = dict(self.cache)
        notes = out.pop("notes", [])
        out.update(self.header())
        out["network"]["notes"] = notes
        out.update({"time": time.time(), "lang": lang(), "thresholds": THRESHOLDS,
                    "advice_on": getattr(self.w, "advice_on", True),
                    # nodes whose Matter name differs from the one in Home Assistant (None until the first check)
                    "rename_todo": (getattr(self.w, "labels", None).last.get("to_rename")
                                    if getattr(getattr(self.w, "labels", None), "last", {}).get("date") else None),
                    "live": self.live.connected, "live_since": self.live.since,
                    # announced on the fabric but unknown to the Matter Server: what their announcement says
                    "unknown_nodes": self.w.unknown_nodes() if hasattr(self.w, "unknown_nodes") else [],
                    "reading": self.quality.reading() if getattr(self, "quality", None) else None,
                    # commands this add-on sent to the Matter Server, by type (counted, nothing sent for it)
                    "matter_commands": self.h.command_counts() if hasattr(self.h, "command_counts") else None})
        return out

    def _ping_silent(self, rows):
        """A node that has just gone silent gets one ping, in the background: if it answers,
        the contact clears the silence; if not, it stays silent until the Matter Server
        decides. One ping per silence (a node keeps the same last contact while silent)."""
        pinged = self.__dict__.setdefault("_silent_pinged", {})
        for r in rows:
            if not r.get("silent_s"):
                continue
            nid = f"{int(r['id'], 16):016X}"
            last = self.live.contacts.get(nid)
            if pinged.get(nid) == last:
                continue
            pinged[nid] = last

            def ping(nid=nid, name=r["name"]):
                try:
                    res = self.h.matter_command("ping_node", {"node_id": int(nid, 16)}, timeout=60)
                    if isinstance(res, dict) and any(res.values()):
                        self.live.note_contact(nid, src="ping")
                        self.cache_t = 0
                    LOG.debug("silent %s pinged: %s", name, res)
                except Exception as err:  # noqa: BLE001
                    LOG.debug("silent %s ping: %s", name, err)
            threading.Thread(target=ping, daemon=True, name="ping-silent").start()

    def run(self):
        """Keep the parent history going even when nobody looks at the page."""
        time.sleep(60)
        while not self.w.stop.is_set():
            if self.live.connected:
                try:
                    with self.lock:
                        rows = self.build()
                        self.cache = {"rows": rows, "notes": self._advise(rows)}
                        self.cache_t = time.time()
                    self._ping_silent(self.cache["rows"])
                except Exception as err:  # noqa: BLE001
                    LOG.debug("table: %s", err)
            if self.w.stop.wait(BACKGROUND_S):
                return

