# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Domaestro.

OpenAI-compatible endpoint (/v1/models, /v1/chat/completions) that answers
Home Assistant Assist requests with Claude Code (`claude -p`), connected to
Home Assistant through a local ha-mcp server.
"""

import functools
import hashlib
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import blocked
import config_files
import mcp_proxy
import memory
import position
import prompts
import scheduler

OPTIONS_FILE = Path(os.environ.get("OPTIONS_FILE", "/data/options.json"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
CONFIG_DIR = Path(os.environ.get("ADDON_CONFIG_DIR", "/config"))
HA_CONFIG_DIR = Path(os.environ.get("HA_CONFIG_DIR", "/homeassistant"))
CLAUDE_BIN = os.environ.get("CLAUDE_BIN", "claude")
HTTP_PORT = int(os.environ.get("GATEWAY_PORT", "8791"))
MCP_PORT = int(os.environ.get("HA_MCP_PORT", "9583"))
MCP_RELAY_PORT = int(os.environ.get("HA_MCP_RELAY_PORT", "9584"))
SESSION_TTL = 30 * 60
WEB_DIR = Path(os.environ.get("WEB_DIR", Path(__file__).parent / "web"))
INGRESS_IPS = {"172.30.32.2", "127.0.0.1", "::1"}

log = logging.getLogger("voice_agent_bridge")


def load_options() -> dict:
    defaults = {
        "language": "en",
        "claude_token": "",
        "anthropic_api_key": "",
        "model": "haiku",
        "effort": "low",
        "web_search": True,
        "read_only": False,
        "forward_ha_prompt": True,
        "max_turns": 12,
        "max_budget_usd": 0.5,
        "timeout": 90,
        "advanced_model": "claude-opus-5-5",
        "advanced_effort": "medium",
        "advanced_timeout": 180,
        "advanced_max_turns": 30,
        "advanced_max_budget_usd": 2,
        "gateway_api_key": "",
        "tool_search": True,
        "ha_tool_modules": "all",
        "notes_file": "",
        "logbook": True,
        "memory": True,
        "config_file_access": False,
        "spontaneous_speech": False,
        "spontaneous_quiet_hours": "22:00-07:00",
        "spontaneous_max_per_hour": 1,
        "speaker_position": False,
        "history_days": 90,
        "log_level": "info",
    }
    try:
        defaults.update(json.loads(OPTIONS_FILE.read_text()))
    except FileNotFoundError:
        pass
    return defaults


OPTIONS = load_options()
LANG = OPTIONS["language"] if OPTIONS["language"] in prompts.TEXT else "en"
T = prompts.TEXT[LANG]


# --------------------------------------------------------------------------
# ha-mcp (Home Assistant MCP server), started once and kept warm
# --------------------------------------------------------------------------

def start_ha_mcp() -> str | None:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        log.warning("No SUPERVISOR_TOKEN: Home Assistant tools disabled")
        return None
    secret_path = "/mcp-" + secrets.token_urlsafe(16)
    env = dict(os.environ)
    env.update({
        "HOMEASSISTANT_URL": "http://supervisor/core",
        "HOMEASSISTANT_TOKEN": token,
        "MCP_HOST": "127.0.0.1",
        "MCP_PORT": str(MCP_PORT),
        "MCP_SECRET_PATH": secret_path,
        "READ_ONLY_MODE": "true" if OPTIONS["read_only"] else "false",
        "ENABLED_TOOL_MODULES": OPTIONS.get("ha_tool_modules") or "all",
        "LOG_LEVEL": "WARNING",
    })
    proc = subprocess.Popen(["ha-mcp-web"], env=env)

    def watch():
        code = proc.wait()
        log.error("ha-mcp stopped (exit code %s), restarting the app", code)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()
    # Claude Code reaches ha-mcp through the local relay, which marks the common tools as
    # always loaded (no ToolSearch call before them); see mcp_proxy.py
    # The relay is also the gate of the explicit yes: without it, the agent only reads.
    mcp_proxy.entity_name = entity_name
    try:
        mcp_proxy.start(MCP_RELAY_PORT, f"http://127.0.0.1:{MCP_PORT}", secret_path)
    except OSError as exc:
        log.error("MCP relay not started (%s): Home Assistant tools in read-only mode", exc)
        NO_GATE[0] = True
        return f"http://127.0.0.1:{MCP_PORT}{secret_path}"
    return f"http://127.0.0.1:{MCP_RELAY_PORT}{secret_path}"


NO_GATE = [False]  # True when the relay (gate of the explicit yes) could not start
HA_MCP_URL: list = [None]
_NAMES: dict = {}  # entity_id -> (time, friendly name)


def entity_name(entity_id: str) -> str:
    """Friendly name of an entity (kept 5 minutes), or ""."""
    now = time.monotonic()
    hit = _NAMES.get(entity_id)
    if hit and now - hit[0] < 300:
        return hit[1]
    state = ha_get("states/" + urllib.parse.quote(entity_id), timeout=5)
    name = str(((state or {}).get("attributes") or {}).get("friendly_name") or "") \
        if isinstance(state, dict) else ""
    if len(_NAMES) > 2000:
        _NAMES.clear()
    _NAMES[entity_id] = (now, name)
    return name


# A clear yes: the whole message is an agreement, with no "no", "not", "wait", "but"...
_YES = re.compile(r"^(oui|ouais|yes|yeah|yep|ok|okay|d'accord|daccord|vas[- ]y|go|confirme|je confirme|"
                  r"i confirm|confirmed|affirmatif|ja|bien sur|absolument|sure|go ahead|do it|fais[- ]le|"
                  r"c'est bon|exactement|tout a fait)\b")
_NOT_YES = re.compile(r"\b(non|no|not|pas|jamais|never|attends?|wait|stop|annule\w*|cancel\w*|nee|nein|"
                      r"plutot|rather|mais|but|sauf|except|ou|or)\b|\?")


def clear_yes(text: str) -> bool:
    folded = memory.fold(text).replace("’", "'").strip(" .!,;\n\t")
    return len(folded) <= 80 and bool(_YES.match(folded)) and not _NOT_YES.search(folded)


def armed_by_yes(turns: list, resume: str | None) -> bool:
    """The request may unlock, open, disarm or administer: its message is a clear yes, and the
    turn before is a question of Domaestro. resume proves that turn is what Domaestro said (the
    history matched the one it kept), not a text sent by the client. A yes to the advanced mode
    never counts: it is the answer to another question."""
    return (bool(resume) and len(turns) >= 2 and turns[-2][0] == "assistant"
            and turns[-2][1].rstrip().endswith("?") and clear_yes(turns[-1][1])
            and not offers_advanced(turns[-2][1], SESSIONS.advanced(turns[:-1])))


# --------------------------------------------------------------------------
# Advanced mode: a stronger model, with its own limits, for the heavy requests
# --------------------------------------------------------------------------
#
# Domaestro offers it in one question (prompts: advanced_offer, err_unfinished_offer), or the user
# asks for it ("in advanced mode, ..."). It stays on for the rest of the conversation. The yes to
# that question lets the request change dashboards, automations and the like (mcp_proxy.CONFIG),
# never unlock, open, disarm, remove or restart anything.

_ADVANCED = r"(?:mode avance|advanced mode)"
_ASKS_ADVANCED = re.compile(r"^(?:(?:ok|oui|yes|domaestro|please|alors)[ ,]+)*"
                            r"(?:(?:passe|passer|vas-y|continue|switch|go|use|utilise)\s+)?"
                            r"(?:(?:en|in|to|le|the)\s+)*" + _ADVANCED + r"\b(?P<rest>.*)$", re.S)


def advanced_enabled() -> bool:
    return bool(str(OPTIONS.get("advanced_model") or "").strip())


def setting(name: str, advanced: bool = False):
    """The value of model, effort, timeout, max_turns or max_budget_usd for the mode in use."""
    return OPTIONS.get("advanced_" + name if advanced else name)


def offers_advanced(text: str, advanced: bool = False) -> bool:
    """The text is a question of Domaestro that offers the advanced mode. Outside that mode, one
    mention is enough (a doubt is never a yes to open); in it, only the question itself counts."""
    folded = memory.fold(text).strip()
    if not folded.endswith("?"):
        return False
    if advanced:
        folded = re.split(r"[.!?…]\s", folded)[-1]
    return bool(re.search(_ADVANCED, folded))


def asks_advanced(text: str) -> str | None:
    """"all" when the message is only "advanced mode", "request" when a request follows, else None."""
    m = _ASKS_ADVANCED.match(memory.fold(text).replace("’", "'").strip())
    if not m:
        return None
    return "request" if re.search(r"\w", m.group("rest")) else "all"


def choose_mode(turns: list) -> tuple[bool, object, str]:
    """(advanced, grant, request) for the last message. grant: mcp_proxy.CONFIG when the message
    asks for the advanced mode, else False. request: the earlier request to carry out, or ""."""
    history, text = turns[:-1], turns[-1][1]
    current = advanced_enabled() and SESSIONS.advanced(history)
    if not advanced_enabled():
        return False, False, ""
    earlier = next((t for role, t in reversed(history) if role == "user"), "")
    if (history and SESSIONS.known(history) and offers_advanced(history[-1][1], current)
            and clear_yes(text)):
        return True, mcp_proxy.CONFIG, earlier
    asked = asks_advanced(text)
    if asked:
        return True, mcp_proxy.CONFIG, earlier if asked == "all" else ""
    return current, False, ""


def memory_enabled() -> bool:
    return bool(OPTIONS.get("memory", True))


READ_MCP_CONFIG = "mcp-read.json"


def with_token(url: str, token: str | None) -> str:
    """The address of one request: /g/<token> before the path (see mcp_proxy.Grants)."""
    if not token:
        return url
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(parts._replace(path="/g/" + token + parts.path))


def mcp_servers(url: str | None, token: str | None = None) -> dict:
    servers = {}
    if url:
        servers["homeassistant"] = {"type": "http", "url": with_token(url, token)}
    if memory_enabled():
        # Served by this gateway, on a secret path that only answers the local Claude Code
        servers["memory"] = {"type": "http", "url": f"http://127.0.0.1:{HTTP_PORT}{MEMORY_PATH}"}
    if config_access_enabled():
        # Same: served by this gateway, reads a closed list of configuration files, never writes
        servers["config"] = {"type": "http", "url": f"http://127.0.0.1:{HTTP_PORT}{CONFIG_PATH}"}
    if schedule_enabled():
        # Same: served by this gateway, plans actions for later (run through outward()); the
        # token tells it whether the request gave the explicit yes
        servers["scheduler"] = {"type": "http", "url": with_token(
            f"http://127.0.0.1:{HTTP_PORT}{SCHEDULE_PATH}", token)}
    return servers


def request_mcp_config(token: str) -> Path:
    """The MCP configuration of one request, with its own token (removed after the request)."""
    path = DATA_DIR / f"mcp-request-{secrets.token_hex(6)}.json"
    path.write_text(json.dumps({"mcpServers": mcp_servers(HA_MCP_URL[0], token)}))
    return path


def write_mcp_config(url: str | None) -> Path:
    HA_MCP_URL[0] = url
    for old in DATA_DIR.glob("mcp-request-*.json"):  # left by a stop in the middle of a request
        old.unlink(missing_ok=True)
    servers = mcp_servers(url)
    path = DATA_DIR / "mcp.json"
    path.write_text(json.dumps({"mcpServers": servers}))
    # Speak first gets the same ha-mcp server through its /readonly address, where ha-mcp itself
    # refuses every write: a second lock, kept by ha-mcp, besides the closed list of tools.
    # It never gets the configuration files.
    read_servers = {name: server for name, server in servers.items() if name not in ("config", "scheduler")}
    if url:
        read_servers["homeassistant"] = {"type": "http", "url": url.rstrip("/") + "/readonly"}
    path.with_name(READ_MCP_CONFIG).write_text(json.dumps({"mcpServers": read_servers}))
    return path


def notes_path() -> Path:
    name = (OPTIONS.get("notes_file") or "").strip().lstrip("/")
    if name and ".." not in Path(name).parts:
        return HA_CONFIG_DIR / name
    return CONFIG_DIR / "CLAUDE.md"


def ensure_house_notes() -> Path:
    notes = notes_path()
    if notes.parent == HA_CONFIG_DIR or HA_CONFIG_DIR in notes.parents:
        if not notes.exists():
            log.warning("Notes file %s not found (create it with the File editor)", notes)
        return notes
    notes = CONFIG_DIR / "CLAUDE.md"
    if not notes.exists():
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        notes.write_text(T["notes_template"])
        log.info("Created %s: describe your home there", notes)
    return notes


# --------------------------------------------------------------------------
# Conversations: OpenAI clients resend the whole history at every turn.
# We map a hash of that history to the Claude session that produced it.
# --------------------------------------------------------------------------

class Sessions:
    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[str, tuple[str, float, str, bool]] = {}

    @staticmethod
    def key(turns: list[tuple[str, str]]) -> str:
        return hashlib.sha256(json.dumps(turns, ensure_ascii=False).encode()).hexdigest()

    def get(self, turns, prompt_id: str):
        """Session to resume, or None. A session started with another system prompt
        (house notes or options changed since) is not resumed: Claude Code keeps the
        system prompt of the first request when resuming."""
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._items.items() if now - v[1] > SESSION_TTL]:
                del self._items[k]
            item = self._items.get(self.key(turns))
        if not item:
            return None
        if item[2] != prompt_id:
            log.info("House notes or settings changed: new Claude session")
            return None
        return item[0]

    def put(self, turns, session_id, prompt_id: str, advanced: bool = False):
        with self._lock:
            self._items[self.key(turns)] = (session_id, time.time(), prompt_id, advanced)

    def _live(self, turns):
        with self._lock:
            item = self._items.get(self.key(turns))
        return item if item and time.time() - item[1] <= SESSION_TTL else None

    def known(self, turns) -> bool:
        """This history is one Domaestro kept: its last turn is really what Domaestro said."""
        return self._live(turns) is not None

    def advanced(self, turns) -> bool:
        """The last answer of this conversation came from the advanced mode."""
        item = self._live(turns)
        return bool(item and item[3])

    def clear(self):
        """Forget every Claude session: the next request of every conversation starts anew."""
        with self._lock:
            self._items.clear()


SESSIONS = Sessions()


class History:
    """Conversation history shown in the sidebar panel (one line per exchange)."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.items: list[dict] = []
        self.next_id = 1
        self.cleared_at = 0.0  # time of the last "Clear" from the panel
        self._cleared_file = path.with_name("history_cleared")

    def load(self):
        try:
            mark = json.loads(self._cleared_file.read_text())
            self.cleared_at = float(mark.get("cleared_at") or 0)
            min_next_id = int(mark.get("next_id") or 1)
        except (OSError, ValueError, AttributeError):
            self.cleared_at, min_next_id = 0.0, 1
        keep_after = time.time() - int(OPTIONS.get("history_days") or 90) * 86400
        try:
            lines = self.path.read_text().splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if item.get("ts", 0) >= keep_after:
                self.items.append(item)
        self.items = self.items[-5000:]
        self.next_id = max(max((i.get("id", 0) for i in self.items), default=0) + 1, min_next_id)
        if len(self.items) != len(lines):
            self._rewrite()

    def _rewrite(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in self.items))
        tmp.replace(self.path)

    def add(self, conv: str, source: str, place: str, user: str, assistant: str,
            run: str | None = None, ts: float | None = None, advanced: bool = False) -> dict | None:
        with self._lock:
            if run and any(i.get("run") == run for i in self.items):
                return None
            if ts is not None and ts < self.cleared_at:
                return None  # an exchange from before "Clear" (local answers read from Assist)
            item = {"id": self.next_id, "ts": ts or time.time(), "conv": conv, "source": source,
                    "place": place, "user": user.strip(), "assistant": assistant.strip()}
            if run:
                item["run"] = run
            if advanced:
                item["advanced"] = True
            self.next_id += 1
            self.items.append(item)
            with self.path.open("a") as f:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
            if len(self.items) > 6000:
                self.items = self.items[-5000:]
                self._rewrite()
            return item

    def clear(self) -> float:
        """Delete every exchange (panel "Clear"). Ids keep growing so open panels stay in step."""
        with self._lock:
            self.items = []
            self.cleared_at = time.time()
            self._rewrite()
            try:
                self._cleared_file.write_text(json.dumps({"cleared_at": self.cleared_at,
                                                          "next_id": self.next_id}))
            except OSError as exc:
                log.warning("Could not record the time of the clear: %s", exc)
            return self.cleared_at

    def since(self, after: int, limit: int = 500) -> list[dict]:
        with self._lock:
            return [i for i in self.items if i["id"] > after][-limit:]


