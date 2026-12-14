#!/usr/bin/env python3
# Thread Anchor — Home Assistant add-on
# Author: Pintjes — https://github.com/Pintjes/ha-addons
# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Thread Anchor: keeps the OpenThread border router of Home Assistant on a fixed OMR prefix.

Every Thread device has an address in the OMR (off-mesh routable) prefix of the network, chosen
among the prefixes the border routers publish. A prefix a border router generates itself has a
low preference; some border routers (Google TV, Nest Hub…) replace theirs now and then, and the
whole network moves to another prefix: Matter devices drop out until they are found again.

With `omr_prefix`, the border router is given a custom OMR prefix with a higher preference
(`ot-ctl br omrconfig custom <prefix> <preference>`): every border router favors it over the low
ones and withdraws its own. OpenThread keeps this setting in memory only, so it is read again every
`check_interval` and set again at once when the border router container restarts. The prefix the
whole network favors (`br omrprefix`) is read too: it shows that the other border routers follow.

The border router is reached through the Docker API (`docker exec` in its container): Protection
mode off. Every `ot-ctl` command goes through `Anchor.otctl`, one at a time (OpenThread ignores a
command received while an asynchronous one is pending). The state is published on MQTT
(`thread_anchor/state`, retained), with entities; Mesh Guardian reads it. The Thread role of the
border router is shown too, never changed.
"""
import http.client
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import threading
import time
import urllib.request
from datetime import datetime, timezone

VERSION = "0.1.26"
LOG = logging.getLogger("thread_anchor")
STATE_TOPIC = "thread_anchor/state"
DISCOVERY = "homeassistant"
OTBR_ADDON = "core_openthread_border_router"
# app not found under that name: the border router is the running app container in which the OpenThread
# border router agent runs, whatever the app and its repository (no list of names)
OTBR_PROCESS = "otbr-agent"
OTBR_SEARCH_S = 300   # s: the containers are looked at this often at most
HANDOVER_CHECKS, HANDOVER_EVERY_S = 8, 2   # from `br omrconfig custom` to the network data: looked at again 8 times, 2 s apart
PREFERENCES = ("high", "med", "low")
ULA = ipaddress.IPv6Network("fc00::/7")   # local prefixes: the only ones accepted as omr_prefix
DOCKER_SOCK = "/run/docker.sock"
MEMORY_FILE = "/data/anchor.json"         # since when the prefix is anchored: kept over a restart
PARENT_FILE = "/data/parent_history.json"  # the last parent changes of the border router: kept over a restart
PARENT_HISTORY = 10                        # how many changes of parent are kept
CHILDREN_FILE = "/data/children.json"      # what is learned about the nodes: kept over a restart
CHILDREN_TOPIC = "thread_anchor/children"  # the same, published (retained)
CHILDREN_S = 900                           # published again this often, even unchanged
CHILDREN_KEEP_S = 7 * 86400                # a node not learned again for this long is dropped
TICK_S = 5               # s between two looks at the border router container (restart detection)
HEARTBEAT_S = 300        # the state is published again this often, even unchanged
MQTT_RETRY_S = 60        # s before the MQTT broker is looked for again when it was not found
CONFLICT_MAX = 3         # overwrites of the prefix by another tool, within CONFLICT_WINDOW_S: conflict alert
CONFLICT_WINDOW_S = 600  # the alert ends after this long without an overwrite
STOP_JOIN_S = 2         # on a stop, the loop gets this long to end before `offline` is published
DIAG_REQUEST_TOPIC = "thread_anchor/diag/request"
DIAG_RESULT_TOPIC = "thread_anchor/diag/result"
DIAG_TIMEOUT_S = 15      # at most this long for one diagnostic
DIAG_GAP_S = 10          # at most one diagnostic of the same node this often
DIAG_SCAN_TIMEOUT_S = 90   # budget of the meshdiag step (routers asked one by one)
DIAG_SCAN_GAP_S = 300      # at most one meshdiag scan of the network this often
DIAG_RESUME_S = 1800       # a scan that stopped before the end is carried on by the next ones for this long
LINK_S = 60                # the link of the border router with its parent is read at most this often
OTCTL_TRIES = 3           # an empty answer of ot-ctl is a command ignored (another one is pending): asked again
OTCTL_RETRY_S = 3          # s between two tries
OTCTL_LOCK_S = 60          # s a command waits for the one in progress
ROLES = ("disabled", "detached", "child", "router", "leader")
SEARCH_TEXTS = {           # one line of the log per step of the search for an RLOC16
    "found": "ext found, RLOC16 {d}",
    "not_found": "{n} rows, ext not in it",
    "no_answer": "no answer",
    "ext_differs": "answered with another ext ({d})",
    "error": "error: {d}",
    "not_supported": "not supported by this border router",
    "too_soon": "scan done {d} s ago, ext not in it",
    "stopped": "stopped: {d}",
    "kids": "children of {n} routers read{d}",
    "fallback": "{n} routers taken from the router table and the request, asked one by one",
    "no_list": "this router gave no list of its children",
    "asked": "{n} children asked, {d} answered, ext not among them{s}",
    "old_listed": "still listed under {d}",
    "old_gone": "not listed any more under {d}",
}

TEXTS = {
    "fr": {
        "Thread Anchor {v} starting": "Démarrage de Thread Anchor {v}",
        "No omr_prefix: the border router is only watched, nothing is set":
            "Pas d'omr_prefix : le border router est seulement observé, rien n'est imposé",
        "Invalid omr_prefix {p}: {err}": "omr_prefix {p} invalide : {err}",
        "Invalid omr_preference {p}: high, med or low": "omr_preference {p} invalide : high, med ou low",
        "an OMR prefix is a /64": "un préfixe OMR est un /64",
        "not a local prefix (ULA, fc00::/7): nothing is set":
            "ce n'est pas un préfixe local (ULA, fc00::/7) : rien n'est imposé",
        "The network does not follow: it favors {p} ({prf}) instead of {w} ({wprf})":
            "Le réseau ne suit pas : il retient {p} ({prf}) au lieu de {w} ({wprf})",
        "The network follows again: it favors {p} ({prf})": "Le réseau suit de nouveau : il retient {p} ({prf})",
        "No MQTT broker yet ({err}): the state is only in the log, tried again every {s} s":
            "Pas encore de broker MQTT ({err}) : l'état n'est que dans le journal, nouvel essai toutes les {s} s",
        "OMR prefix {p} (preference {prf}) set on the border router (it was: {was})":
            "Préfixe OMR {p} (préférence {prf}) imposé au border router (il était : {was})",
        "OMR prefix {p} (preference {prf}) in place on the border router":
            "Préfixe OMR {p} (préférence {prf}) en place sur le border router",
        "The network favors {p} ({prf})": "Le réseau retient {p} ({prf})",
        "Border router restarted: OMR prefix checked again": "Border router redémarré : préfixe OMR revérifié",
        "Parent of the border router changed: {a} -> {b}": "Parent du border router changé : {a} -> {b}",
        "Border router unreachable": "Border router injoignable",
        "Border router: cannot run a command in its container (restarting?)":
            "Border router : commande impossible dans son conteneur (redémarrage ?)",
        "Border router: no answer in time": "Border router : pas de réponse à temps",
        "Border router container not found or stopped": "Conteneur du border router introuvable ou arrêté",
        "Border router found in the app {slug}": "Border router trouvé dans l'app {slug}",
        "This border router does not know the command: {err}": "Ce border router ne connaît pas la commande : {err}",
        "Border router without `br omrconfig`: the prefix is published in the network data":
            "Border router sans `br omrconfig` : le préfixe est publié dans les données du réseau",
        "No access to the Docker API; turn Protection mode off":
            "Pas d'accès à l'API Docker ; désactiver le mode protection",
        "Connected to MQTT": "Connecté à MQTT",
        "Another tool sets the OMR prefix {p} ({prf}): set again":
            "Un autre outil impose le préfixe OMR {p} ({prf}) : réimposé",
        "No more conflict on the OMR prefix": "Plus de conflit sur le préfixe OMR",
        "Diagnostic request ignored (no usable id): {err}": "Demande de diagnostic ignorée (pas d'id utilisable) : {err}",
        "Latency request ignored (no usable id): {err}": "Demande de mesure ignorée (pas d'id utilisable) : {err}",
        "Transmit power: {now} dBm (asked: {n}, it was: {was})": "Puissance d'émission : {now} dBm (demandé : {n}, avant : {was})",
        "Transmit power not set: {err}": "Puissance d'émission non réglée : {err}",
        "Read request ignored (no usable id): {err}": "Demande de lecture ignorée (pas d'id utilisable) : {err}",
        "Reading {what}: ot-ctl {cmd}": "Lecture {what} : ot-ctl {cmd}",
        "count 10 to 200, interval_s 0.5 to 3": "count de 10 à 200, interval_s de 0,5 à 3",
        "no read of the chip answered": "aucune lecture de la puce n'a répondu",
        "Latency to the chip: {st} ({cmd}, {n} pairs): median {m} ms, p95 {p} ms, max {x} ms, {sp} above {lim} ms":
            "Aller-retour jusqu'à la puce : {st} ({cmd}, {n} paires) : médiane {m} ms, p95 {p} ms, max {x} ms, {sp} au-dessus de {lim} ms",
        "invalid rloc16: {v}": "rloc16 invalide : {v}",
        "invalid ext: {v}": "ext invalide : {v}",
        "invalid mleid: {v}": "mleid invalide : {v}",
        "rloc16, ext or mleid needed": "rloc16, ext ou mleid nécessaire",
        "mleid is not in the mesh-local prefix": "mleid n'est pas dans le préfixe mesh-local",
        "RLOC16 found by {m}": "RLOC16 trouvé par {m}",
        "Search {step}: {text}": "Recherche {step} : {text}",
        "ext found, RLOC16 {d}": "ext trouvée, RLOC16 {d}",
        "{n} rows, ext not in it": "{n} lignes, ext absente",
        "no answer": "pas de réponse",
        "answered with another ext ({d})": "a répondu avec une autre ext ({d})",
        "error: {d}": "erreur : {d}",
        "not supported by this border router": "non pris en charge par ce border router",
        "scan done {d} s ago, ext not in it": "balayage fait il y a {d} s, ext absente",
        "stopped: {d}": "arrêtée : {d}",
        "children of {n} routers read{d}": "enfants de {n} routeurs lus{d}",
        "{n} routers taken from the router table and the request, asked one by one":
            "{n} routeurs pris dans la table des routeurs et la demande, interrogés un par un",
        "this router gave no list of its children": "ce routeur n'a pas donné la liste de ses enfants",
        "{n} children asked, {d} answered, ext not among them{s}":
            "{n} enfants interrogés, {d} ont répondu, ext absente{s}",
        "; silent: {l}": " ; muets : {l}",
        "still listed under {d}": "toujours listé sous {d}",
        "not listed any more under {d}": "n'est plus listé sous {d}",
        "ot-ctl: no answer (another command pending?)": "ot-ctl : pas de réponse (autre commande en attente ?)",
        "time budget used": "budget de temps épuisé",
        "no answer to the network diagnostic": "pas de réponse au diagnostic réseau",
        "another node answers at this RLOC16: ext {got} instead of {want}":
            "une autre node répond à ce RLOC16 : ext {got} au lieu de {want}",
        "ping ok {ms} ms": "ping ok {ms} ms",
        "no ping answer": "pas de réponse au ping",
        "Diagnostic {r} ({rloc}): {ping}, {n} addresses, {o} OMR, {x} on another prefix{err}":
            "Diagnostic {r} ({rloc}) : {ping}, {n} adresses, {o} OMR, {x} sur un autre préfixe{err}",
    },
}
LANG = "en"


def t(key, **kw):
    return TEXTS.get(LANG, {}).get(key, key).format(**kw)


# ---------------------------------------------------------------- Docker API (unix socket)
class DockerError(RuntimeError):
    """The Docker API refused or could not be reached."""


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._sock_path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._sock_path)
        self.sock = s


def classify_docker_error(err):
    """(error_kind, short text key) of a Docker failure; the raw text only goes to the log."""
    s = str(err)
    low = s.lower()
    if s.startswith(("403", "[Errno 2]", "[Errno 13]")):
        return "access_denied", "No access to the Docker API; turn Protection mode off"
    if "timed out" in low:
        return "timeout", "Border router: no answer in time"
    if s[:1] == "5" or s.startswith("409") or "oci runtime" in low or "exec failed" in low or "is not running" in low:
        return "exec_failed", "Border router: cannot run a command in its container (restarting?)"
    if s.startswith("404") or "no such container" in low:
        return "not_found", "Border router container not found or stopped"
    return "other", "Border router unreachable"


def _docker(method, path, body=None, timeout=30):
    conn = _UnixHTTPConnection(DOCKER_SOCK, timeout)
    try:
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=data, headers={"Content-Type": "application/json"} if data else {})
        resp = conn.getresponse()
        raw = resp.read()
    except OSError as err:
        raise DockerError(str(err)) from err
    finally:
        conn.close()
    if resp.status >= 300:
        try:
            msg = json.loads(raw).get("message", "")
        except ValueError:
            msg = raw.decode(errors="replace").strip()
        raise DockerError(f"{resp.status} {msg}".strip())
    return raw


def demux(raw):
    """Output of a Docker exec without a tty: frames of [stream, 0, 0, 0, size (4 bytes)] + data."""
    if len(raw) < 8 or raw[0] not in (0, 1, 2) or raw[1:4] != b"\0\0\0":
        return raw.decode(errors="replace")
    out, i = [], 0
    while i + 8 <= len(raw):
        size = int.from_bytes(raw[i + 4:i + 8], "big")
        out.append(raw[i + 8:i + 8 + size])
        i += 8 + size
    return b"".join(out).decode(errors="replace")


class Docker:
    """The two calls the add-on needs: start time of a container, and a command run in it."""

    def running(self, process):
        """Names of the running app containers in which a process of that name runs (read only: nothing is run)."""
        found = []
        for c in json.loads(_docker("GET", "/containers/json")):
            name = next((n.lstrip("/") for n in c.get("Names") or [] if n.lstrip("/").startswith(("app_", "addon_"))), None)
            if not name:
                continue
            try:
                top = json.loads(_docker("GET", f"/containers/{name}/top"))
            except (DockerError, ValueError):
                continue
            if any(process in " ".join(map(str, row)) for row in top.get("Processes") or []):
                found.append(name)
        return found

    def started_at(self, container):
        info = json.loads(_docker("GET", f"/containers/{container}/json"))
        state = info.get("State") or {}
        return state.get("StartedAt") if state.get("Running") else None

    def exec(self, container, cmd, timeout=30):
        ex = json.loads(_docker("POST", f"/containers/{container}/exec",
                                {"AttachStdout": True, "AttachStderr": True, "Cmd": cmd}, timeout))
        raw = _docker("POST", f"/exec/{ex['Id']}/start", {"Detach": False, "Tty": False}, timeout)
        info = json.loads(_docker("GET", f"/exec/{ex['Id']}/json", None, timeout))
        return info.get("ExitCode"), demux(raw)


class OtctlNoAnswer(RuntimeError):
    """ot-ctl printed nothing, every time: the command was ignored (another one is pending)."""


class Stopping(RuntimeError):
    """The app is stopping: no new `ot-ctl` command is sent."""


class Gate:
    """One `ot-ctl` command at a time, first come first served. The interpreter of OpenThread is
    unique: a command received while an asynchronous one (meshdiag, networkdiagnostic, ping) is
    pending is ignored without a word. The gate is taken for ONE command, never for a whole scan."""

    def __init__(self, stop=None):
        self.cv, self.busy, self.queue = threading.Condition(), False, []
        self.stop = stop or threading.Event()    # set: whoever waits gives up at once

    def acquire(self, timeout):
        """True when the gate is ours; False after `timeout` s of waiting (real time), or at once
        when the app is stopping."""
        ticket, end = object(), time.monotonic() + timeout
        with self.cv:
            self.queue.append(ticket)
            while self.busy or self.queue[0] is not ticket:
                left = end - time.monotonic()
                if left <= 0 or self.stop.is_set():
                    self.queue.remove(ticket)
                    self.cv.notify_all()
                    return False
                self.cv.wait(min(left, 0.5))    # short waits: a stop is seen within half a second
            self.queue.pop(0)
            self.busy = True
            return True

    def release(self):
        with self.cv:
            self.busy = False
            self.cv.notify_all()


# ---------------------------------------------------------------- ot-ctl answers
CUSTOM_RE = re.compile(r"custom\s*\(\s*([0-9a-fA-F:.]+/\d+)\s*,\s*prf:\s*(\w+)\s*\)")
PREFIX_RE = re.compile(r"([0-9a-fA-F:.]+/\d+)(?:\s+prf:\s*(\w+))?")


def _lines(text):
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    for ln in lines:
        if ln.startswith("Error"):
            raise RuntimeError(ln)
    return lines


def _net(p):
    return str(ipaddress.IPv6Network(p, strict=False))


def parse_prefixes(text):
    """`prefix` -> [(prefix, flags, preference)]: the on-mesh prefixes the border router publishes itself
    ("fd00:1::/64 paros high"). A line that starts with "-" is not one of them."""
    out = []
    for ln in _lines(text):
        parts = ln.split()
        if len(parts) >= 3 and not ln.startswith("-") and "/" in parts[0]:
            try:
                out.append((_net(parts[0]), parts[1], parts[2].lower()))
            except ValueError:
                continue
    return out


def parse_omrconfig(text):
    """`br omrconfig` -> (mode, prefix, preference): ("custom", "fd00:1::/64", "high"), ("auto", None, None)…"""
    lines = _lines(text)
    for ln in lines:
        m = CUSTOM_RE.search(ln)
        if m:
            return "custom", _net(m.group(1)), m.group(2).lower()
        if ln in ("auto", "disabled"):
            return ln, None, None
    raise RuntimeError(f"unexpected answer: {lines[-1] if lines else '(empty)'}")


def parse_state(text):
    """`state` -> disabled, detached, child, router or leader."""
    for ln in _lines(text):
        if ln.lower() in ROLES:
            return ln.lower()
    raise RuntimeError(f"unexpected answer: {(_lines(text) or ['(empty)'])[0]}")


def parse_router_list(text):
    """`router list` -> router ids (`8 24 50` then `Done`). Read from the router table of the border
    router: no radio traffic."""
    ids = []
    for ln in _lines(text):
        if ln != "Done":
            ids += [int(n) for n in re.findall(r"\b\d+\b", ln)]
    return ids


LQ_WORDS = {0: "unknown", 1: "weak", 2: "medium", 3: "good"}     # Thread link quality, 0 to 3
MLE_KEYS = ("role_detached", "role_child", "role_router", "role_leader", "attach_attempts",
            "partition_id_changes", "better_partition_attach_attempts", "parent_changes")
MAC_KEYS = ("tx_total", "tx_ack_requested", "tx_acked", "tx_retry", "tx_err_cca", "tx_err_abort",
            "tx_err_busy_channel", "rx_total", "rx_err_no_frame", "rx_err_unknown_neighbor", "rx_err_sec", "rx_err_fcs")
# counters of which the change over an hour is kept (LinkStats): they only go up, until the radio or the
# border router starts again
STATS_KEYS = ("tx_total", "tx_ack_requested", "tx_acked", "tx_retry", "tx_err_cca", "tx_err_abort",
              "tx_err_busy_channel", "rx_total", "rx_err_no_frame", "rx_err_unknown_neighbor", "rx_err_sec",
              "rx_err_fcs", "role_detached", "role_child", "role_router", "parent_changes", "attach_attempts",
              "partition_id_changes")
LINK_STATS_FILE = "/data/link_stats.json"        # the baseline and the hourly changes: kept over a restart
LINK_STATS_TOPIC = "thread_anchor/link_stats"    # the last hourly changes, published (retained)
LINK_HISTORY = 72                                # hourly windows kept (3 days)
LINK_ALIGN_S = 120                               # a baseline taken this long after the hour starts is "aligned"
LINK_WINDOW_S = (3300, 5400)                     # a window shorter or longer than this is not an hour: dropped
STAT_SENSORS = (      # (key of the last window, name, unit, icon)
    ("tx_err_abort", "TX aborted per hour", None, "mdi:close-octagon-outline"),
    ("tx_err_cca", "TX CCA errors per hour", None, "mdi:radio-tower"),
    ("tx_no_ack", "TX without ack per hour", None, "mdi:email-off-outline"),
    ("tx_retry", "TX retries per hour", None, "mdi:repeat"),
    ("role_detached", "Detachments per hour", None, "mdi:lan-disconnect"),
    ("parent_changes", "Parent changes per hour", None, "mdi:swap-horizontal"),
    ("tx_err_abort_pct", "TX abort ratio", "%", "mdi:percent-outline"),
)


def _int(value):
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def parse_parent(text):
    """`parent` -> {"rloc16", "ext", "lq_in", "lq_out", "age"} of the parent of a child, or None when
    it lists none. Lines look like `Ext Addr: 5a6b7c8d9e0f1a2b`, `Rloc: 3400`, `Link Quality In: 3`."""
    out = {}
    for ln in _lines(text):
        key, _, val = ln.partition(":")
        key, val = re.sub(r"[^a-z]", "", key.lower()), val.strip()
        try:
            if key in ("extaddr", "extaddress"):
                out["ext"] = parse_ext(val)
            elif key == "rloc":
                out["rloc16"] = parse_rloc16(val)
            elif key == "linkqualityin":
                out["lq_in"] = _int(val)
            elif key == "linkqualityout":
                out["lq_out"] = _int(val)
            elif key == "age":
                out["age"] = _int(val)
        except ValueError:
            continue
    return {"rloc16": out.get("rloc16"), "ext": out.get("ext"), "lq_in": out.get("lq_in"),
            "lq_out": out.get("lq_out"), "age": out.get("age")} if out.get("rloc16") is not None else None


def parse_rows(text):
    """A table drawn with `|` columns (`neighbor table`, `router table`) -> a dict per row, by column name."""
    rows, cols = [], None
    for ln in _lines(text):
        if not ln.startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if "RLOC16" in cells:
            cols = cells
        elif cols is not None and len(cells) == len(cols):
            rows.append(dict(zip(cols, cells)))
    return rows


def parse_neighbors(text):
    """`neighbor table` -> [{"rloc16", "ext", "role" (R router, C child), "age", "rssi_avg", "rssi_last"}].
    Read from the border router: no radio traffic."""
    out = []
    for row in parse_rows(text):
        try:
            out.append({"rloc16": parse_rloc16(row["RLOC16"]), "ext": parse_ext(row["Extended MAC"]),
                        "role": row.get("Role", "").strip().upper()[:1] or None, "age": _int(row.get("Age")),
                        "rssi_avg": _int(row.get("Avg RSSI")), "rssi_last": _int(row.get("Last RSSI"))})
        except (KeyError, ValueError):
            continue
    return out


def parse_router_rows(text):
    """`router table` -> {router rloc16: {"lq_in", "lq_out", "path_cost", "ext"}}."""
    out = {}
    for row in parse_rows(text):
        try:
            out[parse_rloc16(row["RLOC16"])] = {"lq_in": _int(row.get("LQ In")), "lq_out": _int(row.get("LQ Out")),
                                                "path_cost": _int(row.get("Path Cost")),
                                                "ext": _ext_or_none(row.get("Extended MAC"))}
        except (KeyError, ValueError):
            continue
    return out


def _ext_or_none(value):
    try:
        return parse_ext(value)
    except ValueError:
        return None


def parse_counters(text, keys):
    """`counters mle` or `counters mac` -> {snake_case name: int} of the lines (`TxTotal: 12`,
    `Parent Changes: 3`) named in `keys`. OpenThread writes the counters of `counters mac` indented
    under `TxTotal` / `RxTotal` (`    TxRetry: 4`): the indentation does not matter, the names are
    unique."""
    out = {}
    for raw in (text or "").splitlines():
        if ":" not in raw:
            continue
        key, _, val = raw.strip().partition(":")
        key = re.sub(r"[\s_]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key.strip())).lower()
        n = _int(val)
        if key in keys and n is not None:
            out[key] = n
    return out


def parse_omrprefix(text):
    """`br omrprefix` -> {"local": prefix|None, "favored": prefix|None, "favored_preference": prf|None}."""
    out = {"local": None, "favored": None, "favored_preference": None}
    for ln in _lines(text):
        key, _, rest = ln.partition(":")
        key = key.strip().lower()
        if key not in ("local", "favored") or not rest.strip():
            continue
        m = PREFIX_RE.search(rest)
        if not m:
            continue
        try:
            out[key] = _net(m.group(1))
        except ValueError:
            continue
        if key == "favored" and m.group(2):
            out["favored_preference"] = m.group(2).lower()
    return out


# ---------------------------------------------------------------- what is learned about the nodes
class Children:
    """What the add-on already learns about the nodes of the network, kept and published as it comes
    (`thread_anchor/children`, retained): extended address -> RLOC16 and parent, with the way it was
    learned (`source`) and when (`read_at`). No reading of its own: it only keeps what the searches
    (meshdiag scans, tables of the border router) and the periodic reading of the link give. The parent
    of a child is its RLOC16 & 0xFC00; a router has none. A `signal` is given only when it was read
    (`toward: otbr`: measured between that node and the border router, NOT toward its own parent).
    Kept over a restart in `path`, entries not seen for CHILDREN_KEEP_S dropped."""

    def __init__(self, path=None, clock=time.time):
        self.path, self.clock = path, clock
        self.lock = threading.Lock()
        self.nodes, self.seen = {}, {}      # ext -> entry, ext -> time it was last learned (Unix)
        self.changed, self.published_at = False, None
        self._load()

    def _iso(self, ts=None):
        return datetime.fromtimestamp(self.clock() if ts is None else ts, timezone.utc).astimezone().isoformat(timespec="seconds")

    def _load(self):
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                kept = json.load(f)
            for ext, entry in kept["nodes"].items():
                parse_ext(ext)
                self.nodes[ext] = {k: entry[k] for k in ("rloc16", "parent", "role", "source", "read_at")}
                if isinstance(entry.get("signal"), dict):
                    self.nodes[ext]["signal"] = entry["signal"]
                self.seen[ext] = float(kept["seen"][ext])
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as err:
            LOG.debug("children: %s", err)
            self.nodes, self.seen = {}, {}

    def note(self, ext, rloc16, parent, role, source, signal=None):
        """One node learned: `parent` is None for a router. A change of RLOC16, parent or role is a
        change to publish; a node seen again unchanged only refreshes `read_at`."""
        try:
            ext = parse_ext(ext)
        except ValueError:
            return
        entry = {"rloc16": f"0x{rloc16:04x}", "parent": f"0x{parent:04x}" if parent is not None else None,
                 "role": role, "source": source, "read_at": self._iso()}
        if signal:
            entry["signal"] = dict(signal, toward="otbr")
        with self.lock:
            old = self.nodes.get(ext)
            if old is None or (old["rloc16"], old["parent"], old["role"]) != (entry["rloc16"], entry["parent"], role):
                self.changed = True
            self.nodes[ext], self.seen[ext] = entry, self.clock()

    def due(self):
        """To publish: something changed, or CHILDREN_S went by since the last publication."""
        with self.lock:
            return bool(self.nodes) and (self.changed or self.published_at is None
                                         or self.clock() - self.published_at >= CHILDREN_S)

    def public(self):
        with self.lock:
            now = self.clock()
            for ext in [e for e, ts in self.seen.items() if now - ts > CHILDREN_KEEP_S]:
                self.nodes.pop(ext, None)
                self.seen.pop(ext, None)
                self.changed = True
            nodes = {e: self.nodes[e] for e in sorted(self.nodes)}
        return {"version": 1, "updated": self._iso(), "count": len(nodes), "nodes": nodes}

    def published(self):
        """Called once the payload went out: nothing is due until the next change or heartbeat."""
        with self.lock:
            self.changed, self.published_at = False, self.clock()
            if not self.path:
                return
            try:
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"nodes": self.nodes, "seen": self.seen}, f)
                os.replace(tmp, self.path)
            except OSError as err:
                LOG.debug("children: %s", err)


class LinkStats:
    """The change of the counters of the border router (`counters mac`, `counters mle`) over each hour,
    to follow the health of the radio link over days (the counters themselves only say "since the
    start"). A window runs from a reading just after the hour starts to the next one (about 60 min):
    its change per counter, the frames sent without an ack (`tx_no_ack`: asked for an ack, not acked)
    and the share of aborted frames. Nothing is read for it: it keeps the counters of the link reading.
    A restart of the border router or a counter that went down starts a new baseline (no window: that
    hour is not counted); so does a window that is not an hour (add-on stopped for long). Kept over a
    restart of the add-on in `path`."""

    def __init__(self, path=None, clock=time.time):
        self.path, self.clock = path, clock
        self.baseline, self.history, self.fresh = None, [], False    # fresh: a window was added, not published
        self._load()

    def _iso(self, ts):
        return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(timespec="seconds")

    def _load(self):
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                kept = json.load(f)
            base = kept.get("baseline")
            if base:
                self.baseline = {"at": float(base["at"]), "otbr": base["otbr"], "aligned": bool(base["aligned"]),
                                 "c": {k: int(v) for k, v in base["c"].items()}}
            self.history = [h for h in kept["history"] if isinstance(h, dict) and "to" in h][-LINK_HISTORY:]
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as err:
            LOG.debug("link stats: %s", err)
            self.baseline, self.history = None, []

    def _save(self):
        if not self.path:
            return
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"baseline": self.baseline, "history": self.history}, f)
            os.replace(tmp, self.path)
        except OSError as err:
            LOG.debug("link stats: %s", err)

    def update(self, counters, otbr_started, role):
        """Called at every reading of the link with {name: int} of both counter groups. The window that
        just ended (a dict) when this reading closes one, else None."""
        now = self.clock()
        snap = {"at": now, "otbr": otbr_started, "aligned": now % 3600 < LINK_ALIGN_S,
                "c": {k: v for k, v in counters.items() if k in STATS_KEYS}}
        base = self.baseline
        if base is None or base["otbr"] != otbr_started or any(v < base["c"].get(k, 0) for k, v in snap["c"].items()):
            self.baseline = snap       # first reading, border router restarted, counter reset
            self._save()
            return None
        if now // 3600 == base["at"] // 3600:
            return None                # still in the hour of the baseline
        rec = None
        elapsed = now - base["at"]
        if base["aligned"] and LINK_WINDOW_S[0] <= elapsed <= LINK_WINDOW_S[1]:
            rec = {"from": self._iso(base["at"]), "to": self._iso(now), "seconds": int(elapsed), "role": role}
            for k, v in snap["c"].items():
                if k in base["c"]:
                    rec[k] = v - base["c"][k]
            if "tx_ack_requested" in rec and "tx_acked" in rec:
                rec["tx_no_ack"] = max(0, rec["tx_ack_requested"] - rec["tx_acked"])
            if rec.get("tx_total"):
                for k in ("tx_err_abort", "tx_no_ack", "tx_err_cca"):
                    if k in rec:
                        rec[k + "_pct"] = round(100.0 * rec[k] / rec["tx_total"], 2)
            self.history = (self.history + [rec])[-LINK_HISTORY:]
            self.fresh = True
        self.baseline = snap
        self._save()
        return rec

    @property
    def last(self):
        return self.history[-1] if self.history else None

    def public(self):
        """For the state: the last window, and since when the current one runs."""
        return {"last": self.last, "since": self._iso(self.baseline["at"]) if self.baseline else None}

    def published(self):
        self.fresh = False


# ---------------------------------------------------------------- the anchor
class Anchor:
    def __init__(self, options, docker=None, clock=time.time, memory=None, history=None, children=None,
                 stats=None):
        self.prefix, self.config_error = None, None
        raw = str(options.get("omr_prefix") or "").strip()
        self.preference = str(options.get("omr_preference") or "high").strip().lower()
        if self.preference not in PREFERENCES:
            self.config_error = t("Invalid omr_preference {p}: high, med or low", p=self.preference)
            self.preference = "high"
            raw = ""
        if raw:
            try:
                net = ipaddress.IPv6Network(raw, strict=True)
                if net.prefixlen != 64:
                    raise ValueError(t("an OMR prefix is a /64"))
                if not net.subnet_of(ULA):
                    # a global prefix published by mistake would be worse than none
                    raise ValueError(t("not a local prefix (ULA, fc00::/7): nothing is set"))
                self.prefix = str(net)
            except ValueError as err:
                self.config_error = t("Invalid omr_prefix {p}: {err}", p=raw, err=err)
        self.slug = str(options.get("otbr_addon") or "").strip() or OTBR_ADDON
        # container of an add-on: app_<slug> since add-ons became apps (2026), addon_<slug> before
        self.containers = [f"app_{self.slug}", f"addon_{self.slug}"]
        self.container = self.containers[0]
        self.interval = max(10, int(options.get("check_interval") or 30))
        # transmit power of the radio (dBm), set again after each start of the border router; None: left as it is
        try:
            self.tx_power = int(options["tx_power"]) if options.get("tx_power") not in (None, "") else None
        except (ValueError, TypeError):
            self.tx_power = None
        if self.tx_power is not None and not -20 <= self.tx_power <= 20:
            self.tx_power = None
        self.tx_done, self.tx_now = None, None   # start of the border router it was set for, and the value read back
        # how the prefix is kept: `br omrconfig custom` ("omrconfig"), or published as an on-mesh prefix with
        # `prefix add` and `netdata register` ("netdata", for a border router without `br omrconfig`: the others
        # withdraw their own prefix for one of a higher preference all the same). "auto": the first, else the second
        self.method = str(options.get("omr_method") or "auto").strip().lower()
        if self.method not in ("auto", "omrconfig", "netdata"):
            self.method = "auto"
        self.no_omrconfig = False   # the border router answered InvalidCommand to `br omrconfig`
        self.docker, self.clock = docker or Docker(), clock
        self.stopping = threading.Event()            # set on SIGTERM: no new command, waits end at once
        self.gate = Gate(self.stopping)              # every ot-ctl of the add-on goes through `otctl`
        self.sleep = self.stopping.wait              # the pause between two tries ends on a stop
        self.role = self.routers = None              # Thread role of the border router, routers it sees
        self.link, self.link_at, self.link_role = None, 0.0, None   # its link with the parent and neighbors
        self.mode = self.current = self.current_prf = self.error = self.error_kind = self.applied_at = None
        self.favored = self.favored_prf = self.local = None
        self.started_at = None
        self.applied = 0
        self.last_check = None
        self.events = []
        self.unfollowed = False      # the "network does not follow" warning was given for this episode
        self.overwrites = []         # times the border router was found on another custom prefix (recent)
        self.conflict = None         # {"prefix", "preference", "since"}: another tool keeps overwriting it (alert only)
        self.memory = memory         # file that keeps anchored_since over a restart of the add-on
        self.anchored_since = self._remember()
        self.history = history       # file that keeps the changes of parent over a restart of the add-on
        self.last_parent, self.parent_log = self._load_history()
        self.children = Children(children, clock)     # what is learned about the nodes (published)
        self.stats = LinkStats(stats, clock)          # the hourly change of the counters of the link
        self.own_rloc16 = None                        # RLOC16 of the border router, when read

    def _load_history(self):
        """(last parent seen, [{"at", "from", "to"}] of the last changes) of the earlier runs."""
        if not self.history:
            return None, []
        try:
            with open(self.history, encoding="utf-8") as f:
                kept = json.load(f)
            log = [{"at": str(e["at"]), "from": str(e["from"]), "to": str(e["to"])} for e in kept["log"]]
            last = kept.get("last")
            return (str(last) if last else None), log[-PARENT_HISTORY:]
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as err:
            LOG.debug("parent history: %s", err)
            return None, []

    def _save_history(self):
        if not self.history:
            return
        try:
            tmp = self.history + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"last": self.last_parent, "log": self.parent_log}, f)
            os.replace(tmp, self.history)
        except OSError as err:
            LOG.debug("parent history: %s", err)

    @property
    def enabled(self):
        return self.prefix is not None

    def enforced(self):
        return self.enabled and self.mode == "custom" and self.current == self.prefix \
            and self.current_prf == self.preference

    def followed(self):
        """The whole network favors the anchored prefix, with its preference."""
        return self.enforced() and self.favored == self.prefix and self.favored_prf == self.preference

    def _remember(self):
        """anchored_since of the last run, when it was for the same prefix and preference."""
        if not (self.memory and self.enabled):
            return None
        try:
            with open(self.memory, encoding="utf-8") as f:
                kept = json.load(f)
            if kept.get("prefix") == self.prefix and kept.get("preference") == self.preference:
                since = kept.get("anchored_since")
                datetime.fromisoformat(since)
                return since
        except (OSError, ValueError, TypeError, AttributeError) as err:
            LOG.debug("memory: %s", err)
        return None

    def _since(self, since):
        """Start of the unbroken period the prefix is in place (None: seen lost), kept in the memory file."""
        if since == self.anchored_since:
            return
        self.anchored_since = since
        if not self.memory:
            return
        try:
            tmp = self.memory + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"prefix": self.prefix, "preference": self.preference, "anchored_since": since}, f)
            os.replace(tmp, self.memory)
        except OSError as err:
            LOG.debug("memory: %s", err)

    def _now_iso(self):
        return datetime.fromtimestamp(self.clock(), timezone.utc).astimezone().isoformat(timespec="seconds")

    def emit(self, kind, text, level=logging.INFO, detail=None):
        # detail: the raw error, in the log only (the event and the state carry the short text)
        LOG.log(level, "%s [%s]" % (text, detail) if detail else text)
        self.events.append((kind, text))

    def _call(self, fn, *args):
        """fn(container, *args) on the border router container, trying the other naming on a 404."""
        try:
            return fn(self.container, *args)
        except DockerError as err:
            if not str(err).startswith("404"):
                raise
            first = err
        for other in self.containers:
            if other == self.container:
                continue
            try:
                res = fn(other, *args)
            except DockerError as err:
                if str(err).startswith("404"):
                    continue
                raise
            self.container = other
            return res
        for other in self._search():
            try:
                res = fn(other, *args)
            except DockerError as err:
                if str(err).startswith("404"):
                    continue
                raise
            self.container = other
            self.containers.append(other)
            LOG.info(t("Border router found in the app {slug}", slug=other.split("_", 1)[1]))
            return res
        raise first

    def _search(self):
        """Running app containers in which the border router agent runs, not tried yet; looked for
        every OTBR_SEARCH_S at most."""
        now = self.clock()
        if not hasattr(self.docker, "running") or now - self.__dict__.get("searched_at", -OTBR_SEARCH_S) < OTBR_SEARCH_S:
            return []
        self.__dict__["searched_at"] = now
        try:
            return [n for n in self.docker.running(OTBR_PROCESS) if n not in self.containers]
        except (DockerError, ValueError, TypeError, AttributeError) as err:
            LOG.debug("containers: %s", err)
            return []

    def otctl(self, *args, deadline=None, limit=None):
        """One `ot-ctl` command: the only way the add-on runs one (anchor and diagnostic alike).
        The gate is taken for this command only, so that nothing is sent while another is pending.
        An empty answer with exit code 0 (no `Done`) is a command OpenThread ignored because another
        one was pending (another client of ot-ctl, for instance): asked again OTCTL_TRIES times,
        OTCTL_RETRY_S apart, then OtctlNoAnswer. With `deadline` (clock time), `limit` is the budget
        named in the message of the timeout."""
        for attempt in range(1, OTCTL_TRIES + 1):
            if self.stopping.is_set():
                raise Stopping("stopping")
            if deadline is not None and deadline - self.clock() < 1:
                raise RuntimeError(f"timeout ({limit} s)")
            if not self.gate.acquire(OTCTL_LOCK_S):
                if self.stopping.is_set():
                    raise Stopping("stopping")
                raise OtctlNoAnswer(t("ot-ctl: no answer (another command pending?)"))
            try:
                extra = []
                if deadline is not None:
                    extra = [deadline - self.clock()]   # the wait for the gate counts
                    if extra[0] < 1:
                        raise RuntimeError(f"timeout ({limit} s)")
                code, out = self._call(self.docker.exec, ["ot-ctl", *args], *extra)
            finally:
                self.gate.release()
            if code not in (0, None) and "Done" not in out:
                last = (out.strip().splitlines() or [f"exit {code}"])[-1]
                if last.startswith("Error ") or attempt == OTCTL_TRIES:
                    raise RuntimeError(last)
                # not an answer of OpenThread: ot-ctl itself failed (its link to the agent was cut): asked again
                LOG.debug("ot-ctl %s: %s (try %d/%d)", " ".join(args), last, attempt, OTCTL_TRIES)
                self.sleep(OTCTL_RETRY_S)
                continue
            if out.strip():
                return out
            LOG.debug("ot-ctl %s: empty answer (try %d/%d)", " ".join(args), attempt, OTCTL_TRIES)
            if attempt < OTCTL_TRIES:
                self.sleep(OTCTL_RETRY_S)
        raise OtctlNoAnswer(t("ot-ctl: no answer (another command pending?)"))

    _otctl = otctl

    def restarted(self):
        """True when the border router container started again since the last look."""
        try:
            started = self._call(self.docker.started_at)
        except Exception as err:  # noqa: BLE001 - reported by the next check
            LOG.debug("started_at: %s", err)
            return False
        if started and self.started_at and started != self.started_at:
            self.started_at = started
            return True
        if started:
            self.started_at = started
        return False

    def _tx_power(self):
        """The transmit power of the options, once for each start of the border router (which forgets it).
        The chip rounds or limits it: the value read back is the one said."""
        mark = self.started_at or "start"
        if self.tx_power is None or self.tx_done == mark:
            return
        self.tx_done = mark   # also after a failure: not tried again at every reading
        try:
            was = self._otctl("txpower").split()[0]
            out = self._otctl("txpower", str(self.tx_power))
            if "Done" not in out:
                raise RuntimeError((out.strip().splitlines() or ["(empty)"])[-1])
            self.tx_now = self._otctl("txpower").split()[0]
            self.emit("tx_power", t("Transmit power: {now} dBm (asked: {n}, it was: {was})", now=self.tx_now,
                                    n=self.tx_power, was=was))
        except Exception as err:  # noqa: BLE001 - the anchor itself still works
            LOG.warning(t("Transmit power not set: {err}", err=err))

    def due(self):
        # after a failure (border router starting…), look again sooner
        wait = min(self.interval, 10) if self.error else self.interval
        return self.last_check is None or self.clock() - self.last_check >= wait

    def check(self, reason=None):
        """One reading (and the custom prefix set again when needed); True when the state changed."""
        before = self._signature()
        self.last_check = self.clock()
        was_ok, was_favored = self.enforced(), (self.favored, self.favored_prf)
        if reason == "restart":
            self.emit("otbr_restart", t("Border router restarted: OMR prefix checked again"))
        try:
            self.mode, self.current, self.current_prf = self._read_anchor()
            applied_now = False
            if self.enabled and not self._netdata():
                self._watch_conflict()
            if self.enabled and not self.enforced():
                self._since(None)   # read, and not in place: the anchoring is seen lost
            if self.enabled and not self.enforced():
                was =f"{self.mode} {self.current or ''} {self.current_prf or ''}".strip()
                self._set_anchor()
                self.applied += 1
                self.applied_at = self.clock()
                applied_now, self.unfollowed = True, False
                self.mode, self.current, self.current_prf = self._read_anchor()
                self.emit("anchor_set", t("OMR prefix {p} (preference {prf}) set on the border router (it was: {was})",
                                          p=self.prefix, prf=self.preference, was=was))
            elif self.enforced() and not was_ok:
                self.emit("anchor_ok", t("OMR prefix {p} (preference {prf}) in place on the border router",
                                         p=self.prefix, prf=self.preference))
            if self.enforced() and not self.anchored_since:
                self._since(self._now_iso())
            favored_read = False
            try:
                pr = parse_omrprefix(self._otctl("br", "omrprefix"))
                self.favored, self.favored_prf, self.local = pr["favored"], pr["favored_preference"], pr["local"]
                favored_read = True
            except Exception as err:  # noqa: BLE001 - the anchor itself still works
                LOG.debug("omrprefix: %s", err)
                self.favored = self.favored_prf = self.local = None
            self._read_role()
            self._read_link()
            self._tx_power()
            if self.favored and (self.favored, self.favored_prf) != was_favored:
                self.emit("favored", t("The network favors {p} ({prf})", p=self.favored, prf=self.favored_prf or "?"))
            if self.followed():
                if self.unfollowed:
                    self.unfollowed = False
                    self.emit("follow_back", t("The network follows again: it favors {p} ({prf})",
                                               p=self.favored, prf=self.favored_prf))
            elif self.enforced() and favored_read and not applied_now and not self.unfollowed:
                # once per episode, and not in the pass that set the prefix: the network needs a moment
                self.unfollowed = True
                self.emit("follow_lost", t("The network does not follow: it favors {p} ({prf}) instead of {w} ({wprf})",
                                           p=self.favored or "-", prf=self.favored_prf or "?", w=self.prefix,
                                           wprf=self.preference), logging.WARNING)
            self.error = self.error_kind = None
            if self.conflict:
                self.error, self.error_kind = self._conflict_text(), "conflict"
        except DockerError as err:
            kind, key = classify_docker_error(err)
            self._fail(t(key), kind=kind, raw=str(err))
        except OtctlNoAnswer as err:
            # the border router is there, another command kept it busy: what was read stays as it was
            self._fail(str(err), keep=True, kind="no_answer")
        except Stopping:
            pass     # the app stops: nothing is wrong with the border router, the state stays as it was
        except Exception as err:  # noqa: BLE001
            if "InvalidCommand" in str(err):
                self._fail(t("This border router does not know the command: {err}", err=err), kind="too_old")
            else:
                self._fail(t("Border router unreachable"), kind="other", raw=str(err) or type(err).__name__)
        return self._signature() != before

    def _netdata(self):
        """The prefix is kept as an on-mesh prefix of the network data (not with `br omrconfig`)."""
        return self.method == "netdata" or (self.method == "auto" and self.no_omrconfig)

    def _done(self, *cmd):
        out = self._otctl(*cmd)
        if "Done" not in out:
            raise RuntimeError((out.strip().splitlines() or ["(empty)"])[-1])
        return out

    def _read_anchor(self):
        """(mode, prefix, preference) of what the border router holds, by the method in use. With the network
        data: ("custom", prefix, preference) when it publishes the prefix of the options, else ("auto", None, None)."""
        if not self._netdata():
            try:
                return parse_omrconfig(self._otctl("br", "omrconfig"))
            except (DockerError, OtctlNoAnswer, Stopping):
                raise
            except Exception as err:  # noqa: BLE001
                if self.method != "auto" or "InvalidCommand" not in str(err):
                    raise
                self.no_omrconfig = True
                self.emit("method", t("Border router without `br omrconfig`: the prefix is published in the network data"))
        if self.enabled and not self.no_omrconfig and self._custom_held():
            return "auto", None, None   # still held by `br omrconfig custom`: to be handed over to the network data
        if self.enabled:
            for prefix, flags, preference in parse_prefixes(self._otctl("prefix")):
                if prefix == self.prefix and set("paos") <= set(flags):
                    return "custom", prefix, preference
        return "auto", None, None

    def _set_anchor(self):
        """Sets the prefix of the options on the border router, by the method in use."""
        if not self._netdata():
            self._done("br", "omrconfig", "custom", self.prefix, self.preference)
            return
        handed = not self.no_omrconfig and self._custom_held()
        if handed:
            # asked on a border router that knows `br omrconfig`: it must not hold a custom prefix of its own
            self._done("br", "omrconfig", "auto")
        self._publish(replace=True)
        for _ in range(HANDOVER_CHECKS if handed else 0):
            # back on auto, the border router withdraws the prefix it published itself, a moment later and
            # under the same name: looked at again for a few seconds, and published again when it is gone
            if self.sleep(HANDOVER_EVERY_S):
                raise Stopping("stopping")
            self._publish(replace=False)

    def _custom_held(self):
        """The border router holds a custom prefix with `br omrconfig` (False when it does not know the command)."""
        try:
            return parse_omrconfig(self._otctl("br", "omrconfig"))[0] == "custom"
        except (DockerError, OtctlNoAnswer, Stopping):
            raise
        except Exception as err:  # noqa: BLE001
            if "InvalidCommand" not in str(err):
                raise
            self.no_omrconfig = True
            return False

    def _publish(self, replace):
        """The prefix of the options as an on-mesh prefix of the border router, registered in the network data."""
        mine = [(flags, pref) for prefix, flags, pref in parse_prefixes(self._otctl("prefix")) if prefix == self.prefix]
        if mine and not replace and mine[0][1] == self.preference and set("paos") <= set(mine[0][0]):
            return   # still there
        if mine:
            self._done("prefix", "remove", self.prefix)   # there with another preference
        self._done("prefix", "add", self.prefix, "paros", self.preference)
        self._done("netdata", "register")

    def _conflict_text(self):
        return t("Another tool sets the OMR prefix {p} ({prf}): set again",
                 p=self.conflict["prefix"] or "-", prf=self.conflict["preference"] or "?")

    def _watch_conflict(self):
        """Another tool that sets another custom prefix (another app, a script, `ot-ctl` by hand) and
        this app answer each other, and the whole network is renumbered in turn. The border router
        found on ANOTHER custom prefix is an overwrite (back on `auto` after a restart is not). The
        prefix of the options is always set again (alert only): after CONFLICT_MAX overwrites within
        CONFLICT_WINDOW_S the state says it (`conflict`, one warning per episode), until no overwrite
        is seen for CONFLICT_WINDOW_S."""
        foreign = self.mode == "custom" and (self.current, self.current_prf) != (self.prefix, self.preference)
        now = self.clock()
        self.overwrites = [w for w in self.overwrites if now - w < CONFLICT_WINDOW_S]
        if foreign:
            self.overwrites.append(now)
        if self.conflict:
            if foreign:
                # the last prefix the other tool set; `since` stays the start of the episode
                self.conflict["prefix"], self.conflict["preference"] = self.current, self.current_prf
            elif not self.overwrites:
                self.conflict = None
                self.emit("conflict_end", t("No more conflict on the OMR prefix"))
            return
        if len(self.overwrites) >= CONFLICT_MAX:
            self.conflict = {"prefix": self.current, "preference": self.current_prf, "since": self._now_iso()}
            self.emit("conflict", self._conflict_text(), logging.WARNING)

    def _signature(self):
        """What counts as a change of the state: all of it, except the values of the link that move at
        every reading (ages, RSSI, counters), which go out with the next change or the heartbeat."""
        pub = self.public()
        link = pub.pop("thread_link")
        if link:
            parent = link.get("parent") or {}
            pub["link"] = [link.get("rloc16"), parent.get("rloc16"), parent.get("ext"), parent.get("quality"),
                           [b["rloc16"] for b in link.get("best", [])], len(link.get("parent_history", [])),
                           ((link.get("stats") or {}).get("last") or {}).get("to")]
        return json.dumps(pub, sort_keys=True)

    def _read_role(self):
        """Thread role of the border router and number of routers it sees: two reads, no radio
        traffic. Read only, shown and nothing more: the role is never changed by this add-on."""
        try:
            self.role = parse_state(self.otctl("state"))
            self.routers = None
            if self.role in ("child", "router", "leader"):
                self.routers = len(parse_router_list(self.otctl("router", "list")))
        except OtctlNoAnswer:
            LOG.debug("role: no answer, the last one is kept")
        except Exception as err:  # noqa: BLE001 - the anchor itself still works
            LOG.debug("role: %s", err)
            self.role = self.routers = None

    def _read_link(self):
        """The link of the border router with its parent and its neighbors, read from the border router
        itself (`rloc16`, `parent`, `neighbor table`, `router table`, `counters mle`, `counters mac`):
        local reads, no radio traffic, nothing written. At most one reading every LINK_S. Each part that
        cannot be read is left out (None); a command nobody answered keeps what was read before."""
        now = self.clock()
        if self.role in (None, "disabled"):
            self.link = None
            return
        if self.link is not None and self.link_role == self.role and now - self.link_at < LINK_S:
            return
        link = {"rloc16": None, "parent": None, "routers_heard": None, "best": [], "counters": {}}

        def read(cmd, parser, *extra):
            try:
                return parser(self.otctl(*cmd), *extra)
            except OtctlNoAnswer:
                raise
            except Exception as err:  # noqa: BLE001 - this part is left out, the others are still read
                LOG.debug("link %s: %s", " ".join(cmd), err)
                return None

        try:
            own = read(("rloc16",), lambda text: parse_rloc16(_lines(text)[0]))
            link["rloc16"] = f"0x{own:04x}" if own is not None else None
            self.own_rloc16 = own
            parent = read(("parent",), parse_parent) if self.role == "child" else None
            raw_nb, neighbors = read(("neighbor", "table"), lambda text: (text, parse_neighbors(text))) or (None, None)
            routers = read(("router", "table"), parse_router_rows)
            mle = read(("counters", "mle"), parse_counters, MLE_KEYS)
            mac = read(("counters", "mac"), parse_counters, MAC_KEYS)
        except OtctlNoAnswer:
            LOG.debug("link: no answer, the last reading is kept")
            return
        self._learn(neighbors, routers, own)
        by_rloc = {n["rloc16"]: n for n in neighbors or []}
        if parent:
            # the parent is looked for by its RLOC16, then by its extended address
            seen = by_rloc.get(parent["rloc16"]) or next(
                (n for n in neighbors or [] if parent["ext"] and n["ext"] == parent["ext"]), None)
            if neighbors is not None and seen is None:
                LOG.debug("link: parent 0x%04x not in the neighbor table (%d rows read), raw table:\n%s",
                          parent["rloc16"], len(neighbors), "\n".join((raw_nb or "").splitlines()[:30]))
            seen = seen or {}
            lq = [q for q in (parent["lq_in"], parent["lq_out"]) if q is not None]
            link["parent"] = {"rloc16": f"0x{parent['rloc16']:04x}", "ext": parent["ext"],
                              "lq_in": parent["lq_in"], "lq_out": parent["lq_out"],
                              "quality": LQ_WORDS.get(min(lq)) if lq else None, "age": parent["age"],
                              "rssi_avg": seen.get("rssi_avg"), "rssi_last": seen.get("rssi_last"),
                              "in_neighbor_table": bool(seen) if neighbors is not None else None}
        if neighbors is not None:
            heard = [n for n in neighbors if n["role"] == "R"]
            link["routers_heard"] = len(heard)
            heard.sort(key=lambda n: (n["rssi_avg"] is None, -(n["rssi_avg"] or 0), n["rloc16"]))
            for n in heard[:3]:
                row = (routers or {}).get(n["rloc16"], {})
                link["best"].append({"rloc16": f"0x{n['rloc16']:04x}", "ext": n["ext"], "rssi_avg": n["rssi_avg"],
                                     "rssi_last": n["rssi_last"], "age": n["age"], "lq_in": row.get("lq_in"),
                                     "lq_out": row.get("lq_out"), "path_cost": row.get("path_cost"),
                                     "is_parent": bool(parent) and n["rloc16"] == parent["rloc16"]})
        link["counters"] = {k: v for k, v in (("mle", mle), ("mac", mac)) if v}
        self.stats.update({**(mle or {}), **(mac or {})}, self.started_at, self.role)
        link["stats"] = self.stats.public()
        link["read_at"] = self._now_iso()
        # the changes of parent: seen between two readings (a back and forth within a minute is not),
        # also across a restart of the add-on or a detachment (the last parent seen is kept)
        after = (link["parent"] or {}).get("rloc16")
        if after and after != self.last_parent:
            before = self.last_parent
            self.last_parent = after
            if before:
                self.parent_log = (self.parent_log + [{"at": self._now_iso(), "from": before, "to": after}])[-PARENT_HISTORY:]
                self.emit("parent_changed", t("Parent of the border router changed: {a} -> {b}", a=before, b=after))
            self._save_history()
        link["parent_history"] = list(self.parent_log)
        self.link, self.link_at, self.link_role = link, now, self.role

    def _learn(self, neighbors, routers, own):
        """Keeps what the tables just read say about the nodes (no new reading): the routers the border
        router hears (with the signal it measures: RSSI of the neighbor table, link quality of the router
        table, both toward the border router), the routers of its router table, and its own children when
        it is itself a router (then their parent is it)."""
        heard = set()
        for n in neighbors or []:
            row = (routers or {}).get(n["rloc16"], {})
            signal = {k: v for k, v in (("rssi_avg", n["rssi_avg"]), ("rssi_last", n["rssi_last"]),
                                        ("lq_in", row.get("lq_in")), ("lq_out", row.get("lq_out"))) if v is not None}
            if n["role"] == "R":
                self.children.note(n["ext"], n["rloc16"], None, "router", "neighbor table", signal)
                heard.add(n["rloc16"])
            elif n["role"] == "C" and own is not None and own & 0x3FF == 0:
                self.children.note(n["ext"], n["rloc16"], own, "child", "neighbor table", signal)
        for rloc16, row in (routers or {}).items():
            if rloc16 not in heard and row.get("ext"):
                signal = {k: row[k] for k in ("lq_in", "lq_out") if row.get(k) is not None}
                self.children.note(row["ext"], rloc16, None, "router", "router table", signal)

    def _fail(self, txt, keep=False, kind="other", raw=None):
        if not keep:
            self.mode = self.current = self.current_prf = None
            self.favored = self.favored_prf = self.local = None
            self.role = self.routers = self.link = None
        if txt != self.error:
            self.emit("error", txt, logging.WARNING, detail=raw)
        self.error = txt
        self.error_kind = kind

    def public(self):
        return {"otbr_addon": self.slug, "wanted": self.prefix, "preference": self.preference, "mode": self.mode,
                "method": "netdata" if self._netdata() else "omrconfig",
                "current": self.current, "current_preference": self.current_prf, "enforced": self.enforced(),
                "favored": self.favored, "favored_preference": self.favored_prf, "local": self.local,
                "applied": self.applied, "applied_at": self.applied_at, "otbr_started_at": self.started_at,
                "error": self.error, "error_kind": self.error_kind, "config_error": self.config_error,
                "conflict": self.conflict,
                "anchored_since": self.anchored_since, "followed": self.followed(),
                "thread_role": self.role, "thread_routers": self.routers, "thread_link": self.link}


# ---------------------------------------------------------------- diagnostic of one node (read only)
_STOP = object()    # the time budget of the meshdiag step is used
LINK_LOCAL = ipaddress.IPv6Network("fe80::/10")
GLOBAL = ipaddress.IPv6Network("2000::/3")
EXT_RE = re.compile(r"Ext Address:\s*'?([0-9a-fA-F]{16})'?")
RLOC_RE = re.compile(r"Rloc16:\s*(0x[0-9a-fA-F]{1,4})")
EXT_ADDR_RE = re.compile(r"(?:0x)?([0-9a-fA-F]{16})")
SENT_RE = re.compile(r"(\d+) packets transmitted, (\d+) packets received")
RTT_RE = re.compile(r"Round-trip min/avg/max = [\d.]+/([\d.]+)/[\d.]+ ms")
REPLY_RE = re.compile(r"bytes from \S+: icmp_seq=\d+ hlim=\d+ time=(\d+)ms")


def parse_rloc16(value):
    """"0x6C05", "6c05" or 27653 -> 0x6c05; ValueError otherwise."""
    if isinstance(value, bool):
        raise ValueError(value)
    n = value if isinstance(value, int) else int(str(value).strip(), 16)
    if not 0 <= n <= 0xFFFE:
        raise ValueError(value)
    return n


def parse_ext(value):
    """"1A2B3C4D5E6F7081" or "0x1a2b…" -> "1a2b3c4d5e6f7081"; ValueError otherwise."""
    m = EXT_ADDR_RE.fullmatch(str(value).strip())
    if not m:
        raise ValueError(value)
    return m.group(1).lower()


def parse_table(text):
    """`child table`, `neighbor table` or `router table` -> {extended address: rloc16}.
    The tables are drawn with `|` columns; the two columns are found from the header line."""
    out, cols = {}, None
    for ln in _lines(text):
        if not ln.startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if "RLOC16" in cells and "Extended MAC" in cells:
            cols = (cells.index("RLOC16"), cells.index("Extended MAC"))
            continue
        if cols is None or len(cells) <= max(cols):
            continue
        try:
            out[parse_ext(cells[cols[1]])] = parse_rloc16(cells[cols[0]])
        except ValueError:
            continue
    return out


MESHDIAG_RE = re.compile(r"rloc16:(0x[0-9a-fA-F]{1,4})\s+ext-addr:([0-9a-fA-F]{16})")
ME_RE = re.compile(r"\s-\s+me\b")


def parse_help(text):
    """`help` -> set of the commands (one per line)."""
    return set(_lines(text))


def parse_topology(text):
    """`meshdiag topology` -> routers [{"rloc16", "ext", "me"}] ("me": the border router itself).
    Lines look like `id:02 rloc16:0x0800 ext-addr:6f70819203142536 ver:4 - me - leader`."""
    out = []
    for ln in _lines(text):
        m = MESHDIAG_RE.search(ln) if ln.startswith("id:") else None
        if m:
            out.append({"rloc16": int(m.group(1), 16), "ext": m.group(2).lower(), "me": bool(ME_RE.search(ln))})
    return out


def parse_childtable(text):
    """`meshdiag childtable <router>` -> {extended address: rloc16} of its children.
    Each child starts with `rloc16:0x6402 ext-addr:4d5e6f7081920314 ver:4`; the lines under it are details."""
    out = {}
    for ln in _lines(text):
        m = MESHDIAG_RE.match(ln)
        if m:
            out[m.group(2).lower()] = int(m.group(1), 16)
    return out


KID_RE = re.compile(r"rloc16:(0x[0-9a-fA-F]{1,4})\s+lq:")


def parse_topology_children(text):
    """`meshdiag topology children` -> ({router rloc16: [rloc16 of its children]}, error line or None).
    Under each router line (`id:02 rloc16:0x0800 ext-addr:… `) come `children:` and one line per child,
    `rloc16:0x0803 lq:0, mode:rn`: the children have no extended address here. Tolerant: what was
    read before an `Error …` line is kept (the error comes back beside it)."""
    out, router, error = {}, None, None
    for ln in (text or "").splitlines():
        ln = ln.strip()
        if ln.startswith("Error"):
            error = ln
            continue
        m = MESHDIAG_RE.search(ln) if ln.startswith("id:") else None
        if m:
            router = int(m.group(1), 16)
            out.setdefault(router, [])
            continue
        m = KID_RE.match(ln)
        if m and router is not None:
            out[router].append(int(m.group(1), 16))
    return out, error


def rloc_address(mesh_local, rloc16):
    """RLOC address of a node: <mesh-local prefix>:0:ff:fe00:<rloc16>."""
    net = ipaddress.IPv6Network(mesh_local, strict=False)
    return str(ipaddress.IPv6Address(int(net.network_address) | 0xFFFE000000 | rloc16))


def parse_ping(text):
    """`ping` output -> {"ok": bool, "rtt_ms": float|None}; RuntimeError on `Error …`."""
    _lines(text)
    m = SENT_RE.search(text or "")
    if not m:
        raise RuntimeError(f"unexpected ping answer: {(text or '').strip()[-80:] or '(empty)'}")
    ok = int(m.group(2)) > 0
    rtt = RTT_RE.search(text) or REPLY_RE.search(text)
    return {"ok": ok, "rtt_ms": float(rtt.group(1)) if ok and rtt else None}


def parse_diag(text):
    """`networkdiagnostic get <addr> 0 [1] 8` -> {"answered", "ext", "rloc16", "addresses"}.
    The answer comes as `DIAG_GET.rsp/ans from …`; without it the node did not answer in time."""
    lines = _lines(text)
    out = {"answered": any(ln.startswith("DIAG_GET.rsp/ans") for ln in lines), "ext": None, "rloc16": None,
           "addresses": []}
    in_list = False
    for ln in lines:
        m = EXT_RE.search(ln)
        if m:
            out["ext"] = m.group(1).lower()
        m = RLOC_RE.search(ln)
        if m:
            out["rloc16"] = int(m.group(1), 16)
        if ln.startswith("IP6 Address List"):
            in_list = True
            continue
        if in_list:
            try:
                addr = str(ipaddress.IPv6Address(ln.lstrip("- ").strip()))
            except ValueError:
                in_list = False
                continue
            if addr not in out["addresses"]:
                out["addresses"].append(addr)
    return out


def classify(addresses, mesh_local, prefixes):
    """omr_addresses: in the wanted or favored prefix; other_prefix_addresses: other GUA / ULA,
    neither mesh-local nor link-local: an old OMR prefix the node kept."""
    mlp = ipaddress.IPv6Network(mesh_local, strict=False) if mesh_local else None
    nets = [ipaddress.IPv6Network(p) for p in prefixes if p]
    omr, other = [], []
    for a in addresses:
        ip = ipaddress.IPv6Address(a)
        if any(ip in n for n in nets):
            omr.append(a)
        elif (ip in ULA or ip in GLOBAL) and ip not in LINK_LOCAL and not (mlp and ip in mlp):
            other.append(a)
    return omr, other


class Diag:
    """Diagnostic of one node asked on MQTT (`thread_anchor/diag/request`): ping of its RLOC address
    and its IPv6 addresses read with a network diagnostic. Reads only: nothing is set on the
    border router. One at a time, at most one per node every DIAG_GAP_S, DIAG_TIMEOUT_S each.
    Without `rloc16`, it is found from the extended address (`ext`): in the tables of the border
    router (child, neighbor, router), or from the mesh-local address of the node (`mleid`), and
    last by asking the routers one by one (`meshdiag`), at most one scan every DIAG_SCAN_GAP_S."""

    def __init__(self, anchor, reply, clock=time.time, spawn=None):
        self.anchor, self.reply, self.clock = anchor, reply, clock
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.lock = threading.Lock()
        self.running = False
        self.blocked = lambda: False             # true while another measurement uses the border router
        self.last = {}   # rloc16 -> time of the last accepted request
        self.limit = DIAG_TIMEOUT_S              # budget in force, for the message of a timeout
        self.meshdiag, self.meshdiag_for = None, None   # `help` knows meshdiag (for this start of the OTBR)
        self.scan_at, self.scan_map = None, {}   # last scan: when, and {ext: (rloc16, parent rloc16)}
        self.scan_kids, self.scan_topo = {}, None   # last scan: children known per router, `topology children`
        # a scan that stopped before its end (time budget, a hit) is carried on by the next one:
        # routers whose children are all known are not asked again, nor are the children that answered
        self.partial, self.done, self.tried = False, set(), set()
        self.silent = {}          # router rloc16 -> children asked that did not answer
        self.router_rows = None   # {ext: rloc16} of the `router table` read by the current search

    def submit(self, raw):
        """A request from MQTT: answered at once when refused, else run in the background."""
        try:
            req = json.loads(raw)
            rid = str(req["id"]).strip()
            if not rid or "/" in rid or "+" in rid or "#" in rid:
                raise ValueError("id")
        except (ValueError, TypeError, KeyError) as err:
            LOG.warning(t("Diagnostic request ignored (no usable id): {err}", err=err))
            return
        base = {"id": rid, "rloc16": req.get("rloc16"), "rloc16_from": None, "parent": None, "alive": None,
                "rloc_address": None, "ext": None, "ping": None, "addresses": [], "omr_addresses": [],
                "other_prefix_addresses": [], "search": [], "silent_children": []}
        raw16, raw_ext, raw_ml = req.get("rloc16"), req.get("ext"), req.get("mleid", req.get("ml_eid"))
        try:
            rloc16 = None if raw16 is None or raw16 == "" else parse_rloc16(raw16)
        except (ValueError, TypeError):
            return self._done(base, t("invalid rloc16: {v}", v=raw16))
        try:
            ext = parse_ext(raw_ext) if str(raw_ext or "").strip() else None
        except ValueError:
            return self._done(base, t("invalid ext: {v}", v=raw_ext))
        try:
            ml = str(ipaddress.IPv6Address(str(raw_ml).strip())) if str(raw_ml or "").strip() else None
        except ValueError:
            return self._done(base, t("invalid mleid: {v}", v=raw_ml))
        if rloc16 is None and not ext and not ml:
            return self._done(base, t("rloc16, ext or mleid needed"))
        # the node asked for: its RLOC16 when given, else its extended address, else its ML-EID
        key = ("rloc16", rloc16) if rloc16 is not None else ("ext", ext) if ext else ("mleid", ml)
        with self.lock:
            if self.running or self.blocked():
                return self._done(base, "busy")
            last = self.last.get(key)
            if last is not None and self.clock() - last < DIAG_GAP_S:
                return self._done(base, "too soon")
            self.running, self.last[key] = True, self.clock()
        # RLOC16s of the request's `routers`: a router or a child (its old RLOC16). The routers they
        # belong to are asked first in the meshdiag step; a child RLOC16 is looked for in their lists.
        hints = []
        for v in req.get("routers") if isinstance(req.get("routers"), list) else []:
            try:
                hints.append(parse_rloc16(v))
            except (ValueError, TypeError):
                LOG.debug("routers: ignored %r", v)
        self.spawn(lambda: self.run(base, rloc16, ext, ml, req.get("ping", True) is not False, hints,
                                    req.get("scan", True) is not False))

    def run(self, res, rloc16, ext, ml, ping, hints=(), scan=True):
        try:
            self._run(res, rloc16, ext, ml, ping, hints, scan)
        except Exception as err:  # noqa: BLE001 - always an answer
            res["error"] = str(err) or type(err).__name__
        finally:
            with self.lock:
                self.running = False
        self._done(res, res.get("error"))

    def _otctl(self, deadline, *args):
        """Through the single entry point of the anchor (one command at a time, empty answers asked again)."""
        return self.anchor.otctl(*args, deadline=deadline, limit=self.limit)

    def _step(self, res, step, result, detail=None, rows=None, extra=""):
        """One step of the search for an RLOC16: kept in the answer (`search`) and said in the log
        (`extra`: more words for the log only)."""
        res["search"].append({"step": step, "result": result, "rows": rows, "detail": detail})
        LOG.info(t("Search {step}: {text}", step=step, text=t(SEARCH_TEXTS[result], d=detail, n=rows, s=extra)))

    def _resolve(self, res, deadline, mlp, ext, ml, hints, scan):
        """RLOC16 of a node known by its extended address and / or its ML-EID:
        (rloc16, how, diag, parent rloc16) or (None, None, None, None). The ML-EID answers by itself
        (one request: ext, RLOC16, addresses); the tables of the border router cost no radio traffic
        but hold only its own children and neighbors, and the routers; the meshdiag step asks the
        other routers for their children."""
        if ml:
            if ipaddress.IPv6Address(ml) not in ipaddress.IPv6Network(mlp):
                raise RuntimeError(t("mleid is not in the mesh-local prefix"))
            try:
                diag = parse_diag(self._otctl(deadline, "networkdiagnostic", "get", ml, "0", "1", "8"))
            except RuntimeError as err:
                if "timeout" in str(err):
                    raise
                self._step(res, "mleid", "error", str(err))
            else:
                if not (diag["answered"] and diag["rloc16"] is not None):
                    self._step(res, "mleid", "no_answer")
                elif ext and diag["ext"] != ext:
                    # another extended address than asked: the address is not that node's any more
                    self._step(res, "mleid", "ext_differs", diag["ext"])
                else:
                    self._step(res, "mleid", "found", f"0x{diag['rloc16']:04x}")
                    return diag["rloc16"], "mleid", diag, None
        if ext:
            self.router_rows = None
            for name, cmd in (("child table", ("child", "table")), ("neighbor table", ("neighbor", "table")),
                              ("router table", ("router", "table"))):
                try:
                    rows = parse_table(self._otctl(deadline, *cmd))
                except RuntimeError as err:
                    if "timeout" in str(err):
                        raise
                    self._step(res, name, "error", str(err))
                    continue
                if name == "router table":
                    self.router_rows = rows
                self._learn_table(name, rows)
                found = rows.get(ext)
                if found is not None:
                    self._step(res, name, "found", f"0x{found:04x}", rows=len(rows))
                    return found, name, None, None
                self._step(res, name, "not_found", rows=len(rows))
            if scan:
                hit = self._scan(res, ext, hints, mlp)
                if hit:
                    return hit[0], "meshdiag", None, hit[1]
        return None, None, None, None

    def _learn_table(self, name, rows):
        """Keeps what a table of the border router says ({ext: rloc16}): the routers of the router
        table; the children of the border router when it is a router (it is then their parent)."""
        own = self.anchor.own_rloc16
        for e, rl in rows.items():
            if name == "router table":
                self.anchor.children.note(e, rl, None, "router", "router table")
            elif name == "child table" and own is not None and own & 0x3FF == 0:
                self.anchor.children.note(e, rl, own, "child", "child table")

    def _scan(self, res, ext, hints, mlp):
        """The meshdiag step: (rloc16, parent rloc16 or None) or None. The routers are asked one by
        one for their children, in DIAG_SCAN_TIMEOUT_S at most, at most one scan every DIAG_SCAN_GAP_S
        (in between, the last scan is read again, no traffic). A router that does not answer
        `meshdiag childtable` is asked for its children by `meshdiag topology children` (RLOC16 only),
        and each child is then asked for its extended address. A scan that stopped before its end
        (time budget, a hit) is carried on by the next ones for DIAG_RESUME_S: routers whose children
        are all known, and the children that answered, are not asked again. Listing a child proves
        nothing about its being alive: only a ping or a diagnostic answer does."""
        self.limit = DIAG_SCAN_TIMEOUT_S
        try:
            hit = self._scan_run(res, ext, hints, mlp)
            self._old_rloc16(res, hints)
            res["silent_children"] = [{"rloc16": f"0x{rl:04x}", "parent": f"0x{r:04x}"}
                                      for r in sorted(self.silent) for rl in sorted(self.silent[r])]
            return hit
        finally:
            self.limit = DIAG_TIMEOUT_S

    def _forget(self):
        """Nothing is kept of the earlier scans (the border router started again, or a scan is new)."""
        self.scan_map, self.scan_kids, self.scan_topo = {}, {}, None
        self.partial, self.done, self.tried, self.silent = False, set(), set(), {}

    def _mark(self, router, silent):
        """The children of a router that did not answer (none: the entry goes)."""
        if silent:
            self.silent[router] = silent
        else:
            self.silent.pop(router, None)

    def _old_rloc16(self, res, hints):
        """Says whether a child RLOC16 of the request (the old one of the node) is still listed under
        its router, when that router gave the list of its children in the last scan."""
        for h in dict.fromkeys(hints):
            router = h & 0xFC00
            if h != router and router in self.scan_kids:
                self._step(res, f"old RLOC16 0x{h:04x}", "old_listed" if h in self.scan_kids[router] else "old_gone",
                           f"0x{router:04x}")

    def _children(self, res, deadline, ext, router, hints, mlp, again=False):
        """Children of a router that did not answer `meshdiag childtable`: their RLOC16 come from
        `meshdiag topology children` (one per scan, same Diagnostic Get as `topology`, which these
        routers do answer), then each child is asked for its extended address (`networkdiagnostic
        get <RLOC address> 0`), the old RLOC16 of the request first. The children that answered
        earlier are not asked again. A child asleep answers late, when its parent gets to hand it the
        question: many do not answer; they are kept in `silent`, and with `again` only those are
        asked once more. (rloc16, router), None, or _STOP when the time budget is used."""
        if self.scan_topo is None:
            self.scan_topo = {}
            name = "meshdiag topology children"
            try:
                kids, err = parse_topology_children(self._otctl(deadline, "meshdiag", "topology", "children"))
            except RuntimeError as err:
                self._step(res, name, "error", str(err))
            else:
                self.scan_topo = kids
                if err and not kids:
                    self._step(res, name, "error", err)
                else:
                    self._step(res, name, "kids", f" ({err})" if err else "", rows=len(kids))
        name = f"children of 0x{router:04x}" + (" (again)" if again else "")
        rlocs = self.scan_topo.get(router)
        if rlocs is None:
            self._step(res, name, "no_list")
            return None
        self.scan_kids[router] = set(rlocs)
        known = {rl for rl, parent in self.scan_map.values() if parent == router}    # answered already
        todo = [rl for rl in rlocs if rl not in known]
        if again:
            todo = [rl for rl in todo if rl in self.silent.get(router, ())]
        asked, answered, silent = 0, 0, []
        for rl in sorted(todo, key=lambda r: (r not in hints, r)):
            if deadline - self.clock() < 1:
                self._mark(router, silent)
                self._step(res, name, "stopped", t("time budget used"))
                return _STOP
            asked += 1
            try:
                diag = parse_diag(self._otctl(deadline, "networkdiagnostic", "get", rloc_address(mlp, rl), "0"))
            except RuntimeError as err:
                LOG.debug("child 0x%04x: %s", rl, err)
                silent.append(rl)
                continue
            if not diag["answered"] or not diag["ext"]:
                silent.append(rl)
                continue
            answered += 1
            self.scan_map[diag["ext"]] = (rl, router)
            self.anchor.children.note(diag["ext"], rl, router, "child", "diagnostic")
            if diag["ext"] == ext:
                self._mark(router, silent)
                self._step(res, name, "found", f"0x{rl:04x}", rows=len(rlocs))
                return rl, router
        if silent:
            self.silent[router] = silent
        else:
            self.silent.pop(router, None)
            self.done.add(router)      # every child of the router answered: nothing left to ask
        self._step(res, name, "asked", answered, rows=asked,
                   extra=t("; silent: {l}", l=", ".join(f"0x{r:04x}" for r in silent)) if silent else "")
        return None

    def _routers_fallback(self, res, hints):
        """Routers to ask one by one when `meshdiag topology` gave no list: those of the router table
        read earlier in this search, then the routers of the request (RLOC16 only). [] when there are none."""
        found = {}
        for e, rl in (self.router_rows or {}).items():
            found[rl & 0xFC00] = e
        for h in hints:
            found.setdefault(h & 0xFC00, None)
        routers = [{"rloc16": rl, "ext": e, "me": False} for rl, e in sorted(found.items())]
        if routers:
            self._step(res, "routers from the router table", "fallback", rows=len(routers))
        return routers

    def _scan_run(self, res, ext, hints, mlp):
        now = self.clock()
        deadline = now + DIAG_SCAN_TIMEOUT_S
        started = self.anchor.started_at
        if self.meshdiag is None or self.meshdiag_for != started:
            try:     # asked once per start of the border router, when a search needs it
                self.meshdiag = "meshdiag" in parse_help(self._otctl(deadline, "help"))
            except RuntimeError as err:
                self._step(res, "meshdiag help", "error", str(err))
                return None
            self.meshdiag_for = started
            self._forget()
        if not self.meshdiag:
            self._step(res, "meshdiag", "not_supported")
            return None
        if self.scan_at is not None and now - self.scan_at < DIAG_SCAN_GAP_S:
            hit = self.scan_map.get(ext)
            if hit:
                self._step(res, "meshdiag", "found", f"0x{hit[0]:04x}")
                return hit
            self._step(res, "meshdiag", "too_soon", int(now - self.scan_at))
            return None
        resume = self.partial and self.scan_at is not None and now - self.scan_at < DIAG_RESUME_S
        self.scan_at, self.scan_topo = now, None     # a scan counts as done even when it fails
        if not resume:
            self._forget()
        self.partial = True      # until the scan reaches its end with every router known
        try:
            routers = parse_topology(self._otctl(deadline, "meshdiag", "topology"))
        except RuntimeError as err:
            self._step(res, "meshdiag topology", "error", str(err))
            if "Busy" in str(err):     # another meshdiag is running: not worth insisting
                return None
            # `topology` timed out (it asks every router at once): the routers are those of the router
            # table already read, and of the request; each is then asked on its own
            routers = self._routers_fallback(res, hints)
            if not routers:
                return None
            fallback = True
        else:
            fallback = False
        rhit = next((r for r in routers if r["ext"] == ext), None)
        for r in routers:
            if r["ext"]:
                self.scan_map[r["ext"]] = (r["rloc16"], None)
                if not fallback:
                    self.anchor.children.note(r["ext"], r["rloc16"], None, "router", "topology")
        if not fallback:
            self._step(res, "meshdiag topology", "found" if rhit else "not_found",
                       f"0x{rhit['rloc16']:04x}" if rhit else None, rows=len(routers))
        if rhit:
            return rhit["rloc16"], None
        old = self.scan_map.get(ext)     # a child that answered in the scan this one carries on
        if old:
            self._step(res, "meshdiag", "found", f"0x{old[0]:04x}")
            return old
        # the border router's own children are in `child table` already
        others = [r["rloc16"] for r in routers if not r["me"]]
        first = list(dict.fromkeys(h & 0xFC00 for h in hints))    # routers of the request: read again
        todo = [o for o in others if o not in self.done or o in first]
        order = [h for h in first if h in todo] + [o for o in todo if o not in first and o not in self.tried] \
            + [o for o in todo if o not in first and o in self.tried]
        failed = []     # routers that did not answer `meshdiag childtable`, in the order they were asked
        for router in order:
            name = f"meshdiag childtable 0x{router:04x}"
            if deadline - self.clock() < 1:
                self._step(res, name, "stopped", t("time budget used"))
                return None
            self.tried.add(router)
            try:
                kids = parse_childtable(self._otctl(deadline, "meshdiag", "childtable", f"0x{router:04x}"))
            except RuntimeError as err:
                self._step(res, name, "error", str(err))
                if "Busy" in str(err):     # another meshdiag is running: not worth insisting
                    return None
                failed.append(router)
                if router in first:        # a router the request names: its children at once
                    hit = self._children(res, deadline, ext, router, hints, mlp)
                    failed.remove(router)
                    if hit is _STOP:
                        return None
                    if hit:
                        return hit
                continue
            self.scan_kids[router] = set(kids.values())
            self.silent.pop(router, None)
            self.done.add(router)
            for e, rl in kids.items():
                self.scan_map[e] = (rl, router)
                self.anchor.children.note(e, rl, router, "child", "childtable")
            if ext in kids:
                self._step(res, name, "found", f"0x{kids[ext]:04x}", rows=len(kids))
                return kids[ext], router
            self._step(res, name, "not_found", rows=len(kids))
        # a child asleep answers once awake: the silent children of the routers named in the request
        # get one more try, BEFORE the other silent routers are read (those can use up the whole budget)
        for router in first:
            if self.silent.get(router) and router in others and deadline - self.clock() >= 1:
                hit = self._children(res, deadline, ext, router, hints, mlp, again=True)
                if hit is _STOP:
                    return None
                if hit:
                    return hit
        for router in failed:      # the other routers that kept silent
            hit = self._children(res, deadline, ext, router, hints, mlp)
            if hit is _STOP:
                return None
            if hit:
                return hit
        self.partial = not all(o in self.done for o in others)
        return None
    def _run(self, res, rloc16, ext, ml, ping, hints=(), scan=True):
        deadline = self.clock() + DIAG_TIMEOUT_S
        self.limit = DIAG_TIMEOUT_S
        # mesh-local prefix from the RLOC address of the border router itself (no secret in it,
        # unlike `dataset active`)
        own = _lines(self._otctl(deadline, "ipaddr", "rloc"))
        mlp = str(ipaddress.IPv6Network(f"{ipaddress.IPv6Address(own[0])}/64", strict=False))
        diag = None
        if rloc16 is None:
            rloc16, how, diag, parent = self._resolve(res, deadline, mlp, ext, ml, hints, scan)
            if rloc16 is None:
                res["error"] = "not found"
                return
            res["rloc16"], res["rloc16_from"] = f"0x{rloc16:04x}", how
            res["parent"] = f"0x{parent:04x}" if parent is not None else None
            deadline = self.clock() + DIAG_TIMEOUT_S   # the search had its own time
        else:
            res["rloc16_from"] = "request"
        res["rloc_address"] = addr = rloc_address(mlp, rloc16)
        res["alive"] = False   # a table lists the node, which proves nothing: only an answer does
        if ping:
            try:
                res["ping"] = parse_ping(self._otctl(deadline, "ping", addr, "16", "1"))
            except OtctlNoAnswer:
                res["alive"] = None    # the ping was never sent: it says nothing, and is not "lost"
                raise
            except RuntimeError as err:
                if "timeout" in str(err):
                    raise
                res["ping"] = {"ok": False, "rtt_ms": None}
                LOG.debug("ping: %s", err)
            res["alive"] = res["ping"]["ok"]
        if diag is None:
            diag = parse_diag(self._otctl(deadline, "networkdiagnostic", "get", addr, "0", "8"))
        if not diag["answered"]:
            res["error"] = t("no answer to the network diagnostic")
            return
        res["alive"] = True
        res["ext"], res["addresses"] = diag["ext"], diag["addresses"]
        if diag["ext"]:       # that node answered at that RLOC16: a child's parent is its RLOC16 & 0xFC00
            self.anchor.children.note(diag["ext"], rloc16, rloc16 & 0xFC00 if rloc16 & 0x3FF else None,
                                      "child" if rloc16 & 0x3FF else "router", "diagnostic")
        a = self.anchor
        res["omr_addresses"], res["other_prefix_addresses"] = classify(diag["addresses"], mlp, (a.prefix, a.favored))
        if ext and diag["ext"] and diag["ext"] != ext:
            res["alive"] = False   # somebody else is alive at this RLOC16
            res["error"] = t("another node answers at this RLOC16: ext {got} instead of {want}", got=diag["ext"], want=ext)

    def _done(self, res, error):
        res["error"] = error
        res["at"] = datetime.fromtimestamp(self.clock(), timezone.utc).astimezone().isoformat(timespec="seconds")
        p = res.get("ping")
        short = (t("ping ok {ms} ms", ms=p["rtt_ms"]) if p and p["ok"] else t("no ping answer") if p else "-")
        how = res.get("rloc16_from")
        via = f" [{t('RLOC16 found by {m}', m=how)}]" if how not in (None, "request") else ""
        LOG.info(t("Diagnostic {r} ({rloc}): {ping}, {n} addresses, {o} OMR, {x} on another prefix{err}",
                   r=res.get("rloc16") or res["id"], rloc=res.get("rloc_address") or "-", ping=short,
                   n=len(res["addresses"]), o=len(res["omr_addresses"]), x=len(res["other_prefix_addresses"]),
                   err=via + (f" — {error}" if error else "")))
        self.reply(f"{DIAG_RESULT_TOPIC}/{res['id']}", res)
        return res


LATENCY_REQUEST_TOPIC = "thread_anchor/latency/request"
LATENCY_RESULT_TOPIC = "thread_anchor/latency/result"    # + /<id>, not retained
LATENCY_LAST_TOPIC = "thread_anchor/latency/last"        # the last measurement, retained
LATENCY_N = (10, 200, 100)       # pairs of reads: least, most, default
LATENCY_GAP_S = (0.5, 3.0, 1.0)  # s between two pairs: least, most, default
LATENCY_SPIKE_MS = 50            # a difference above this is listed with its time
LATENCY_SLOWER_MS = 1.0          # `txpower` must be this much slower than `state`, else it is a cache
LATENCY_CANDIDATES = ("txpower", "ccathreshold")    # reads that go to the chip (spinel), no radio emission


def _stats(values):
    """min / median / p95 / max in ms of a list of times (nearest rank for the p95)."""
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    median = v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2
    return {"min": round(v[0], 2), "median": round(median, 2),
            "p95": round(v[max(0, -(-95 * len(v) // 100) - 1)], 2), "max": round(v[-1], 2)}


READ_REQUEST_TOPIC = "thread_anchor/read/request"
READ_RESULT_TOPIC = "thread_anchor/read/result"    # + /<id>, not retained
# what can be read on request: `ot-ctl` commands that set nothing. "local": answered by the border router
# alone, no radio traffic. The others send one request on the radio
READS = {
    "trel": (True, (("trel",), ("trel", "peers"), ("multiradio", "neighbor", "list"))),
    "radio": (True, (("txpower",), ("channel",), ("ccathreshold",), ("region",))),
    "history": (True, (("history", "netinfo", "list", "20"), ("history", "neighbor", "list", "40"),
                       ("history", "router", "list", "40"), ("history", "prefix", "list", "20"),
                       ("history", "route", "list", "20"))),
    "netdata": (True, (("netdata", "show"),)),
    "srp": (True, (("srp", "server", "state"), ("srp", "server", "host"))),
    "childip6": (False, (("meshdiag", "childip6", "{rloc16}"),)),
    "discover": (False, (("channel",), ("discover", "{channel}"))),
}
READ_WAIT_S = 30   # s: one command of a reading


class Reads:
    """Readings asked on MQTT (`thread_anchor/read/request`), never on their own: a closed list of
    `ot-ctl` commands that set nothing (READS). One reading at a time, none while a diagnostic or a
    latency measurement runs. Each command and its output are in the answer and in the log."""

    def __init__(self, anchor, reply, clock=time.time, spawn=None, busy=lambda: False):
        self.anchor, self.reply, self.clock, self.busy = anchor, reply, clock, busy
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.lock = threading.Lock()
        self.running = False

    def submit(self, raw):
        try:
            req = json.loads(raw)
            rid = str(req["id"]).strip()
            if not rid or "/" in rid or "+" in rid or "#" in rid:
                raise ValueError("id")
        except (ValueError, TypeError, KeyError) as err:
            LOG.warning(t("Read request ignored (no usable id): {err}", err=err))
            return
        what = str(req.get("what") or "")
        out = {"id": rid, "what": what, "state": None, "error": None, "commands": []}
        if what not in READS:
            return self.reply(rid, dict(out, state="refused", error="what: " + ", ".join(sorted(READS))))
        args = {}
        if what == "childip6":
            try:
                args["rloc16"] = f"0x{int(str(req.get('rloc16')), 16) & 0xFC00:04x}"   # the router, not one of its children
            except (ValueError, TypeError):
                return self.reply(rid, dict(out, state="refused", error="rloc16"))
        with self.lock:
            if self.running or self.busy():
                return self.reply(rid, dict(out, state="refused", error="busy"))
            self.running = True
        self.spawn(lambda: self.run(out, what, args))

    def run(self, out, what, args):
        try:
            for parts in READS[what][1]:
                entry = {"cmd": " ".join(parts), "output": None, "error": None}
                try:
                    cmd = tuple(part.format(**args) for part in parts)   # KeyError: what it needs could not be read
                    entry["cmd"] = " ".join(cmd)
                    entry["output"] = self.anchor.otctl(*cmd, deadline=self.clock() + READ_WAIT_S, limit=READ_WAIT_S).strip()
                    if cmd == ("channel",):   # the scan stays on the channel of the network
                        args["channel"] = str(int(entry["output"].split()[0]))
                except Exception as err:  # noqa: BLE001 - a command the border router does not know: said, the others go on
                    entry["error"] = str(err) or type(err).__name__
                out["commands"].append(entry)
                LOG.info("%s", t("Reading {what}: ot-ctl {cmd}", what=what, cmd=entry["cmd"]) + "\n"
                         + (entry["output"] if entry["error"] is None else entry["error"]))
            out["state"] = "ok"
        finally:
            with self.lock:
                self.running = False
            out["at"] = datetime.fromtimestamp(self.clock(), timezone.utc).astimezone().isoformat(timespec="seconds")
            self.reply(out["id"], out)


class Latency:
    """Round trip to the radio chip, measured on request (`thread_anchor/latency/request`), never on
    its own: `ot-ctl state` is answered by the host alone, `ot-ctl txpower` (or `ccathreshold`) reads a
    setting of the chip over spinel, with no radio emission. Each read is timed; both go through the
    same `docker exec`, so the difference of the two is the round trip to the chip (through USB/IP when
    the radio is far). Pairs alternate, DEFAULT 100, one a second. `txpower` must be clearly slower
    than `state` (else it was answered from a cache): `ccathreshold` is then tried. Reads only:
    `state`, `txpower`, `ccathreshold`, `counters mac` (the frames sent and aborted before / after).
    One measurement at a time, none while a diagnostic runs."""

    def __init__(self, anchor, reply, clock=time.time, spawn=None, perf=time.perf_counter, sleep=time.sleep,
                 busy=lambda: False):
        self.anchor, self.reply, self.clock, self.perf, self.sleep, self.busy = anchor, reply, clock, perf, sleep, busy
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.lock = threading.Lock()
        self.running = False

    def submit(self, raw):
        try:
            req = json.loads(raw)
            rid = str(req["id"]).strip()
            if not rid or "/" in rid or "+" in rid or "#" in rid:
                raise ValueError("id")
        except (ValueError, TypeError, KeyError) as err:
            LOG.warning(t("Latency request ignored (no usable id): {err}", err=err))
            return
        out = {"id": rid, "state": None, "error": None}

        def num(key, bounds, kind):
            try:
                value = kind(req.get(key, bounds[2]))
            except (ValueError, TypeError):
                return None
            return value if bounds[0] <= value <= bounds[1] else None

        n, gap = num("count", LATENCY_N, int), num("interval_s", LATENCY_GAP_S, float)
        if n is None or gap is None:
            return self.reply(rid, dict(out, state="refused", error=t("count 10 to 200, interval_s 0.5 to 3")))
        with self.lock:
            if self.running or self.busy():
                return self.reply(rid, dict(out, state="refused", error="busy"))
            self.running = True
        self.spawn(lambda: self.run(out, n, gap))

    def _timed(self, *cmd):
        """(milliseconds, output) of one read; RuntimeError when it fails."""
        t0 = self.perf()
        out = self.anchor.otctl(*cmd)
        return (self.perf() - t0) * 1000.0, out

    def _mac(self):
        try:
            c = parse_counters(self.anchor.otctl("counters", "mac"), ("tx_total", "tx_err_abort"))
        except Exception as err:  # noqa: BLE001
            LOG.debug("latency counters: %s", err)
            return None
        return c or None

    def run(self, out, n, gap):
        started = self.clock()
        try:
            out.update(self._measure(n, gap))
            out["state"] = "ok"
        except Exception as err:  # noqa: BLE001 - always an answer
            out["state"], out["error"] = "error", str(err) or type(err).__name__
        finally:
            with self.lock:
                self.running = False
        out["seconds"] = int(self.clock() - started)
        out["started"] = datetime.fromtimestamp(started, timezone.utc).astimezone().isoformat(timespec="seconds")
        s = out.get("diff_ms") or {}
        LOG.info(t("Latency to the chip: {st} ({cmd}, {n} pairs): median {m} ms, p95 {p} ms, max {x} ms, {sp} above {lim} ms",
                   st=out["state"], cmd=out.get("command"), n=out.get("n", 0), m=s.get("median"), p=s.get("p95"),
                   x=s.get("max"), sp=out.get("spikes_count", 0), lim=LATENCY_SPIKE_MS))
        self.reply(out["id"], out)

    def _measure(self, n, gap):
        before = self._mac()
        # the read that goes to the chip: the first of the candidates clearly slower than `state`
        command, cached, tried = LATENCY_CANDIDATES[0], True, False
        for cand in LATENCY_CANDIDATES:
            diffs = []
            try:
                for _ in range(5):
                    a, _out = self._timed("state")
                    b, _out = self._timed(cand)
                    diffs.append(b - a)
            except (DockerError, OtctlNoAnswer):
                raise                        # the border router itself does not answer: nothing to measure
            except RuntimeError as err:      # this firmware does not know that read: the next one
                LOG.debug("latency %s: %s", cand, err)
                continue
            tried = True
            if _stats(diffs)["median"] >= LATENCY_SLOWER_MS:
                command, cached = cand, False
                break
            self.sleep(gap)
        if not tried:
            raise RuntimeError(t("no read of the chip answered"))
        times_a, times_b, diffs, spikes, errors = [], [], [], [], 0
        for i in range(n):
            if i:
                self.sleep(gap)
            try:
                a, _out = self._timed("state")
                b, _out = self._timed(command)
            except DockerError:
                raise
            except RuntimeError:             # one read that did not answer (ignored, error): counted, the rest goes on
                errors += 1
                continue
            times_a.append(a)
            times_b.append(b)
            diffs.append(b - a)
            if b - a > LATENCY_SPIKE_MS:
                spikes.append({"at": datetime.fromtimestamp(self.clock(), timezone.utc).astimezone()
                               .isoformat(timespec="seconds"), "diff_ms": round(b - a, 1)})
        after = self._mac()
        res = {"command": command, "n": len(diffs), "errors": errors, "interval_s": gap, "cached_suspected": cached,
               "state_ms": _stats(times_a), "chip_ms": _stats(times_b), "diff_ms": _stats(diffs),
               "spikes_count": len(spikes), "spikes": spikes[:20]}
        if before and after and all(k in before and k in after for k in ("tx_total", "tx_err_abort")):
            d_tx, d_ab = after["tx_total"] - before["tx_total"], after["tx_err_abort"] - before["tx_err_abort"]
            res["counters"] = {"before": before, "after": after, "delta": {"tx_total": d_tx, "tx_err_abort": d_ab},
                               "abort_pct": round(100.0 * d_ab / d_tx, 2) if d_tx > 0 else None}
        return res


# ---------------------------------------------------------------- Home Assistant side
def supervisor(path, method="GET", timeout=30):
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise RuntimeError("no Supervisor token")
    req = urllib.request.Request(f"http://supervisor{path}", method=method, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    return json.loads(body).get("data", {}) if body else {}


def _paho_client():
    import paho.mqtt.client as mqtt   # noqa: PLC0415
    return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="thread_anchor")


class Mqtt:
    """The state on MQTT. The broker is looked for again every MQTT_RETRY_S until it is found
    (`start`, called at every tick); once the client exists, paho reconnects by itself."""

    def __init__(self, anchor, service=None, factory=_paho_client, clock=time.time):
        self.anchor, self.client, self.clock = anchor, None, clock
        self.service = service or (lambda: supervisor("/services/mqtt"))
        self.factory = factory
        self.next_try, self.last_error = 0.0, None
        self.diag = Diag(anchor, self._reply, clock=clock)
        self.latency = Latency(anchor, self._latency_reply, clock=clock, busy=lambda: self.diag.running or self.reads.running)
        self.reads = Reads(anchor, lambda rid, payload: self._reply(f"{READ_RESULT_TOPIC}/{rid}", payload), clock=clock,
                           busy=lambda: self.diag.running or self.latency.running)
        self.diag.blocked = lambda: self.latency.running or self.reads.running

    def _latency_reply(self, rid, payload):
        """The answer of a measurement: on its own topic, and as the last one, retained."""
        c = self.client
        if c is not None:
            body = json.dumps(payload)
            c.publish(f"{LATENCY_RESULT_TOPIC}/{rid}", body)
            if payload.get("state") == "ok":
                c.publish(LATENCY_LAST_TOPIC, body, retain=True)

    def _reply(self, topic, payload):
        c = self.client
        if c is not None:
            c.publish(topic, json.dumps(payload))   # not retained: one answer for one request

    def on_message(self, client, userdata, message):
        if message.topic == DIAG_REQUEST_TOPIC:
            self.diag.submit(message.payload)
        elif message.topic == LATENCY_REQUEST_TOPIC:
            self.latency.submit(message.payload)
        elif message.topic == READ_REQUEST_TOPIC:
            self.reads.submit(message.payload)

    def start(self):
        """True when the MQTT client exists (made now or before)."""
        if self.client is not None:
            return True
        if self.clock() < self.next_try:
            return False
        c = None
        try:
            conf = self.service()
            c = self.factory()
            if conf.get("username"):
                c.username_pw_set(conf["username"], conf.get("password"))
            c.will_set(STATE_TOPIC + "/available", "offline", retain=True)
            c.on_connect = self.on_connect
            c.on_message = self.on_message
            c.reconnect_delay_set(1, 60)
            c.connect_async(conf.get("host", "core-mosquitto"), int(conf.get("port", 1883)), keepalive=60)
            c.loop_start()
        except Exception as err:  # noqa: BLE001 - no broker yet, add-on stopped, bad answer…
            self.next_try = self.clock() + MQTT_RETRY_S
            if str(err) != self.last_error:   # said once, not every minute
                LOG.warning(t("No MQTT broker yet ({err}): the state is only in the log, tried again every {s} s",
                              err=err, s=MQTT_RETRY_S))
            self.last_error = str(err)
            return False
        self.client, self.last_error = c, None
        return True

    def stop(self):
        """Clean stop: `offline` said at once (the will is only sent when the connection is lost)."""
        c, self.client = self.client, None
        if c is None:
            return
        try:
            info = c.publish(STATE_TOPIC + "/available", "offline", retain=True)
            info.wait_for_publish(2)
        except Exception as err:  # noqa: BLE001 - not connected: the retained value stays as it is
            LOG.debug("offline: %s", err)
        for end in (c.disconnect, c.loop_stop):
            try:
                end()
            except Exception as err:  # noqa: BLE001
                LOG.debug("mqtt stop: %s", err)

    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "is_failure", False):
            return
        LOG.info(t("Connected to MQTT"))
        client.publish(STATE_TOPIC + "/available", "online", retain=True)
        client.subscribe(DIAG_REQUEST_TOPIC)
        client.subscribe(LATENCY_REQUEST_TOPIC)
        client.subscribe(READ_REQUEST_TOPIC)
        dev ={"identifiers": ["thread_anchor"], "name": "Thread Anchor", "manufacturer": "Pintjes", "sw_version": VERSION}
        common = {"state_topic": STATE_TOPIC, "availability_topic": STATE_TOPIC + "/available",
                  "json_attributes_topic": STATE_TOPIC, "device": dev}
        client.publish(f"{DISCOVERY}/binary_sensor/thread_anchor/anchored/config", json.dumps(dict(
            common, name="OMR prefix anchored", unique_id="thread_anchor_anchored", icon="mdi:anchor",
            value_template="{{ 'ON' if value_json.enforced else 'OFF' }}")), retain=True)
        client.publish(f"{DISCOVERY}/sensor/thread_anchor/favored/config", json.dumps(dict(
            common, name="Favored OMR prefix", unique_id="thread_anchor_favored", icon="mdi:ip-network",
            value_template="{{ value_json.favored or 'unknown' }}")), retain=True)
        # read only: the role of the border router in the Thread network (the number of routers is
        # in the attributes, `thread_routers`); Thread Anchor never tries to change it
        client.publish(f"{DISCOVERY}/sensor/thread_anchor/thread_role/config", json.dumps(dict(
            common, name="Thread role", unique_id="thread_anchor_thread_role", icon="mdi:router-network",
            value_template="{{ value_json.thread_role or 'unknown' }}")), retain=True)
        # the change of the counters of the link over the last hour, one value per hour for the long
        # history of Home Assistant (statistics): no attributes, only the value
        light = {k: v for k, v in common.items() if k != "json_attributes_topic"}
        for key, name, unit, icon in STAT_SENSORS:
            cfg = dict(light, name=name, unique_id=f"thread_anchor_link_{key}", icon=icon, state_class="measurement",
                       value_template="{% set s = (value_json.thread_link or {}).get('stats') or {} %}"
                                      "{% set w = s.get('last') or {} %}{{ w.get('" + key + "', 'None') }}")
            if unit:
                cfg["unit_of_measurement"] = unit
            client.publish(f"{DISCOVERY}/sensor/thread_anchor/link_{key}/config", json.dumps(cfg), retain=True)
        self.anchor.stats.fresh = bool(self.anchor.stats.history)      # the retained history is sent again
        self.publish()

    def publish(self):
        c = self.client      # read once: `stop` may clear it from another thread
        if c is not None:
            state = dict(self.anchor.public(), version=VERSION,
                         updated=datetime.now().astimezone().isoformat(timespec="seconds"))
            c.publish(STATE_TOPIC, json.dumps(state), retain=True)

    def publish_stats(self):
        """The hourly changes of the counters of the link (`thread_anchor/link_stats`, retained), when a
        window was added. Nothing is read for it: no radio traffic."""
        if self.client is not None and self.anchor.stats.fresh:
            self.client.publish(LINK_STATS_TOPIC, json.dumps({
                "version": 1, "interval": "hour", "add_on_version": VERSION,
                "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
                "history": self.anchor.stats.history}), retain=True)
            self.anchor.stats.published()

    def publish_children(self):
        """What the add-on has learned about the nodes (`thread_anchor/children`, retained), when it
        changed or every CHILDREN_S. Nothing is read for it: no radio traffic."""
        if self.client is not None and self.anchor.children.due():
            payload = dict(self.anchor.children.public(), add_on_version=VERSION)
            self.client.publish(CHILDREN_TOPIC, json.dumps(payload), retain=True)
            self.anchor.children.published()


def main():
    global LANG
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    try:
        with open("/data/options.json", encoding="utf-8") as f:
            options = json.load(f)
    except OSError:
        options = {}
    LANG = options.get("language", "en")
    if options.get("debug"):
        logging.getLogger().setLevel(logging.DEBUG)
    LOG.info(t("Thread Anchor {v} starting", v=VERSION))
    anchor = Anchor(options, memory=MEMORY_FILE, history=PARENT_FILE, children=CHILDREN_FILE, stats=LINK_STATS_FILE)
    if anchor.config_error:
        LOG.error(anchor.config_error)
    elif not anchor.enabled:
        LOG.info(t("No omr_prefix: the border router is only watched, nothing is set"))
    mq = Mqtt(anchor)
    stop = anchor.stopping
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    serve(anchor, mq, stop)


def run_loop(anchor, mq, stop, tick=TICK_S):
    """The checks and the publications, until `stop` is set."""
    last_pub = 0.0
    while not stop.is_set():
        changed = False
        mq.start()
        try:
            if anchor.restarted():
                changed = anchor.check("restart")
            elif anchor.due():
                changed = anchor.check()
        except Exception as err:  # noqa: BLE001 - one bad pass must not end the add-on
            LOG.warning("check: %s", err)
        if stop.is_set():
            break
        if changed or anchor.events or time.time() - last_pub > HEARTBEAT_S:
            anchor.events = []
            mq.publish()
            last_pub = time.time()
        try:
            mq.publish_children()
            mq.publish_stats()
        except Exception as err:  # noqa: BLE001 - the state does not depend on it
            LOG.warning("children / link stats: %s", err)
        stop.wait(tick)


def serve(anchor, mq, stop, tick=TICK_S, join_s=STOP_JOIN_S):
    """Runs the loop in its own thread, so that a stop never waits for a command in progress (a
    `docker exec` can take up to 30 s): once `stop` is set, the loop gets `join_s` to end, then
    `offline` is published and the app exits (a command still running is left to the border router)."""
    worker = threading.Thread(target=run_loop, args=(anchor, mq, stop, tick), daemon=True, name="loop")
    worker.start()
    while not stop.wait(1):
        if not worker.is_alive():      # the loop ended by itself (never expected): stop all the same
            break
    stop.set()
    worker.join(join_s)
    mq.stop()


if __name__ == "__main__":
    main()
