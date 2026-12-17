# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Local relay between Claude Code and ha-mcp that marks a few tools as always loaded.

With tool search on, Claude Code defers every MCP tool: the model must call ToolSearch before
it can use one, one more call to the model. Tools marked with _meta "anthropic/alwaysLoad" in
the tools/list answer are loaded at once. ha-mcp does not mark any, so this relay adds the mark
to ALWAYS_LOAD in tools/list answers and passes everything else through unchanged.

It listens on 127.0.0.1 only and forwards only the secret path of ha-mcp (and what is under it).

It is also the gate of the explicit yes. Each request of the user gets its own address
(/g/<token><secret path>), opened by the gateway: "armed" when the user's message is a clear yes
to a question Domaestro asked just before. A tool call that unlocks, opens or disarms, acts on a
switch or button of a door, gate or garage, or changes the configuration of Home Assistant is
refused here, in code, unless the request is armed: whatever the model decides, it never
reaches Home Assistant without that yes. An unknown token is refused (404).

The yes to the advanced mode opens less (CONFIG): changes to dashboards, automations, scripts,
scenes, helpers and the registry, sent whole so that they can be read here. Anything that touches
a lock, a cover, a valve, an alarm, a door or a gate, and every removal, restart, update or
service call that needs the yes, still waits for a yes of its own.
"""

import json
import logging
import re
import secrets
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import blocked
import memory

log = logging.getLogger("voice_agent_bridge")

ALWAYS_LOAD = ("ha_search", "ha_get_state", "ha_call_service")
META_KEY = "anthropic/alwaysLoad"
_SKIP_HEADERS = {"host", "content-length", "connection", "transfer-encoding", "keep-alive",
                 "accept-encoding"}

# --------------------------------------------------------------------------
# The explicit yes
# --------------------------------------------------------------------------

# Tools that never need the yes: they only read, or they are everyday lists (to-do items,
# adding a calendar event). The calls of devices (ha_call_service, ha_bulk_control) are looked
# at one by one: running a scene or a script is free. Every other tool (configuration, removal,
# restart, updates, apps, changing a script or a scene, a tool of a newer ha-mcp...) needs the yes.
FREE_TOOLS = {"ha_search", "ha_eval_template", "ha_get_skill_guide", "ha_set_todo_item",
              "ha_remove_todo_item", "ha_config_set_calendar_event"}
FREE_PREFIXES = ("ha_get_", "ha_list_", "ha_config_get_", "ha_config_list_")
DEVICE_TOOLS = {"ha_call_service", "ha_bulk_control"}
# Opening, unlocking, disarming
OPENING = {("lock", "unlock"), ("lock", "open"), ("alarm_control_panel", "alarm_disarm"),
           ("cover", "open_cover"), ("cover", "open_cover_tilt"), ("cover", "set_cover_position"),
           ("cover", "set_cover_tilt_position"), ("cover", "toggle"), ("cover", "toggle_cover_tilt"),
           ("valve", "open_valve"), ("valve", "set_valve_position"), ("valve", "toggle"),
           ("lock", "toggle")}
# Services that run anything or reconfigure: as an administration tool (scenes and scripts are free)
ADMIN_DOMAINS = {"automation", "shell_command", "python_script", "rest_command", "hassio",
                 "pyscript", "recorder", "backup", "system_log", "logger", "persistent_notification"}
GENERIC = {"turn_on", "turn_off", "toggle"}  # on any domain through homeassistant.*
SENSITIVE_DOMAINS = {"lock", "cover", "valve", "alarm_control_panel"}
# Actions of ha_bulk_control that never open
SAFE_BULK = {"lock": {"lock"}, "cover": {"close", "off", "close_cover", "stop"},
             "valve": {"close", "off", "close_valve", "stop"}}
_OPENINGS = re.compile(r"(porte|portail|garage|gate|door)")
_ENTITY = re.compile(r"\b([a-z_]+)\.[a-z0-9_]+\b")
_WIDE_KEYS = ("area_id", "device_id", "floor_id", "label_id")

REFUSED = ("Refused by Domaestro, nothing was done: this action (unlocking, opening, disarming, a door, "
           "gate or garage, or a change to the configuration of Home Assistant) needs the explicit "
           "yes of the user. Ask one short question (\"Do you confirm that I ...?\") and stop; do it "
           "only in the next request, after a clear yes.")

# --------------------------------------------------------------------------
# The yes to the advanced mode
# --------------------------------------------------------------------------

CONFIG = "config"  # the grant of a request that answers yes to the advanced mode
# Tools that write what Home Assistant runs later: only these arguments, the whole config among them
# (a python_transform does not show what it changes; run_actions, run_sequence, activate... run now)
RUNNABLE = {"ha_config_set_automation", "ha_config_set_script", "ha_config_set_scene"}
RUNNABLE_ARGS = {"entity_id", "script_id", "scene_id", "config", "config_hash", "force_replace", "category",
                 "enabled", "wait", "BestPracticeKey", "MandatoryBPS"}
CONFIG_TOOLS = RUNNABLE | {
    "ha_config_set_dashboard", "ha_config_set_helper", "ha_config_set_group", "ha_config_set_label",
    "ha_config_set_category", "ha_set_area_or_floor", "ha_set_entity", "ha_set_device", "ha_manage_energy_prefs"}
# Words that name an opening, between non-letters: open_cover, lock.front, domain: lock, alarm_disarm
_TOUCHES = re.compile(r"(?<![a-z])(lock|unlock|unlocked|cover|valve|alarm_control_panel|disarm|disarmed)(?![a-z])")
# Services that run anything, and a service whose name is a template (unknown here)
_RUNS_ANYTHING = re.compile(r"(?<![a-z_])(shell_command|python_script|rest_command|hassio|pyscript)\.|"
                            r"(?<![a-z_])homeassistant\.(?!turn_on|turn_off|toggle|update_entity)[a-z]")
_SERVICE_KEYS = ("action", "service", "perform_action", "service_template")
_DEVICE_ID = re.compile(r"\b[0-9a-f]{32}\b")

REFUSED_ADVANCED = (
    "Refused by Domaestro, nothing was done: the yes to the advanced mode does not cover this call. It covers "
    "dashboards, automations, scripts, scenes, helpers, areas and entities, with the whole config in one call "
    "(no python_transform, nothing run now). It does not cover what touches a lock, a cover, a valve, an alarm, a "
    "door, a gate or a garage, nor a removal, a restart or an update. Finish the rest of the request, then "
    "ask one short question for this part (\"Do you confirm that I ...?\"); do it only in the next request, after "
    "a clear yes.")


def _templated_service(value) -> bool:
    if isinstance(value, dict):
        return any((k in _SERVICE_KEYS and isinstance(v, str) and "{" in v) or _templated_service(v)
                   for k, v in value.items())
    if isinstance(value, list):
        return any(_templated_service(v) for v in value)
    return False


def advanced_allows(tool: str, args) -> bool:
    """True when the yes to the advanced mode is enough for this tool call."""
    args = args if isinstance(args, dict) else {}
    if tool not in CONFIG_TOOLS:
        return False
    if tool in ("ha_config_set_dashboard", "ha_manage_energy_prefs"):
        return True  # what is shown, never what is run
    if tool in RUNNABLE and any(v for k, v in args.items() if k not in RUNNABLE_ARGS):
        return False
    if tool == "ha_config_set_helper" and args.get("helper_type") == "config_subentry":
        return False  # the settings of an integration
    if tool == "ha_set_entity" and not args.get("entity_id"):
        return False  # the settings of every entity
    args = {k: v for k, v in args.items() if k not in ("BestPracticeKey", "config_hash")}  # not a config
    text = memory.fold(json.dumps(args, ensure_ascii=False))
    if _TOUCHES.search(text) or _RUNS_ANYTHING.search(text) or _templated_service(args):
        return False
    if "homeassistant." in text and _wide(args):
        return False  # on every entity of an area or a device: may hold a lock or a garage
    if "use_blueprint" in text and _DEVICE_ID.search(text):
        return False  # a device given to a blueprint: what it does is unknown here
    return not any(opening_entity(e) for e in blocked.entities_in(args))


entity_name = lambda entity_id: ""  # noqa: E731 - set by the gateway: the friendly name, or ""


def _entities(value) -> list[str]:
    """Entity ids in a value: a string ('a.b' or 'a.b,c.d'), a list, or nested objects."""
    if isinstance(value, str):
        return [e.strip().lower() for e in value.split(",") if _ENTITY.fullmatch(e.strip().lower())]
    if isinstance(value, list):
        return [e for v in value for e in _entities(v)]
    if isinstance(value, dict):
        return [e for k, v in value.items() if k in ("entity_id", "target") or isinstance(v, (dict, list))
                for e in _entities(v)]
    return []


def _wide(value) -> bool:
    """A target by area, device, floor or label (its entities are not known here)."""
    if isinstance(value, dict):
        return any(k in _WIDE_KEYS and v for k, v in value.items()) or any(_wide(v) for v in value.values())
    if isinstance(value, list):
        return any(_wide(v) for v in value)
    return False


def opening_entity(entity_id: str) -> bool:
    """A switch or button whose id or name names a door, gate or garage."""
    domain = entity_id.split(".", 1)[0]
    if domain not in ("switch", "button", "input_button"):
        return False
    if _OPENINGS.search(entity_id):
        return True
    try:
        name = entity_name(entity_id) or ""
    except Exception:  # noqa: BLE001 - unknown name: the id alone decides
        name = ""
    return bool(_OPENINGS.search(memory.fold(name)))


def needs_yes(tool: str, args) -> bool:
    """True when this ha-mcp tool call may only run after the explicit yes."""
    args = args if isinstance(args, dict) else {}
    if tool in FREE_TOOLS or tool.startswith(FREE_PREFIXES):
        return False
    if tool == "ha_call_service":
        if args.get("ws_command"):
            return True
        domain = str(args.get("domain") or "").strip().lower()
        service = str(args.get("service") or "").strip().lower()
        if not domain and not service:
            return False  # nothing to run: ha-mcp refuses it
        if (domain, service) in OPENING or domain in ADMIN_DOMAINS:
            return True
        if domain == "homeassistant" and service not in GENERIC:
            return True  # restart, stop, reload, update...
        entities = _entities(args.get("entity_id")) + _entities(args.get("data"))
        if domain == "homeassistant" and (_wide(args.get("data")) or not entities):
            return True  # on every entity of an area: may hold a lock or a garage
        if service in GENERIC and any(e.split(".", 1)[0] in SENSITIVE_DOMAINS for e in entities):
            return True
        return any(opening_entity(e) for e in entities)
    if tool == "ha_bulk_control":
        action = str(args.get("action") or "").strip().lower()
        selector = args.get("selector") if isinstance(args.get("selector"), dict) else None
        if selector:
            domain = str(selector.get("domain") or "").strip().lower()
            if domain in ("switch", "button", "input_button"):
                return True  # names unknown before the call
            return domain in SENSITIVE_DOMAINS and action not in SAFE_BULK.get(domain, ())
        for op in args.get("operations") or []:
            if not isinstance(op, dict):
                return True
            entity = str(op.get("entity_id") or "").strip().lower()
            domain, act = entity.split(".", 1)[0], str(op.get("action") or "").strip().lower()
            if domain in SENSITIVE_DOMAINS and act not in SAFE_BULK.get(domain, ()):
                return True
            if opening_entity(entity):
                return True
        return False
    return True  # every other tool changes the configuration: administration


class Grants:
    """The addresses of the requests in progress: token -> armed: True (a clear yes was given),
    CONFIG (a yes to the advanced mode) or False."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[str, bool | str] = {}

    def open(self, armed: bool | str) -> str:
        token = secrets.token_urlsafe(16)
        with self._lock:
            self._items[token] = CONFIG if armed == CONFIG else armed is True
        return token

    def close(self, token: str):
        with self._lock:
            self._items.pop(token, None)

    def get(self, token: str):
        """True (armed), CONFIG (advanced mode), False (not armed), or None (unknown token)."""
        with self._lock:
            return self._items.get(token)