HISTORY = History(DATA_DIR / "history.jsonl")

# Long-term memory (facts the user asked to remember) and its MCP server for Claude
MEMORY = memory.Memory(DATA_DIR / "memory.jsonl")
MEMORY_PATH = "/memory-" + secrets.token_urlsafe(16)
MEMORY_SERVER = memory.MemoryServer(MEMORY, lambda: HISTORY.since(0, 100_000))
CONFIG_PATH = "/config-" + secrets.token_urlsafe(16)
CONFIG_SERVER = config_files.ConfigServer(config_files.ConfigFiles(HA_CONFIG_DIR))


def schedule_enabled() -> bool:
    """Actions for later (scheduler.py): not in read-only mode, where nothing may be changed."""
    return not OPTIONS["read_only"]


def run_planned(domain: str, service: str, body: dict):
    """A planned action that is due: the call to the Home Assistant service, through outward(), the
    one gate of every write (a check added there covers the planned actions too)."""
    if not schedule_enabled():
        return "read-only mode"
    hits = blocked.STORE.hits(body)
    if hits:  # blocked in the Security tab after it was planned
        return "blocked entity: " + ", ".join(hits)
    return outward("ha", f"services/{domain}/{service}", body)


def planned_logbook(message: str):
    if OPTIONS.get("logbook", True):
        outward("ha", "services/logbook/log", {"name": "Domaestro", "message": message,
                                               "domain": "conversation"})


SCHEDULE = scheduler.Schedule(DATA_DIR / "scheduled.json", run_planned, planned_logbook)
SCHEDULE_PATH = "/schedule-" + secrets.token_urlsafe(16)
SCHEDULE_SERVER = scheduler.ScheduleServer(SCHEDULE, schedule_enabled)


def config_access_enabled() -> bool:
    """Option config_file_access: Claude may read a closed list of configuration files (never in
    a read-only request, i.e. when Domaestro speaks first)."""
    return bool(OPTIONS.get("config_file_access", False))
