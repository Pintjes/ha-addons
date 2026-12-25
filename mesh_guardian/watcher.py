#!/usr/bin/env python3
# Mesh Guardian — Home Assistant add-on
# Author: Pintjes — https://github.com/Pintjes/ha-addons
# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Mesh Guardian.

Listens to mDNS on the local network and continuously follows:
- the Thread border routers (_meshcop._udp): presence, Thread role (leader,
  router, ...), partition, OMR prefix — any vendor;
- the Matter nodes announced (_matter._tcp) for the Home Assistant fabric;
- smart speakers / hubs that are often border routers (Google Cast
  _googlecast._tcp, Apple AirPlay _airplay._tcp): friendly name and restarts.

Publishes the state to MQTT (Home Assistant discovery) and logs every change
(MQTT, add-on log, /share/mesh_guardian).
"""

import ipaddress
import json
import logging
import os
import queue
import re
import signal
import socket
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import paho.mqtt.client as mqtt
from zeroconf import IPVersion, ServiceBrowser, ServiceStateChange, Zeroconf

import i18n


# --------------------------------------------------------------------------
# Configuration: add-on options (/data/options.json) and MQTT credentials
# provided by the Supervisor ("mqtt" service).
# --------------------------------------------------------------------------
def _load_options():
    try:
        with open("/data/options.json") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return {}


def _load_mqtt():
    token = os.environ.get("SUPERVISOR_TOKEN")
    if token:
        try:
            req = urllib.request.Request("http://supervisor/services/mqtt",
                                         headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.load(resp).get("data", {}) or {}
        except Exception as err:  # noqa: BLE001
            print(f"Cannot read the MQTT service from the Supervisor: {err}", flush=True)
    return {}


OPTIONS = _load_options()
i18n.set_language(OPTIONS.get("language", "en"))
from i18n import t, tn  # noqa: E402

from advice import Advisor  # noqa: E402
from answers import Answers  # noqa: E402
from anchor import ANCHOR_AVAIL_TOPIC, ANCHOR_TOPIC, CHILDREN_TOPIC, DIAG_RESULT_TOPIC, READ_RESULT_TOPIC, Anchor  # noqa: E402
from healer import Healer  # noqa: E402
from labels import LabelSync  # noqa: E402
from matterlive import MatterLive  # noqa: E402
from nodetable import NodeTable, is_thread, part_key  # noqa: E402
from quality import Quality  # noqa: E402
from reattach import Reattach  # noqa: E402
from history import History  # noqa: E402
from radio import Radio  # noqa: E402
from storm import Storm  # noqa: E402
from matterlog import MatterLog  # noqa: E402
from suplog import SupervisorLog  # noqa: E402
from store import load_json, note_write, save_json  # noqa: E402
from webui import WebUI  # noqa: E402

VERSION = "2.41.28"
OMR_LEFT_KEEP_S = 7 * 86400   # an OMR prefix left by the border routers is remembered this long
OMR_EPISODE_S = 1800          # OMR prefix changes closer than this count as one episode

_MQ = _load_mqtt()
MQTT_HOST = _MQ.get("host") or os.environ.get("MQTT_HOST", "core-mosquitto")
MQTT_PORT = int(_MQ.get("port") or os.environ.get("MQTT_PORT", 1883))
MQTT_USER = _MQ.get("username") or os.environ.get("MQTT_USER") or None
MQTT_PASS = _MQ.get("password") or os.environ.get("MQTT_PASS") or None
FABRIC = str(OPTIONS.get("matter_fabric", os.environ.get("MATTER_FABRIC", ""))).upper().strip()
PROBE_INTERVAL = 60
OFFLINE_AFTER = 2
NODES_ASKED = 20   # nodes in doubt asked in mDNS per pass, the others at the next ones
LOG_TO_FILE = bool(OPTIONS.get("log_events_to_file", True))
ALL_NETWORKS = bool(OPTIONS.get("all_thread_networks", False))

BASE = "mesh_guardian"
DISCOVERY = "homeassistant"
EVENT_DIR = "/share/mesh_guardian"
EVENT_FILE = os.path.join(EVENT_DIR, "events.jsonl")
EVENT_FILE_MAX = 5 * 1024 * 1024
KNOWN_FILE = "/data/known_nodes.json"
BR_NAMES_FILE = "/data/br_names.json"
BR_FORGOTTEN_FILE = "/data/br_forgotten.json"   # border routers removed by the user, ignored while unchanged
BR_FORGOTTEN_KEEP_S = 30 * 86400
LEADER_FILE = "/data/leader.json"   # Thread leader as last published: kept while the add-on starts
PREFIXES_FILE = "/data/prefixes.json"
NETWORKS_FILE = "/data/thread_networks.json"   # extended PAN ids of the nodes: the filter works at once after a start
PROXY_HOST = "mg-proxy-"   # host name of the announcements made in a node's place
HOLDS_FILE = "/data/proxy_holds.json"   # those announcements, made again after a restart of the app
PROXY_HOLD_S = 24 * 3600   # an announcement in a node's place kept until it announces itself, this long at most
USB_LINK_TOPIC = "usbip_link/state"   # state published by the USB/IP Link add-on
OMR_FIXED_GRACE_S = 60   # fixed OMR prefix off without an error: a restart of the border router, said after this time
RENAME_CONFIRM = 5   # announcements in a row giving the same new name before a border router is renamed
MESHCOP_REBROWSE = 5 * 60
BR_FIELDS = ("instance", "network", "ext_pan", "vendor", "model", "role", "interface", "bbr_primary",
             "bbr_active", "partition", "omr", "xa", "addrs", "port", "agent_id")
BR_HEARD_S = 180   # a border router heard by a Matter node within this time is online
ROLE_SETTLE_S = 60       # a border router role change is reported after this time
SETTLE_S = 30            # partitions and leader change once the new state held this long
BR_SILENT_S = 5 * 60    # a border router is offline after this time without any answer (asked every PROBE_INTERVAL)
BR_RETURN_S = 15 * 60   # a removed border router heard again after this silence is a return
BR_MERGE_QUIET_S = 120   # a border router announced this recently is alive on its own: a new one is not merged with it
STARTUP_QUIET = 150  # seconds without "appeared" events after start

T_MESHCOP = "_meshcop._udp.local."
T_MATTER = "_matter._tcp.local."
T_CAST = "_googlecast._tcp.local."
T_AIRPLAY = "_airplay._tcp.local."
COMPANIONS = (T_CAST, T_AIRPLAY)

ROLES = {0: "detached", 1: "child", 2: "router", 3: "leader"}
IF_STATUS = {0: "not_initialized", 1: "inactive", 2: "active", 3: "unknown"}


def thread_state(sb):
    """(role, Thread interface) of the state bitmap a border router announces. The interface is only
    "active" while attached (child, router or leader): active with the role bits at zero is an older
    Thread stack that does not announce its role, not a detached border router."""
    role, interface = ROLES[(sb >> 9) & 0b11], IF_STATUS[(sb >> 3) & 0b11]
    return ("not_announced" if role == "detached" and interface == "active" else role), interface


# --------------------------------------------------------------------------
# Readable log in the UI (ANSI colors + icons)
# --------------------------------------------------------------------------
RESET = "\033[0m"
COLORS = {"red": "\033[91m", "green": "\033[92m", "yellow": "\033[93m", "blue": "\033[94m",
          "magenta": "\033[95m", "cyan": "\033[96m", "grey": "\033[90m", "bold": "\033[1m"}
STYLE = {  # event kind -> (icon, color)
    "gave_up": ("⛔", "red"), "ping_error": ("⚠️ ", "red"), "name_failed": ("⚠️ ", "yellow"),
    "offline": ("🔴", "red"), "unavailable": ("🔴", "red"), "unreachable": ("🔴", "red"),
    "global_outage": ("🔴", "red"),
    "back": ("🟢", "green"), "recovered": ("🟢", "green"), "online": ("🟢", "green"), "appeared": ("🟢", "green"),
    "global_return": ("🟢", "green"),
    "ping": ("🟠", "yellow"), "sweep": ("🟠", "yellow"),
    "burst": ("⚡", "magenta"),
    "stale_prefix": ("🧭", "yellow"), "usb_link_lost": ("🔌", "red"), "usb_link_back": ("🔌", "green"),
    "omr_fixed_lost": ("🧭", "yellow"), "omr_fixed_back": ("🧭", "green"),
    "leader": ("👑", "cyan"), "partition": ("🧩", "cyan"), "omr": ("🧭", "cyan"), "prefix": ("🧭", "cyan"),
    "br_merged": ("🔀", "cyan"), "br_split": ("🔀", "cyan"), "br_change": ("🔁", "cyan"), "br_detach": ("🔁", "yellow"), "renamed": ("🏷️ ", "cyan"),
    "radio_survey": ("📡", "blue"), "statistics": ("📊", "blue"), "startup": ("🚀", "blue"),
    "auto_recovery": ("🔧", "blue"), "name": ("🏷️ ", "blue"),
    "parent_change": ("🔀", "cyan"), "advice": ("💡", "yellow"),
    "ping_all": ("📣", "yellow"), "reattach": ("🧲", "cyan"), "recover_": ("🛟", "cyan"), "node_reset": ("♻️ ", "yellow"),
    "storm_start": ("⛈️ ", "magenta"), "storm_end": ("🌤️ ", "green"),
    "routing_problem": ("🚧", "red"), "routing_ok": ("🟢", "green"), "addon_stop": ("⏹️ ", "blue"),
    "server_restart": ("🔄", "yellow"),
}


def style_for(kind):
    for key, val in STYLE.items():
        if key in kind:
            return val
    return ("🔵", "blue")


class _Fmt(logging.Formatter):
    def format(self, record):
        msg = record.getMessage()
        if record.levelno >= logging.WARNING:
            msg = f"⚠️  {COLORS['yellow']}{msg}{RESET}"
        return f"{COLORS['grey']}{self.formatTime(record, '%H:%M:%S')}{RESET} {msg}"


_h = logging.StreamHandler()
_h.setFormatter(_Fmt())
logging.basicConfig(level=logging.INFO, handlers=[_h])
logging.getLogger("zeroconf").setLevel(logging.ERROR)  # harmless network noise (e.g. ::1 unreachable)
LOG = logging.getLogger("mg")

DEVICE = {
    "identifiers": [BASE],
    "name": "Mesh Guardian",
    "manufacturer": "Pintjes",
    "model": "Mesh Guardian (app)",
    "configuration_url": "https://github.com/Pintjes/ha-addons",
    "sw_version": VERSION,
}


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def txt_str(props, key):
    v = props.get(key.encode()) if props else None
    if v is None:
        return ""
    try:
        return v.decode("utf-8")
    except Exception:
        return v.hex()


def txt_bytes(props, key):
    v = props.get(key.encode()) if props else None
    return v if isinstance(v, (bytes, bytearray)) else b""


def parse_omr(raw):
    """TXT "omr": 1 byte = prefix length in bits, then the prefix."""
    if not raw or len(raw) < 2:
        return ""
    plen = raw[0]
    prefix = bytes(raw[1:]) + bytes(16)
    try:
        return str(ipaddress.IPv6Network((prefix[:16], plen), strict=False))
    except Exception:
        return raw.hex()


def prefix64(addr):
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return None
    if ip.version != 6 or ip.is_link_local:
        return None
    return str(ipaddress.IPv6Network(f"{addr}/64", strict=False))


def short(name, type_):
    return name[: -len(type_) - 1] if name.endswith("." + type_) else name


NODE_HEX = re.compile(r"[0-9A-F]{16}")
CONFLICT_SUFFIX = re.compile(r" \(\d+\)$")


def matter_instance(inst):
    """(fabric, node id, renamed) of a Matter operational instance "<fabric>-<node>", or None. A name
    conflict on the local network renames an instance "<fabric>-<node> (5)": still the same node.
    Anything else than 16 hex digits is not a node id."""
    if "-" not in inst:
        return None
    fabric, node = inst.split("-", 1)
    bare = CONFLICT_SUFFIX.sub("", node).upper()
    if not NODE_HEX.fullmatch(bare):
        return None
    return fabric, bare, bare != node.upper()


def _int16(text):
    try:
        return int(text, 16)
    except ValueError:
        return None


def local_addresses(if_inet6="/proc/net/if_inet6", fib_trie="/proc/net/fib_trie"):
    """Addresses of this machine (the add-on runs on the host network: those of Home Assistant's host),
    IPv6 from if_inet6, IPv4 from the local routes of fib_trie. Empty set when they cannot be read."""
    out = set()
    try:
        with open(if_inet6, encoding="ascii") as f:
            for line in f:
                raw = line.split()[0] if line.split() else ""
                if len(raw) == 32:
                    out.add(str(ipaddress.IPv6Address(int(raw, 16))))
    except (OSError, ValueError):
        pass
    try:
        with open(fib_trie, encoding="ascii") as f:
            last = None
            for line in f:
                s = line.strip()
                if s.startswith("|--"):
                    last = s[3:].strip()
                elif "/32 host LOCAL" in s and last:
                    out.add(last)
    except OSError:
        pass
    out.discard("127.0.0.1")
    out.discard("::1")
    return out


def own_announcement(n, own):
    """True for an announcement made from this machine: one of its addresses is ours."""
    return bool(own) and any(str(a).split("%")[0] in own for a in (n or {}).get("addrs") or [])


def txt_of(props):
    """TXT record of an announcement (zeroconf: bytes -> bytes or None) as plain text, short values only."""
    out = {}
    for k, v in (props or {}).items():
        try:
            key = k.decode() if isinstance(k, bytes) else str(k)
            val = v.decode() if isinstance(v, bytes) else ("" if v is None else str(v))
        except UnicodeDecodeError:
            continue
        if key and len(val) <= 64:
            out[key] = val
    return out


def unknown_records(matter, ghosts):
    """The nodes announced on the fabric but unknown to the Matter Server, with what their
    announcement says: node id, instance, host name, addresses, port, TXT, first and last seen
    (since the start of the add-on). Read from the mDNS listening only: no radio traffic."""
    out = []
    for k in ghosts:
        n = matter.get(k) or {}
        out.append({"id": "0x" + (k.lstrip("0") or "0"), "node": k, "instance": f"{FABRIC}-{k}" if FABRIC else None,
                    "host": n.get("host"), "addresses": list(n.get("addrs") or []), "port": n.get("port"),
                    "txt": dict(n.get("txt") or {}), "first": n.get("first"), "last": n.get("last")})
    return out


def fmt_duration(seconds):
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 5400:
        return f"{seconds // 60}min"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}"


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
class Watch:
    def __init__(self):
        self.lock = threading.RLock()
        self.start = time.time()
        self.br = {}      # border agent key -> dict
        self.matter = {}  # node id hex -> dict
        self.cast = {}    # companion device (Cast / AirPlay) instance name -> dict
        self.br_by_name = {}  # meshcop instance name -> key
        self.ha_networks = set()  # extended PAN ids used by the Home Assistant nodes
        self._nets_said = False   # the Thread network of the nodes was said in the log since the start
        self._load_networks()
        self.last_event = t("Starting")
        self.events_count = 0
        self.prev_leaders = None
        self.global_lock = threading.RLock()   # check_global: called from several threads, one change said once
        self.prev_partitions = None
        self._settled = None       # partitions and leader as published
        self._unsettled = None     # a different state, not held SETTLE_S yet
        self._short_detaches = []  # (key, label, seconds): border routers back before SETTLE_S
        self.prev_omr = None
        self.prev_node_prefixes = None
        self.omr_left = {}      # OMR prefix a border router stopped publishing -> (time, border router)
        self.omr_changes = []   # times of the OMR prefix changes (24h)
        self._prefixes_dirty = False   # a node prefix changed: prefixes.json to write again
        self.proxies = {}              # node hex -> ServiceInfo announced in its place (proxy_announce)
        self.proxy_holds = {}          # node hex -> announcement kept until it announces itself (proxy_hold)
        self.holds_saved = load_json(HOLDS_FILE, {})   # before the restart (restore_proxy_holds)
        self.usb_links = None          # last state of the USB/IP Link add-on (usbip_link/state), if any
        self.omr_fixed_off = None      # time the OMR prefix fixed by USB/IP Link was seen no longer in place
        self.omr_fixed_said = False    # its loss was said in the log (omr_fixed_lost)
        self.anchor = None             # Anchor: radio and OMR prefix of the border router of HA (anchor.py)
        self.dirty = True
        self.discovered_br = set()
        self.mqtt = None
        self.zc = None
        self.answers = None   # Answers: packets really received (border routers, nodes), never the memory of zeroconf
        self.q = queue.Queue()
        self.stop = threading.Event()
        # mDNS removals waiting for confirmation: (type, name) -> time of removal.
        # Border routers often withdraw then re-announce the same services
        # (bursts): a disappearance is only reported after a check.
        self.pending = {}
        self.burst = None
        self.bursts_count = 0
        self.healer = None
        self.radio = None
        self.published = set()   # discovery topics published by this run
        self.retained = set()    # retained discovery topics of this add-on found on the broker
        self.storm = None
        self.br_names = {}       # border agent key -> {"name": confirmed name, "detached": [times]}
        self._load_known()
        self._load_br_names()
        self.br_forgotten = {}   # border agent key -> {"names": [mDNS names], "role": role when removed, "t", "seen"}
        self._load_br_forgotten()
        self.leader_saved = None   # {"keys", "text"}: the Thread leader as last published
        self._load_leader()
        self._load_prefixes()
        self.restore_brs()

    # ---------------------------------------------------------------- known
    def _load_known(self):
        known = load_json(KNOWN_FILE)
        if known is None:
            return
        try:
            for node in known:
                if not NODE_HEX.fullmatch(str(node)):
                    continue   # e.g. "…23 (5)" kept by 2.40.9 and older from a renamed announcement
                self.matter.setdefault(node, {
                    "online": False, "since": None, "fails": 0,
                    "addrs": [], "prefix": None, "seen": False,
                })
            LOG.info(t("{n} known Matter nodes loaded", n=len(self.matter)))
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot read {file}: {err}", file=KNOWN_FILE, err=err))

    def _save_known(self):
        try:
            own = local_addresses()
            with self.lock:
                # without the controller of the Matter Server of Home Assistant: not a node
                nodes = sorted(k for k, n in self.matter.items() if not own_announcement(n, own))
            save_json(KNOWN_FILE, nodes)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot write {file}: {err}", file=KNOWN_FILE, err=err))

    def _load_prefixes(self):
        """OMR prefixes left by the border routers, their changes, the prefix of each node:
        kept across restarts (a node stuck on an old prefix stays recognized)."""
        d = load_json(PREFIXES_FILE)
        if not isinstance(d, dict):
            return
        try:
            now = time.time()
            self.omr_left = {p: (float(v[0]), str(v[1])) for p, v in (d.get("omr_left") or {}).items()
                             if isinstance(v, list) and len(v) == 2 and now - float(v[0]) < OMR_LEFT_KEEP_S}
            self.omr_changes = [float(x) for x in d.get("omr_changes") or [] if now - float(x) < 86400]
            for node, p in (d.get("nodes") or {}).items():
                if node in self.matter and isinstance(p, str) and not self.matter[node].get("prefix"):
                    self.matter[node]["prefix"] = p
        except (TypeError, ValueError) as err:
            LOG.warning(t("Cannot read {file}: {err}", file=PREFIXES_FILE, err=err))

    def _save_prefixes(self):
        try:
            with self.lock:
                d = {"omr_left": {p: list(v) for p, v in self.omr_left.items()}, "omr_changes": self.omr_changes,
                     "nodes": {k: n["prefix"] for k, n in self.matter.items() if n.get("prefix")}}
            save_json(PREFIXES_FILE, d)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot write {file}: {err}", file=PREFIXES_FILE, err=err))

    def _load_br_names(self):
        names = load_json(BR_NAMES_FILE)
        if isinstance(names, dict):
            self.br_names = names

    def _load_br_forgotten(self):
        saved = load_json(BR_FORGOTTEN_FILE)
        now = time.time()
        if isinstance(saved, dict):
            # still announced as at the removal until proven otherwise: a restart is not a return
            self.br_forgotten = {k: dict(v, seen=now) for k, v in saved.items()
                                 if isinstance(v, dict) and now - (v.get("t") or 0) < BR_FORGOTTEN_KEEP_S}

    def _save_br_forgotten(self):
        try:
            save_json(BR_FORGOTTEN_FILE, self.br_forgotten, ensure_ascii=False)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot write {file}: {err}", file=BR_FORGOTTEN_FILE, err=err))

    def _br_still_forgotten(self, key, role, now):
        """True while a border router removed by the user is announced as it was then (lock held).
        It comes back as a new border router once its announcement went away (withdrawn, or
        nothing for BR_RETURN_S), or once its Thread role changes (its Thread turned on again).
        now: time of its last packet, not of a copy from memory."""
        f = self.br_forgotten.get(key)
        if f is None:
            return False
        if f.get("role") == "detached" and role == "not_announced":
            f["role"] = role   # removed before 2.41.27, which read this same announcement as detached
        if not f.get("ignore", True) or now - (f.get("seen") or 0) > BR_RETURN_S or role != f.get("role"):
            self._br_unforget(key)
            return False
        f["seen"] = max(now, f.get("seen") or 0)
        return True

    def _br_unforget(self, key):
        """A removed border router comes back: as a new entry, with the name the user confirmed
        for it (lock held)."""
        f = self.br_forgotten.pop(key, None)
        self._save_br_forgotten()
        if f and f.get("name") and key not in self.br_names:
            self.br_names[key] = {"name": f["name"], "detached": []}
            self._save_br_names()

    def _save_br_names(self):
        cutoff = time.time() - 7 * 86400
        for v in self.br_names.values():
            v["detached"] = [x for x in v.get("detached", []) if x >= cutoff]
        try:
            save_json(BR_NAMES_FILE, self.br_names, ensure_ascii=False)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot write {file}: {err}", file=BR_NAMES_FILE, err=err))

    def br_stats(self, key):
        times = self.br_names.get(key, {}).get("detached", [])
        last = max(times or [0])
        return {"detached_24h": sum(1 for x in times if x >= time.time() - 86400),
                "last_detached": datetime.fromtimestamp(last).astimezone().isoformat(timespec="seconds") if last else None}

    @property
    def quiet(self):
        return time.time() - self.start < STARTUP_QUIET

    # ---------------------------------------------------------------- events
    def emit(self, kind, text, quiet=False, **data):
        """quiet: minor event, only kept in the event file and on MQTT (not in the log
        nor in Last event)."""
        evt = {"t": now_iso(), "type": kind, "msg": text, **data}
        if not quiet:
            self.last_event = f"{datetime.now().strftime('%H:%M:%S')} {text}"[:250]
            self.events_count += 1
            self.dirty = True
            icon, color = style_for(kind)
            LOG.info("%s %s%s%s", icon, COLORS[color], text, RESET)
        if self.storm:
            try:
                self.storm.observe(kind, data)
            except Exception:  # noqa: BLE001
                pass
        if self.mqtt:
            self.mqtt.publish(f"{BASE}/event", json.dumps(evt, ensure_ascii=False))
        if LOG_TO_FILE:
            try:
                os.makedirs(EVENT_DIR, exist_ok=True)
                if os.path.exists(EVENT_FILE) and os.path.getsize(EVENT_FILE) > EVENT_FILE_MAX:
                    os.replace(EVENT_FILE, EVENT_FILE + ".1")
                line = json.dumps(evt, ensure_ascii=False) + "\n"
                with open(EVENT_FILE, "a") as f:
                    f.write(line)
                note_write(EVENT_FILE, len(line.encode("utf-8")))
            except Exception as err:  # noqa: BLE001
                LOG.warning(t("Cannot write the event log: {err}", err=err))

    # ---------------------------------------------------------------- helpers
    def br_candidate(self, b):
        """Friendly name of the smart speaker / hub at the same IPv4 address as the border
        router (Google Cast "fn", or AirPlay name), so that it follows a rename in the
        vendor app. Returns (name, exact): exact = same set of IPv4 addresses."""
        ip4 = {a for a in b.get("addrs", []) if "." in a}
        if not ip4:
            return None, False
        # companions at the same IPv4, ignoring speaker groups (they share a speaker's IP)
        cands = [c for c in self.cast.values()
                 if c.get("fn") and c.get("online", True) and "group" not in (c.get("model") or "").lower()
                 and ip4 & {a for a in c.get("addrs", []) if "." in a}]
        if not cands:
            return None, False
        exact = sorted(c["fn"] for c in cands if {a for a in c.get("addrs", []) if "." in a} == ip4)
        if b.get("label") in [c["fn"] for c in cands]:
            return b["label"], b["label"] in exact
        return (exact[0], True) if exact else (sorted(c["fn"] for c in cands)[0], False)

    def confirm_label(self, key, b):
        """Called once per announcement of the border router. The name is tied to its
        stable key (border agent id) and kept in /data; it only changes after the same
        new name was found RENAME_CONFIRM times in a row with an exact address match."""
        saved = self.br_names.setdefault(key, {"name": None, "detached": []})
        if not b.get("label") and saved.get("name"):
            b["label"] = saved["name"]
        if "user_name" not in b and saved.get("user_name"):
            b["user_name"] = saved["user_name"]   # name given in Home Assistant, until read again
        cand, exact = self.br_candidate(b)
        if not cand or cand == b.get("label"):
            b.pop("_cand", None)
            if cand and saved.get("name") != cand:
                saved["name"] = cand
                self._save_br_names()
            return
        if not b.get("label"):   # first name ever: taken at once, no event
            b["label"] = saved["name"] = cand
            self._save_br_names()
            return
        if not exact:
            return   # an approximate match never renames a known border router
        if b.get("_cand") == cand:
            b["_cand_n"] += 1
        else:
            b["_cand"], b["_cand_n"] = cand, 1
        if b["_cand_n"] < RENAME_CONFIRM:
            return
        before = b["label"]
        b["label"] = saved["name"] = cand
        b.pop("_cand", None)
        self._save_br_names()
        if not self.quiet:
            self.emit("br_renamed", t("Border router renamed: \"{before}\" → \"{after}\"", before=before, after=cand),
                      before=before, after=cand, key=key[:16])

    def br_label(self, b):
        """Name a user gave the border router in Home Assistant, else its confirmed name, else its
        mDNS instance name. Two border routers with the same name get the end of their address after it,
        as in the name they announce (#1A2B): the list and the entities are told apart by the name."""
        def base(x):
            return x.get("user_name") or x.get("label") or x.get("instance", "?")
        name = base(b)
        if isinstance(b.get("xa"), int) and any(x is not b and x.get("xa") != b["xa"] and base(x) == name
                                                for x in list(getattr(self, "br", {}).values())):
            return f"{name} #{b['xa'] & 0xFFFF:04X}"
        return name

    def _refresh_user_names_safe(self):
        try:
            self.refresh_user_names()
        except Exception as err:  # noqa: BLE001
            LOG.debug("border router names from the device registry: %s", err)

    def set_preferred(self, datasets):
        """The border router Home Assistant prefers (Thread integration: preferred dataset, its
        preferred border agent id and extended address): the one whose Thread credentials Home
        Assistant gives to the Android and iOS apps. None when unknown (read only)."""
        pref = next((d for d in datasets or [] if isinstance(d, dict) and d.get("preferred")), None)
        if pref is None:
            self.preferred = None
            return
        xa = pref.get("preferred_extended_address")
        try:
            xa = int(xa, 16) if xa else None
        except (TypeError, ValueError):
            xa = None
        try:   # the Thread network Home Assistant prefers: the reference while the nodes' one is unknown
            xp = int(str(pref.get("extended_pan_id") or ""), 16) or None
        except ValueError:
            xp = None
        self.preferred = {"agent_id": str(pref.get("preferred_border_agent_id") or "").lower() or None, "xa": xa,
                          "network": pref.get("network_name"), "ext_pan": xp}

    def is_preferred(self, b):
        """True for the border router Home Assistant prefers (by border agent id, else extended address)."""
        p = getattr(self, "preferred", None)
        if not p:
            return False
        if p["agent_id"] and str(b.get("agent_id") or "").lower() == p["agent_id"]:
            return True
        return p["xa"] is not None and isinstance(b.get("xa"), int) and abs(b["xa"] - p["xa"]) <= 4096

    def refresh_user_names(self, devices=None, entries=None):
        """Names a user gave the border routers in Home Assistant, the same rule for every installation.
        An OpenThread border router integrated in Home Assistant (entry of the otbr integration) is tied
        to its entry by its border agent id (unique id of the entry = TXT "id" of its _meshcop announcement);
        with no id to compare, only when there is one otbr entry and one OpenThread border router, never
        by guess. Its name, in this order: the device of the add-on that runs it renamed (add-on given by
        Thread Anchor, otbr_addon, tied to the entry discovered from an add-on), a device of that entry
        renamed, the title of the entry when the user changed it (not a default title). Any other border
        router (Google TV, Apple TV, Nest Hub…): its device renamed, found by its original name, the one
        it announces. Otherwise, or when it is ambiguous: its mDNS name."""
        if devices is None:
            got = self.healer.device_registry() if self.healer else None
            if got is None:
                return False
            devices, entries = got
            self.set_preferred(getattr(self.healer, "thread_datasets", None))
        devs = [d for d in devices or [] if isinstance(d, dict)]
        entries = [e for e in entries or [] if isinstance(e, dict) and e.get("domain", "otbr") == "otbr"]

        def flat(s):
            return str(s or "").lower().replace(" ", "").replace("-", "").replace("_", "")
        # original name -> name given by the user; a name shared by several devices that are not all
        # renamed the same way is ambiguous (which device is this border router?): no name taken
        given = {}
        for d in devs:
            orig = str(d.get("name") or "").strip().lower()
            if orig:
                given.setdefault(orig, set()).add(d.get("name_by_user") or None)
        by_name = {orig: next(iter(names)) for orig, names in given.items() if len(names) == 1 and None not in names}
        st = getattr(getattr(self, "anchor", None), "state", None)
        addon = st.get("otbr_addon") if isinstance(st, dict) else None
        addon_dev = next((d for d in devs if addon and any(list(i or [])[:2] == ["hassio", addon]
                                                            for i in d.get("identifiers") or [])), None)
        defaults = {"openthreadborderrouter", "otbr", "homeassistantopenthreadborderrouter", "silabsmultiprotocol"}
        if addon_dev:
            defaults.add(flat(addon_dev.get("name")))   # an entry discovered from the add-on is titled after it

        def entry_name(e):
            """Name the user gave this otbr entry: a device of the entry renamed, else its title changed."""
            dev = next((d["name_by_user"] for d in devs if d.get("name_by_user")
                        and e.get("entry_id") and e["entry_id"] in (d.get("config_entries") or [])
                        and d is not addon_dev), None)
            title = e.get("title")
            return dev or (title if title and flat(title) not in defaults else None)

        changed = False
        saved_names = getattr(self, "br_names", None)
        keep = False   # a name to keep in /data changed
        with self.lock:
            keys = {id(b): k for k, b in self.br.items()}
            brs = list(self.br.values())
            otbrs = [b for b in brs if "openthread" in flat(f"{b.get('vendor') or ''}{b.get('model') or ''}")
                     or "homeassistant" in flat(f"{b.get('vendor') or ''}{b.get('model') or ''}")]
            tie = {}   # id(border router) -> otbr entry
            for e in entries:
                uid = flat(e.get("unique_id"))
                hit = [b for b in brs if uid and flat(b.get("agent_id")) == uid]
                if len(hit) == 1:
                    tie[id(hit[0])] = e
            if not tie and len(entries) == 1 and len(otbrs) == 1 and not entries[0].get("unique_id"):
                tie[id(otbrs[0])] = entries[0]   # one of each and nothing to compare: no doubt
            for b in brs:
                e = tie.get(id(b))
                name = None
                if e is not None:
                    from_addon = addon_dev is not None and e.get("source") == "hassio" and \
                        sum(1 for x in entries if x.get("source") == "hassio") == 1
                    name = (addon_dev.get("name_by_user") if from_addon else None) or entry_name(e)
                elif b not in otbrs:
                    name = by_name.get(str(b.get("label") or b.get("instance") or "").strip().lower())
                if name != b.get("user_name"):
                    changed = True
                b["user_name"] = name
                # kept in /data: after a restart the card shows it at once, not the vendor name first
                saved = saved_names.get(keys[id(b)]) if isinstance(saved_names, dict) else None
                if saved is not None and saved.get("user_name") != name:
                    if name:
                        saved["user_name"] = name
                    else:
                        saved.pop("user_name", None)
                    keep = True
            if keep:
                self._save_br_names()
        if changed:
            self.dirty = True
        return changed

    def br_display(self, b):
        """Name used in radio tables and on the map (unique, never empty)."""
        return self.br_label(b) or b.get("instance") or "border router"

    @staticmethod
    def br_network(b):
        """Extended PAN id the border router announces (TXT "xp"), or None when it announces none."""
        try:
            return int(b.get("ext_pan") or "", 16) or None
        except ValueError:
            return None

    @staticmethod
    def same_network(xp, nets):
        return any(abs(xp - n) <= 4096 for n in nets)   # JSON may round 64-bit ints

    def ref_networks(self):
        """(extended PAN ids, source) of the reference Thread network: the one of the Home Assistant
        nodes ("nodes"), else the network Home Assistant prefers ("preferred"), else (set(), None)."""
        if self.ha_networks:
            return set(self.ha_networks), "nodes"
        xp = (getattr(self, "preferred", None) or {}).get("ext_pan")
        return ({xp}, "preferred") if xp else (set(), None)

    def br_relevant(self, b):
        """True if the border router belongs to the reference Thread network (or if every network
        is followed). A border router that announces no network is kept: nothing proves it is
        another one (it is shown, but not counted, see counted_brs)."""
        refs, _ = self.ref_networks()
        xp = self.br_network(b)
        if ALL_NETWORKS or not refs or xp is None:
            return True
        return self.same_network(xp, refs)

    def counted_brs(self, mine):
        """Border routers whose partition and role count for the network (partitions, leader,
        "partitioned", score): two different Thread networks are never two partitions of one.
        - the reference network known: its border routers only (with all_thread_networks too);
        - unknown: one network seen, its border routers; several, None (ambiguous: no partition across
          them, and no border router taken as the leader);
        - a border router that announces no network counts only when none of them announces one
          (firmware without "xp": as before)."""
        nets = {k: self.br_network(b) for k, b in mine.items()}
        if all(x is None for x in nets.values()):
            return dict(mine)
        refs, _ = self.ref_networks()
        if refs:
            return {k: b for k, b in mine.items() if nets[k] is not None and self.same_network(nets[k], refs)}
        seen = []
        for k, b in mine.items():
            if b["online"] and nets[k] is not None and not self.same_network(nets[k], seen):
                seen.append(nets[k])
        if len(seen) > 1:
            return None
        return {k: b for k, b in mine.items() if nets[k] is not None and (not seen or self.same_network(nets[k], seen))}

    def filter_state(self):
        """What the border router list shows, said on the page: the reference network and where it
        comes from, the border routers of other networks hidden, those that announce no network."""
        with self.lock:
            refs, src = self.ref_networks()
            hidden = sum(1 for b in self.br.values() if not self.br_relevant(b))
            nets = {self.br_network(b) for b in self.br.values()}
            no_net = sum(1 for b in self.br.values() if self.br_network(b) is None) if nets - {None} else 0
            names = sorted({b.get("network") for b in self.br.values() if b.get("network") and self.br_network(b) is not None
                            and refs and self.same_network(self.br_network(b), refs)})
        return {"source": src, "all": ALL_NETWORKS, "hidden": hidden, "no_network": no_net,
                "networks": len({n for n in nets if n is not None}), "names": names}

    def set_ha_networks(self, nets):
        nets = {n for n in nets if isinstance(n, int) and not isinstance(n, bool) and n > 0}
        if not nets:
            return
        with self.lock:
            changed = nets != self.ha_networks
            self.ha_networks = set(nets)
            others = [b for b in self.br.values() if not self.br_relevant(b)]
            say, self._nets_said = changed or not self._nets_said, True
        if changed:
            self._save_networks()
        if say:
            LOG.info(t("Thread network: {nets}{others}",
                       nets=", ".join(f"{n:016x}" for n in sorted(nets)),
                       others=t(" ({n} other networks ignored)", n=len(others)) if others else ""))
        self.dirty = True

    def _load_networks(self):
        saved = load_json(NETWORKS_FILE)
        try:
            nets = {int(str(x), 16) for x in (saved or {}).get("nodes", [])}
        except (AttributeError, TypeError, ValueError):
            nets = set()
        self.ha_networks = {n for n in nets if n > 0}

    def _save_networks(self):
        try:
            save_json(NETWORKS_FILE, {"nodes": [f"{n:016x}" for n in sorted(self.ha_networks)]})
        except OSError as err:
            LOG.warning(t("Cannot write {file}: {err}", file=NETWORKS_FILE, err=err))

    # ---------------------------------------------------------------- bursts
    def note_flap(self, type_, name):
        """Service withdrawn then re-announced: counted in the current burst."""
        now = time.time()
        if self.burst is None:
            self.burst = {"start": now, "last": now, "matter": set(), "br": set(), "cast": set()}
        self.burst["last"] = now
        if type_ == T_MATTER:
            parsed = matter_instance(short(name, T_MATTER))   # a renamed copy "… (5)" is the same node
            if parsed:
                self.burst["matter"].add(parsed[1])
        elif type_ == T_MESHCOP:
            self.burst["br"].add(name)
        else:
            self.burst["cast"].add(name)

    def flush_burst(self, force=False):
        b = self.burst
        if not b or (not force and time.time() - b["last"] < 30):
            return
        self.burst = None
        self.bursts_count += 1
        t0 = datetime.fromtimestamp(b["start"]).strftime("%H:%M:%S")
        t1 = datetime.fromtimestamp(b["last"]).strftime("%H:%M:%S")
        parts = []
        if b["matter"]:
            parts.append(tn("{n} Matter node", "{n} Matter nodes", len(b["matter"])))
        if b["br"]:
            parts.append(tn("{n} border router", "{n} border routers", len(b["br"])))
        if b["cast"]:
            parts.append(tn("{n} smart speaker", "{n} smart speakers", len(b["cast"])))
        self.emit("mdns_burst",
                  t("mDNS burst: {parts} re-announced",
                    t0=t0, t1=t1, parts=", ".join(parts)),
                  start=t0, end=t1, duration_s=int(b["last"] - b["start"]),
                  matter=sorted(f"0x{n.lstrip('0') or '0'}" for n in b["matter"]),
                  border_routers=len(b["br"]), cast=len(b["cast"]), quiet=True)

    def confirm_pending(self):
        """Check removals older than 20s: really gone -> disappearance,
        otherwise a plain re-announcement (burst)."""
        now = time.time()
        with self.lock:
            due = [k for k, t in self.pending.items() if now - t >= 20]
        for type_, name in due:
            try:
                info = self.zc.get_service_info(type_, name, timeout=3000)
            except Exception:  # noqa: BLE001
                info = None
            with self.lock:
                if (type_, name) not in self.pending:
                    continue
                del self.pending[(type_, name)]
                if info:
                    self.note_flap(type_, name)
            if info:
                self.handle_info(type_, name, info)
            else:
                self.handle_removed(type_, name, t("announcement withdrawn, no answer"))

    # ---------------------------------------------------------------- meshcop
    def update_br(self, name, info):
        props = info.properties or {}
        key = txt_bytes(props, "id").hex() or short(name, T_MESHCOP)
        sb_raw = txt_bytes(props, "sb")
        sb = int.from_bytes(sb_raw, "big") if sb_raw else None
        role, ifst = thread_state(sb) if sb is not None else ("?", "?")
        pt_raw = txt_bytes(props, "pt")
        new = {
            "instance": short(name, T_MESHCOP),
            "network": txt_str(props, "nn"),
            "ext_pan": txt_bytes(props, "xp").hex(),
            "vendor": txt_str(props, "vn"),
            "model": txt_str(props, "mn"),
            "role": role,
            "interface": ifst,
            "bbr_primary": bool(sb is not None and (sb >> 8) & 1),
            "bbr_active": bool(sb is not None and (sb >> 7) & 1),
            "partition": pt_raw.hex() if pt_raw else "",
            "agent_id": txt_bytes(props, "id").hex(),   # border agent id: unique id of its otbr entry in HA
            "omr": parse_omr(txt_bytes(props, "omr")),
            "xa": int.from_bytes(txt_bytes(props, "xa"), "big") if len(txt_bytes(props, "xa")) == 8 else None,
            "addrs": sorted(info.parsed_addresses(IPVersion.All)),
            "port": info.port,
        }
        # what zeroconf gives can come from its memory: only a packet received is a sign of life
        answered = self.answers.last(name) if self.answers else None
        with self.lock:
            if self._br_still_forgotten(key, role, answered or time.time()):
                return   # removed by the user and announced as it was then: not news
            prev = self.br_by_name.get(name)
            self.br_by_name[name] = key
            if prev and prev != key and prev in self.br:
                # same mDNS instance, new border agent id: it is the same border router
                if key not in self.br:
                    self.br[key] = self.br.pop(prev)
                    saved = self.br_names.pop(prev, None)
                    if saved:
                        self.br_names[key] = saved
                    self._save_br_names()
                    self._clear_br_entity(prev)
                else:
                    self._drop_br(prev)
            # A border router whose Thread restarted announces itself anew, under another
            # border agent id and another instance name, while its old announcement stays on
            # the network until it expires: same addresses, same network, so the same device.
            # The new announcement takes the entry over; the old one is then ignored.
            if self._br_replaced(key, new):
                return
            if key not in self.br:
                twin = self._br_twin_now(key, new, time.time())
                if twin:
                    self._br_take_over(twin, key, new)
            old = self.br.get(key)
            now = time.time()
            if old is None:
                b = {**new, "online": True, "since": now, "fails": 0, "last_seen": answered or now, "mdns_seen": answered}
                self.br[key] = b
                self.confirm_label(key, b)
                if role == "detached":
                    self.br_names[key].setdefault("detached", []).append(now)
                    self._save_br_names()
                label = self.br_label(b)
                # back from a merge undone (_br_unmerge): it was there all along, not news
                unmerged = getattr(self, "_br_unmerged", set())
                restored = key in unmerged
                unmerged.discard(key)
                if not self.quiet and self.br_relevant(b) and not restored:
                    self.emit("br_appeared", t("Border router {name} appeared ({role})", name=label, role=t(role)),
                              br=label, role=role, partition=new["partition"], omr=new["omr"])
            else:
                b = old
                was_online = b["online"]
                if not was_online and (answered or 0) <= (b.get("since") or 0):
                    return   # offline, and nothing received from it since: a copy from memory
                # during a re-announcement, some border routers publish an empty OMR prefix
                # or partition for a few seconds: keep the last known value
                for field in ("omr", "partition"):
                    if not new[field] and old.get(field):
                        new[field] = old[field]
                changes = []
                if old.get("role") != new["role"]:
                    # role event only once the new role held ROLE_SETTLE_S (no event for a round trip)
                    if b.get("_role_from") == new["role"]:
                        b.pop("_role_from", None)
                        b.pop("_role_t", None)
                    elif "_role_from" not in b:
                        b["_role_from"], b["_role_t"] = old.get("role"), now
                for field, txt in (("partition", t("partition")),
                                   ("omr", t("OMR prefix")), ("interface", t("Thread interface")),
                                   ("bbr_primary", t("primary BBR"))):
                    if old.get(field) != new[field]:
                        before, after = old.get(field), new[field]
                        if field == "bbr_primary":
                            changes.append(t("becomes primary") if after else t("no longer primary"))
                            continue
                        if field in ("role", "interface"):
                            before, after = t(str(before)), t(str(after))
                        changes.append(f"{txt} {before or '-'} → {after or '-'}")
                if role == "detached" and old.get("role") != "detached":
                    self.br_names.setdefault(key, {"name": None, "detached": []}).setdefault("detached", []).append(now)
                    self._save_br_names()
                omr_was = old.get("omr") if old.get("omr") and old.get("omr") != new["omr"] else None
                b.update(new)
                b["fails"] = 0
                if answered:
                    b["mdns_seen"] = answered
                    b["last_seen"] = max(answered, b.get("last_seen") or 0)
                self.confirm_label(key, b)
                label = self.br_label(b)
                relevant = self.br_relevant(b)
                if omr_was and relevant:
                    # the nodes on this prefix must change their address: the ones that do not
                    # follow are unreachable (stale_prefix)
                    self.omr_left[omr_was] = (now, label)
                    self._save_prefixes()
                if not was_online:
                    down = now - (b.get("since") or now)
                    b["online"] = True
                    b["since"] = now
                    if self.br_names.get(key, {}).pop("offline_since", None):
                        self._save_br_names()
                    if relevant:
                        self.emit("br_back", t("Border router {name} back ({d})", name=label, d=fmt_duration(down)),
                                  br=label, offline_s=int(down), role=role)
                if changes and relevant:
                    self.emit("br_change", t("Border router {name}: ", name=label) + "; ".join(changes),
                              br=label, changes=changes)
            self._remember_br(key, name, b)
            self.dirty = True
        self.check_global()

    @staticmethod
    def _br_addrs(b):
        """Addresses that tell a device (link-local ones are the same on every network)."""
        return {a for a in b.get("addrs") or [] if not str(a).lower().startswith("fe80")}

    def _br_iids(self, b):
        """Interface ids built from a hardware address (EUI-64: "ff:fe" in the middle) of the global
        IPv6 addresses of a border router: they belong to one network card, whatever IPv4 address it
        is given."""
        out = set()
        for a in self._br_addrs(b):
            if ":" not in str(a):
                continue
            try:
                iid = ipaddress.IPv6Address(str(a)).packed[8:]
            except ValueError:
                continue
            if iid[3:5] == b"\xff\xfe":
                out.add(iid)
        return out

    def _br_distinct(self, a, b):
        """True when two announcements cannot be one device: another vendor or model, or global IPv6
        addresses on both sides with no proof of one device: no address in common and no hardware-based
        interface id in common. An IPv4 address alone proves nothing (a router may give it to another
        device while the old entry keeps it in memory)."""
        for field in ("vendor", "model"):
            if a.get(field) and b.get(field) and a[field] != b[field]:
                return True
        v6a = {x for x in self._br_addrs(a) if ":" in str(x)}
        v6b = {x for x in self._br_addrs(b) if ":" in str(x)}
        return bool(v6a and v6b and not v6a & v6b and not self._br_iids(a) & self._br_iids(b))

    def _br_twin(self, key, new):
        """Key of the entry that is the same device as this announcement (lock held): same Thread
        network, an address in common (not link-local), nothing that tells two devices apart, and
        only one such entry online (an address shared by several tells nothing)."""
        addrs = self._br_addrs(new)
        if not addrs:
            return None
        found = [other for other, b in self.br.items()
                 if other != key and b.get("ext_pan") == new.get("ext_pan") and self._br_addrs(b) & addrs
                 and not self._br_distinct(b, new)]
        live = [other for other in found if self.br[other].get("online")]
        pool = live or found
        return pool[0] if len(pool) == 1 else None

    def _br_twin_now(self, key, new, now):
        """Twin that a new announcement may take over now (lock held): not one announced in the last
        BR_MERGE_QUIET_S, which is a device still alive on its own (two devices can share an address
        for a while). A real restart is folded later, once the old announcement is silent
        (_br_fold_stale)."""
        twin = self._br_twin(key, new)
        if twin and now - (self.br[twin].get("mdns_seen") or 0) < BR_MERGE_QUIET_S:
            return None
        return twin

    def _br_replaced(self, key, new=None):
        """True for the key of an old announcement whose device announces itself under another
        key, as long as that one is online (lock held). An announcement that cannot be that device
        (see _br_distinct) is not ignored: an earlier version merged it by mistake, it leaves
        "replaces" and is a border router of its own again."""
        for k, saved in list(self.br_names.items()):   # a split may give key its entry back
            if key not in (saved.get("replaces") or []) or not (self.br.get(k) or {}).get("online"):
                continue
            if new is not None and self._br_distinct(self.br[k], new):
                saved["replaces"] = [r for r in saved["replaces"] if r != key]
                if (saved.get("unmerge") or {}).get("key") == key:
                    self._br_unmerge(k, key, saved)
                self._save_br_names()
                self.emit("br_split", t("Border router {name}: announcement {new} is not the one of {old}, shown on its own again",
                                        name=self.br_label(self.br[k]), new=new.get("instance") or key[:8],
                                        old=self.br[k].get("instance") or k[:8]),
                          br=self.br_label(self.br[k]), new=new.get("instance"), old=self.br[k].get("instance"))
                continue
            return True
        return False

    def _br_unmerge(self, k, key, saved):
        """A merge undone (lock held): the entry of k had taken over the one of key, which is another
        device. The name and the history of key go back to it (its entry is made again from its
        announcement, without an "appeared" event), and k gets back what it had of its own."""
        undo = saved.pop("unmerge", None) or {}
        own = dict(undo.get("own") or {})
        own.setdefault("name", None)
        own.setdefault("detached", [])
        mine = set(own.get("replaces") or [])
        back = {f: v for f, v in saved.items() if f != "replaces"}
        back["replaces"] = [r for r in saved.get("replaces") or [] if r not in mine and r != key]
        self.br_names[key] = back
        self.br_names[k] = own
        b = self.br[k]
        b["label"] = own.get("name")
        for f in ("user_name", "_cand", "_cand_n", "_role_from", "_role_t"):
            b.pop(f, None)   # the name given in Home Assistant is read again for each one
        self._br_unmerged = getattr(self, "_br_unmerged", set()) | {key}

    def _br_merged(self, old, new, shared):
        """Says (journal and event) that two announcements were taken for one border router."""
        self.emit("br_merged", t("Border router {name}: announcement {old} replaced by {new} (same device, shared address {addr})",
                                 name=self.br_label(new), old=old.get("instance") or "?", new=new.get("instance") or "?",
                                 addr=", ".join(sorted(shared)[:2])),
                  br=self.br_label(new), old=old.get("instance"), new=new.get("instance"), shared=sorted(shared))

    def _br_take_over(self, old_key, key, new=None):
        """The entry of old_key goes on under key: its name and its history follow (lock held).
        new: the announcement of key, to tell what was shared."""
        old = dict(self.br[old_key])
        self.br[key] = self.br.pop(old_key)
        saved = self.br_names.pop(old_key, None) or {"name": None, "detached": []}
        gone = self.br_names.pop(key, None) or {}
        saved["replaces"] = sorted((set(saved.get("replaces") or []) | set(gone.get("replaces") or []) | {old_key}) - {key})[-6:]
        # what key had of its own, given back if the merge is undone (_br_unmerge)
        saved["unmerge"] = {"key": old_key, "own": {f: v for f, v in gone.items() if f != "unmerge"}}
        self.br_names[key] = saved
        self._save_br_names()
        self._clear_br_entity(old_key)
        LOG.debug("border router %s announces itself anew: %s -> %s", self.br_label(self.br[key]), old_key[:8], key[:8])
        if new is not None:
            self._br_merged(old, dict(self.br[key], **{k: v for k, v in new.items() if k in ("instance", "addrs")}),
                            self._br_addrs(old) & self._br_addrs(new))

    def _br_fold_stale(self):
        """An entry that went offline while another one, online, has its addresses on the same
        network was the old announcement of that border router: its name and its detaches go
        to the online one and it leaves the list (lock held). Returns True when one left."""
        done = False
        for key, b in list(self.br.items()):
            if b.get("online"):
                continue
            twin = self._br_twin(key, b)
            if not twin or not self.br[twin].get("online"):
                continue
            gone = self.br_names.get(key) or {}
            kept = self.br_names.setdefault(twin, {"name": None, "detached": []})
            if not kept.get("name") and gone.get("name"):
                kept["name"] = gone["name"]
                self.br[twin]["label"] = gone["name"]
            kept["detached"] = sorted(set(kept.get("detached") or []) | set(gone.get("detached") or []))
            kept["replaces"] = sorted((set(kept.get("replaces") or []) | set(gone.get("replaces") or []) | {key}) - {twin})[-6:]
            self._br_merged(b, self.br[twin], self._br_addrs(b) & self._br_addrs(self.br[twin]))
            self._drop_br(key)
            done = True
        return done

    def _remember_br(self, key, name, b):
        """Keep the last announcement of a border router, restored at the next start."""
        saved = self.br_names.setdefault(key, {"name": None, "detached": []})
        name = name or (saved.get("last") or {}).get("mdns")
        last = {k: b.get(k) for k in BR_FIELDS} | {"mdns": name}
        contact = {"mdns": b.get("mdns_seen"), "thread": b.get("thread_seen")}
        due = time.time() - saved.get("_saved_t", 0) >= 300
        if saved.get("last") != last or (due and saved.get("contact") != contact):
            saved["last"] = last
            saved["contact"] = contact
            saved["_saved_t"] = time.time()
            self._save_br_names()

    def flush_br_roles(self):
        """Role change of a border router reported once the new role held ROLE_SETTLE_S."""
        now = time.time()
        with self.lock:
            if self._br_fold_stale():
                self.dirty = True
            for b in self.br.values():
                if "_role_from" not in b or now - b["_role_t"] < ROLE_SETTLE_S:
                    continue
                before = b.pop("_role_from")
                b.pop("_role_t", None)
                after = b.get("role")
                if after == before or not b["online"] or not self.br_relevant(b):
                    continue
                label = self.br_label(b)
                change = f"{t('role')} {t(str(before)) if before else '-'} → {t(str(after)) if after else '-'}"
                self.emit("br_change", t("Border router {name}: ", name=label) + change, br=label, changes=[change])

    def _clear_br_entity(self, key):
        """Remove the MQTT entity of a border router key that is no longer used."""
        topic = f"{DISCOVERY}/sensor/{BASE}/br_{key[:16]}/config"
        self.published.discard(topic)
        self.discovered_br = {x for x in self.discovered_br if x[0] != key}
        if self.mqtt:
            self.mqtt.publish(topic, b"", retain=True)
            self.mqtt.publish(f"{BASE}/br/{key}", b"", retain=True)
        self.dirty = True

    def forget_br(self, key):
        """The user removes a border router from the list (taken away, or its Thread turned off on
        purpose), online or not: it leaves the list, the alerts, the score and its entity. Its
        announcements are then ignored while it is announced as it was; it comes back by itself as
        a new border router when it leaves and returns, or when its Thread role changes."""
        with self.lock:
            b = self.br.get(key)
            if not b:
                return False
            label = self.br_label(b)
            names = [k for k, v in self.br_by_name.items() if v == key]
            now = time.time()
            # online: its announcements are ignored while unchanged; offline: back at its next one.
            # Either way it keeps the name the user confirmed when it comes back
            self.br_forgotten[key] = {"names": names, "role": b.get("role"), "t": now, "seen": now,
                                      "ignore": bool(b.get("online")),
                                      "name": (self.br_names.get(key) or {}).get("name")}
            self._save_br_forgotten()
            self._drop_br(key)
            self.br_by_name = {k: v for k, v in self.br_by_name.items() if v != key}
        self.emit("br_removed", t("Border router {name} removed from the list", name=label), br=label)
        self.dirty = True
        return True

    def _drop_br(self, key):
        """Forget a border router key replaced by a newer one (lock held)."""
        self.br.pop(key, None)
        self.br_names.pop(key, None)
        self._save_br_names()
        self._clear_br_entity(key)

    @staticmethod
    def _saved_contact(saved):
        c = (saved or {}).get("contact") or {}
        return max([x for x in (c.get("mdns"), c.get("thread")) if x] or [0])

    def restore_brs(self):
        """At start, border routers already known keep their last state until they
        answer again, or are reported offline after BR_SILENT_S without any answer."""
        now = time.time()
        with self.lock:
            # one entry per mDNS instance: keep the key with the latest contact
            by_name = {}
            for key, saved in list(self.br_names.items()):
                name = (saved.get("last") or {}).get("mdns")
                if not name:
                    continue
                other = by_name.get(name)
                if other is None:
                    by_name[name] = key
                    continue
                if self._saved_contact(saved) > self._saved_contact(self.br_names[other]):
                    by_name[name], key = key, other
                self.br_names.pop(key, None)
                self._save_br_names()
            for key, saved in self.br_names.items():
                last = saved.get("last")
                if not last or key in self.br:
                    continue
                name = last.get("mdns")
                b = {k: v for k, v in last.items() if k != "mdns"}
                b.update({"online": True, "since": now, "fails": 0, "last_seen": now})
                if saved.get("offline_since"):
                    # offline before the restart: stays offline, without a new event
                    b.update({"online": False, "since": saved["offline_since"]})
                if saved.get("name"):
                    b["label"] = saved["name"]
                if saved.get("user_name"):
                    b["user_name"] = saved["user_name"]   # name given in Home Assistant, until read again
                c = saved.get("contact") or {}
                b["mdns_seen"], b["thread_seen"] = c.get("mdns"), c.get("thread")
                self.br[key] = b
                if name:
                    self.br_by_name[name] = key
            self.dirty = True

    @staticmethod
    def br_contact(b):
        """(time, source) of the last sign of life of a border router: mDNS answer or Thread."""
        m, th = b.get("mdns_seen"), b.get("thread_seen")
        if m is None and th is None:
            return None, None
        if th is not None and (m is None or th > m):
            return th, "thread"
        return m, "mdns"

    def _br_heard(self, key, b, heard):
        """A Matter node heard this border router `heard` seconds ago over Thread."""
        ts = time.time() - heard
        if ts > (b.get("thread_seen") or 0):
            b["thread_seen"] = ts
        if ts > (b.get("last_seen") or 0):
            b["last_seen"] = ts
        self._remember_br(key, None, b)

    def br_thread_refresh(self):
        """After each radio survey: the neighbor tables of the nodes also tell when each
        border router was last heard over Thread (keeps the offline timer fresh)."""
        live = getattr(self, "live", None)
        if not live or not live.connected:
            return
        with self.lock:
            items = [(k, b) for k, b in self.br.items() if b.get("xa") is not None]
        for key, b in items:
            heard = live.last_heard(b["xa"])
            if heard is not None:
                with self.lock:
                    self._br_heard(key, b, heard)
        self.dirty = True

    def reset_stats(self, origin):
        """Reset button: every statistic back to zero. Names, settings and the switch are kept."""
        self.healer.reset_stats()
        if getattr(self, "live", None):
            self.live.reset_contacts()
        if getattr(self, "radio", None):
            self.radio.reset()
        if getattr(self, "advisor", None):
            self.advisor.reset()
        if self.storm:
            self.storm.reset()
        if getattr(self, "quality", None):
            self.quality.reset()
        if getattr(self, "history", None):
            with self.history.lock:
                self.history.data = {}
            self.history.save()
        with self.lock:
            for v in self.br_names.values():
                v["detached"] = []
                v["contact"] = {"mdns": None, "thread": None}
            for b in self.br.values():
                b["mdns_seen"] = b["thread_seen"] = None
            self._save_br_names()
            self.bursts_count = 0
            self.dirty = True
        self.emit("stats_reset", t("Statistics reset"), origin=origin)

    def prune_gone(self):
        """Forget, in every file, the nodes that no longer exist in the Matter Server."""
        live = getattr(self, "live", None)
        if not live or not live.connected:
            return
        ids = live.node_ids()
        if not ids:
            return
        n = self.healer.prune(ids) + live.prune(ids)
        for part in (getattr(self, "quality", None), getattr(self, "matterlog", None)):
            if part:
                n += part.prune(ids)
        with self.lock:
            gone = [k for k in self.matter if _int16(k) not in ids and not self.matter[k].get("online")]
            for k in gone:
                del self.matter[k]
            # still announced on the fabric but unknown to the Matter Server. Not one of them: a node
            # reset with the Reset button (its old identity stays announced by the border routers until
            # their record of it expires), nor an announcement made from this machine (the controller
            # node of the Matter Server of Home Assistant announces itself on the fabric too)
            rt = getattr(self, "reattach", None)
            own = local_addresses()
            ghosts = sorted(k for k in self.matter if _int16(k) not in ids and self.matter[k].get("online")
                            and not (rt and rt.was_reset(_int16(k))) and not own_announcement(self.matter[k], own))
            mine = {k for k, n in self.matter.items() if own_announcement(n, own)}
        # saved again once its own announcement is recognized (its addresses come after the first save)
        if gone or mine != getattr(self, "_own_left_out", set()):
            self._own_left_out = mine
            self._save_known()
        if ghosts != getattr(self, "ghosts", []):
            self.ghosts = ghosts
            if ghosts:
                LOG.warning(t("Announced on the Matter fabric but unknown to the Matter Server: {ids}",
                              ids=", ".join("0x" + (k.lstrip("0") or "0") for k in ghosts)))
        if getattr(self, "advisor", None) and getattr(self, "radio", None) and self.radio.last:
            names = {v for v in (self.radio.last.get("names") or [])}
            if names:
                n += self.advisor.prune(names)
        if n or gone:
            LOG.info(t("Forgotten nodes: {n}", n=max(n, len(gone))))

    def br_heard_in_thread(self, b):
        """Seconds since a Matter node last heard this border router over the radio, or None."""
        live = getattr(self, "live", None)
        if not live or not live.connected or b.get("xa") is None:
            return None
        return live.last_heard(b["xa"])

    def br_gone(self, key, reason):
        """A border router is only reported offline when nothing came from it for
        BR_SILENT_S: no mDNS packet (check_brs asks it every minute) and no radio contact
        seen by a Matter node."""
        with self.lock:
            b = self.br.get(key)
            if not b or not b["online"]:
                return
            xa = b.get("xa")
            silent = time.time() - (b.get("last_seen") or 0)
        if silent < BR_SILENT_S:
            return
        heard = self.br_heard_in_thread(b)
        if (heard is None or heard > BR_HEARD_S) and xa is not None and getattr(self, "live", None) \
                and self.live.connected:
            # mDNS is silent: ask the mesh (neighbor table of a router next to it)
            heard = self.live.check_heard(xa)
        with self.lock:
            if not b["online"]:
                return
            if heard is not None and heard <= BR_HEARD_S:
                # mDNS did not answer, but the mesh still hears it: it is there
                LOG.debug("%s silent in mDNS but heard in Thread %ds ago", self.br_label(b), heard)
                self._br_heard(key, b, heard)
                return
            reason = t("not seen for {m}min", m=int(silent // 60))
            b["online"] = False
            b["since"] = time.time()
            self.br_names.setdefault(key, {"name": None, "detached": []})["offline_since"] = b["since"]
            self._save_br_names()
            label = self.br_label(b)
            if self.br_relevant(b):
                self.emit("br_offline", t("Border router {name} offline", name=label,
                                          reason=reason, role=t(b.get("role") or "?")),
                          br=label, role=b.get("role"), reason=reason)
            self.dirty = True
        self.check_global()

    # ---------------------------------------------------------------- matter
    def update_matter(self, name, info):
        parsed = matter_instance(short(name, T_MATTER))
        if not parsed:
            return
        fabric, node, _renamed = parsed
        if FABRIC and fabric.upper() != FABRIC:
            return
        if info is not None and str(getattr(info, "server", "") or "").startswith(PROXY_HOST):
            return   # our own announcement made in the node's place (proxy_announce): not the node
        addrs = sorted(info.parsed_addresses(IPVersion.All)) if info else []
        prefixes = sorted({p for p in (prefix64(a) for a in addrs) if p})
        with self.lock:
            now = time.time()
            n = self.matter.get(node)
            is_new = n is None
            if is_new:
                n = {"online": False, "since": None, "fails": 0, "addrs": [], "prefix": None, "seen": False}
                self.matter[node] = n
                self._save_known()
            if not n["online"]:
                silent = n.pop("silent_off", False)
                if n.get("seen") and n.get("since") and not silent:
                    down = now - n["since"]
                    self.emit("matter_back", t("{node} back in mDNS ({d})", node=self.node_disp(node), d=fmt_duration(down)),
                              node=node, name=self.node_name(node), offline_s=int(down))
                elif not self.quiet and is_new and not self.node_name(node):
                    # a node known by Home Assistant seen for the first time since start is not news
                    self.emit("matter_appeared", t("Node 0x{id} unknown to Home Assistant",
                                                   id=node.lstrip("0") or "0"), node=node)
                n["online"] = True
                n["since"] = now
            n["seen"] = True
            n["fails"] = 0
            n["fabric"] = fabric.upper()   # while the fabric of Home Assistant is not known, every fabric is listened to
            n["addrs"] = addrs
            # what the announcement says, kept to identify a node unknown to the Matter Server
            # (host name: often the extended address of a Thread device), first and last seen since start
            if info is not None:
                n["host"] = str(getattr(info, "server", "") or "").rstrip(".") or None
                n["port"] = getattr(info, "port", None)
                n["txt"] = txt_of(getattr(info, "properties", None))
            n.setdefault("first", now)
            n["last"] = now
            before = n.get("prefix")
            n["prefix"] = prefixes[0] if prefixes else before
            if n["prefix"] != before:
                # saved by check_node_prefixes: one write for a whole renumbering, not one per node
                self._prefixes_dirty = True
            self.dirty = True

    def proxy_announce(self, node, ips):
        """TRIAL (2.29.0): announce a node in its place (_matter._tcp, its operational name, port
        5540) on addresses where it answers the ping, when it no longer announces itself: the
        Matter Server can then find its address again. Short TTL, withdrawn by proxy_withdraw.
        False when it cannot be done (fabric not known, name already announced by the node)."""
        from zeroconf import IPVersion, NonUniqueNameException, ServiceInfo   # noqa: PLC0415
        node = str(node).upper().zfill(16)
        raw = []
        for ip in ips:
            try:
                raw.append(socket.inet_pton(socket.AF_INET6, ip.split("%")[0]))
            except (OSError, ValueError):
                continue
        if not FABRIC or not self.zc or not raw:
            return False
        info = ServiceInfo(T_MATTER, f"{FABRIC}-{node}.{T_MATTER}", port=5540, addresses=raw,
                           server=f"{PROXY_HOST}{node.lower()}.local.", properties={"SII": "5000", "SAI": "300"},
                           host_ttl=120, other_ttl=120)
        with self.lock:
            old = self.proxies.get(node)
        if old is not None:
            # already announced in its place (kept by proxy_hold, or a recovery attempt): never a
            # second registration, which fails and used to drop the record of the one still
            # published (it could no longer be withdrawn). Same addresses: nothing to do; else updated
            if set(old.addresses_by_version(IPVersion.All)) == set(raw):   # .addresses: IPv4 only
                return True
            try:
                self.zc.update_service(info)
            except Exception as err:  # noqa: BLE001
                LOG.warning(t("Announcement in the place of {node}, update: {err}", node=self.node_disp(node), err=err))
                return False
            with self.lock:
                self.proxies[node] = info
            LOG.info(t("Announcement in the place of {node} moved to {ips}", node=self.node_disp(node), ips=", ".join(ips)))
            return True
        try:
            self.zc.register_service(info, allow_name_change=False)
        except NonUniqueNameException:
            LOG.info(t("Not announced in the place of {node}: the name is announced already", node=self.node_disp(node)))
            return False
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Announcement in the place of {node}: {err}", node=self.node_disp(node), err=err))
            return False
        with self.lock:
            self.proxies[node] = info   # kept only once published: proxy_withdraw can always find it
        LOG.info(t("Announced in the place of {node} on {ips}", node=self.node_disp(node), ips=", ".join(ips)))
        return True

    def proxy_withdraw(self, node):
        node = str(node).upper().zfill(16)
        with self.lock:
            if node in self.proxy_holds:
                return   # kept until the node announces itself (check_proxy_holds drops the hold first)
            info = self.proxies.pop(node, None)
        if info is None:
            return
        try:
            self.zc.unregister_service(info)
        except Exception as err:  # noqa: BLE001
            LOG.debug("withdraw announcement of %s: %s", node, err)

    def unknown_nodes(self):
        """Nodes announced on the fabric but unknown to the Matter Server, with their announcement."""
        with self.lock:
            return unknown_records(self.matter, list(getattr(self, "ghosts", []) or []))

    def node_name(self, node):
        """"Name (area)" of the node according to Home Assistant, or None."""
        try:
            return self.healer.label(node) if self.healer else None
        except Exception:  # noqa: BLE001
            return None

    def node_disp(self, node):
        short_hex = "0x" + (node.lstrip("0") or "0")
        name = self.node_name(node)
        return f"{name} [{short_hex}]" if name else t("Matter node {id}", id=short_hex)

    def matter_gone(self, node, reason):
        with self.lock:
            n = self.matter.get(node)
            if not n or not n["online"]:
                return
            n["online"] = False
            n["since"] = time.time()
            self.dirty = True
            h = self.healer.nodes.get(str(node).upper().zfill(16)) if self.healer else None
            if h and h.get("battery") and h.get("available"):
                # a sleepy battery node often drops out of mDNS while Home Assistant still reaches it
                n["silent_off"] = True
                LOG.debug("%s missing from mDNS (battery, available in Home Assistant)", self.node_disp(node))
                return
            self.emit("matter_offline", t("{node} missing from mDNS", node=self.node_disp(node), reason=reason),
                      node=node, name=self.node_name(node), reason=reason)
            st = self.stale_prefix(node)
            if st:
                self.emit("node_stale_prefix",
                          t("{node}: still on the old prefix {prefix} ({br}, {at})",
                            node=self.node_disp(node), prefix=st["prefix"], br=st["br"], at=st["at"]),
                          node=node, name=self.node_name(node), prefix=st["prefix"], br=st["br"])

    def _omr_now(self):
        return {b["omr"] for b in self.br.values() if b.get("online") and b.get("omr") and self.br_relevant(b)}

    def stale_prefix(self, node, thread=False):
        """{"prefix", "br", "at", "t"} when the last address announced by this node is on an OMR
        prefix the border routers no longer publish: it did not take the new prefix, so nothing
        (Matter Server, recovery attempt) can reach it until it announces itself again. Else None.
        thread: the node is a Thread node; a prefix no border router publishes now is then an old
        OMR prefix even when its change was not seen (before the add-on, more than a week ago):
        "br" and "at" are None."""
        with self.lock:
            n = self.matter.get(str(node).upper().zfill(16))
            p = (n or {}).get("prefix")
            left = self.omr_left.get(p) if p else None
            now_omr = self._omr_now()
            fav = self.favored_omr() if thread else None
            if not p or (p == fav if fav else p in now_omr):
                # with Thread Anchor, the prefix the network favors is the only current one: a
                # Google TV keeps announcing its own local prefix in its TXT even when unused
                return None
            if fav and not left:
                return {"prefix": p, "br": None, "t": None, "at": None}
            if not left:
                return {"prefix": p, "br": None, "t": None, "at": None} if thread and now_omr else None
            return {"prefix": p, "br": left[1], "t": left[0],
                    "at": time.strftime("%H:%M", time.localtime(left[0]))}

    def favored_omr(self):
        """The OMR prefix the network favors, as Thread Anchor reads it (br omrprefix), or None."""
        st = getattr(getattr(self, "anchor", None), "state", None)
        return st.get("favored") if isinstance(st, dict) and st.get("favored") else None

    # ------------------------------------------------ announcement in a node's place, kept
    def proxy_hold(self, node, ips, name):
        """The announcement in the place of a node stays until the node announces itself again on
        the prefix of the network (its own record, the one the Matter Server reads after a reconnection),
        PROXY_HOLD_S at most: withdrawn at once, the old record could come back and drop it again."""
        node = str(node).upper().zfill(16)
        with self.lock:
            self.proxy_holds[node] = {"since": time.time(), "ips": list(ips), "name": name}
        self._save_holds()

    def _save_holds(self):
        with self.lock:
            data = {k: dict(v) for k, v in self.proxy_holds.items()}
        try:
            save_json(HOLDS_FILE, data, ensure_ascii=False)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot write {file}: {err}", file=HOLDS_FILE, err=err))

    def restore_proxy_holds(self, now=None):
        """Once the start is over: the announcements kept before a restart of the app are made again, with
        their first date, unless the node announces itself since."""
        now = time.time() if now is None else now
        saved, self.holds_saved = self.holds_saved, None
        for node, h in (saved if isinstance(saved, dict) else {}).items():
            try:
                since, ips, name = float(h["since"]), [str(x) for x in h["ips"]], str(h["name"])
            except (KeyError, TypeError, ValueError):
                continue
            with self.lock:
                own = self.matter.get(node) or {}
                skip = node in self.proxy_holds or now - since >= PROXY_HOLD_S
                good = self.favored_omr() or next(iter(self._omr_now()), None)
            if skip or (own.get("online") and own.get("prefix") and own.get("prefix") == good):
                continue
            if self.proxy_announce(node, ips):
                with self.lock:
                    self.proxy_holds[node] = {"since": since, "ips": ips, "name": name}
        if saved:
            self._save_holds()

    def check_proxy_holds(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            holds = dict(self.proxy_holds)
        for node, h in holds.items():
            with self.lock:   # the border routers and the nodes change from other threads
                own = dict(self.matter.get(node) or {})
                good = self.favored_omr() or next(iter(self._omr_now()), None)
            fixed = own.get("online") and own.get("prefix") and own.get("prefix") == good
            if not fixed and now - h["since"] < PROXY_HOLD_S:
                continue
            with self.lock:
                self.proxy_holds.pop(node, None)
            self._save_holds()
            self.proxy_withdraw(node)
            if fixed:
                self.emit("proxy_released", t("{node}: announces itself again on {prefix}, announcement in its place withdrawn",
                                              node=h["name"], prefix=own["prefix"]), node=h["name"], prefix=own["prefix"])
            else:
                self.emit("proxy_expired", t("{node}: still not announcing itself on the prefix of the network after 24 h, "
                                             "announcement in its place withdrawn", node=h["name"]), node=h["name"])

    def omr_episodes_24h(self):
        """OMR prefix changes in the last 24h, as episodes (changes less than 30 min apart are one)."""
        now, n, last = time.time(), 0, None
        with self.lock:
            for x in self.omr_changes:
                if now - x < 86400:
                    if last is None or x - last > OMR_EPISODE_S:
                        n += 1
                    last = x
        return n

    # ---------------------------------------------------------------- companions
    def update_cast(self, type_, name, info):
        """Smart speaker / hub announced via Google Cast or Apple AirPlay."""
        props = info.properties or {}
        if type_ == T_CAST:
            fn, model = txt_str(props, "fn"), txt_str(props, "md")
        else:
            fn, model = short(name, T_AIRPLAY), txt_str(props, "model")
        new = {"fn": fn, "model": model, "kind": "cast" if type_ == T_CAST else "airplay",
               "addrs": sorted(info.parsed_addresses(IPVersion.All))}
        with self.lock:
            now = time.time()
            c = self.cast.get(name)
            if c is None:
                self.cast[name] = {**new, "online": True, "since": now, "fails": 0}
                if not self.quiet:
                    # the kind is said, as when it goes offline: a Google TV is not taken for a border router
                    text = 'Google Cast "{name}" appeared' if new["kind"] == "cast" else 'AirPlay "{name}" appeared'
                    self.emit("speaker_appeared", t(text, name=fn), cast=fn)
            else:
                c.update(new)
                c["fails"] = 0
                if not c["online"]:
                    down = now - (c.get("since") or now)
                    hint = t(" (restart likely)") if down < 900 else ""
                    text = 'Google Cast "{name}" back ({d})' if c["kind"] == "cast" else 'AirPlay "{name}" back ({d})'
                    self.emit("speaker_back", t(text, name=c["fn"], d=fmt_duration(down)) + hint,
                              cast=c["fn"], offline_s=int(down))
                    c["online"] = True
                    c["since"] = now
            self.dirty = True

    def cast_gone(self, name, reason):
        with self.lock:
            c = self.cast.get(name)
            if not c or not c["online"]:
                return
            c["online"] = False
            c["since"] = time.time()
            # the kind of announcement says what it is (a Google TV, a speaker…): Google Cast or AirPlay
            text = ('Google Cast "{name}" offline' if c.get("kind") == "cast"
                    else 'AirPlay "{name}" offline' if c.get("kind") == "airplay" else '"{name}" offline')
            self.emit("speaker_offline", t(text, name=c.get("fn")), cast=c.get("fn"), reason=reason,
                      cast_kind=c.get("kind"))
            self.dirty = True

    # ---------------------------------------------------------------- global
    def summary(self):
        with self.lock:
            mine = {k: b for k, b in self.br.items() if self.br_relevant(b)}
            online = [b for b in mine.values() if b["online"]]
            # partitions and leader within one Thread network only (see counted_brs)
            counted = self.counted_brs(mine)
            if counted is None:
                # several networks, none known as the reference: the partitions of each one apart (the
                # one that has most), and no border router taken as the leader (the nodes are asked)
                by_net = {}
                for b in online:
                    if (b["partition"] and b["interface"] == "active" and b["role"] != "detached"
                            and self.br_network(b) is not None):
                        by_net.setdefault(self.br_network(b), set()).add(part_key(b["partition"]))
                partitions = sorted(max(by_net.values(), key=len)) if by_net else []
                counted, leader_keys = {}, []
            else:
                leader_keys = sorted(k for k, b in counted.items() if b["online"] and b["role"] == "leader")
                # a detached border router is in no partition: the id it still announces is its last one
                # (part_key: the same characters in another order are the same partition)
                partitions = sorted({part_key(b["partition"]) for b in counted.values()
                                     if b["online"] and b["partition"] and b["interface"] == "active"
                                     and b["role"] != "detached"})
            leaders = sorted(self.br_label(self.br[k]) for k in leader_keys)
            leader_txt = ", ".join(leaders) if leaders else t("none")
            if not leaders and partitions:
                # the leader can be any router of the mesh, e.g. a bulb: not announced in mDNS
                # keyed by node id, named with the names known now: a name that arrives later
                # (Home Assistant read after the leader) is not a leader change
                mesh = self.radio.mesh_leaders() if self.radio else []
                leader_txt = ", ".join(name for _, name in mesh) if mesh else t("unknown")
                leader_keys = [key for key, _ in mesh]
                if self.quiet or not self._names_loaded():
                    # start: the roles come from before the restart, the leader found by asking a
                    # router comes at +30 s and Home Assistant gives the names at about +45 s (a
                    # leader would be "0x2C" then "0x13"). Keep the leader published before the
                    # restart, else "unknown", until the start is over and the names are there
                    saved = self.leader_saved or {}
                    leader_keys = list(saved.get("keys") or [])
                    leader_txt = saved.get("text") or t("unknown")
            st = self._settle({"parts": partitions, "leader_keys": leader_keys, "leader": leader_txt,
                               "leaders_count": len(leaders)}, counted)
            partitions, leader_keys, leader_txt = st["parts"], st["leader_keys"], st["leader"]
            if (not self.quiet and leader_keys and leader_txt != t("unknown")
                    and self.leader_saved != {"keys": list(leader_keys), "text": leader_txt}):
                self.leader_saved = {"keys": list(leader_keys), "text": leader_txt}
                self._save_leader()
            leaders_count = st["leaders_count"]
            omr = sorted({b["omr"] for b in online if b["omr"]})
            mine_k = self._own_nodes()   # the controller of the Matter Server of Home Assistant: not a node
            nodes_on = sorted(k for k, n in self.matter.items() if n["online"] and k not in mine_k)
            nodes_off = sorted(k for k, n in self.matter.items() if not n["online"] and k not in mine_k)
            node_prefixes = {}
            for k in nodes_on:
                p = self.matter[k].get("prefix")
                if p and not self._not_thread(k):   # a Wi-Fi node announces the prefix of the LAN
                    node_prefixes[p] = node_prefixes.get(p, 0) + 1
            casts_on = sorted(c["fn"] for c in self.cast.values() if c["online"])
            casts_off = sorted(c["fn"] for c in self.cast.values() if not c["online"])
            return {
                "br_online": len(online),
                "br_total": len(mine),
                "br_other_networks": len(self.br) - len(mine),
                "br_list": {self.br_label(b): (b["role"] if b["online"] else "offline") for b in mine.values()},
                "leader": leader_txt,
                "leader_keys": leader_keys,
                "bursts_count": self.bursts_count,
                "pending": len(self.pending),
                "leaders_count": leaders_count,
                "partitions": len(partitions),
                "partition_ids": partitions,
                "omr": ", ".join(omr) if omr else t("none"),
                "omr_list": omr,
                "omr_changes_24h": self.omr_episodes_24h(),
                "matter_online": len(nodes_on),
                "matter_known": len(nodes_on) + len(nodes_off),
                "matter_missing": len(nodes_off),
                "matter_missing_ids": [f"0x{n.lstrip('0') or '0'}" for n in nodes_off],
                "node_prefixes": node_prefixes,
                "cast_online": len(casts_on),
                "cast_list_online": casts_on,
                "cast_list_offline": casts_off,
                "partitioned": "ON" if len(partitions) > 1 or leaders_count > 1 else "OFF",
                "last_event": self.last_event,
                "events_count": self.events_count,
                "updated": now_iso(),
            }

    def _own_nodes(self):
        """Keys of the announcements made from this machine (the controller node of the Matter
        Server of Home Assistant announces itself on the fabric with the LAN address of the host):
        not a node of the network (see own_announcement). The addresses are read once a minute."""
        cached = self.__dict__.get("_own_cache")
        if not cached or time.time() - cached[0] > 60:
            cached = self._own_cache = (time.time(), local_addresses())
        return {k for k, n in self.matter.items() if own_announcement(n, cached[1])}

    def _not_thread(self, node):
        """True when the attributes of this node show it is not a Thread node (Wi-Fi, Ethernet):
        the prefix of its announcement is then that of the LAN, not a Thread one. Remembered, so a
        lost Matter Server link changes nothing. Unknown (not interviewed yet): False."""
        known = self.__dict__.setdefault("_lan_nodes", set())
        n = getattr(getattr(self, "live", None), "nodes", {}).get(node)
        attrs = (n or {}).get("attributes") or {}
        if attrs.get("0/53/1") is not None or is_thread(attrs):
            known.discard(node)
        elif attrs.get("0/51/0") or any(k.startswith(("0/54/", "0/55/")) for k in attrs):
            known.add(node)
        return node in known

    def _names_loaded(self):
        """Home Assistant gave the names of the nodes (read about 45 s after the start)."""
        h = getattr(self, "healer", None)
        return h is None or any(n.get("name") for n in list(h.nodes.values()))

    def _load_leader(self):
        saved = load_json(LEADER_FILE)
        if isinstance(saved, dict) and isinstance(saved.get("keys"), list) and saved.get("text"):
            self.leader_saved = {"keys": [str(k) for k in saved["keys"]], "text": str(saved["text"])}

    def _save_leader(self):
        try:
            save_json(LEADER_FILE, self.leader_saved, ensure_ascii=False)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("Cannot write {file}: {err}", file=LEADER_FILE, err=err))

    def _settle(self, raw, mine):
        """Partitions and leader as published (lock held): a change counts once it held
        SETTLE_S. A border router that left the partitions of the network and came back
        sooner is a short detach of that border router, not a partition of the network."""
        now = time.time()
        if self._settled is None or self.quiet:
            self._settled, self._unsettled = raw, None
            return raw
        st, u = self._settled, self._unsettled
        if raw != st and {k: v for k, v in raw.items() if k != "leader"} == {k: v for k, v in st.items() if k != "leader"}:
            # same leaders, only their names (a name known later): shown at once, nothing to settle
            st = self._settled = dict(st, leader=raw["leader"])
        if raw == st:
            if u:
                self._unsettled = None
                self._short_detaches += [(k, label, now - u["since"]) for k, label in u["brs"].items()]
            return st
        if u is None:
            u = self._unsettled = {"since": now, "raw": raw, "raw_t": now, "brs": {}}
        elif u["raw"] != raw:
            u["raw"], u["raw_t"] = raw, now
        for k, b in mine.items():
            if b["online"] and b["partition"] and b["role"] != "detached" and part_key(b["partition"]) not in st["parts"]:
                u["brs"][k] = self.br_label(b)
        if now - u["raw_t"] >= SETTLE_S:
            self._settled, self._unsettled = raw, None
            return raw
        return st

    def flush_short_detaches(self):
        with self.lock:
            eps, self._short_detaches = self._short_detaches, []
            for key, _label, _d in eps:
                self.br_names.setdefault(key, {"name": None, "detached": []}).setdefault("detached", []).append(time.time())
            if eps:
                self._save_br_names()
        for _key, label, d in eps:
            self.emit("br_detach", t("Border router {name}: detach ({d}s)", name=label, d=max(1, round(d))),
                      br=label, seconds=round(d, 1))

    def check_global(self):
        # mDNS callbacks and the main loop call it: without a lock, two threads can both see the
        # same change against the same previous values and say it twice
        with self.global_lock:
            self._check_global()

    def _check_global(self):
        s = self.summary()
        self.flush_short_detaches()
        leaders = (tuple(s["leader_keys"]), s["leader"])
        parts = tuple(s["partition_ids"])
        omr = tuple(s["omr_list"])
        # the ids as announced, for the event below: part_key only serves to compare
        with self.lock:
            told = {part_key(p): p for p in sorted((b.get("partition") or "" for b in self.br.values()), reverse=True)}
        known = getattr(self, "_part_ids", {})
        ids = self._part_ids = {k: known.get(k) or told.get(k, k) for k in {*parts, *(self.prev_partitions or ())}}
        if self.quiet:
            self.prev_leaders, self.prev_partitions, self.prev_omr = leaders, parts, omr
            return
        if self.prev_leaders is not None and leaders[0] != self.prev_leaders[0] \
                and self.prev_leaders[1] != t("unknown"):
            self.emit("leader_change", t("Thread leader: {before} → {after}", before=self.prev_leaders[1], after=leaders[1]),
                      before=self.prev_leaders[1], after=leaders[1])
        if self.prev_partitions is not None and parts != self.prev_partitions:
            # same count: the partition itself was replaced (new leader)
            self.emit("partition_change",
                      t("New Thread partition") if len(parts) == len(self.prev_partitions)
                      else t("Thread partitions: {before} → {after}", before=len(self.prev_partitions), after=len(parts)),
                      before=[ids[k] for k in self.prev_partitions], after=[ids[k] for k in parts])
        if self.prev_omr is not None and omr != self.prev_omr:
            now = time.time()
            with self.lock:
                self.omr_changes = [x for x in self.omr_changes if now - x < 86400] + [now]
                self.omr_left = {p: v for p, v in self.omr_left.items() if now - v[0] < OMR_LEFT_KEEP_S}
            self._save_prefixes()
            self.emit("omr_change", t("OMR prefix: {before} → {after}", before=", ".join(self.prev_omr) or t("none"),
                                      after=", ".join(omr) or t("none")),
                      before=list(self.prev_omr), after=list(omr))
            if self.healer:
                self.healer.prefix_changed()
        self.prev_leaders, self.prev_partitions, self.prev_omr = leaders, parts, omr

    def check_node_prefixes(self):
        if self._prefixes_dirty:
            self._prefixes_dirty = False
            self._save_prefixes()
        s = self.summary()
        keys = tuple(sorted(s["node_prefixes"]))
        if self.quiet:
            self.prev_node_prefixes = keys
            return
        if self.prev_node_prefixes is not None and keys != self.prev_node_prefixes:
            self.emit("node_prefix_change",
                      t("Node prefixes: {before} → {after}", before=", ".join(self.prev_node_prefixes) or t("none"),
                        after=", ".join(tn("{p} ({n} node)", "{p} ({n} nodes)", n, p=p)
                                        for p, n in sorted(s["node_prefixes"].items())) or t("none")),
                      before=list(self.prev_node_prefixes), after=s["node_prefixes"])
            if self.healer:
                self.healer.prefix_changed()
        self.prev_node_prefixes = keys

    # ---------------------------------------------------------------- zeroconf
    def on_change(self, zeroconf, service_type, name, state_change):
        self.q.put((service_type, name, state_change))

    def worker(self):
        while not self.stop.is_set():
            try:
                type_, name, change = self.q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                if change is ServiceStateChange.Removed:
                    with self.lock:
                        self.pending.setdefault((type_, name), time.time())
                else:
                    with self.lock:
                        if self.pending.pop((type_, name), None) is not None:
                            self.note_flap(type_, name)
                    info = self.zc.get_service_info(type_, name, timeout=3000)
                    if info:
                        self.handle_info(type_, name, info)
            except Exception as err:  # noqa: BLE001
                LOG.warning(t("Cannot process {name}: {err}", name=name, err=err))

    def handle_info(self, type_, name, info):
        if type_ == T_MESHCOP:
            self.update_br(name, info)
        elif type_ == T_MATTER:
            self.update_matter(name, info)
        elif type_ in COMPANIONS:
            self.update_cast(type_, name, info)

    def handle_removed(self, type_, name, reason):
        if type_ == T_MESHCOP:
            key = self.br_by_name.get(name)
            if key:
                self.br_gone(key, reason)
            else:
                with self.lock:
                    # a removed border router withdrew its announcement: its next one is a return
                    gone = [k for k, f in self.br_forgotten.items() if name in (f.get("names") or [])]
                    for k in gone:
                        self._br_unforget(k)
        elif type_ == T_MATTER:
            parsed = matter_instance(short(name, T_MATTER))
            # a renamed copy "<fabric>-<node> (5)" going away says nothing about the node: its own
            # name may still be announced
            if parsed and not parsed[2] and (not FABRIC or parsed[0].upper() == FABRIC):
                self.matter_gone(parsed[1], reason)
        elif type_ in COMPANIONS:
            self.cast_gone(name, reason)

    # ---------------------------------------------------------------- probes
    def probe_one(self, type_, name):
        try:
            info = self.zc.get_service_info(type_, name, timeout=3000)
        except Exception:  # noqa: BLE001
            info = None
        return type_, name, info

    def _keep_running(self, loop, what):
        """Run a loop of a thread again when it fails: one bad value must not stop the probes
        or the MQTT states for good while the add-on looks alive."""
        while not self.stop.is_set():
            try:
                loop()
                return
            except Exception as err:  # noqa: BLE001
                LOG.warning(t("{what} failed, started again: {err}", what=what, err=err))
                LOG.debug("%s", what, exc_info=True)
                if self.stop.wait(30):
                    return

    def prober(self):
        self._keep_running(self._prober, t("Active probes"))

    def find_fabric(self, now=None):
        """The fabric of Home Assistant, asked of the Matter Server again (once a minute) while it is not
        known: at a start of the machine the Matter Server may not answer yet, and the add-on used to
        go on without it for good. Once known, the nodes of other fabrics heard meanwhile are forgotten."""
        global FABRIC
        now = time.time() if now is None else now
        if FABRIC or not self.healer or now - getattr(self, "_fabric_t", 0) < 60:
            return bool(FABRIC)
        self._fabric_t = now
        found = self.healer.fabric_id() or ""
        if not found:
            return False
        FABRIC = found
        with self.lock:
            others = [k for k, n in self.matter.items() if n.get("fabric") and n["fabric"] != FABRIC]
            for k in others:
                del self.matter[k]
            self.dirty = True
        self._save_known()
        LOG.info(t("Home Assistant Matter fabric detected: {fabric}", fabric=FABRIC))
        return True

    def check_brs(self):
        """Ask every border router if it is there, with a question it has to answer itself (a device
        unplugged says no goodbye and stays in the memory of zeroconf for 75 minutes)."""
        with self.lock:
            known = list(self.br_by_name)
            removed = {n for f in self.br_forgotten.values() for n in f.get("names") or []} - set(known)
        answered = self.answers.ask(known + sorted(removed), self.stop)
        if self.stop.is_set():
            return
        for name in known + sorted(removed):
            if name in answered:
                info = self.probe_one(T_MESHCOP, name)[2]   # the records just received
                if info:
                    self.handle_info(T_MESHCOP, name, info)
                    continue
                with self.lock:   # it answered, its other records (addresses) are missing
                    b = self.br.get(self.br_by_name.get(name))
                    if b and b["online"]:
                        b["last_seen"] = b["mdns_seen"] = self.answers.last(name)
            elif name not in removed:
                self.br_gone(self.br_by_name.get(name), "no answer")

    def check_nodes(self):
        """Ask for the announcement of the nodes in doubt only: unavailable in Home Assistant, or no longer
        announced. The others answer Matter, the memory of zeroconf is enough. Asked on the local network
        (the border routers answer in their place), nothing goes over Thread. Returns every node in doubt:
        the memory must not be read for them, it can be 75 minutes old."""
        h, down = self.healer, set()
        if h:
            with h.lock:
                down = {k for k, n in h.nodes.items() if not n.get("available")}
        with self.lock:
            doubt = sorted((k for k, n in self.matter.items() if k in down or not n["online"]),
                           key=lambda k: self.matter[k].get("asked") or 0)
            batch = doubt[:NODES_ASKED] if not h or time.time() >= h.mass_until else []
            for k in batch:
                self.matter[k]["asked"] = time.time()
        names = [f"{FABRIC}-{k}.{T_MATTER}" for k in batch]
        answered = self.answers.ask(names, self.stop, rounds=2) if names else set()
        if not self.stop.is_set():
            for name in names:
                if name not in answered:
                    self._no_answer(T_MATTER, name)
                    continue
                info = self.probe_one(T_MATTER, name)[2]   # the records just received
                if info:
                    self.handle_info(T_MATTER, name, info)
        return set(doubt)

    def _no_answer(self, type_, name):
        with self.lock:
            if type_ in COMPANIONS:
                obj = self.cast.get(name)
            else:
                obj = self.matter.get(short(name, T_MATTER).split("-", 1)[1].upper())
            if not obj:
                return
            obj["fails"] = obj.get("fails", 0) + 1
            fails = obj["fails"]
        if fails >= OFFLINE_AFTER:
            self.handle_removed(type_, name, t("no answer to {n} probes", n=OFFLINE_AFTER))

    def _prober(self):
        """Actively query every known service: detects a disappearance even
        without a removal announcement (device unplugged, crashed, restarted)."""
        pool = getattr(self, "_probe_pool", None) or ThreadPoolExecutor(max_workers=8)
        self._probe_pool = pool
        last_browse = time.time()
        first = True
        while not self.stop.wait(30 if first else PROBE_INTERVAL):
            if first or time.time() - last_browse >= MESHCOP_REBROWSE:
                # a fresh browser queries the network again: catches a border router whose
                # announcement was missed (e.g. at start) and that probes cannot know about
                first = False
                last_browse = time.time()
                old = self.browsers.get(T_MESHCOP)
                self.browsers[T_MESHCOP] = ServiceBrowser(self.zc, T_MESHCOP, handlers=[self.on_change])
                if old:
                    old.cancel()
            self.check_brs()
            self.find_fabric()
            doubt = self.check_nodes() if FABRIC else set()
            with self.lock:
                targets = [(T_CAST if n.endswith(T_CAST) else T_AIRPLAY, n)
                           for n in self.cast]
                targets += [(T_MATTER, f"{FABRIC}-{node}.{T_MATTER}") for node in self.matter
                            if node not in doubt] if FABRIC else []
            for type_, name, info in pool.map(lambda t: self.probe_one(*t), targets):
                if info:
                    self.handle_info(type_, name, info)
                else:
                    self._no_answer(type_, name)
            self.check_node_prefixes()

    # ---------------------------------------------------------------- MQTT
    def disc(self, component, key, name, extra):
        cfg = {
            "name": name,
            "unique_id": f"{BASE}_{key}",
            "default_entity_id": f"{component}.{BASE}_{key}",
            "availability_topic": f"{BASE}/status",
            "device": DEVICE,
            **extra,
        }
        self.published.add(f"{DISCOVERY}/{component}/{BASE}/{key}/config")
        self.mqtt.publish(f"{DISCOVERY}/{component}/{BASE}/{key}/config", json.dumps(cfg, ensure_ascii=False), retain=True)

    def publish_discovery(self):
        st = f"{BASE}/state"
        sensors = [
            ("border_routers_online", t("Border routers online"), "{{ value_json.br_online }}", "mdi:router-wireless",
             "{{ {'total': value_json.br_total, 'other_networks': value_json.br_other_networks, "
             "'border_routers': value_json.br_list} | tojson }}"),
            ("thread_leader", t("Thread leader"), "{{ value_json.leader[:250] }}", "mdi:crown",
             "{{ {'leaders': value_json.leaders_count} | tojson }}"),
            ("thread_partitions", t("Thread partitions"), "{{ value_json.partitions }}", "mdi:call-split",
             "{{ {'partitions': value_json.partition_ids} | tojson }}"),
            ("omr_prefix", t("OMR prefix"), "{{ value_json.omr[:250] }}", "mdi:ip-network",
             "{{ {'prefixes': value_json.omr_list, 'node_prefixes': value_json.node_prefixes} | tojson }}"),
            ("last_event", t("Last event"), "{{ value_json.last_event }}", "mdi:message-alert-outline",
             "{{ {'events': value_json.events_count, 'mdns_bursts': value_json.bursts_count, "
             "'removals_being_checked': value_json.pending, 'updated': value_json.updated} | tojson }}"),
        ]
        for key, name, tpl, icon, attr_tpl in sensors:
            extra = {"state_topic": st, "value_template": tpl, "icon": icon,
                     "json_attributes_topic": st, "json_attributes_template": attr_tpl}
            if key in ("border_routers_online", "thread_partitions"):
                extra["state_class"] = "measurement"
            self.disc("sensor", key, name, extra)
        hs = f"{BASE}/healer"
        self.disc("sensor", "matter_nodes_unavailable", t("Unavailable nodes"), {
            "state_topic": hs, "value_template": "{{ value_json.unavailable }}",
            "json_attributes_topic": hs,
            "json_attributes_template": "{{ {'nodes': value_json.unavailable_list, 'last_ping': value_json.last_ping, "
                                        "'routing': value_json.routing} | tojson }}",
            "icon": "mdi:lan-disconnect", "state_class": "measurement"})
        self.disc("sensor", "matter_nodes_available", t("Available nodes"), {
            "state_topic": hs, "value_template": "{{ value_json.available }}",
            "icon": "mdi:lan-connect", "state_class": "measurement"})
        # nodes back just after an action on them (ping or recovery attempt), not "recovered by" it:
        # the attribute back_on_their_own counts the others
        self.disc("sensor", "recovered_by_ping", t("Back after an action"), {
            "state_topic": hs, "value_template": "{{ value_json.recovered_by_ping }}",
            "json_attributes_topic": hs,
            "json_attributes_template": "{{ {'back_on_their_own': value_json.back_on_their_own, 'gave_up': value_json.gave_up, "
                                        "'pings_sent': value_json.pings_sent, 'last_ping': value_json.last_ping, "
                                        "'since_start': value_json.since_start, 'last_24h': value_json.last_24h, "
                                        "'started': value_json.started, "
                                        "'home_assistant_ok': value_json.ha_ok, 'matter_server_ok': value_json.matter_server_ok} | tojson }}",
            "icon": "mdi:lan-check", "state_class": "total_increasing"})
        rs = f"{BASE}/radio"
        self.disc("sensor", "weak_radio_links", t("Weak links"), {
            "state_topic": rs, "value_template": "{{ value_json.weak_links }}",
            "json_attributes_topic": rs,
            "json_attributes_template": "{{ {'links': value_json.weak_links_list, 'survey_time': value_json.survey_time, "
                                        "'roles': value_json.roles} | tojson }}",
            "icon": "mdi:signal-cellular-1", "state_class": "measurement"})
        self.disc("sensor", "thread_parents", t("Thread parents"), {
            "state_topic": rs, "value_template": "{{ value_json.parents | length }}",
            "json_attributes_topic": rs, "json_attributes_template": "{{ value_json.parents | tojson }}",
            "icon": "mdi:family-tree"})
        ps = f"{BASE}/reattach"
        self.disc("sensor", "parent_search", t("Last parent search"), {
            "state_topic": ps, "value_template": "{{ value_json.date }}",
            "json_attributes_topic": ps,
            "json_attributes_template": "{{ {'checked': value_json.checked, 'poor_links': value_json.poor, "
                                        "'better': value_json.better, 'nodes': value_json.nodes} | tojson }}",
            "icon": "mdi:family-tree"})
        self.disc("button", "find_better_parents", t("Find better parents"), {
            "command_topic": f"{BASE}/reattach/set", "payload_press": "PRESS", "icon": "mdi:magnet"})
        ls = f"{BASE}/labels"
        self.disc("sensor", "nodes_to_rename", t("Nodes to rename"), {
            "state_topic": ls, "value_template": "{{ value_json.to_rename }}",
            "json_attributes_topic": ls,
            "json_attributes_template": "{{ {'nodes': value_json.nodes, 'in_sync': value_json.in_sync, "
                                        "'checked': value_json.date, 'last_rename': value_json.last_rename} | tojson }}",
            "icon": "mdi:tag-text-outline", "state_class": "measurement"})
        self.disc("button", "rename_nodes", t("Rename nodes"), {
            "command_topic": f"{BASE}/rename/set", "payload_press": "PRESS", "icon": "mdi:tag-edit-outline"})
        self.disc("button", "ping_all_nodes", t("Ping all nodes"), {
            "command_topic": f"{BASE}/ping_all/set", "payload_press": "PRESS", "icon": "mdi:access-point-check"})
        self.disc("button", "reset_statistics", t("Reset statistics"), {
            "command_topic": f"{BASE}/reset/set", "payload_press": "PRESS", "icon": "mdi:restore",
            "entity_category": "config"})
        self.disc("switch", "auto_recovery", t("Automatic recovery"), {
            "state_topic": hs, "value_template": "{{ value_json.auto }}",
            "command_topic": f"{BASE}/healer/set", "payload_on": "ON", "payload_off": "OFF",
            "icon": "mdi:auto-fix"})
        qs = f"{BASE}/quality"
        self.disc("sensor", "network_quality", t("Network quality"), {
            "state_topic": qs, "value_template": "{{ value_json.score }}",
            "unit_of_measurement": "%", "state_class": "measurement", "icon": "mdi:shield-check",
            "json_attributes_topic": qs,
            "json_attributes_template": "{{ {'parts': value_json.parts, 'capped': value_json.capped, "
                                        "'minutes': value_json.minutes, 'score_24h': value_json.score_24h, "
                                        "'capped_24h': value_json.capped_24h, "
                                        "'parts_24h': value_json.parts_24h, 'median_response_ms': value_json.median_response_ms, "
                                        "'probed_nodes': value_json.probed_nodes, "
                                        "'passive_contact': value_json.passive_contact} | tojson }}"})
        self.disc("binary_sensor", "thread_network_partitioned", t("Thread network partitioned"), {
            "state_topic": st, "value_template": "{{ value_json.partitioned }}",
            "device_class": "problem",
        })
        self.disc("binary_sensor", "thread_storm", t("Thread storm"), {
            "state_topic": f"{BASE}/storm", "value_template": "{{ value_json.state }}",
            "json_attributes_topic": f"{BASE}/storm", "device_class": "problem", "icon": "mdi:weather-lightning",
        })
        with self.lock:
            keys = [k for k, b in self.br.items() if self.br_relevant(b)]
        for key in keys:
            self.publish_br_discovery(key)

    def publish_br_discovery(self, key):
        with self.lock:
            b = self.br.get(key)
            if not b:
                return
            label = self.br_label(b)
        self.disc("sensor", f"br_{key[:16]}", t("Border router {name}", name=label), {
            "state_topic": f"{BASE}/br/{key}",
            "value_template": "{{ value_json.state }}",
            "json_attributes_topic": f"{BASE}/br/{key}",
            "icon": "mdi:router-network",
        })
        self.discovered_br.add((key, label))

    def publish_states(self):
        if not self.mqtt or not self.mqtt.is_connected():
            return
        s = self.summary()
        # keep "updated" as the time of the last real change: a new timestamp at
        # every publish made Home Assistant record the last event every few seconds
        sig = json.dumps({k: v for k, v in s.items() if k != "updated"}, sort_keys=True, ensure_ascii=False)
        if sig == getattr(self, "state_sig", None):
            s["updated"] = self.state_updated
        else:
            self.state_sig, self.state_updated = sig, s["updated"]
        self.mqtt.publish(f"{BASE}/state", json.dumps(s, ensure_ascii=False), retain=True)
        # not before the first read of the nodes from Home Assistant (about 45 s after the start): the
        # counts would be 0 available, 0 unavailable. The values retained from before stay meanwhile
        if self.healer and getattr(self.healer, "ha_read", True):
            self.mqtt.publish(f"{BASE}/healer", json.dumps(self.healer.summary(), ensure_ascii=False), retain=True)
        if self.radio:
            self.mqtt.publish(f"{BASE}/radio", json.dumps(self.radio.summary(), ensure_ascii=False), retain=True)
        if getattr(self, "labels", None) and self.labels.last.get("date"):
            self.mqtt.publish(f"{BASE}/labels", json.dumps(self.labels.last, ensure_ascii=False), retain=True)
        if getattr(self, "reattach", None) and self.reattach.last.get("date"):
            self.mqtt.publish(f"{BASE}/reattach", json.dumps(self.reattach.last, ensure_ascii=False), retain=True)
        if getattr(self, "quality", None):
            self.mqtt.publish(f"{BASE}/quality", json.dumps(self.quality.summary(), ensure_ascii=False), retain=True)
        if self.storm:
            self.mqtt.publish(f"{BASE}/storm", json.dumps(self.storm.summary(), ensure_ascii=False), retain=True)
        with self.lock:
            items = [(k, b) for k, b in self.br.items() if self.br_relevant(b)]
        for key, b in items:
            with self.lock:
                label = self.br_label(b)
            if (key, label) not in self.discovered_br:
                self.publish_br_discovery(key)
            payload = {
                "state": b["role"] if b["online"] else "offline",
                "name": label,
                "key": key[:16],
                **self.br_stats(key),
                "same_subnet_as_home_assistant": self.healer.same_subnet(b.get("addrs")) if self.healer else None,
                "instance": b.get("instance"),
                "role": b.get("role"),
                "thread_interface": b.get("interface"),
                "partition": b.get("partition"),
                "omr_prefix": b.get("omr"),
                "bbr_primary": b.get("bbr_primary"),
                "last_contact": (datetime.fromtimestamp(self.br_contact(b)[0]).astimezone().isoformat(timespec="seconds")
                                 if self.br_contact(b)[0] else None),
                "network": b.get("network"),
                "extended_pan_id": b.get("ext_pan"),
                "vendor": b.get("vendor"),
                "model": b.get("model"),
                "addresses": b.get("addrs"),
                "since": datetime.fromtimestamp(b["since"]).astimezone().isoformat(timespec="seconds") if b.get("since") else None,
            }
            self.mqtt.publish(f"{BASE}/br/{key}", json.dumps(payload, ensure_ascii=False), retain=True)
        self.dirty = False

    def confirmer(self):
        while not self.stop.wait(2):
            try:
                self.confirm_pending()
                self.flush_burst()
                self.flush_br_roles()
            except Exception as err:  # noqa: BLE001
                LOG.warning(t("Cannot check the removals: {err}", err=err))

    def hourly(self):
        s = self.summary()
        h = self.healer.summary() if self.healer else {}
        r = self.radio.summary() if self.radio else {}
        def count(one, many, n):
            return tn(one, many, n) if isinstance(n, int) else t(many, n=n)
        LOG.info("🕐 %s%s%s%s%s", COLORS["bold"], t("Summary"), RESET, t(": "),
                 ", ".join((count("{n} border router", "{n} border routers", s["br_online"]),
                            t("leader {leader}", leader=s["leader"]),
                            count("{n} node unavailable", "{n} nodes unavailable", h.get("unavailable", "?")),
                            count("{n} back after an action", "{n} back after an action", h.get("recovered_by_ping", "?")),
                            count("{n} back on its own", "{n} back on their own", h.get("back_on_their_own", "?")),
                            count("{n} weak link", "{n} weak links", r.get("weak_links", "?")))))

    def publisher(self):
        self._keep_running(self._publisher, t("MQTT publishing"))

    def _publisher(self):
        last_full = 0
        last_hourly = time.time()
        startup_reported = getattr(self, "_startup_reported", False)   # once, also when the loop starts again
        while not self.stop.wait(5):
            if self.storm and not self.quiet:
                try:
                    self.storm.check(self.summary())
                    self.flush_short_detaches()
                except Exception as err:  # noqa: BLE001
                    LOG.warning(t("Storm check failed: {err}", err=err))
            if not startup_reported and not self.quiet:
                s = self.summary()
                self.emit("startup", t("Monitoring ready: {br} border routers, leader {leader}, automatic recovery {auto}",
                                       v=VERSION, br=s["br_online"], leader=s["leader"], nodes=s["matter_online"],
                                       speakers=s["cast_online"], auto=t("on") if self.healer.enabled else t("off"),
                                       origin=self.healer.enabled_origin),
                          version=VERSION, br=s["br_list"], matter=s["matter_online"], cast=s["cast_list_online"],
                          auto_recovery=self.healer.enabled, auto_recovery_origin=self.healer.enabled_origin)
                startup_reported = self._startup_reported = True
                self.check_global()
                self.check_node_prefixes()
                try:
                    self.restore_proxy_holds()
                except Exception as err:  # noqa: BLE001
                    LOG.warning("proxy holds: %s", err)
            if startup_reported and not getattr(self, "_cleaned", False) and self.mqtt.is_connected() \
                    and time.time() - getattr(self, "_connected_t", time.time()) >= 30:
                # once, and only when the broker had the time to send what it keeps: with MQTT not
                # connected yet at the end of the start, nothing was found and nothing was ever removed
                self._cleaned = True
                try:
                    self.cleanup_discovery()
                except Exception as err:  # noqa: BLE001
                    LOG.warning(t("Cannot publish to MQTT: {err}", err=err))
            if self.anchor:
                # Thread Anchor and USB/IP Link publish on a change: grace times and takeover end here
                try:
                    self.anchor.update()
                except Exception as err:  # noqa: BLE001
                    LOG.warning("anchor: %s", err)
            if self.proxy_holds:
                try:
                    self.check_proxy_holds()
                except Exception as err:  # noqa: BLE001
                    LOG.warning("proxy holds: %s", err)
            if startup_reported and time.time() - getattr(self, "_names_t", 0) >= 600:
                # names the user gave the border routers in Home Assistant (device registry)
                self._names_t = time.time()
                threading.Thread(target=self._refresh_user_names_safe, daemon=True, name="br-names").start()
            if time.time() - last_hourly >= 3600:
                last_hourly = time.time()
                try:
                    self.hourly()
                except Exception as err:  # noqa: BLE001
                    LOG.warning(t("Cannot write the hourly summary: {err}", err=err))
            if self.dirty or time.time() - last_full > 60:
                try:
                    self.publish_states()
                    last_full = time.time()
                except Exception as err:  # noqa: BLE001
                    LOG.warning(t("Cannot publish to MQTT: {err}", err=err))

    def cleanup_discovery(self):
        """Remove retained discovery topics of this add-on that are no longer
        published (entities of an older version, border routers of other networks)."""
        self.mqtt.publish(f"{BASE}/advice", b"", retain=True)   # state topic of a sensor removed in 1.3.0
        for topic in list(self.retained):
            # a known border router that did not announce itself yet keeps its entity
            parts = topic.split("/")
            if len(parts) > 3 and parts[3].startswith("br_") and any(k[:16] == parts[3][3:] for k in self.br_names):
                continue
            if topic not in self.published:
                self.mqtt.publish(topic, b"", retain=True)
                LOG.info(t("🧹 obsolete entity removed: {topic}", topic=topic))
        self.retained.clear()

    # The MQTT library stops its loop for good when a callback raises: no reconnection after
    # that. Every callback is wrapped.
    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        try:
            if getattr(reason_code, "is_failure", False):
                # refused (password changed in the Mosquitto add-on…): not connected, nothing to
                # subscribe; the settings are read again for the next try
                LOG.warning(t("MQTT connection refused: {err}", err=reason_code))
                self._mqtt_refresh(client)
                return
            self._on_connect(client, reason_code)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("MQTT connection: {err}", err=err))

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        try:
            self._mqtt_refresh(client)
        except Exception as err:  # noqa: BLE001
            LOG.debug("mqtt refresh: %s", err)

    def _mqtt_refresh(self, client):
        """Read the MQTT service of the Supervisor again (at most once a minute): a broker moved,
        or a user and password changed since the start, are used from the next reconnection on
        without restarting the add-on. The password is never logged."""
        if time.time() - getattr(self, "_mq_t", 0) < 60:
            return
        self._mq_t = time.time()
        mq = _load_mqtt()
        if not mq:
            return
        now = (mq.get("host") or MQTT_HOST, int(mq.get("port") or MQTT_PORT),
               mq.get("username") or None, mq.get("password") or None)
        if now == getattr(self, "_mq_now", None):
            return
        before, self._mq_now = getattr(self, "_mq_now", None), now
        client.username_pw_set(now[2], now[3])
        if before and before[:2] != now[:2]:
            client.connect_async(now[0], now[1], keepalive=60)
        LOG.info(t("MQTT settings read again from the Supervisor"))

    def on_message(self, client, userdata, msg):
        try:
            self._on_message(msg)
        except Exception as err:  # noqa: BLE001
            LOG.warning(t("MQTT message on {topic}: {err}", topic=getattr(msg, "topic", "?"), err=err))

    def _on_connect(self, client, reason_code):
        LOG.info(t("Connected to MQTT", code=reason_code))
        self._connected_t = getattr(self, "_connected_t", None) or time.time()   # first connection: cleanup_discovery waits for it
        client.publish(f"{BASE}/status", "online", retain=True)
        client.subscribe(f"{BASE}/healer/set")
        client.subscribe(f"{BASE}/ping_all/set")
        client.subscribe(f"{BASE}/rename/set")
        client.subscribe(f"{BASE}/reattach/set")
        client.subscribe(f"{BASE}/reset/set")
        client.subscribe(f"{DISCOVERY}/+/{BASE}/+/config")
        client.subscribe(USB_LINK_TOPIC)   # USB/IP Link add-on: a radio plugged into another computer
        client.subscribe(ANCHOR_TOPIC)     # Thread Anchor add-on: OMR prefix of the border router of HA
        client.subscribe(ANCHOR_AVAIL_TOPIC)
        client.subscribe(DIAG_RESULT_TOPIC + "+")   # answers of the Thread diagnostic (recovery attempt)
        client.subscribe(READ_RESULT_TOPIC + "+")   # answers of the readings asked of Thread Anchor
        client.subscribe(CHILDREN_TOPIC)   # children Thread Anchor learned: parent of a child of a border router
        self.publish_discovery()
        self.dirty = True

    def usb_link(self, payload):
        """State of the USB/IP Link add-on (usbip_link/state): a device that is no longer
        attached is the radio of a border router cut off. Events when it is lost and back."""
        data = json.loads(payload) if payload else None
        if not isinstance(data, dict):
            return
        prev = {d.get("name"): d for d in (self.usb_links or {}).get("devices") or []}
        self.usb_links = data
        for d in data.get("devices") or []:
            name, was = d.get("name") or "?", prev.get(d.get("name"))
            if was is None and d.get("attached"):
                continue   # first state read, attached: nothing to say
            if was is not None and bool(was.get("attached")) == bool(d.get("attached")):
                continue
            if d.get("attached"):
                self.emit("usb_link_back", t("{name}: USB/IP link back ({server})", name=name, server=data.get("server")),
                          device=name, server=data.get("server"))
            else:
                self.emit("usb_link_lost", t("{name}: USB/IP link cut ({server})", name=name, server=data.get("server")),
                          device=name, server=data.get("server"), error=d.get("error"))
        if getattr(self, "anchor", None):
            self.anchor.update()   # radio cut: recovery paused; prefix (Thread Anchor, else "omr" here)
        else:
            self.omr_fixed(data.get("omr"))
        self.dirty = True

    def omr_fixed(self, omr, now=None):
        """OMR prefix the OpenThread border router is kept on by USB/IP Link (option omr_prefix).
        Lost: said at once with an error, else once off for OMR_FIXED_GRACE_S (a restart of the
        border router is followed by a new setting within the minute). Back: said if the loss was."""
        now = time.time() if now is None else now
        if not isinstance(omr, dict) or omr.get("enforced"):
            if self.omr_fixed_said and isinstance(omr, dict):
                self.emit("omr_fixed_back", t("Fixed OMR prefix {p} back in place on the border router", p=omr.get("wanted")),
                          prefix=omr.get("wanted"))
            self.omr_fixed_off, self.omr_fixed_said = None, False
            return
        if self.omr_fixed_off is None:
            self.omr_fixed_off = now
        if self.omr_fixed_said or (not omr.get("error") and now - self.omr_fixed_off < OMR_FIXED_GRACE_S):
            return
        self.omr_fixed_said = True
        cur = omr.get("current") or omr.get("mode") or t("unknown")
        # the same prefix still published, nobody imposing it any more: not "no longer in place
        # (now: the same prefix)"
        same = not omr.get("error") and omr.get("current") and omr.get("current") == omr.get("wanted")
        text = (t("Thread Anchor stopped: OMR prefix {p} still published, no longer imposed", p=omr.get("wanted"))
                if same and omr.get("stopped") else
                t("OMR prefix {p} still published, no longer imposed", p=omr.get("wanted"))
                if same else t("Fixed OMR prefix {p} no longer in place on the border router (now: {cur})",
                               p=omr.get("wanted"), cur=cur))
        self.emit("omr_fixed_lost", text + (f" ({omr['error']})" if omr.get("error") else ""),
                  prefix=omr.get("wanted"), current=omr.get("current"), mode=omr.get("mode"), error=omr.get("error"))

    def _on_message(self, msg):
        if msg.topic.startswith(f"{DISCOVERY}/"):
            if msg.retain and msg.payload:
                self.retained.add(msg.topic)
            return
        if msg.topic == USB_LINK_TOPIC:
            self.usb_link(msg.payload)
            return
        if msg.topic in (ANCHOR_TOPIC, ANCHOR_AVAIL_TOPIC):
            if self.anchor:
                # retained: sent again by the broker at (re)connection, maybe old (anchor.RETAINED_GRACE_S)
                (self.anchor.on_state if msg.topic == ANCHOR_TOPIC else self.anchor.on_available)(
                    msg.payload, retained=bool(getattr(msg, "retain", False)))
            return
        if msg.topic.startswith((DIAG_RESULT_TOPIC, READ_RESULT_TOPIC)):
            if self.anchor:
                self.anchor.on_diag(msg.topic, msg.payload)
            return
        if msg.topic == CHILDREN_TOPIC:
            if self.anchor:
                self.anchor.on_children(msg.payload)
                self.dirty = True
            return
        if msg.topic == f"{BASE}/rename/set" and getattr(self, "labels", None) and msg.payload:
            threading.Thread(target=self.labels.rename, args=(t("the button in Home Assistant"),),
                             daemon=True, name="rename").start()
            return
        if msg.topic == f"{BASE}/reattach/set" and getattr(self, "reattach", None) and msg.payload:
            threading.Thread(target=self.reattach.run_now, args=(t("the button in Home Assistant"),),
                             daemon=True, name="reattach").start()
            return
        if msg.topic == f"{BASE}/reset/set" and self.healer and msg.payload:
            threading.Thread(target=self.reset_stats, args=(t("the button in Home Assistant"),),
                             daemon=True, name="reset").start()
            return
        if msg.topic == f"{BASE}/ping_all/set" and self.healer and msg.payload:
            threading.Thread(target=self.healer.ping_all_now, args=(t("the button in Home Assistant"),),
                             daemon=True, name="ping_all").start()
            return
        if msg.topic == f"{BASE}/healer/set" and self.healer:
            self.healer.set_enabled(msg.payload.decode(errors="replace").strip().upper() == "ON",
                                    t("switch.mesh_guardian_auto_recovery in Home Assistant"))

    # ---------------------------------------------------------------- run
    def run(self):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=BASE)
        if MQTT_USER:
            client.username_pw_set(MQTT_USER, MQTT_PASS)
        self._mq_now, self._mq_t = (MQTT_HOST, MQTT_PORT, MQTT_USER, MQTT_PASS), time.time()
        client.will_set(f"{BASE}/status", "offline", retain=True)
        client.on_connect = self.on_connect
        client.on_disconnect = self.on_disconnect
        client.on_message = self.on_message
        self.healer = Healer(self, OPTIONS)
        self.anchor = Anchor(self, event_files=[EVENT_FILE + ".1", EVENT_FILE])
        self.healer.anchor = self.anchor
        self.radio = Radio(self, self.healer, OPTIONS)
        self.labels = LabelSync(self, self.healer, OPTIONS)
        self.advisor = Advisor(self)
        self.radio.advisor = self.advisor
        self.live = MatterLive(self, self.healer)
        self.radio.live = self.live
        self.labels.live = self.live
        self.reattach = Reattach(self, self.healer)
        self.reattach.live = self.live
        self.reattach.advisor = self.advisor
        # option: unavailable nodes heard on the radio recovered by the Thread diagnostic of Thread Anchor
        self.reattach.auto_diag = bool(OPTIONS.get("thread_diag_recovery", True))
        self.storm = Storm(self)
        self.healer.storm = self.storm
        self.quality = Quality(self, self.healer, self.live, OPTIONS)
        self.history = History(self)
        self.table = NodeTable(self, self.healer, self.radio, self.live, self.advisor)
        self.reattach.table = self.table
        self.table.quality = self.quality
        self.webui = WebUI(self, self.table)
        LOG.info(t("Mesh Guardian {v} starting", v=VERSION,
                   auto=t("on") if self.healer.enabled else t("off"), origin=self.healer.enabled_origin))
        global FABRIC
        if not FABRIC:
            FABRIC = self.healer.fabric_id() or ""
            if FABRIC:
                LOG.info(t("Home Assistant Matter fabric detected: {fabric}", fabric=FABRIC))
            else:
                LOG.warning(t("Matter fabric not found: every node followed"))
        self.suplog = SupervisorLog(self)
        self.matterlog = MatterLog(self)
        self.advice_on = bool(OPTIONS.get("advice", True))   # option: advice for the available nodes
        client.reconnect_delay_set(1, 60)
        client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=60)
        client.loop_start()
        self.mqtt = client

        self.zc = Zeroconf(ip_version=IPVersion.All)
        self.answers = Answers(self.zc, T_MESHCOP, T_MATTER)   # before the browsers: hears the first announcements
        self.browsers = {ty: ServiceBrowser(self.zc, ty, handlers=[self.on_change])
                         for ty in (T_MESHCOP, T_MATTER, T_CAST, T_AIRPLAY)}
        threads = [threading.Thread(target=f, daemon=True, name=f.__name__)
                   for f in (self.worker, self.worker, self.prober, self.publisher, self.confirmer,
                             self.healer.run, self.healer.run_sweeper, self.radio.run, self.radio.run_leader,
                             self.labels.run, self.live.run, self.suplog.run, self.matterlog.run, self.table.run, self.webui.run,
                             self.quality.run_probe, self.quality.run_sniffer, self.quality.run_score,
                             self.history.run, self.reattach.run_auto)]
        for th in threads:
            th.start()
        LOG.info(t("mDNS listening started", types=", ".join((T_MESHCOP, T_MATTER, T_CAST, T_AIRPLAY))))

        def shutdown(signum, _frame):
            if self.stop.is_set():
                return
            name = signal.Signals(signum).name
            self.emit("addon_stop", t("Stopping",
                                      signal=name) if signum == signal.SIGTERM else
                      t("Stopping ({signal})", signal=name), signal=name, version=VERSION)
            self.stop.set()

        signal.signal(signal.SIGTERM, shutdown)
        signal.signal(signal.SIGINT, shutdown)
        while not self.stop.is_set():
            time.sleep(1)
        try:
            self.live.save_fresh()
            self.matterlog.save()
            self.history.save()
        except Exception:  # noqa: BLE001
            pass
        for b in self.browsers.values():
            b.cancel()
        client.publish(f"{BASE}/status", "offline", retain=True)
        client.loop_stop()
        self.zc.close()


if __name__ == "__main__":
    Watch().run()