GRANTS = Grants()


def refusals(body: bytes, armed: bool | str):
    """The answer that refuses the tool calls of this message, or None to let it through.
    A call on a blocked entity (Security tab) is refused even after the explicit yes."""
    if not body:
        return None
    try:
        message = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    batch = message if isinstance(message, list) else [message]
    refused, text = [], REFUSED
    for m in batch:
        if not (isinstance(m, dict) and m.get("method") == "tools/call"):
            continue
        params = m.get("params") if isinstance(m.get("params"), dict) else {}
        name = str(params.get("name") or "")
        hits = blocked.STORE.refuses(name, params.get("arguments"))
        if hits:
            log.warning("Refused, blocked entity: %s %s", name, ", ".join(hits))
            refused.append(m)
            text = blocked.REFUSED
        elif armed is not True and needs_yes(name, params.get("arguments")):
            if armed == CONFIG:
                if advanced_allows(name, params.get("arguments")):
                    continue
                text = REFUSED_ADVANCED if text is REFUSED else text
            log.warning("Refused without an explicit yes: %s %s", name,
                        json.dumps(params.get("arguments"), ensure_ascii=False)[:200])
            refused.append(m)
    if not refused:
        return None
    # One refused call refuses the whole message (Claude Code sends one call per message)
    answers = [{"jsonrpc": "2.0", "id": m.get("id"),
                "result": {"content": [{"type": "text", "text": text}], "isError": True}}
               for m in batch if isinstance(m, dict) and m.get("id") is not None]
    if not answers:
        return []  # calls without an id: answered with nothing, never run
    return answers if isinstance(message, list) else answers[0]