LOCAL_IPS = {"127.0.0.1", "::1"}


def place_from_context(ha_context: str) -> str:
    """First line of the agent prompt, e.g. 'Satellite room: Office' -> 'Office'."""
    first = (ha_context or "").strip().splitlines()[0] if ha_context.strip() else ""
    if ":" not in first or len(first) > 120:
        return ""
    value = first.split(":", 1)[1].strip()
    return "" if value.lower() in ("", "none", "unknown", "inconnue", "inconnu") else value


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def split_messages(messages: list[dict]):
    """Return (ha_context, turns) where turns are (role, text) pairs."""
    ha_context = []
    turns = []
    for m in messages:
        role = m.get("role")
        text = text_of(m.get("content")).strip()
        if role in ("system", "developer"):
            if text:
                ha_context.append(text)
        elif role in ("user", "assistant") and text:
            turns.append((role, text))
    return "\n\n".join(ha_context), turns


# A satellite that listens again after a question can catch a noise ("À.", "Euh"): no call to
# Claude, no follow-up question, nothing in the history. Short answers that mean something stay.
NOISE_REPLY = "…"
_FILLERS = {"euh", "heu", "hum", "hm", "hmm", "mmm", "mm", "uh", "um", "umm", "ah", "oh", "eh", "bah", "ben", "pff"}
_SHORT_OK = {"ok", "no", "si", "ja", "go"}


def is_noise(text: str) -> bool:
    words = re.findall(r"[^\W_]+", memory.fold(text))
    joined = "".join(words)
    if not joined:
        return True
    if any(c.isdigit() for c in joined) or joined in _SHORT_OK:
        return False
    return len(joined) <= 2 or (len(words) == 1 and words[0] in _FILLERS)


def drop_noise(turns: list) -> list:
    """The turns without the noise exchanges (a noise, then the NOISE_REPLY), so that the Claude
    session is still found after one."""
    out, i = [], 0
    while i < len(turns):
        if (turns[i][0] == "user" and is_noise(turns[i][1]) and i + 1 < len(turns)
                and turns[i + 1] == ("assistant", NOISE_REPLY)):
            i += 2
            continue
        out.append(turns[i])
        i += 1
    return out


# --------------------------------------------------------------------------
# Claude
# --------------------------------------------------------------------------

def home_time_zone() -> str:
    """The home's time zone, e.g. Europe/Brussels (TZ of the container), else its abbreviation."""
    return os.environ.get("TZ") or datetime.now().astimezone().tzname() or "local time"


def local_now_header(now: datetime | None = None) -> str:
    """The first line of every request: local date and time, with the UTC offset written out, so
    that times read in UTC from the tools can be converted (issue: 15:42 UTC said as 15:42)."""
    now = now or datetime.now()
    if now.tzinfo is None:
        now = now.astimezone()  # the container's local time
    offset = now.strftime("%z") or "+0000"
    name = f"{now.tzname()}, " if now.tzname() else ""
    return f"[{now:%Y-%m-%d %H:%M} {name}UTC{offset[:3]}:{offset[3:]}]"


BLOCKED_IN_PROMPT = 100   # blocked entities named in the system prompt; the relay refuses the others as well


def identity_rule(advanced: bool = False) -> str:
    """Who Domaestro is, with the model and effort really configured (no effort set: none said)."""
    effort = str(setting("effort", advanced) or "").strip()
    return T["identity"].format(model=str(setting("model", advanced) or "").strip() or "claude",
                                effort=T["identity_effort"].format(effort=effort) if effort else "")


def system_prompt(with_memories: bool = True, advanced: bool = False, offer: bool = True) -> str:
    """The system prompt (offer False: the advanced mode is not offered). Without the saved facts, it identifies the Claude session to resume:
    a fact saved during a conversation must not start a new session (Claude already knows it)."""
    notes = ""
    try:
        notes = notes_path().read_text().strip()
    except OSError:
        pass
    parts = [T["system"], T["time_rule"].format(tz=home_time_zone()), identity_rule(advanced)]
    if OPTIONS["read_only"]:
        parts.append(T["read_only"])
    if advanced:
        parts.append(T["advanced_rules"])
    elif offer and advanced_enabled():
        parts.append(T["advanced_offer"])
    locked = blocked.STORE.all()
    if locked:
        # Claude knows what is blocked: it says so at once instead of asking for a yes the relay then refuses
        more = T["blocked_more"].format(n=len(locked) - BLOCKED_IN_PROMPT) if len(locked) > BLOCKED_IN_PROMPT else ""
        parts.append(T["blocked_rule"].format(ids=", ".join(locked[:BLOCKED_IN_PROMPT]), more=more))
    if schedule_enabled():
        parts.append(T["schedule_rules"])
    if memory_enabled():
        parts.append(T["memory_rules"])
    if config_access_enabled():
        parts.append(T["config_rules"])
    if position_enabled():
        parts.append(T["position_rules"])
    if notes:
        parts.append(T["notes_header"] + "\n\n" + notes)
    if with_memories and memory_enabled():
        # Preferences after the owner's notes (the notes win), then the fixed safety sentence,
        # then the facts. Like the facts, they stay out of the session identity: a preference
        # saved by voice is already known to the Claude session that saved it.
        for saved in (MEMORY.preferences_text(T["prefs_header"], T["prefs_guard"]),
                      MEMORY.prompt_text(T["memory_header"])):
            if saved:
                parts.append(saved)
    return "\n\n".join(parts)


PANEL_REVISION = [0]  # bumped when the panel changes a preference: the next request starts a new session


def session_prompt_id(advanced: bool = False) -> str:
    """Identity of the system prompt for resuming a Claude session."""
    return hashlib.sha256((system_prompt(with_memories=False, advanced=advanced)
                           + f"\n{PANEL_REVISION[0]}").encode()).hexdigest()


def _clip(text: str, size: int = 200) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= size else text[:size - 1] + "…"


def recent_exchanges() -> str:
    """Last exchanges of every channel (panel, satellites, Assist, local HA answers)."""
    count = int(OPTIONS.get("recent_context", 20) or 0)
    if count <= 0:
        return ""
    after = time.time() - int(OPTIONS.get("recent_context_hours", 24) or 24) * 3600
    with HISTORY._lock:
        items = [i for i in HISTORY.items if i.get("ts", 0) >= after][-count:]
    lines = []
    for i in items:
        when = datetime.fromtimestamp(i["ts"]).astimezone().strftime("%d/%m %H:%M")
        who = T["recent_local"] if i.get("source") == "local" else "Claude"
        where = f" · {i['place']}" if i.get("place") else ""
        if i.get("source") == "hal":  # Claude spoke first, after an event
            lines.append(f"{when} · {T['recent_event']}: {_clip(i.get('user'))} → Claude: {_clip(i.get('assistant'))}")
            continue
        lines.append(f"{when}{where} · {T['recent_user']}: {_clip(i.get('user'))} → {who}: {_clip(i.get('assistant'))}")
    return (T["recent_header"] + "\n" + "\n".join(lines)) if lines else ""


def position_enabled() -> bool:
    """Option speaker_position: the room of the person speaking is given to Claude."""
    return bool(OPTIONS.get("speaker_position", False))


def speaker_position(device_id: str | None) -> tuple[str, str]:
    """(lines for Claude, room of the satellite) for the device of the request. Nothing when the
    option is off or the agent prompt has no 'Domaestro device:' line. Only the kind of source and
    the level are written in the app log, never the room."""
    if not position_enabled() or not device_id:
        return "", ""
    kind, room, level = position.resolve(device_id, position.render(device_id))
    log.info("Position: %s", position.log_text(kind, level))
    return position.lines(kind, room, level, T), room if kind == "satellite" else ""


def build_prompt(text: str, ha_context: str, history: list[tuple[str, str]], where: str = "") -> str:
    lines = [local_now_header()]
    if where:
        lines.append(where)
    if ha_context and OPTIONS["forward_ha_prompt"]:
        lines.append(T["ha_context"] + "\n" + ha_context)
    recent = recent_exchanges()
    if recent:
        lines.append(recent)
    if history:
        lines.append(T["history"])
        lines += [f"{'User' if r == 'user' else 'Assistant'}: {t}" for r, t in history]
    lines.append(text)
    return "\n\n".join(lines)


def claude_command(prompt: str, resume: str | None, mcp_config: Path,
                   read_only: bool = False, advanced: bool = False) -> list[str]:
    offer = not read_only  # Speak first never offers the advanced mode
    if NO_GATE[0]:
        read_only = True  # no gate of the explicit yes: nothing may be changed
    builtin =["WebSearch", "WebFetch"] if OPTIONS["web_search"] else []
    if OPTIONS.get("tool_search", True):
        # --tools lists the built-in tools Claude Code keeps: without ToolSearch in it,
        # Claude Code turns tool search off and sends every Home Assistant tool in full.
        builtin.append("ToolSearch")
    # --allowedTools decides what the agent can reach; any other tool call is refused
    # (--permission-mode dontAsk). The Home Assistant tools come from outward(), the one gate of
    # every write to the outside. read_only: only tools that read (Speak first).
    memory_tools = []
    if memory_enabled():
        memory_tools = (["mcp__memory__list_memories", "mcp__memory__search_history"] if read_only
                        else ["mcp__memory"])
    config_tools = ["mcp__config"] if config_access_enabled() and not read_only else []
    schedule_tools = ["mcp__scheduler"] if schedule_enabled() and not read_only else []
    allowed = (outward("agent", "read" if read_only else "write") + memory_tools + config_tools
               + schedule_tools + builtin)
    if read_only:
        mcp_config = mcp_config.with_name(READ_MCP_CONFIG)  # ha-mcp's /readonly address
    cmd = [
        CLAUDE_BIN, "-p", prompt,
        "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        "--model", setting("model", advanced),
        "--system-prompt", system_prompt(advanced=advanced, offer=offer),
        "--tools", ",".join(builtin),
        "--mcp-config", str(mcp_config), "--strict-mcp-config",
        "--allowedTools", *allowed,
        "--permission-mode", "dontAsk",
        "--max-turns", str(setting("max_turns", advanced)),
    ]
    if setting("effort", advanced):
        cmd += ["--effort", setting("effort", advanced)]
    if setting("max_budget_usd", advanced):
        cmd += ["--max-budget-usd", str(setting("max_budget_usd", advanced))]
    if resume:
        cmd += ["--resume", resume]
    return cmd


