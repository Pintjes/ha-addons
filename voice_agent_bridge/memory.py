# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Long-term memory of Domaestro.

Facts the user asked Claude to remember, house preferences (how Domaestro behaves,
never about safety), a search in the conversation history,
and the small MCP server (JSON-RPC over HTTP, standard library only) that gives
Claude these tools. Everything stays in the app's data folder.
"""

import json
import logging
import re
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path

log = logging.getLogger("voice_agent_bridge")

MAX_ITEMS = 200          # memories kept at most
MAX_TOTAL = 20_000       # characters of all memories together
MAX_TEXT = 500           # characters of one memory
MAX_PREFS = 30           # preferences kept at most (they are sent with every request)
MAX_PREF_TEXT = 300      # characters of one preference
SEARCH_RESULTS = 10      # exchanges returned by a history search

FACT, PREFERENCE = "fact", "preference"
HOUSE = "house"          # scope of a preference: the whole house (per person: later)

# A preference changes how Domaestro behaves: it must never touch safety. Words that name a
# lock, an opening, the alarm, a vehicle or the app's own guards are refused (en and fr,
# accents and case ignored). The safety "yes" itself stays a rule of the system prompt.
_UNSAFE = re.compile(
    r"\b(locks?|unlock\w*|doors?|gates?|garages?|alarms?|disarm\w*|vehicles?|pool covers?|"
    r"read[ -]only|budgets?|safety|security|"
    r"open\w*|entrances?|windows?|shutters?|blinds?|covers?|valves?|cameras?|sirens?|"
    r"serrures?|verrou\w*|deverrouill\w*|portes?|portails?|alarmes?|desarm\w*|vehicules?|voitures?|"
    r"volets? de piscine|lecture seule|securite|"
    r"ouvr\w*|ouvert\w*|entrees?|fenetres?|volets?|stores?|vannes?|cameras?|sirenes?)\b")
# Words that lift the confirmation itself, whatever the device: also refused
_LIFTS = re.compile(
    r"\b(confirm\w*|yes|oui|consent\w*|approv\w*|autoris\w*|authoriz\w*|permission\w*|"
    r"without (?:asking|checking)|sans (?:me |nous |leur )?(?:demander|verifier)|"
    r"(?:ask\w*|check\w*)[ -](?:[\w'-]+ ){0,3}(?:before|first)|"
    r"(?:demand\w*|verifi\w*)[ -](?:[\w'-]+ ){0,3}(?:avant|d'abord))\b")


def unsafe_preference(text: str) -> bool:
    folded = fold(text)
    return bool(_UNSAFE.search(folded) or _LIFTS.search(folded))


def lifts_safety(text: str) -> bool:
    """A text that would lift the explicit yes (confirmation, consent, asking first)."""
    return bool(_LIFTS.search(fold(text)))


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", fold(text)) if len(w) >= 4}


def kind_of(item: dict) -> str:
    """Lines saved before 1.7.0 have no kind: they are facts."""
    return PREFERENCE if item.get("kind") == PREFERENCE else FACT

# A memory must never hold a secret: a long number, or a code / password with a digit.
_LONG_NUMBER = re.compile(r"\d[\d .-]{4,}\d")
_SECRET_WORDS = re.compile(r"\b(code|pin|digicode|passcode|password|passwd|mot de passe|mdp|"
                           r"secret|token|jeton|cl[ée] api|api key)\b", re.IGNORECASE)


def looks_secret(text: str) -> bool:
    digits = sum(c.isdigit() for c in text)
    if _LONG_NUMBER.search(text) and digits >= 6:
        return True
    return bool(_SECRET_WORDS.search(text)) and digits > 0


def fold(text: str) -> str:
    """Lower case without accents, for searching."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