def mark_tools(message: dict) -> bool:
    """Add the always-load mark to the chosen tools of a tools/list answer. True if changed."""
    tools = (message.get("result") or {}).get("tools") if isinstance(message, dict) else None
    changed = False
    for tool in tools or []:
        if isinstance(tool, dict) and tool.get("name") in ALWAYS_LOAD:
            meta = tool.get("_meta") if isinstance(tool.get("_meta"), dict) else {}
            meta[META_KEY] = True
            tool["_meta"] = meta
            changed = True
    return changed


def mark_body(body: bytes, content_type: str) -> bytes:
    """Mark the tools in a JSON or server-sent-event answer; anything not understood is kept."""
    text = body.decode("utf-8", errors="replace")
    if "text/event-stream" in content_type:
        lines = []
        for line in text.split("\n"):
            if line.startswith("data:"):
                try:
                    message = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    lines.append(line)
                    continue
                if mark_tools(message):
                    line = "data: " + json.dumps(message, ensure_ascii=False)
            lines.append(line)
        return "\n".join(lines).encode()
    try:
        message = json.loads(text)
    except json.JSONDecodeError:
        return body
    if mark_tools(message):
        return json.dumps(message, ensure_ascii=False).encode()
    return body


def is_tools_list(body: bytes) -> bool:
    try:
        message = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    return isinstance(message, dict) and message.get("method") == "tools/list"


