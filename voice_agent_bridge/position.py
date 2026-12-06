# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Position of the person speaking (option speaker_position, off by default).

The agent prompt of Extended OpenAI Conversation carries one standard line,
``Domaestro device: {{ current_device_id }}``. The gateway always removes it before
anything is sent to Claude, and, when the option is on, resolves the device:

- a voice satellite (the device has an ``assist_satellite`` entity): its room, sure;
- a phone of the Home Assistant app (``mobile_app``): the person whose ``device_trackers``
  list a tracker of that phone, then the router trackers of that person that say which
  Wi-Fi access point they are connected to (``ap_mac``, UniFi). The access point is found
  in the device registry by its MAC, even when its device is disabled; its room is
  probable;
- anything else: unknown.

Only the room, the level and the kind of source go to Claude: never an id, a MAC, a name.
Home Assistant is only read: a template (REST) and the device and area registries
(WebSocket of the Supervisor), standard library only.
"""

import base64
import json
import logging
import os
import re
import socket
import struct
import threading
import time
import urllib.request

log = logging.getLogger("voice_agent_bridge")

API_URL = os.environ.get("HA_API_URL", "http://supervisor/core/api/")
WS_HOST = os.environ.get("HA_WS_HOST", "supervisor")
WS_PORT = int(os.environ.get("HA_WS_PORT", "80"))
WS_PATH = os.environ.get("HA_WS_PATH", "/core/websocket")
REGISTRY_TTL = 300      # seconds the registry of access points is kept
REGISTRY_RETRY = 60     # seconds before trying again after a failure

DEVICE_LINE = re.compile(r"^[ \t]*Domaestro device[ \t]*:[ \t]*(.*?)[ \t]*$", re.IGNORECASE | re.MULTILINE)
DEVICE_ID = re.compile(r"^[0-9a-f]{32}$")


def take_device_line(ha_context: str) -> tuple[str, str | None]:
    """Remove every ``Domaestro device: …`` line from the context. Returns (context, device_id):
    the id only when it looks like a Home Assistant device id, else None."""
    if not ha_context:
        return ha_context, None
    found = [m.group(1).strip().lower() for m in DEVICE_LINE.finditer(ha_context)]
    if not found:
        return ha_context, None
    cleaned = DEVICE_LINE.sub("", ha_context)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    device = next((d for d in found if DEVICE_ID.match(d)), None)
    return cleaned, device


# The device id is checked against DEVICE_ID before it is put in the template: no injection.
TEMPLATE = """{%- set d = "__DEVICE__" -%}
{%- set ents = device_entities(d) or [] -%}
{%- set ids = device_attr(d, 'identifiers') or [] -%}
{%- set trackers = ents | select('match', 'device_tracker\\\\.') | list -%}
{%- set ns = namespace(person=none, routers=[]) -%}
{%- for p in states.person if ns.person is none -%}
{%- if trackers | select('in', p.attributes.device_trackers or []) | list | count > 0 -%}
{%- set ns.person = p -%}
{%- endif -%}
{%- endfor -%}
{%- if ns.person is not none -%}
{%- for s in expand(ns.person.attributes.device_trackers or []) -%}
{%- if s.attributes.source_type == 'router' and s.state == 'home' and s.attributes.ap_mac is defined -%}
{%- set ns.routers = ns.routers + [s.attributes.ap_mac | lower] -%}
{%- endif -%}
{%- endfor -%}
{%- endif -%}
{{ {'known': device_attr(d, 'id') is not none,
    'satellite': ents | select('match', 'assist_satellite\\\\.') | list | count > 0,
    'room': area_name(d),
    'phone': ids | selectattr(0, 'eq', 'mobile_app') | list | count > 0,
    'person': ns.person.state if ns.person is not none else none,
    'access_points': ns.routers} | tojson }}"""


def render(device_id: str, timeout: float = 5) -> dict | None:
    """What Home Assistant knows about the device, or None."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token or not DEVICE_ID.match(device_id or ""):
        return None
    body = json.dumps({"template": TEMPLATE.replace("__DEVICE__", device_id)}).encode()
    req = urllib.request.Request(API_URL + "template", data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except (OSError, ValueError) as exc:
        log.debug("Position: template failed: %s", exc)
        return None
    return data if isinstance(data, dict) else None


# --------------------------------------------------------------------------
# WebSocket of the Supervisor (read only), standard library
# --------------------------------------------------------------------------

class WebSocket:
    """A minimal WebSocket client (RFC 6455): text messages, masked frames, ping answered."""

    def __init__(self, host: str, port: int, path: str, timeout: float = 10):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        try:
            self._handshake(host, path)
        except OSError:
            self.sock.close()
            raise

    def _handshake(self, host: str, path: str):
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("connection closed during the handshake")
            head += chunk
            if len(head) > 65536:
                raise OSError("handshake too long")
        head, self.buffer = head.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status + b" ":
            raise OSError("handshake refused: " + status.decode(errors="replace")[:80])

    def _read(self, n: int) -> bytes:
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("connection closed")
            self.buffer += chunk
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def _frame(self, opcode: int, payload: bytes):
        mask = os.urandom(4)
        size = len(payload)
        if size < 126:
            head = struct.pack("!BB", 0x80 | opcode, 0x80 | size)
        elif size < 65536:
            head = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, size)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, size)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def send(self, message: dict):
        self._frame(0x1, json.dumps(message).encode())

    def recv(self, limit: int = 64 * 1024 * 1024) -> dict:
        parts = []
        while True:
            b1, b2 = self._read(2)
            opcode, size = b1 & 0x0F, b2 & 0x7F
            if size == 126:
                size = struct.unpack("!H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self._read(8))[0]
            if size > limit:
                raise OSError("message too large")
            mask = self._read(4) if b2 & 0x80 else None
            payload = self._read(size)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise OSError("connection closed by the server")
            if opcode == 0x9:
                self._frame(0xA, payload)
                continue
            if opcode in (0x1, 0x2, 0x0):
                parts.append(payload)
                if b1 & 0x80:
                    return json.loads(b"".join(parts).decode())

    def close(self):
        try:
            self._frame(0x8, b"")
        except OSError:
            pass
        self.sock.close()


def read_registries(timeout: float = 10) -> tuple[list, list]:
    """(devices, areas) of the registries of Home Assistant, read once through the WebSocket of
    the Supervisor with the app's token. Raises OSError when it is refused or fails."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise OSError("no Home Assistant access")
    ws = WebSocket(WS_HOST, WS_PORT, WS_PATH, timeout)
    try:
        ws.recv()  # auth_required
        ws.send({"type": "auth", "access_token": token})
        if ws.recv().get("type") != "auth_ok":
            raise OSError("authentication refused")
        out = []
        for i, kind in enumerate(("config/device_registry/list", "config/area_registry/list"), 1):
            ws.send({"id": i, "type": kind})
            res = ws.recv()
            while res.get("id") != i:  # nothing is subscribed, but to be safe
                res = ws.recv()
            if not res.get("success") or not isinstance(res.get("result"), list):
                raise OSError(f"{kind} refused: {(res.get('error') or {}).get('code', 'no result')}")
            out.append(res["result"])
        return out[0], out[1]
    finally:
        ws.close()


def access_point_rooms(devices: list, areas: list) -> dict:
    """MAC of a device (lower case) -> name of its room, for the devices placed in a room.
    Disabled devices count too: an access point disabled in Home Assistant keeps its room."""
    names = {a.get("area_id"): a.get("name") for a in areas if isinstance(a, dict)}
    rooms = {}
    for d in devices:
        if not isinstance(d, dict) or not names.get(d.get("area_id")):
            continue
        for conn in d.get("connections") or []:
            if isinstance(conn, (list, tuple)) and len(conn) == 2 and conn[0] == "mac":
                rooms[str(conn[1]).lower()] = names[d["area_id"]]
    return rooms


class Registry:
    """The rooms of the access points, kept REGISTRY_TTL seconds."""

    def __init__(self, reader=read_registries):
        self.reader = reader
        self.rooms: dict | None = None
        self.until = 0.0
        self.state = ""   # last result written in the log, to write it only when it changes
        self._lock = threading.Lock()

    def get(self, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now
        with self._lock:
            if now < self.until:
                return self.rooms
            try:
                devices, areas = self.reader()
                self.rooms = access_point_rooms(devices, areas)
                self.until = now + REGISTRY_TTL
                self._note(f"read ({len(devices)} devices)", logging.INFO)
            except (OSError, ValueError) as exc:
                self.rooms = None
                self.until = now + REGISTRY_RETRY
                self._note(f"could not be read ({exc})", logging.WARNING)
            return self.rooms

    def _note(self, state: str, level: int):
        key = state.split(" (")[0]
        if key != self.state:
            log.log(level, "Position: device registry %s", state)
            self.state = key


REGISTRY = Registry()


# --------------------------------------------------------------------------
# The two lines sent to Claude
# --------------------------------------------------------------------------

def resolve(device_id: str | None, info: dict | None, registry: Registry | None = None) -> tuple[str, str, str]:
    """(device kind, room, level) with kind satellite / phone / other and level sure / probable /
    unknown / home / away. The room is empty unless the level is sure or probable."""
    registry = registry or REGISTRY
    if not device_id or not info or not info.get("known"):
        return "other", "", "unknown"
    if info.get("satellite"):
        room = str(info.get("room") or "")
        return "satellite", room, "sure" if room else "unknown"
    if not info.get("phone"):
        return "other", "", "unknown"
    person = info.get("person")
    if person is None:
        return "phone", "", "unknown"
    if person != "home":
        return "phone", "", "away"
    aps = [str(m).lower() for m in info.get("access_points") or []]
    if aps:
        rooms = registry.get() or {}
        found = {rooms.get(m) for m in aps}
        if len(found) == 1 and None not in found:
            return "phone", found.pop(), "probable"
    return "phone", "", "home"


def lines(kind: str, room: str, level: str, text: dict) -> str:
    """The device line and the position line, in the language of the app."""
    if kind == "satellite":
        device = text["pos_device_satellite"].format(room=room) if room else text["pos_device_satellite_noroom"]
    elif kind == "phone":
        device = text["pos_device_phone"]
    else:
        device = text["pos_device_other"]
    position = {
        "sure": text["pos_sure"], "probable": text["pos_wifi"], "home": text["pos_home"],
        "away": text["pos_away"],
    }.get(level, text["pos_unknown"]).format(room=room)
    return device + "\n" + position


def log_text(kind: str, level: str) -> str:
    """What the app log says: the kind of source and the level, never the room."""
    source = {"satellite": "satellite", "phone": "phone"}.get(kind, "no satellite or phone")
    detail = {"sure": "sure", "probable": "probable (Wi-Fi access point)", "home": "unknown (at home)",
              "away": "unknown (away)"}.get(level, "unknown")
    return f"{source}, {detail}"