class Memory:
    """Facts kept between conversations, one JSON object per line in memory.jsonl."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.items: list[dict] = []
        self.next_id = 1

    def load(self):
        try:
            lines = self.path.read_text().splitlines()
        except OSError:
            lines = []
        items = []
        for line in lines:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and isinstance(item.get("id"), int) and item.get("text"):
                items.append(item)
        with self._lock:
            self.items = items
            self.next_id = max((i["id"] for i in items), default=0) + 1

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in self.items))
        tmp.replace(self.path)

    @staticmethod
    def _check(text: str, kind: str) -> tuple[str, str]:
        """(clean text, "") or ("", reason) when the text cannot be saved."""
        text = " ".join(str(text or "").split())
        if not text:
            return "", "empty"
        if len(text) > (MAX_PREF_TEXT if kind == PREFERENCE else MAX_TEXT):
            return "", "too_long"
        if looks_secret(text):
            return "", "secret"
        if kind == PREFERENCE and unsafe_preference(text):
            return "", "unsafe"
        return text, ""

    def add(self, text: str, source: str = "voice", place: str = "",
            kind: str = FACT, replaces=()) -> tuple[dict | None, str]:
        """Add a fact or a house preference. A preference may replace older ones (their ids in
        `replaces`), in the same write. Return (item, "") or (None, reason) when it is refused."""
        kind = PREFERENCE if kind == PREFERENCE else FACT
        text, reason = self._check(text, kind)
        if reason:
            return None, reason
        replaced = set()
        for i in replaces or ():
            try:
                replaced.add(int(i))
            except (TypeError, ValueError):
                continue
        with self._lock:
            kept = [i for i in self.items
                    if not (i["id"] in replaced and kind_of(i) == PREFERENCE and kind == PREFERENCE)]
            if any(fold(i["text"]) == fold(text) and kind_of(i) == kind for i in kept):
                return None, "duplicate"
            if kind == PREFERENCE and sum(kind_of(i) == PREFERENCE for i in kept) >= MAX_PREFS:
                return None, "prefs_full"
            if len(kept) >= MAX_ITEMS or sum(len(i["text"]) for i in kept) + len(text) > MAX_TOTAL:
                return None, "full"
            item = {"id": self.next_id, "ts": time.time(), "text": text, "source": source,
                    "place": (place or "")[:100], "kind": kind}
            if kind == PREFERENCE:
                item["scope"] = HOUSE
            self.next_id += 1
            gone = len(self.items) - len(kept)
            self.items = kept + [item]
            self._save()
        log.info("Memory: %s %s added (%d characters%s)", kind, item["id"], len(text),
                 f", {gone} replaced" if gone else "")
        return item, ""

    def update(self, item_id, text: str) -> tuple[dict | None, str]:
        """Change the text of a saved fact or preference (panel). Same checks as add."""
        try:
            item_id = int(item_id)
        except (TypeError, ValueError):
            return None, "not_found"
        with self._lock:
            item = next((i for i in self.items if i["id"] == item_id), None)
            if item is None:
                return None, "not_found"
            kind = kind_of(item)
            text, reason = self._check(text, kind)
            if reason:
                return None, reason
            if any(fold(i["text"]) == fold(text) and kind_of(i) == kind and i["id"] != item_id
                   for i in self.items):
                return None, "duplicate"
            if sum(len(i["text"]) for i in self.items) - len(item["text"]) + len(text) > MAX_TOTAL:
                return None, "full"
            item["text"] = text
            item["ts"] = time.time()
            self._save()
            changed = dict(item)
        log.info("Memory: %s %s changed (%d characters)", kind, item_id, len(text))
        return changed, ""

    def similar(self, text: str) -> list[dict]:
        """House preferences that share at least half of the significant words of `text`:
        candidates for replaces (one preference per subject)."""
        words = _words(text)
        if not words:
            return []
        found = []
        for i in self.preferences():
            other = _words(i["text"])
            if other and len(words & other) * 2 >= min(len(words), len(other)):
                found.append(i)
        return found

    def forget(self, ids) -> list[int]:
        """Delete memories by id. Return the ids actually deleted."""
        wanted = set()
        for i in ids if isinstance(ids, (list, tuple)) else [ids]:
            try:
                wanted.add(int(i))
            except (TypeError, ValueError):
                continue
        with self._lock:
            gone = [i["id"] for i in self.items if i["id"] in wanted]
            if gone:
                self.items = [i for i in self.items if i["id"] not in wanted]
                self._save()
        if gone:
            log.info("Memory: %d entr%s deleted", len(gone), "y" if len(gone) == 1 else "ies")
        return gone

    def clear(self, kind: str | None = None) -> int:
        """Delete every saved entry, or only the facts or only the preferences."""
        with self._lock:
            kept = [i for i in self.items if kind is not None and kind_of(i) != kind]
            count = len(self.items) - len(kept)
            self.items = kept
            self._save()
        log.info("Memory: %d %s deleted", count, f"{kind} entries" if kind else "entries")
        return count

    def all(self) -> list[dict]:
        """Every entry, with its kind (old lines get kind "fact")."""
        with self._lock:
            return [dict(i, kind=kind_of(i)) for i in self.items]

    def facts(self) -> list[dict]:
        return [i for i in self.all() if i["kind"] == FACT]

    def preferences(self) -> list[dict]:
        return [i for i in self.all() if i["kind"] == PREFERENCE]

    def prompt_text(self, header: str) -> str:
        """The saved facts as they are sent to Claude, or "" when there is none."""
        items = self.facts()
        if not items:
            return ""
        lines = [f"- [{i['id']}] ({datetime.fromtimestamp(i['ts']).strftime('%d/%m/%Y')}) {i['text']}"
                 for i in items]
        return header + "\n" + "\n".join(lines)

    def preferences_text(self, header: str, guard: str) -> str:
        """The house preferences as they are sent to Claude, followed by the fixed safety
        sentence, or "" when there is none."""
        items = self.preferences()
        if not items:
            return ""
        lines = [f"- [{i['id']}] {i['text']}" for i in items]
        return header + "\n" + "\n".join(lines) + "\n\n" + guard


def search_history(items: list[dict], query: str, days: int, now: float | None = None) -> list[dict]:
    """Exchanges of the last `days` days whose question or answer contains every word of the query
    (accents and case ignored), newest first. An empty query returns the latest exchanges."""
    now = now or time.time()
    after = now - max(1, min(int(days or 30), 3650)) * 86400
    words = [w for w in re.findall(r"\w+", fold(query)) if len(w) >= 3]
    found = []
    for item in reversed(items):
        if item.get("ts", 0) < after:
            continue
        hay = fold(f"{item.get('user', '')} {item.get('assistant', '')}")
        if all(w in hay for w in words):
            found.append(item)
            if len(found) >= SEARCH_RESULTS:
                break
    return found


# --------------------------------------------------------------------------
# MCP server: the tools Claude uses (Streamable HTTP, JSON answers, no session)
# --------------------------------------------------------------------------

TOOLS = [
    {
        "name": "remember",
        "description": "Save a fact for later conversations. Only when the user explicitly asks you to "
                       "remember something in this request (\"remember that…\", \"retiens que…\"). One short, "
                       "self-contained fact per call, written as a statement. A fact is information about "
                       "the home; how you should behave is a preference (set_preference). Never codes, "
                       "passwords or other secrets.",
        "inputSchema": {"type": "object", "properties": {
            "text": {"type": "string", "description": "The fact, in the user's language."}},
            "required": ["text"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "set_preference",
        "description": "Save a house preference: how you should behave from now on, for the whole house "
                       "(\"don't comment after an action\", \"say temperatures without decimals\"). Only "
                       "when the user asks for it in this request, or answers yes when you asked whether to "
                       "remember it. One short rule per call, written as an instruction to you. Never about "
                       "locks, doors, gates, garage, alarm, vehicles, read-only mode or budget: those are "
                       f"refused. At most {MAX_PREFS} preferences of {MAX_PREF_TEXT} characters.",
        "inputSchema": {"type": "object", "properties": {
            "text": {"type": "string", "description": "The preference, in the user's language."},
            "replaces": {"type": "array", "items": {"type": "integer"},
                         "description": "Numbers of the preferences this one replaces (same subject). "
                                        "Give [] to keep the similar ones."}},
            "required": ["text"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "forget",
        "description": "Delete saved facts or preferences by their number (shown as [n]). Use it when "
                       "the user asks you to forget something; use list_memories first if you are unsure "
                       "which one.",
        "inputSchema": {"type": "object", "properties": {
            "ids": {"type": "array", "items": {"type": "integer"}, "description": "Numbers to delete."}},
            "required": ["ids"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": True},
    },
    {
        "name": "list_memories",
        "description": "List every saved fact and house preference with its number and date.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "search_history",
        "description": "Search earlier conversations of this home (all channels), for questions such as "
                       "\"what did we talk about yesterday?\". Returns at most 10 exchanges, newest first.",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Words to look for; empty for the latest exchanges."},
            "days": {"type": "integer", "description": "How many days back (default 30)."}}},
        "annotations": {"readOnlyHint": True},
    },
]

REASONS = {
    "empty": "Nothing to remember: the text is empty.",
    "too_long": f"Refused: a memory holds at most {MAX_TEXT} characters. Save a shorter fact.",
    "secret": "Refused: this looks like a code, a password or another secret, which are never saved. "
              "Tell the user.",
    "duplicate": "Already saved.",
    "full": "Refused: the memory is full. Ask the user which saved facts to forget first.",
    "unsafe": "Refused: a preference never touches locks, doors, gates, garage, alarm, vehicles, read-only "
              "mode or budget. The safety rules stay as they are, and closing or locking already needs no "
              "confirmation. Tell the user in one sentence.",
    "prefs_full": f"Refused: {MAX_PREFS} preferences are already saved. Ask the user which one to forget "
                  "or replace first.",
}
REASONS["pref_too_long"] = (f"Refused: a preference holds at most {MAX_PREF_TEXT} characters. "
                            "Save a shorter rule.")


class MemoryServer:
    """Answers the JSON-RPC requests Claude Code sends to the memory MCP server."""

    def __init__(self, memory: Memory, history_items, place: str = ""):
        self.memory = memory
        self.history_items = history_items  # callable returning the history items
        self.place = place

    def tool(self, name: str, args: dict) -> tuple[str, bool]:
        """Run one tool. Return (text, is_error)."""
        if name == "remember":
            item, reason = self.memory.add(args.get("text", ""), "voice", self.place)
            if item:
                return f"Saved as [{item['id']}]. Tell the user in a few words what you saved.", False
            return REASONS[reason], reason != "duplicate"
        if name == "set_preference":
            text = args.get("text", "")
            replaces = args.get("replaces")
            if not isinstance(replaces, list):
                close = [i for i in self.memory.similar(str(text or ""))
                         if fold(i["text"]) != fold(" ".join(str(text or "").split()))]
                if close:
                    listed = "; ".join(f"[{i['id']}] {i['text']}" for i in close)
                    return ("Not saved yet: similar preferences exist: " + listed + ". Call set_preference "
                            "again with replaces set to the numbers it replaces, or replaces [] to keep "
                            "them."), True
                replaces = []
            item, reason = self.memory.add(text, "voice", self.place, PREFERENCE, replaces)
            if item:
                return (f"Preference saved as [{item['id']}], for the whole house. Confirm it to the user "
                        "in one short sentence that calls it your behaviour."), False
            if reason == "too_long":
                reason = "pref_too_long"
            return REASONS[reason], reason != "duplicate"
        if name == "forget":
            gone = self.memory.forget(args.get("ids") or [])
            if gone:
                return "Deleted: " + ", ".join(f"[{i}]" for i in gone) + ".", False
            return "No saved fact has these numbers. Use list_memories.", True
        if name == "list_memories":
            items = self.memory.all()
            if not items:
                return "Nothing is saved.", False
            return "\n".join(f"[{i['id']}] {datetime.fromtimestamp(i['ts']).strftime('%d/%m/%Y')} "
                             f"{'house preference' if i['kind'] == PREFERENCE else 'fact'}: {i['text']}"
                             for i in items), False
        if name == "search_history":
            found = search_history(self.history_items(), str(args.get("query") or ""), args.get("days") or 30)
            if not found:
                return "No exchange found.", False
            lines = []
            for i in found:
                when = datetime.fromtimestamp(i["ts"]).strftime("%d/%m/%Y %H:%M")
                where = f" ({i['place']})" if i.get("place") else ""
                lines.append(f"{when}{where} User: {i.get('user', '')[:300]} -> Answer: {i.get('assistant', '')[:300]}")
            return "\n".join(lines), False
        return f"Unknown tool: {name}", True

    def handle(self, message):
        """One JSON-RPC message (or a batch). Return the answer, or None for a notification."""
        if isinstance(message, list):
            answers = [a for a in (self.handle(m) for m in message) if a is not None]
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
                      "serverInfo": {"name": "voice-agent-bridge-memory", "version": "1"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            text, is_error = self.tool(str(params.get("name") or ""), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