# The most a refused request is read before its answer
DRAIN_BYTES = 1024 * 1024


class Relay(BaseHTTPRequestHandler):
    upstream = ""  # http://127.0.0.1:<ha-mcp port>
    secret_path = ""  # /mcp-<secret>

    def log_message(self, fmt, *args):
        log.debug("MCP relay: " + fmt, *args)

    def _allowed(self) -> bool:
        """Check the address and take the token off. self.armed: the request gave a clear yes
        (an address without a token, as Speaks first uses, is never armed)."""
        self.armed = False
        if self.path.startswith("/g/"):
            token, _, rest = self.path[3:].partition("/")
            armed = GRANTS.get(token)
            if armed is None:
                return self._not_found()
            self.armed, self.path = armed, "/" + rest
        path = self.path.split("?")[0]
        if self.secret_path and (path == self.secret_path or path.startswith(self.secret_path + "/")):
            return True
        return self._not_found()

    def _not_found(self) -> bool:
        # The request is read before the answer: a connection closed with unread data is
        # reset, and the client gets an error in place of the 404
        length = int(self.headers.get("Content-Length") or 0)
        if 0 < length <= DRAIN_BYTES:
            self.rfile.read(length)
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _forward(self, method: str):
        if not self._allowed():
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        refused = refusals(body, self.armed) if method == "POST" else None
        if refused is not None:
            data = json.dumps(refused, ensure_ascii=False).encode() if refused else b""
            self.send_response(200 if refused else 202)
            if refused:
                self.send_header("Content-Type", "application/json")
            session = self.headers.get("Mcp-Session-Id")
            if session:
                self.send_header("Mcp-Session-Id", session)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        headers = {k: v for k, v in self.headers.items() if k.lower() not in _SKIP_HEADERS}
        req = urllib.request.Request(self.upstream + self.path, data=body, headers=headers,
                                     method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=600)  # noqa: S310 - local ha-mcp only
        except urllib.error.HTTPError as err:
            resp = err
        except OSError as exc:
            log.warning("MCP relay: ha-mcp unreachable: %s", exc)
            self.send_response(502)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        with resp:
            status = resp.status if hasattr(resp, "status") else resp.code
            ctype = resp.headers.get("Content-Type", "")
            self.send_response(status)
            for key, value in resp.headers.items():
                if key.lower() not in _SKIP_HEADERS:
                    self.send_header(key, value)
            if method == "POST" and body and is_tools_list(body):
                data = mark_body(resp.read(), ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                return
            # Anything else, event streams included, goes through as it comes
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:
                pass  # Claude Code closed the connection

    def do_POST(self):
        self._forward("POST")

    def do_GET(self):
        self._forward("GET")

    def do_DELETE(self):
        self._forward("DELETE")


def start(port: int, upstream: str, secret_path: str) -> ThreadingHTTPServer:
    """Start the relay in the background; Claude Code then uses http://127.0.0.1:<port><secret>."""
    handler = type("BoundRelay", (Relay,), {"upstream": upstream.rstrip("/"),
                                            "secret_path": secret_path})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
