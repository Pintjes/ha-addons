# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Long-term memory of Voice Agent Bridge.

Facts the user asked Claude to remember, a search in the conversation history,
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
SEARCH_RESULTS = 10      # exchanges returned by a history search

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

    def add(self, text: str, source: str = "voice", place: str = "") -> tuple[dict | None, str]:
        """Add a memory. Return (item, "") or (None, reason) when it is refused."""
        text = " ".join(str(text or "").split())
        if not text:
            return None, "empty"
        if len(text) > MAX_TEXT:
            return None, "too_long"
        if looks_secret(text):
            return None, "secret"
        with self._lock:
            if any(fold(i["text"]) == fold(text) for i in self.items):
                return None, "duplicate"
            if len(self.items) >= MAX_ITEMS or sum(len(i["text"]) for i in self.items) + len(text) > MAX_TOTAL:
                return None, "full"
            item = {"id": self.next_id, "ts": time.time(), "text": text, "source": source,
                    "place": (place or "")[:100]}
            self.next_id += 1
            self.items.append(item)
            self._save()
        log.info("Memory: entry %s added (%d characters)", item["id"], len(text))
        return item, ""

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

    def clear(self) -> int:
        with self._lock:
            count = len(self.items)
            self.items = []
            self._save()
        log.info("Memory: all %d entries deleted", count)
        return count

    def all(self) -> list[dict]:
        with self._lock:
            return list(self.items)

    def prompt_text(self, header: str) -> str:
        """The memories as they are sent to Claude, or "" when there is none."""
        items = self.all()
        if not items:
            return ""
        lines = [f"- [{i['id']}] ({datetime.fromtimestamp(i['ts']).strftime('%d/%m/%Y')}) {i['text']}"
                 for i in items]
        return header + "\n" + "\n".join(lines)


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
                       "self-contained fact per call, written as a statement. Never codes, passwords or "
                       "other secrets.",
        "inputSchema": {"type": "object", "properties": {
            "text": {"type": "string", "description": "The fact, in the user's language."}},
            "required": ["text"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "forget",
        "description": "Delete saved facts by their number (shown as [n] in the saved facts). Use it when "
                       "the user asks you to forget something; use list_memories first if you are unsure "
                       "which one.",
        "inputSchema": {"type": "object", "properties": {
            "ids": {"type": "array", "items": {"type": "integer"}, "description": "Numbers to delete."}},
            "required": ["ids"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": True},
    },
    {
        "name": "list_memories",
        "description": "List every saved fact with its number and date.",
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
}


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
        if name == "forget":
            gone = self.memory.forget(args.get("ids") or [])
            if gone:
                return "Deleted: " + ", ".join(f"[{i}]" for i in gone) + ".", False
            return "No saved fact has these numbers. Use list_memories.", True
        if name == "list_memories":
            items = self.memory.all()
            if not items:
                return "Nothing is saved.", False
            return "\n".join(f"[{i['id']}] {datetime.fromtimestamp(i['ts']).strftime('%d/%m/%Y')}: {i['text']}"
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