def friendly_error(raw: str) -> str:
    low = (raw or "").lower()
    if any(w in low for w in ("auth", "login", "token", "401", "403", "credential")):
        return T["err_auth"]
    if any(w in low for w in ("limit", "quota", "credit", "429", "usage", "budget")):
        return T["err_limit"]
    if "timeout" in low or "timed out" in low:
        return T["err_timeout"]
    return T["err_generic"]


# Tools that only read: a request that called nothing else changed nothing in the home
# and can be tried again safely.
READ_ONLY_TOOLS = ("ha_search", "ha_get_", "ha_list_", "ha_config_get_", "ha_config_list_",
                   "ha_eval_template", "ToolSearch", "WebSearch", "WebFetch",
                   "mcp__memory__list_memories", "mcp__memory__search_history",
                   "mcp__config__list_config_files", "mcp__config__read_config_file")
UNFINISHED_SUBTYPES = ("error_max_turns", "error_max_budget_usd")

# The ha-mcp tools that only read, by exact name (Speak first runs with these only). A tool
# missing here is refused, never allowed: a new ha-mcp version can only make the list shorter.
# Checked against ha-mcp 9.2.0 (readOnlyHint true). Left out although they only read: images
# (camera, dashboard screenshot, dashboard with screenshot), files and YAML of the
# configuration folder, and the ha-mcp bug report.
HA_TOOL_PREFIX = "mcp__homeassistant__"
READ_ONLY_HA_TOOLS = (
    "ha_search", "ha_get_state", "ha_get_entity", "ha_get_device", "ha_get_history", "ha_get_logs",
    "ha_get_overview", "ha_get_zone", "ha_get_todo", "ha_get_integration", "ha_get_system_health",
    "ha_get_automation_traces", "ha_get_operation_status", "ha_get_entity_exposure",
    "ha_get_app", "ha_get_hacs_info", "ha_list_services", "ha_list_floors_areas",
    "ha_config_get_automation", "ha_config_get_script", "ha_config_get_scene",
    "ha_config_get_calendar_events", "ha_config_get_category", "ha_config_get_label",
    "ha_config_list_helpers", "ha_config_list_groups", "ha_config_list_dashboard_resources",
    "ha_eval_template",
)


def short_tool_name(name: str) -> str:
    return name.removeprefix("mcp__homeassistant__")


def is_read_only_tool(name: str) -> bool:
    name = short_tool_name(name)
    return any(name == p or (p.endswith("_") and name.startswith(p)) for p in READ_ONLY_TOOLS)


def redact(text: str) -> str:
    """Remove secrets (configured token or key, MCP secret path) from text sent to the log."""
    text = text or ""
    for key in ("claude_token", "anthropic_api_key", "gateway_api_key"):
        value = (OPTIONS.get(key) or "").strip()
        if len(value) >= 8:
            text = text.replace(value, "***")
    text = re.sub(r"/mcp-[A-Za-z0-9_-]+", "/mcp-***", text)
    text = re.sub(r"/memory-[A-Za-z0-9_-]+", "/memory-***", text)
    text = re.sub(r"/config-[A-Za-z0-9_-]+", "/config-***", text)
    text = re.sub(r"/schedule-[A-Za-z0-9_-]+", "/schedule-***", text)
    return re.sub(r"sk-ant-[A-Za-z0-9_-]+", "sk-ant-***", text)


def one_line(text: str, limit: int) -> str:
    text = " ".join(redact(str(text)).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def tool_result_text(content) -> str:
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict))
    return str(content or "")


