# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Actions for later: "in 5 minutes", "at 22:00", "then put it back after an hour".

Claude has no way to wait. This module keeps a short list of Home Assistant service calls with the
time they are due, in a file of the data folder, and runs them at that time, also after a restart of
the app. Claude plans, lists and cancels them with three tools of a small MCP server served by the
gateway (like the memory).

This module never talks to Home Assistant itself: a due action goes through the `execute` function
the gateway gives, which is gateway.outward(), the one place every write to the outside goes through.
"""

import json
import logging
import math
import re
import threading
import time
from datetime import datetime

import blocked
import mcp_proxy

log = logging.getLogger("voice_agent_bridge")

MAX_ITEMS = 20  # actions planned at the same time
MIN_DELAY = 5  # seconds: sooner is simply done at once
MAX_DELAY = 24 * 3600  # seconds ahead
CATCH_UP = 600  # seconds: an action more than 10 minutes late (app stopped) is dropped, not run
MAX_DATA = 2000  # characters of the data of one action
MAX_LABEL = 200
WAKE = 30.0  # longest sleep of the loop, to notice a clock that jumped

# Services that run anything, restart or reconfigure: never planned (the user can plan them in
# Home Assistant itself)
DENIED_DOMAINS = {"homeassistant", "script", "automation", "shell_command", "python_script",
                  "rest_command", "hassio"}
# Unlocking, opening, disarming, and switches or buttons of
# a door, gate or garage: planned only in a request that is a clear yes to a question of Domaestro
# (checked in code, see mcp_proxy.Grants), which Claude also states with confirmed true
NEEDS_YES = {("lock", "unlock"), ("lock", "open"), ("alarm_control_panel", "alarm_disarm"),
             ("cover", "open_cover"), ("cover", "open_cover_tilt"), ("cover", "set_cover_position"),
             ("cover", "set_cover_tilt_position"), ("valve", "open_valve"), ("valve", "set_valve_position")}
_NAME = re.compile(r"^[a-z0-9_]+$")
_ENTITY = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

REASONS = {
    "read_only": "Refused: read-only mode is on, nothing can be planned.",
    "full": f"Refused: {MAX_ITEMS} actions are already planned. Ask the user which one to cancel first "
            "(list_scheduled, then cancel_scheduled).",
    "too_soon": f"Refused: less than {MIN_DELAY} seconds ahead. Do the action now with the Home Assistant "
                "tool instead.",
    "too_far": f"Refused: more than {MAX_DELAY // 3600} hours ahead. Tell the user that this is too far.",
    "past": "Refused: this time has already passed. Check the date and time and ask the user.",
    "no_time": "Refused: give a time, either in_seconds (from now) or at (local date and time "
               "YYYY-MM-DDTHH:MM).",
    "bad_time": "Refused: the time is not understood. Use in_seconds (a number) or at "
                "(YYYY-MM-DDTHH:MM, local time).",
    "bad_call": "Refused: domain and service must be lowercase names such as light and turn_on; "
                "entity_id like light.name; data an object with the fields of the service (not entity_id).",
    "all": "Refused: name the entities one by one, never all of them.",
    "toggle": "Refused: a toggle depends on the state at that time. Plan turn_on or turn_off instead; "
              "to put something back, give the value to restore.",
    "denied": "Refused: scripts, automations, restarts and the like cannot be planned. Tell the user.",
    "needs_yes": "Refused: unlocking, opening and disarming later need the explicit yes of the user. Ask "
                 "the user (one question, e.g. \"Do you confirm that I … at …?\"). Only after a yes in "
                 "this conversation, call again with confirmed true.",
    "too_big": f"Refused: the data of one action holds at most {MAX_DATA} characters.",
    "blocked": blocked.REFUSED,
}


def fold_time(due: float, now: float) -> str:
    """'14:05', or '08/12 14:05' when it is not today (local time)."""
    when, today = datetime.fromtimestamp(due), datetime.fromtimestamp(now)
    return when.strftime("%H:%M") if when.date() == today.date() else when.strftime("%d/%m %H:%M")


def parse_at(text: str) -> float | None:
    """A local date and time (YYYY-MM-DDTHH:MM[:SS]), or with an offset, as a timestamp."""
    text = str(text or "").strip().replace(" ", "T", 1)
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


class Schedule:
    """The actions planned for later, kept in a file, run by a loop in the background."""

    def __init__(self, path, execute, announce=None, clock=time.time):
        self.path = path
        self.execute = execute  # execute(domain, service, body) -> None, or the error text
        self.announce = announce or (lambda text: None)  # a line for the Home Assistant logbook
        self.clock = clock
        self.items: list[dict] = []
        self.next_id = 1
        self._cond = threading.Condition()
        self._stop = threading.Event()

    # -- storage ----------------------------------------------------------

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        items = data.get("items") if isinstance(data, dict) else None
        with self._cond:
            self.items = [i for i in items or [] if isinstance(i, dict) and "domain" in i and "service" in i
                          and isinstance(i.get("due"), (int, float)) and math.isfinite(i["due"])]
            self.next_id = max([int(data.get("next") or 1)] + [int(i.get("id", 0)) + 1 for i in self.items])

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"next": self.next_id, "items": self.items}, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            log.warning("Could not save the planned actions: %s", exc)

    # -- planning ---------------------------------------------------------

    def add(self, args: dict, armed: bool = False) -> tuple[dict | None, str]:
        """Plan one action. Return (item, "") or (None, reason). armed: the request is a clear yes
        to a question of Domaestro (checked by the gateway, see mcp_proxy.Grants)."""
        domain, service = str(args.get("domain") or ""), str(args.get("service") or "")
        if not (_NAME.match(domain) and _NAME.match(service)):
            return None, "bad_call"
        if domain in DENIED_DOMAINS:
            return None, "denied"
        if "toggle" in service:
            return None, "toggle"
        entities = args.get("entity_id")
        entities = [] if entities in (None, "", []) else entities
        entities = [entities] if isinstance(entities, str) else entities
        if not isinstance(entities, list) or not all(isinstance(e, str) for e in entities):
            return None, "bad_call"
        if any(e.strip().lower() in ("all", "none") for e in entities):
            return None, "all"
        if not all(_ENTITY.match(e) for e in entities):
            return None, "bad_call"
        data = args.get("data") if args.get("data") is not None else {}
        if not isinstance(data, dict) or "entity_id" in data:
            return None, "bad_call"
        if len(json.dumps(data, ensure_ascii=False)) > MAX_DATA:
            return None, "too_big"
        if blocked.STORE.hits([entities, data]):
            return None, "blocked"
        needs = (domain, service) in NEEDS_YES or any(mcp_proxy.opening_entity(e) for e in entities)
        if needs and not (armed and args.get("confirmed") is True):
            return None, "needs_yes"
        now = self.clock()
        if args.get("in_seconds") is not None:
            try:
                due = now + float(args["in_seconds"])
            except (TypeError, ValueError):
                return None, "bad_time"
        elif args.get("at"):
            due = parse_at(args["at"])
            if due is None:
                return None, "bad_time"
        else:
            return None, "no_time"
        if not math.isfinite(due):  # "nan" passes every comparison below
            return None, "bad_time"
        if due < now - 1:
            return None, "past"
        if due < now + MIN_DELAY:
            return None, "too_soon"
        if due > now + MAX_DELAY:
            return None, "too_far"
        label = " ".join(str(args.get("label") or "").split())[:MAX_LABEL] or (
            f"{domain}.{service} " + ", ".join(entities)).strip()
        with self._cond:
            if len(self.items) >= MAX_ITEMS:
                return None, "full"
            item = {"id": self.next_id, "created": now, "due": due, "domain": domain, "service": service,
                    "entity_id": entities, "data": data, "label": label}
            self.next_id += 1
            self.items.append(item)
            self._save()
            self._cond.notify_all()
        log.info("Planned action [%d] for %s: %s.%s %s", item["id"], fold_time(due, now), domain, service,
                 ", ".join(entities) or "(no entity)")
        return item, ""

    def all(self) -> list[dict]:
        with self._cond:
            return sorted((dict(i) for i in self.items), key=lambda i: i["due"])

    def cancel(self, ids=None, everything: bool = False) -> list[int]:
        """Cancel the actions with these numbers (or all). Return the numbers cancelled."""
        with self._cond:
            wanted = {i["id"] for i in self.items} if everything else {int(x) for x in ids or []
                                                                         if str(x).lstrip("-").isdigit()}
            gone = sorted(i["id"] for i in self.items if i["id"] in wanted)
            if gone:
                self.items = [i for i in self.items if i["id"] not in wanted]
                self._save()
        for n in gone:
            log.info("Planned action [%d] cancelled", n)
        return gone

    # -- running ----------------------------------------------------------

    def _fire(self, item: dict, now: float):
        late = now - item["due"]
        what = f"{item['domain']}.{item['service']} " + ", ".join(item["entity_id"])
        if late > CATCH_UP:
            log.warning("Planned action [%d] dropped, %d min late (the app was stopped): %s",
                        item["id"], late // 60, what.strip())
            self.announce(f"Planned action not done, too late: {item['label']}")
            return
        body = dict(item.get("data") or {})
        if item["entity_id"]:
            body["entity_id"] = item["entity_id"][0] if len(item["entity_id"]) == 1 else item["entity_id"]
        error = self.execute(item["domain"], item["service"], body)
        if error:
            log.error("Planned action [%d] failed: %s: %s", item["id"], what.strip(), error)
            self.announce(f"Planned action failed: {item['label']}")
        else:
            log.info("Planned action [%d] done%s: %s", item["id"],
                     f" ({int(late)} s late)" if late >= 2 else "", what.strip())
            self.announce(f"Planned action done: {item['label']}")

    def step(self, block: bool = True) -> bool:
        """Run the next action that is due, if any. Return True when one was run. With block, wait
        (at most WAKE seconds, or until a new action is planned) when nothing is due."""
        with self._cond:
            now = self.clock()
            due = [i for i in self.items if i["due"] <= now]
            if not due:
                if block:
                    ahead = [i["due"] - now for i in self.items]
                    self._cond.wait(max(0.05, min([WAKE] + ahead)))
                return False
            item = min(due, key=lambda i: i["due"])
            self.items.remove(item)  # first removed and saved: an action never runs twice
            self._save()
        self._fire(item, now)
        return True

    def run(self):
        while not self._stop.is_set():
            try:
                self.step()
            except Exception:  # noqa: BLE001 - the loop must never stop
                log.exception("Planned actions: error in the loop")
                time.sleep(1)

    def stop(self):
        self._stop.set()
        with self._cond:
            self._cond.notify_all()


# --------------------------------------------------------------------------
# MCP server: the tools Claude uses (Streamable HTTP, JSON answers, no session)
# --------------------------------------------------------------------------

TOOLS = [
    {
        "name": "schedule_action",
        "description": "Plan one Home Assistant service call for later: after a delay or at a time. The "
                       "Home Assistant tools cannot wait, so use this for \"in 5 minutes\", \"at 22:00\", "
                       "\"then put it back after an hour\". One call per action; do the immediate part of "
                       "the request now with the normal tool. Same domain, service, entity_id and data as "
                       "ha_call_service (the fields go in data). Give in_seconds (from now) or at (local "
                       "date and time, YYYY-MM-DDTHH:MM). To put something back, give the value to restore "
                       "(read it before you change it); never a toggle. label: one short sentence in the "
                       "user's language saying what will happen, read back when the user asks what is "
                       f"planned. At most {MAX_ITEMS} actions and {MAX_DELAY // 3600} hours ahead. The action "
                       "is run even if the app restarts. Unlocking, opening, disarming, doors, gates and garages: only "
                       "after an explicit yes of the user in this conversation, with confirmed true.",
        "inputSchema": {"type": "object", "properties": {
            "domain": {"type": "string", "description": "For example climate."},
            "service": {"type": "string", "description": "For example set_temperature."},
            "entity_id": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                          "description": "Entity id, or a list of them."},
            "data": {"type": "object", "description": "The other fields of the service, for example "
                                                      "{\"temperature\": 19.5}."},
            "in_seconds": {"type": "number", "description": "Delay from now, in seconds."},
            "at": {"type": "string", "description": "Local date and time, YYYY-MM-DDTHH:MM."},
            "label": {"type": "string", "description": "What will happen, in a short sentence."},
            "confirmed": {"type": "boolean", "description": "True only after the explicit yes of the "
                                                            "user, for unlocking, opening, disarming "
                                                            "and doors, gates or garages."}},
            "required": ["domain", "service", "label"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "list_scheduled",
        "description": "List the actions planned for later, with their number and time.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "cancel_scheduled",
        "description": "Cancel planned actions by their number (shown as [n] by list_scheduled), or all of "
                       "them with all true. Use list_scheduled first if you are unsure which one.",
        "inputSchema": {"type": "object", "properties": {
            "ids": {"type": "array", "items": {"type": "integer"}, "description": "Numbers to cancel."},
            "all": {"type": "boolean", "description": "Cancel every planned action."}}},
        "annotations": {"readOnlyHint": False, "destructiveHint": True},
    },
]


class ScheduleServer:
    """Answers the JSON-RPC messages Claude Code sends to the planned actions MCP server."""

    def __init__(self, schedule: Schedule, allowed=lambda: True):
        self.schedule = schedule
        self.allowed = allowed  # callable: False in read-only mode

    def tool(self, name: str, args: dict, armed: bool = False) -> tuple[str, bool]:
        """Run one tool. Return (text, is_error)."""
        now = self.schedule.clock()
        if name == "schedule_action":
            if not self.allowed():
                return REASONS["read_only"], True
            item, reason = self.schedule.add(args if isinstance(args, dict) else {}, armed=armed)
            if item:
                delay = max(0, int(item["due"] - now))
                span = f"{delay // 60} min" if delay >= 90 else f"{delay} s"
                return (f"Planned as [{item['id']}] for {fold_time(item['due'], now)} (in {span}). Say in one "
                        "short sentence what will happen and when. Do not do it now."), False
            return REASONS[reason], True
        if name == "list_scheduled":
            items = self.schedule.all()
            if not items:
                return "Nothing is planned.", False
            return "\n".join(f"[{i['id']}] {fold_time(i['due'], now)}: {i['label']}" for i in items), False
        if name == "cancel_scheduled":
            if not self.allowed():
                return REASONS["read_only"], True
            gone = self.schedule.cancel(args.get("ids") if isinstance(args, dict) else None,
                                        bool(isinstance(args, dict) and args.get("all") is True))
            if gone:
                return "Cancelled: " + ", ".join(f"[{n}]" for n in gone) + ".", False
            return "No planned action has these numbers. Use list_scheduled.", True
        return f"Unknown tool: {name}", True

    def handle(self, message, armed: bool = False):
        """One JSON-RPC message (or a batch). Return the answer, or None for a notification."""
        if isinstance(message, list):
            answers = [a for a in (self.handle(m, armed) for m in message) if a is not None]
            return answers or None
        if not isinstance(message, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        mid, method = message.get("id"), message.get("method")
        if mid is None:
            return None  # notification (notifications/initialized…)
        params = message.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "voice-agent-bridge-scheduler", "version": "1"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            text, is_error = self.tool(str(params.get("name") or ""), params.get("arguments") or {}, armed)
            result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
