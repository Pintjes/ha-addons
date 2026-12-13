# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Blocked entities: the Security tab of the panel.

The owner picks entities in the panel; Domaestro never acts on them. The list is kept in a file
of the data folder and is changed from the panel only (no tool of Claude reads or writes it).

The check is made in code, by the MCP relay (mcp_proxy.refusals) and before a planned action
runs: a tool call that names a blocked entity is refused, with or without the explicit yes.
Only direct calls are checked: a call by area, device, floor or label names no entity.
Reading (states, history, search) stays possible.
"""

import json
import logging
import os
import re
import threading
import time
import urllib.request

log = logging.getLogger("voice_agent_bridge")

MAX_ITEMS = 500
ENTITY = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_ENTITY_IN = re.compile(r"\b[a-z0-9_]+\.[a-z0-9_]+\b")
API_URL = os.environ.get("HA_API_URL", "http://supervisor/core/api/")

# Tools that only read: they may name a blocked entity
READ_TOOLS = {"ha_search", "ha_eval_template", "ha_get_skill_guide"}
READ_PREFIXES = ("ha_get_", "ha_list_", "ha_config_get_", "ha_config_list_")

REFUSED = ("Refused by Domaestro, nothing was done: this entity is blocked in the Security tab of "
           "the Domaestro panel. Only the owner can change that list, in the panel. Tell the user "
           "in one short sentence, and do not try another way.")

# A slice of the entities, as [entity_id, name, area, device] (one line of JSON). Asked slice by slice:
# Home Assistant refuses a template whose output is over 262144 characters (a home with 2500 entities)
TEMPLATE = ("[{%- for s in (states | list)[START:END] -%}"
            "{{ [s.entity_id, s.name, area_name(s.entity_id) or '', "
            "device_attr(s.entity_id, 'name_by_user') or device_attr(s.entity_id, 'name') or ''] | tojson }}"
            "{{ ',' if not loop.last }}"
            "{%- endfor -%}]")
SLICE = 400         # entities per request
SLICES_MAX = 100    # 40000 entities at most


def entities_in(value) -> set[str]:
    """Entity ids written anywhere in a value (strings, lists, objects, keys included)."""
    found: set[str] = set()
    if isinstance(value, str):
        found.update(m.group(0) for m in _ENTITY_IN.finditer(value.lower()))
    elif isinstance(value, dict):
        for k, v in value.items():
            found |= entities_in(k) | entities_in(v)
    elif isinstance(value, list):
        for v in value:
            found |= entities_in(v)
    return found


class Blocked:
    """The list of blocked entity ids, kept in a file."""

    def __init__(self, path=None):
        self.path = path
        self._lock = threading.Lock()
        self._ids: list[str] = []

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, AttributeError):
            return
        items = data.get("items") if isinstance(data, dict) else None
        with self._lock:
            self._ids = [e for e in items or [] if isinstance(e, str) and ENTITY.match(e)][:MAX_ITEMS]

    def _save(self):
        if self.path is None:
            return
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"items": self._ids}), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            log.warning("Could not save the blocked entities: %s", exc)

    def all(self) -> list[str]:
        with self._lock:
            return list(self._ids)

    def add(self, entity_id) -> str:
        """"" when added, else the reason: bad, duplicate, full."""
        entity_id = str(entity_id or "").strip().lower()
        if not ENTITY.match(entity_id):
            return "bad"
        with self._lock:
            if entity_id in self._ids:
                return "duplicate"
            if len(self._ids) >= MAX_ITEMS:
                return "full"
            self._ids.append(entity_id)
            self._save()
        log.info("Blocked entity added: %s", entity_id)
        return ""

    def remove(self, entity_id) -> bool:
        entity_id = str(entity_id or "").strip().lower()
        with self._lock:
            if entity_id not in self._ids:
                return False
            self._ids.remove(entity_id)
            self._save()
        log.info("Blocked entity removed: %s", entity_id)
        return True

    def hits(self, value) -> list[str]:
        """The blocked entities named in a value."""
        with self._lock:
            ids = set(self._ids)
        return sorted(entities_in(value) & ids) if ids else []

    def refuses(self, tool: str, args) -> list[str]:
        """The blocked entities a tool call would act on ([] lets it through)."""
        if tool in READ_TOOLS or tool.startswith(READ_PREFIXES):
            return []
        return self.hits(args)


STORE = Blocked()


class Entities:
    """Every entity of Home Assistant with its name, area and device (kept 60 seconds)."""

    def __init__(self, ttl: float = 60):
        self.ttl = ttl
        self._lock = threading.Lock()
        self._at = 0.0
        self._items: list = []

    def get(self) -> list:
        with self._lock:
            if self._items and time.monotonic() - self._at < self.ttl:
                return self._items
        items = render()
        if items is None:
            with self._lock:
                return self._items  # the last list known, or []
        with self._lock:
            self._items, self._at = items, time.monotonic()
        return items


def render(timeout: float = 15) -> list | None:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    items: list = []
    for n in range(SLICES_MAX):
        template = TEMPLATE.replace("START", str(n * SLICE)).replace("END", str((n + 1) * SLICE))
        req = urllib.request.Request(API_URL + "template", data=json.dumps({"template": template}).encode(),
                                     method="POST", headers={"Authorization": f"Bearer {token}",
                                                             "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode())
        except (OSError, ValueError) as exc:
            log.warning("Entities not read: %s", exc)
            return None
        if not isinstance(data, list):
            return None
        items += [[str(x) for x in row[:4]] for row in data if isinstance(row, list) and len(row) >= 4]
        if len(data) < SLICE:   # the last slice
            break
    return items


ENTITIES = Entities()