class Run:
    """What one `claude -p` run produced."""

    def __init__(self):
        self.streamed: list[str] = []  # what was said (sent to the speaker)
        # Text of the call to the model in progress, held until it is known whether a tool call
        # follows: words written just before a tool call ("I'll read the sensor") are not an
        # answer and are never said (see settle)
        self.held: list[str] = []
        self.message_tool = False  # the call to the model in progress uses a tool
        self.session_id = None
        self.result = None
        self.returncode = None
        self.stderr = ""
        self.tools: list[str] = []
        self.tool_names: dict[str, str] = {}
        self.pending: dict[str, str] = {}  # tool calls still waiting for their result
        self.previous_cost = 0.0  # conversation total before this run (resumed session)
        # Timings for the log, in seconds from the start of the process (see timing_text)
        self.clock = time.monotonic
        self.started = self.clock()
        self.ready_at = None  # first event of the CLI (tools connected)
        self.first_text_at = None
        self.asked_at = None  # when the current call to the model was asked (start, or tool result)
        self.pass_started = None
        self.pass_wait = 0.0
        # each call to the model: (wait before its first token, writing time)
        self.passes: list[tuple[float, float]] = []
        self.tool_started: dict[str, float] = {}
        self.tool_args: dict[str, str] = {}
        self.tool_times: list[tuple[str, str, float]] = []  # (name, short arguments, duration)
        self.ended_at = None

    def _now(self) -> float:
        return self.clock() - self.started

    def settle(self, on_text, state: dict):
        """End of a call to the model: say its text, unless it only came before a tool call."""
        held, self.held = self.held, []
        if held and self.message_tool:
            log.debug("Words before a tool call, not said: %s", one_line("".join(held), 120))
            state["gap"] = False
            return
        for piece in held:
            self.streamed.append(piece)
            if self.first_text_at is None:
                self.first_text_at = self._now()
            on_text(piece)

    def feed(self, ev: dict, on_text, state: dict):
        now = self._now()
        if self.ready_at is None:
            self.ready_at = self.asked_at = now
        self.session_id = ev.get("session_id") or self.session_id
        etype = ev.get("type")
        if etype == "stream_event":
            inner = ev.get("event", {})
            if inner.get("type") == "message_start":
                # The API sends message_start when the model starts writing: the time before it
                # is the wait (network, reading the prompt and the cache)
                self.pass_started = now
                self.pass_wait = now - self.asked_at if self.asked_at is not None else 0.0
                self.held, self.message_tool = [], False
                state["gap"] = False
            elif inner.get("type") == "message_stop":
                if self.pass_started is not None:
                    self.passes.append((self.pass_wait, now - self.pass_started))
                    self.pass_started = None
                self.settle(on_text, state)
            elif inner.get("type") == "message_delta":
                if (inner.get("delta") or {}).get("stop_reason") == "tool_use":
                    self.message_tool = True
            elif inner.get("type") == "content_block_start":
                kind = (inner.get("content_block") or {}).get("type") or ""
                if "tool_use" in kind:
                    self.message_tool = True
                elif kind == "text" and (self.streamed or self.held):
                    state["gap"] = True
            elif inner.get("type") == "content_block_delta":
                delta = inner.get("delta", {})
                if delta.get("type") == "text_delta" and delta.get("text"):
                    piece = delta["text"]
                    if state.get("gap"):
                        piece = " " + piece.lstrip()
                        state["gap"] = False
                    self.held.append(piece)  # said at the end of this call to the model (settle)
        elif etype == "assistant":
            for block in (ev.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    self.message_tool = True
                    name = block.get("name") or "?"
                    self.tools.append(name)
                    self.tool_names[block.get("id") or ""] = name
                    self.pending[block.get("id") or ""] = name
                    self.tool_started[block.get("id") or ""] = now
                    args = block.get("input")
                    self.tool_args[block.get("id") or ""] = one_line(
                        json.dumps(args, ensure_ascii=False) if args else "", 100)
        elif etype == "user":
            for block in (ev.get("message") or {}).get("content") or []:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                self.pending.pop(block.get("tool_use_id") or "", None)
                start = self.tool_started.pop(block.get("tool_use_id") or "", None)
                if start is not None:
                    name = self.tool_names.get(block.get("tool_use_id") or "", "?")
                    args = self.tool_args.pop(block.get("tool_use_id") or "", "")
                    self.tool_times.append((short_tool_name(name), args, now - start))
                self.asked_at = now  # the model is asked again with this result
                if block.get("is_error"):
                    name = self.tool_names.get(block.get("tool_use_id") or "", "?")
                    log.warning("Tool refused or failed: %s: %s", short_tool_name(name),
                                one_line(tool_result_text(block.get("content")), 300))
        elif etype == "result":
            self.settle(on_text, state)  # a stream that ended without message_stop
            self.result = ev

    def timing_text(self) -> str:
        """'total 3.7 s; start 0.6 s; passes (wait+writing) 0.7+0.7 s, 0.6+0.1 s;
        tools ha_call_service {"domain": "light"} 0.7 s; first words 3.3 s'."""
        def sec(value: float) -> str:
            return f"{value:.1f} s"
        end = self.ended_at if self.ended_at is not None else self._now()
        bits = [f"total {sec(end)}"]
        if self.ready_at is not None:
            bits.append(f"start {sec(self.ready_at)}")
        if self.passes:
            bits.append("passes (wait+writing) " + ", ".join(f"{w:.1f}+{sec(d)}" for w, d in self.passes))
        if self.tool_times:
            bits.append("tools " + ", ".join(f"{n} {a} {sec(d)}" if a else f"{n} {sec(d)}"
                                             for n, a, d in self.tool_times))
        if self.first_text_at is not None:
            bits.append(f"first words {sec(self.first_text_at)}")
        return "; ".join(bits)

    @property
    def failed(self) -> bool:
        return self.result is None or bool(self.result.get("is_error"))

    @property
    def killed(self) -> bool:
        return self.result is None and self.returncode in (-9, 137)

    @property
    def subtype(self) -> str:
        return (self.result or {}).get("subtype") or ""

    @property
    def total_cost(self) -> float | None:
        """Cost Claude Code reports: the total of the conversation when it was resumed."""
        cost = (self.result or {}).get("total_cost_usd")
        return float(cost) if isinstance(cost, (int, float)) else None

    @property
    def cost(self) -> float | None:
        """Cost of this run only."""
        total = self.total_cost
        if total is None:
            return None
        return total - self.previous_cost if total >= self.previous_cost else total

    def cost_text(self) -> str:
        """'$0.0012', or '$0.0012 (conversation $0.1150)' for a resumed conversation."""
        cost = self.cost
        if cost is None:
            return ""
        text = f"${cost:.4f}"
        if self.total_cost - cost > 0.00005:
            text += f" (conversation ${self.total_cost:.4f})"
        return text

    def raw_error(self) -> str:
        """Every clue the CLI gave about the failure, for the log and friendly_error()."""
        if self.killed:
            return "timeout"
        result = self.result or {}
        parts = []
        if result.get("result"):
            parts.append(str(result["result"]))
        errors = result.get("errors")
        if errors:
            parts.append("; ".join(e if isinstance(e, str) else json.dumps(e, ensure_ascii=False)
                                   for e in errors))
        if self.stderr.strip():
            parts.append(self.stderr.strip()[-500:])
        return " | ".join(parts) or f"exit code {self.returncode}"

    def describe(self) -> str:
        result = self.result or {}
        bits = [f"exit code {self.returncode}"]
        if self.subtype:
            bits.insert(0, self.subtype)
        if result.get("num_turns") is not None:
            bits.append(f"{result['num_turns']} turn(s)")
        if result.get("duration_ms") is not None:
            bits.append(f"{result['duration_ms'] / 1000:.1f} s")
        if self.cost_text():
            bits.append(self.cost_text())
        tools = ", ".join(short_tool_name(t) for t in self.tools) or "none"
        text = f"{', '.join(bits)}; tools called: {tools}"
        if self.pending:
            # Stopped (budget, turns, timeout…) before the tool result came back.
            text += "; no result for: " + ", ".join(short_tool_name(t) for t in self.pending.values())
        return f"{text}; cause: {one_line(self.raw_error(), 500)}"

    def can_retry(self) -> bool:
        """True when trying again cannot act twice on the home and may succeed."""
        if not self.failed or self.killed or self.streamed or self.subtype in UNFINISHED_SUBTYPES:
            return False
        if friendly_error(self.raw_error()) in (T["err_auth"], T["err_limit"]):
            return False
        return all(is_read_only_tool(t) for t in self.tools)


def failure_message(run: Run, advanced: bool = False, offer: bool = False) -> str:
    """What is said after a failed run. offer: a request stopped by a limit (steps, budget, time)
    ends with the question that offers the advanced mode."""
    unfinished = run.subtype in UNFINISHED_SUBTYPES
    if offer and (unfinished or run.killed):
        return T["err_unfinished_offer"]
    if unfinished:
        return T["err_unfinished_advanced" if advanced else "err_unfinished"]
    return friendly_error(run.raw_error())


class Finishing:
    """Claude Code processes that already gave their answer and are still ending, by session.

    The answer is sent as soon as Claude Code reports its result; the process ends in the
    background. A request that resumes the same conversation waits for that end first, so the
    conversation it resumes is complete."""

    WAIT = 10.0

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[str, threading.Event] = {}

    def start(self, session_id: str | None) -> threading.Event:
        done = threading.Event()
        if session_id:
            with self._lock:
                self._items[session_id] = done
        return done

    def wait(self, session_id: str | None):
        with self._lock:
            done = self._items.get(session_id or "")
        if done is not None and not done.wait(self.WAIT):
            log.warning("The previous Claude Code process of this conversation is still running")


FINISHING = Finishing()


def run_once(prompt: str, resume: str | None, mcp_config: Path, on_text, read_only: bool = False,
             advanced: bool = False) -> Run:
    cmd = claude_command(prompt, resume, mcp_config, read_only=read_only, advanced=advanced)
    log.debug("Running: %s", " ".join(cmd[:3]) + " ...")
    if resume:
        FINISHING.wait(resume)
    workdir = DATA_DIR / "workspace"
    workdir.mkdir(exist_ok=True)
    run = Run()  # its clock starts here, before the process
    proc = subprocess.Popen(
        cmd, cwd=workdir, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1, env=claude_env(),
    )
    timer = threading.Timer(setting("timeout", advanced), proc.kill)
    timer.start()
    state: dict = {}
    answered = False  # a successful result came: answer now, let the process end by itself
    try:
        for line in proc.stdout:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                run.feed(ev, on_text, state)
                if run.result is not None and not run.failed:
                    answered = True
                    break
        if not answered:
            proc.wait()
    finally:
        if not answered:
            timer.cancel()
    run.ended_at = run._now()
    if answered:
        done = FINISHING.start(run.session_id)

        def finish():
            try:
                proc.communicate()  # reads what is left, so the process never blocks on a pipe
            except (OSError, ValueError):
                pass
            finally:
                timer.cancel()
                done.set()
        threading.Thread(target=finish, daemon=True).start()
        return run
    run.returncode = proc.returncode
    run.stderr = proc.stderr.read() if proc.stderr else ""
    return run


class Costs:
    """Last total cost Claude Code reported for each session. Claude Code reports the total
    of the whole conversation when it resumes one: the difference is the cost of the request."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[str, float] = {}

    def get(self, session_id: str | None) -> float:
        with self._lock:
            return self._items.get(session_id or "", 0.0)

    def put(self, session_id: str | None, total: float | None):
        if not session_id or total is None:
            return
        with self._lock:
            self._items[session_id] = total
            while len(self._items) > 500:
                del self._items[next(iter(self._items))]


COSTS = Costs()


def run_claude(prompt: str, resume: str | None, mcp_config: Path, on_text, runner=None,
               status: dict | None = None, read_only: bool = False, advanced: bool = False):
    """Run Claude, call on_text(delta) for streamed text. Return (text, session_id).

    A failed run is tried once more only when it streamed nothing and called no tool that
    can change the home (see Run.can_retry), so a device is never commanded twice.
    With status, status["failed"] tells whether the text is an error message.
    read_only gives Claude only the tools that read (no change possible in the home).
    advanced uses the model and the limits of the advanced mode.
    """
    runner = runner or run_once
    if read_only:
        runner = functools.partial(runner, read_only=True)
    if advanced:
        runner = functools.partial(runner, advanced=True)

    def attempt() -> Run:
        one = runner(prompt, resume, mcp_config, on_text)
        one.previous_cost = COSTS.get(resume) if resume else 0.0
        COSTS.put(one.session_id, one.total_cost)
        return one

    started = time.monotonic()
    run = attempt()
    if run.failed:
        log.error("Claude error: %s", run.describe())
        if run.can_retry() and time.monotonic() - started < setting("timeout", advanced) / 2:
            log.warning("Trying the request once more (nothing was changed in the home)")
            run = attempt()
            if run.failed:
                log.error("Claude error again: %s", run.describe())
    streamed, session_id, result = run.streamed, run.session_id, run.result
    if status is not None:
        status["failed"] = run.failed

    if run.failed:
        log.info("Timing: %s", run.timing_text())
        message = failure_message(run, advanced, offer=advanced_enabled() and not (advanced or read_only))
        if streamed:
            message = " " + message
        on_text(message)
        return "".join(streamed) + message, session_id

    if not streamed and result.get("result"):
        streamed.append(result["result"])
        on_text(result["result"])
    cost = run.cost_text()
    usage = result.get("usage") or {}
    log.info("Answered in %.1f s, %s turn(s)%s; tokens in %s, cache write %s, cache read %s, out %s",
             (result.get("duration_ms") or 0) / 1000, result.get("num_turns"),
             f", {cost}" if cost else "", usage.get("input_tokens", "?"),
             usage.get("cache_creation_input_tokens", "?"), usage.get("cache_read_input_tokens", "?"),
             usage.get("output_tokens", "?"))
    log.info("Timing: %s", run.timing_text())
    return "".join(streamed), session_id


def claude_env() -> dict:
    env = dict(os.environ)
    env.pop("SUPERVISOR_TOKEN", None)  # Claude reaches HA only through ha-mcp
    token = OPTIONS.get("claude_token", "").strip()
    key = OPTIONS.get("anthropic_api_key", "").strip()
    # The API key comes first: it is the authentication Anthropic documents for apps.
    if key:
        env["ANTHROPIC_API_KEY"] = key
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    elif token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
        env.pop("ANTHROPIC_API_KEY", None)
    env.setdefault("CLAUDE_CONFIG_DIR", str(DATA_DIR / "claude"))
    env["DISABLE_AUTOUPDATER"] = "1"
    env["ENABLE_TOOL_SEARCH"] = "true" if OPTIONS.get("tool_search", True) else "false"
    return env


def outward(kind: str, target: str, body: dict | None = None, timeout: float = 10):
    """The one place every write to the outside goes through. A future check (license) goes
    here and nowhere else.

    - kind "agent": the Home Assistant tools Claude gets for one request, read by
      claude_command(). Claude's actions reach Home Assistant only through these ha-mcp tools.
      target "write": every tool; target "read": only the tools that read, and claude_command()
      then reaches ha-mcp through its /readonly address, where ha-mcp refuses writes too.
    - kind "ha": a write of the app itself to the Home Assistant API (logbook, satellites, the
      Speak first sensor). target is the API path, body the JSON. Returns None when it
      worked, else the error.
    """
    if kind == "agent":
        if target == "read":
            return [HA_TOOL_PREFIX + name for name in READ_ONLY_HA_TOOLS]
        return ["mcp__homeassistant"]
    if kind != "ha":
        raise ValueError(f"unknown kind of write: {kind}")
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return "no Home Assistant access"
    req = urllib.request.Request(
        "http://supervisor/core/api/" + target, data=json.dumps(body or {}).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=timeout).close()
        return None
    except OSError as exc:
        return str(exc) or exc.__class__.__name__


_VERSION = re.compile(r"^\d+(\.\d+){1,3}([-+.][0-9A-Za-z.]+)?$")
APP_VERSION: list = [None]  # read once: the build argument, else the Supervisor; "" when unknown


def supervisor_version() -> str:
    info = ha_get("addons/self/info", timeout=5, base="http://supervisor/")
    data = info.get("data") if isinstance(info, dict) else None
    return str(data.get("version") or "") if isinstance(data, dict) else ""


def app_version() -> str:
    """The version of the app really running, or "" (the panel then shows none)."""
    if APP_VERSION[0] is None:
        found = os.environ.get("APP_VERSION", "").strip()
        if not _VERSION.match(found):
            found = supervisor_version().strip()
        APP_VERSION[0] = found if _VERSION.match(found) else ""
    return APP_VERSION[0]


def ha_get(path: str, timeout: float = 10, base: str = "http://supervisor/core/api/"):
    """GET from the Home Assistant API (JSON), or from the Supervisor with its base, or None."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    req = urllib.request.Request(base + path,
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except (OSError, ValueError) as exc:
        log.debug("Home Assistant API %s failed: %s", path, exc)
        return None


def write_logbook(question: str, answer: str):
    """Record the exchange in the Home Assistant logbook (best effort)."""
    if not OPTIONS.get("logbook", True):
        return
    error = outward("ha", "services/logbook/log", {
        "name": "Claude",
        "message": f"« {question.strip()} » → « {answer.strip()} »",
        "domain": "conversation",
    })
    if error:
        log.debug("Logbook entry failed: %s", error)


# --------------------------------------------------------------------------
# Speak first: an automation asks Claude to speak through a satellite
# --------------------------------------------------------------------------
#
# The automation calls conversation.process on this app's agent with a text that starts with
# the marker, e.g. "[Domaestro] The garage door has been open for 20 minutes" or
# "[Domaestro satellite=assist_satellite.kitchen] ...". The older marker [HAL] still works, so
# existing automations keep working. With the option off nothing happens: no call to Claude,
# nothing said.

HAL_MARKER = re.compile(r"^\s*\[(?:Domaestro|HAL)(?P<args>(?:\s[^\]]*)?)\]\s*(?P<event>.*)$",
                        re.S | re.I)
SATELLITE_ID = re.compile(r"^assist_satellite\.[a-z0-9_]+$")
HAL_SENSOR = "binary_sensor.voice_agent_bridge_hal"  # entity id kept: automations may use it
QUIET_HOURS = re.compile(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$")


def spontaneous_enabled() -> bool:
    return bool(OPTIONS.get("spontaneous_speech", False))


def parse_hal(text: str):
    """(event, satellites) when the text starts with the [Domaestro] (or [HAL]) marker, else None."""
    m = HAL_MARKER.match(text or "")
    if not m:
        return None
    satellites = []
    for part in m.group("args").split():
        key, _, value = part.partition("=")
        if key.lower() in ("satellite", "satellites"):
            for sat in value.split(","):
                sat = sat.strip().lower()
                if SATELLITE_ID.match(sat):
                    satellites.append(sat)
                elif sat:
                    log.warning("Speaks first: %r is not a satellite entity id: ignored", sat[:80])
    return m.group("event").strip(), satellites


def in_quiet_hours(now: datetime) -> bool:
    spec = str(OPTIONS.get("spontaneous_quiet_hours") or "").strip()
    if not spec:
        return False
    m = QUIET_HOURS.match(spec)
    if not m or int(m[1]) > 23 or int(m[3]) > 23 or int(m[2]) > 59 or int(m[4]) > 59:
        log.warning("Speaks first: quiet hours %r not understood (expected 22:00-07:00): ignored", spec)
        return False
    start, end = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    minute = now.hour * 60 + now.minute
    if start == end:
        return False
    return start <= minute < end if start < end else (minute >= start or minute < end)


class SpeakLimit:
    """At most N spontaneous speeches per hour (option, 0 = no limit). Kept in memory, and taken
    back from the saved history at start: a restart (changing an option restarts the app) must not
    reset the limit."""

    def __init__(self):
        self._lock = threading.Lock()
        self._times: list[float] = []

    def restore(self, items: list[dict], now: float):
        """Count again the speeches of the last hour found in the history."""
        with self._lock:
            self._times = sorted(float(i["ts"]) for i in items
                                 if i.get("source") == "hal" and 0 <= now - float(i.get("ts") or 0) < 3600)

    def take(self, now: float) -> bool:
        limit = int(OPTIONS.get("spontaneous_max_per_hour", 1) or 0)
        with self._lock:
            self._times = [t for t in self._times if now - t < 3600]
            if limit and len(self._times) >= limit:
                return False
            self._times.append(now)
            return True

    def give_back(self, when: float):
        with self._lock:
            if when in self._times:
                self._times.remove(when)

    def clear(self):
        """The panel's Clear deletes the history the count comes from: the count starts again too."""
        with self._lock:
            self._times = []


SPEAK_LIMIT = SpeakLimit()


def find_satellites() -> list[str]:
    states = ha_get("states") or []
    return sorted(s["entity_id"] for s in states
                  if isinstance(s, dict) and str(s.get("entity_id", "")).startswith("assist_satellite."))


def publish_hal_state():
    """Show the Speak first option in Home Assistant as a read-only binary sensor."""
    error = outward("ha", "states/" + HAL_SENSOR, {
        "state": "on" if spontaneous_enabled() else "off",
        "attributes": {"friendly_name": T["hal_sensor"], "icon": "mdi:account-voice"},
    })
    if error:
        log.debug("Could not publish %s: %s", HAL_SENSOR, error)


def keep_hal_state(interval: float = 600):
    # Home Assistant forgets a state written through the API when it restarts: write it again
    while True:
        publish_hal_state()
        time.sleep(interval)


def speak_on(satellite: str, text: str, event: str) -> str | None:
    """Say the text on a satellite: listen for an answer after a question, else just announce."""
    if text.rstrip().endswith("?"):
        return outward("ha", "services/assist_satellite/start_conversation", {
            "entity_id": satellite, "start_message": text,
            "extra_system_prompt": T["hal_context"].format(said=text, event=event),
        }, timeout=120)
    return outward("ha", "services/assist_satellite/announce",
                   {"entity_id": satellite, "message": text}, timeout=120)


def speak_everywhere(satellites: list[str], text: str, event: str, taken_at: float):
    spoken = 0
    for sat in satellites:
        error = speak_on(sat, text, event)
        if error:
            log.warning("Speaks first: could not speak on %s: %s", sat, error)
        else:
            spoken += 1
    if not spoken:
        SPEAK_LIMIT.give_back(taken_at)  # nothing was said: it does not count


def handle_hal(event: str, satellites: list[str], ha_context: str, mcp_config: Path,
               speak=None) -> str:
    """A [Domaestro] request from an automation. Return the text answered to the automation."""
    if not spontaneous_enabled():
        log.info("Speaks first is off: ignored (%s)", _clip(event, 80))
        return T["hal_off"]
    if not event:
        return T["hal_skipped"].format(reason=T["hal_reason_empty"])
    now = time.time()
    if in_quiet_hours(datetime.now()):
        log.info("Speaks first: quiet hours, nothing said (%s)", _clip(event, 80))
        return T["hal_skipped"].format(reason=T["hal_reason_quiet"])
    if not satellites:
        found = find_satellites()
        if len(found) != 1:
            log.warning("Speaks first: %d satellites found, name one with [Domaestro satellite=...]", len(found))
            return T["hal_skipped"].format(reason=T["hal_reason_satellite"])
        satellites = found
    if not SPEAK_LIMIT.take(now):
        log.info("Speaks first: limit per hour reached, nothing said (%s)", _clip(event, 80))
        return T["hal_skipped"].format(reason=T["hal_reason_limit"])
    log.info("Speaks first: %s", _clip(event, 120))
    status: dict = {}
    text, _session = run_claude(build_prompt(T["hal_request"].format(event=event), ha_context, []),
                                None, mcp_config, lambda piece: None, status=status, read_only=True)
    text = " ".join(text.split())[:600]
    if status.get("failed") or not text:
        SPEAK_LIMIT.give_back(now)
        log.warning("Speaks first: Claude gave no sentence, nothing said")
        return T["hal_skipped"].format(reason=T["hal_reason_failed"])
    log.info("Speaks first, said on %s: %s", ", ".join(satellites), text[:300])
    HISTORY.add("hal-" + secrets.token_hex(6), "hal", "", event, text)
    threading.Thread(target=write_logbook, args=("[Domaestro] " + event, text), daemon=True).start()
    # The satellite call can last until the end of the spoken exchange: do not keep the automation waiting
    threading.Thread(target=speak or speak_everywhere, args=(satellites, text, event, now),
                     daemon=True).start()
    return text


# --------------------------------------------------------------------------
# HTTP (OpenAI-compatible)
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "ClaudeAssistGateway/1"
    mcp_config: Path = DATA_DIR / "mcp.json"

    def log_message(self, fmt, *args):
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _authorized(self) -> bool:
        expected = OPTIONS.get("gateway_api_key", "").strip()
        if not expected or self.client_address[0] in INGRESS_IPS:
            return True
        got = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if secrets.compare_digest(got, expected):
            return True
        self._json(401, {"error": {"message": "Invalid API key", "type": "invalid_request_error"}})
        return False

    def _json(self, code: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _ingress_only(self) -> bool:
        if self.client_address[0] in INGRESS_IPS:
            return True
        self._json(403, {"error": "access restricted to the Home Assistant ingress"})
        return False

    def _file(self, name: str, ctype: str):
        try:
            data = (WEB_DIR / name).read_bytes()
        except OSError:
            self._json(404, {"error": {"message": "Not found"}})
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        path = path.rstrip("/")
        if path in ("", "/index.html"):
            if self._ingress_only():
                self._file("index.html", "text/html; charset=utf-8")
            return
        if path == "/icon.png":
            self._file("icon.png", "image/png")
            return
        if path == "/api/history":
            if self._ingress_only():
                params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                after = int(params.get("after", "0") or 0)
                self._json(200, {"items": HISTORY.since(after), "lang": LANG,
                                 "model": OPTIONS["model"], "cleared": HISTORY.cleared_at,
                                 "version": app_version()})
            return
        if path == "/api/notes":
            if self._ingress_only():
                notes = notes_path()
                try:
                    text = notes.read_text()
                except OSError:
                    text = ""
                shown = ("/config/" + str(notes.relative_to(HA_CONFIG_DIR))
                         if HA_CONFIG_DIR in notes.parents else
                         "/addon_configs/<app ID>/" + notes.name)
                self._json(200, {"path": shown, "text": text})
            return
        if path == "/api/memory":
            if self._ingress_only():
                self._json(200, {"enabled": memory_enabled(), "items": MEMORY.all(),
                                 "max_items": memory.MAX_ITEMS, "max_text": memory.MAX_TEXT,
                                 "max_prefs": memory.MAX_PREFS, "max_pref_text": memory.MAX_PREF_TEXT})
            return
        if path == "/api/blocked":
            if self._ingress_only():
                self._json(200, {"items": blocked.STORE.all()})
            return
        if path == "/api/entities":
            if self._ingress_only():
                self._json(200, {"items": blocked.ENTITIES.get()})
            return
        if path in (MEMORY_PATH, SCHEDULE_PATH) or path.startswith(SCHEDULE_PATH + "/g/"):
            # These MCP servers answer POST only (no server-sent event stream)
            self.send_response(405)
            self.send_header("Allow", "POST")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/health":
            self._json(200, {"status": "ok"})
        elif path in ("/v1/models", "/models"):
            if self._authorized():
                self._json(200, {"object": "list", "data": [
                    {"id": m, "object": "model", "created": 0, "owned_by": "anthropic"}
                    for m in ("claude", OPTIONS["model"])
                ]})
        else:
            self._json(404, {"error": {"message": "Not found"}})

    def _send_text(self, body: dict, text: str):
        """Answer a chat completion with a ready text (streamed or not, as asked)."""
        cid = "chatcmpl-" + secrets.token_hex(12)
        created, model = int(time.time()), body.get("model") or "claude"
        if not body.get("stream"):
            self._json(200, {
                "id": cid, "object": "chat.completion", "created": created, "model": model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": text}}],
            })
            return

        def chunk(delta: dict, finish=None) -> bytes:
            payload = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                       "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(chunk({"role": "assistant", "content": text}))
            self.wfile.write(chunk({}, "stop"))
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass
        self.close_connection = True

    def _body(self, limit: int = 100_000):
        """The JSON body of the request, or None after answering 400."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > limit:
                raise ValueError("too large")
            return json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._json(400, {"error": "Invalid JSON"})
            return None

    def _post_not_found(self):
        """404 to a POST, after reading its body: a socket closed with unread data may be reset
        before the client reads the answer."""
        try:
            self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 1_000_000))
        except (ValueError, OSError):
            pass
        self._json(404, {"error": {"message": "Not found"}})

    def _config_mcp(self):
        """JSON-RPC requests of the local Claude Code to the configuration files MCP server."""
        if self.client_address[0] not in LOCAL_IPS or not config_access_enabled():
            self._post_not_found()
            return
        message = self._body(1_000_000)
        if message is None:
            return
        answer = CONFIG_SERVER.handle(message)
        if answer is None:  # notifications only
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(200, answer)

    def _schedule_mcp(self, token: str = ""):
        """JSON-RPC requests of the local Claude Code to the planned actions MCP server. token:
        the request's own (mcp_proxy.Grants); armed when it gave the explicit yes."""
        armed = mcp_proxy.GRANTS.get(token) if token else False
        if self.client_address[0] not in LOCAL_IPS or not schedule_enabled() or armed is None:
            self._post_not_found()
            return
        message = self._body(1_000_000)
        if message is None:
            return
        # "is True": the yes to the advanced mode (mcp_proxy.CONFIG) plans no opening
        answer = SCHEDULE_SERVER.handle(message, armed=armed is True)
        if answer is None:  # notifications only
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(200, answer)

    def _memory_mcp(self):
        """JSON-RPC requests of the local Claude Code to the memory MCP server."""
        if self.client_address[0] not in LOCAL_IPS or not memory_enabled():
            self._post_not_found()
            return
        message = self._body(1_000_000)
        if message is None:
            return
        answer = MEMORY_SERVER.handle(message)
        if answer is None:  # notifications only
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(200, answer)

    def _memory_panel(self):
        """Panel: add, change, delete one, or delete every saved fact or preference."""
        if not self._ingress_only():
            return
        body = self._body()
        if body is None:
            return
        if not isinstance(body, dict):
            body = {}
        action = body.get("action")
        kind = memory.PREFERENCE if body.get("kind") == memory.PREFERENCE else memory.FACT
        prefs_before = [(i["id"], i["text"]) for i in MEMORY.preferences()]
        if action == "add":
            item, reason = MEMORY.add(str(body.get("text") or ""), "panel", kind=kind)
            self._json(200 if item else 400, {"ok": bool(item), "item": item, "reason": reason})
        elif action == "edit":
            item, reason = MEMORY.update(body.get("id"), str(body.get("text") or ""))
            self._json(200 if item else (404 if reason == "not_found" else 400),
                       {"ok": bool(item), "item": item, "reason": reason})
        elif action == "delete":
            gone = MEMORY.forget([body.get("id")])
            self._json(200 if gone else 404, {"ok": bool(gone)})
        elif action == "clear":
            self._json(200, {"ok": True, "deleted": MEMORY.clear(kind)})
        else:
            self._json(400, {"error": "Unknown action"})
            return
        if [(i["id"], i["text"]) for i in MEMORY.preferences()] != prefs_before:
            # A preference changed in the panel: the Claude sessions in progress do not know it
            PANEL_REVISION[0] += 1

    def _blocked_panel(self):
        """Panel, Security tab: block an entity (add) or stop blocking it (delete). Never by voice."""
        if not self._ingress_only():
            return
        body = self._body()
        if body is None:
            return
        if not isinstance(body, dict):
            body = {}
        action = body.get("action")
        # one entity ("entity_id") or every entity of a device ("entity_ids")
        many = body.get("entity_ids")
        ids = [e for e in many if isinstance(e, str)][:blocked.MAX_ITEMS] if isinstance(many, list) else None
        targets = ids if ids is not None else [body.get("entity_id")]
        if action == "add":
            reasons = [blocked.STORE.add(e) for e in targets]
            added = reasons.count("")
            # in a device, an entity already blocked is not a failure; a full list or a bad id is said
            reason = "" if added else next((r for r in reasons if r != "duplicate"), "duplicate" if reasons else "bad")
            if added and "full" in reasons:
                reason = "full"
            out = {"ok": bool(added), "reason": reason, "items": blocked.STORE.all()}
            if ids is not None:
                out["added"] = added
            self._json(200 if added else 400, out)
        elif action == "delete":
            gone = sum(1 for e in targets if blocked.STORE.remove(e))
            self._json(200 if gone else 404, {"ok": bool(gone), "items": blocked.STORE.all()})
        else:
            self._json(400, {"error": "Unknown action"})

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        if path == MEMORY_PATH:
            self._memory_mcp()
            return
        if path == CONFIG_PATH:
            self._config_mcp()
            return
        if path == SCHEDULE_PATH or path.startswith(SCHEDULE_PATH + "/g/"):
            self._schedule_mcp(path[len(SCHEDULE_PATH) + 3:])
            return
        if path == "/api/memory":
            self._memory_panel()
            return
        if path == "/api/blocked":
            self._blocked_panel()
            return
        if path == "/api/notes":
            if not self._ingress_only():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > 100_000:
                    raise ValueError("too large")
                body = json.loads(self.rfile.read(length) or b"{}")
                text = str(body["text"])
            except (ValueError, KeyError, json.JSONDecodeError):
                self._json(400, {"error": "Invalid notes"})
                return
            notes = notes_path()
            try:
                notes.parent.mkdir(parents=True, exist_ok=True)
                tmp = notes.with_name(notes.name + ".tmp")
                tmp.write_text(text)
                tmp.replace(notes)
            except OSError as exc:
                log.error("Could not save the house notes: %s", exc)
                self._json(500, {"error": str(exc)})
                return
            log.info("House notes saved from the panel (%d characters)", len(text))
            self._json(200, {"ok": True})
            return
        if path == "/api/clear":
            # Panel "Clear": delete the history and start a new conversation everywhere
            if not self._ingress_only():
                return
            cleared = HISTORY.clear()
            SESSIONS.clear()
            SPEAK_LIMIT.clear()  # same as after a restart with an empty history
            log.info("Conversations cleared from the panel: the next request starts a new conversation")
            self._json(200, {"ok": True, "cleared": cleared})
            return
        if path == "/api/log":
            # Exchanges answered by Home Assistant itself (local intents) in the panel
            if not self._ingress_only():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                self._json(400, {"error": "Invalid JSON"})
                return
            added = None
            noise = is_noise(str(body.get("user") or "")) and str(body.get("assistant") or "") == NOISE_REPLY
            if body.get("user") and body.get("assistant") and not noise:
                ts = body.get("ts")
                ts = float(ts) if isinstance(ts, (int, float)) and 0 < ts <= time.time() + 60 else None
                added = HISTORY.add(str(body.get("conv") or "local"), "local", str(body.get("place") or "")[:100],
                                    str(body["user"])[:2000], str(body["assistant"])[:4000],
                                    run=str(body.get("run") or "")[:64] or None, ts=ts)
            self._json(200, {"ok": True, "added": bool(added)})
            return
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._post_not_found()
            return
        if not self._authorized():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._json(400, {"error": {"message": "Invalid JSON"}})
            return

        ha_context, turns = split_messages(body.get("messages", []))
        # the device id never reaches Claude, whether the option is on or off
        ha_context, device_id = position.take_device_line(ha_context)
        if not turns or turns[-1][0] != "user":
            self._json(400, {"error": {"message": "The last message must come from the user"}})
            return
        hal = parse_hal(turns[-1][1])
        if hal is not None:
            try:
                text = handle_hal(hal[0], hal[1], ha_context, self.mcp_config)
            except Exception:  # noqa: BLE001 - always answer the automation
                log.exception("Speaks first failure")
                text = T["hal_skipped"].format(reason=T["hal_reason_failed"])
            self._send_text(body, text)
            return
        if is_noise(turns[-1][1]):
            log.info("Ignored noise: %r, no call to Claude", turns[-1][1][:20])
            self._send_text(body, NOISE_REPLY)
            return
        turns = drop_noise(turns[:-1]) + [turns[-1]]
        history = turns[:-1]
        advanced, grant, earlier = choose_mode(turns)
        prompt_id = session_prompt_id(advanced)
        # Entering the advanced mode starts a new Claude session (another model), with the history
        entering = advanced and not SESSIONS.advanced(history)
        resume = SESSIONS.get(history, prompt_id) if history and not entering else None
        stream = bool(body.get("stream"))
        log.info("Request: %s%s%s%s", turns[-1][1][:120], " (continued)" if resume else "",
                 " (streamed answer)" if stream else " (answer in one block)",
                 f" (advanced mode, {setting('model', True)})" if advanced else "")
        try:
            where, satellite_room = speaker_position(device_id)
        except Exception:  # noqa: BLE001 - the position is a help, never a reason to fail
            log.exception("Position failure")
            where, satellite_room = "", ""
        words = T["advanced_go"].format(request=earlier) if earlier else turns[-1][1]
        prompt = build_prompt(words, ha_context, [] if resume else history, where)

        model = body.get("model") or "claude"
        cid = "chatcmpl-" + secrets.token_hex(12)
        created = int(time.time())

        def chunk(delta: dict, finish=None) -> bytes:
            payload = {"id": cid, "object": "chat.completion.chunk", "created": created,
                       "model": model,
                       "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(chunk({"role": "assistant", "content": ""}))
            self.wfile.flush()

            def on_text(piece):
                try:
                    self.wfile.write(chunk({"content": piece}))
                    self.wfile.flush()
                except OSError:
                    pass
        else:
            def on_text(piece):
                pass

        # The gate of the explicit yes (mcp_proxy): this request may unlock, open, disarm or
        # administer only when it answers a question of Domaestro with a clear yes
        armed = grant or armed_by_yes(turns, resume)
        if armed is True:
            log.info("Explicit yes to a question: actions that need it are allowed in this request")
        token = mcp_proxy.GRANTS.open(armed)
        config = None
        try:
            config = request_mcp_config(token)
            text, session_id = run_claude(prompt, resume, config, on_text,
                                          **({"advanced": True} if advanced else {}))
        except Exception as exc:  # noqa: BLE001 - always answer the speaker
            log.exception("Gateway failure")
            text, session_id = T["err_generic"], None
            on_text(text)
            log.debug("%s", exc)
        finally:
            mcp_proxy.GRANTS.close(token)
            if config:
                config.unlink(missing_ok=True)

        if session_id:
            SESSIONS.put(turns + [("assistant", text)], session_id, prompt_id, advanced)
        log.info("Answer: %s", text.strip()[:500])
        HISTORY.add(session_id or cid, "assist", place_from_context(ha_context) or satellite_room,
                    turns[-1][1], text, advanced=advanced)
        threading.Thread(target=write_logbook, args=(turns[-1][1], text), daemon=True).start()

        if stream:
            try:
                self.wfile.write(chunk({}, "stop"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except OSError:
                pass
            self.close_connection = True
        else:
            self._json(200, {
                "id": cid, "object": "chat.completion", "created": created, "model": model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": text}}],
            })


def main():
    logging.basicConfig(
        level=getattr(logging, str(OPTIONS.get("log_level", "info")).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout,
    )
    has_key = bool(str(OPTIONS.get("anthropic_api_key") or "").strip())
    has_token = bool(str(OPTIONS.get("claude_token") or "").strip())
    if has_key and has_token:
        log.info("Authentication: Anthropic API key (the Claude token is set too and is not used)")
    elif has_key:
        log.info("Authentication: Anthropic API key")
    elif has_token:
        log.info("Authentication: Claude plan token (see the Documentation tab about this choice)")
    else:
        log.warning("No Anthropic API key or Claude token configured: see the Documentation tab")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY.load()
    SPEAK_LIMIT.restore(HISTORY.since(0, 100_000), time.time())
    MEMORY.load()
    if memory_enabled():
        log.info("Memory: on, %d saved fact(s), %d house preference(s)",
                 len(MEMORY.facts()), len(MEMORY.preferences()))
    else:
        log.info("Memory: off (saved facts are kept but not used)")
    blocked.STORE.path = DATA_DIR / "blocked.json"
    blocked.STORE.load()
    log.info("Blocked entities: %d", len(blocked.STORE.all()))
    log.info("Speaks first: %s", "on" if spontaneous_enabled() else "off")
    log.info("Configuration files: %s", "readable (closed list, read only)" if config_access_enabled() else "off")
    log.info("Position of the person speaking: %s", "on" if position_enabled() else "off")
    log.info("Advanced mode: %s", "%s, effort %s, %s s, %s steps, $%s" % tuple(
        setting(n, True) for n in ("model", "effort", "timeout", "max_turns", "max_budget_usd"))
        if advanced_enabled() else "off")
    if position_enabled():  # says in the log at once whether the device registry can be read
        threading.Thread(target=position.REGISTRY.get, daemon=True).start()
    threading.Thread(target=keep_hal_state, daemon=True).start()
    SCHEDULE.load()
    pending = len(SCHEDULE.all())
    if schedule_enabled():
        log.info("Planned actions: %d waiting%s", pending,
                 " (some may be due: those less than %d min late are run, the others dropped)"
                 % (scheduler.CATCH_UP // 60) if pending else "")
        threading.Thread(target=SCHEDULE.run, daemon=True).start()
    else:
        log.info("Planned actions: off in read-only mode (%d kept, none run)", pending)
    ensure_house_notes()
    Handler.mcp_config = write_mcp_config(start_ha_mcp())
    server = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), Handler)
    log.info("Domaestro listening on port %s (model %s, version %s)", HTTP_PORT, OPTIONS["model"],
             app_version() or "unknown")
    server.serve_forever()


if __name__ == "__main__":
    main()
