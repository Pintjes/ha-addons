# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Reading of Home Assistant configuration files by Claude (option config_file_access).

Read only, by construction: this module has no function that writes, renames or deletes.
Claude gets a closed list of YAML files (see allowed_files()); secrets.yaml, hidden folders
such as .storage, and files with addresses (ip_bans.yaml, known_devices.yaml) are never read.
Values that look secret, and secrets in URLs, are masked before they leave the app, as a second
line of defence:
the real rule stays "put secrets in secrets.yaml".

The small MCP server (JSON-RPC over HTTP, standard library only) gives Claude two tools.
"""

import logging
import os
import re
from pathlib import Path

log = logging.getLogger("voice_agent_bridge")

ROOT_FILES = ("configuration.yaml", "automations.yaml", "scripts.yaml", "scenes.yaml",
              "customize.yaml", "groups.yaml", "ui-lovelace.yaml")
ROOT_DIRS = ("packages", "blueprints", "esphome")
SUFFIXES = (".yaml", ".yml")
DENIED_NAMES = frozenset({"secrets.yaml", "secrets.yml", "ip_bans.yaml", "known_devices.yaml"})
MAX_FILE_BYTES = 1_000_000
MAX_LINES = 400
MAX_CHARS = 40_000
MAX_FILES = 500
MASK = '"[MASKED]"'

_INCLUDE = re.compile(r"!(include(?:_dir_named|_dir_list|_dir_merge_named|_dir_merge_list)?)\s+"
                      r"(\"[^\"]+\"|'[^']+'|[^\s#,\]}]+)")
# key: value, also as a list item ("- password: x") and with a quoted key
_KEY_VALUE = re.compile(r"^(?P<lead>\s*(?:-\s+)?)(?P<q>[\"']?)(?P<key>[A-Za-z0-9_.\- ]+?)(?P=q)"
                        r"(?P<sep>\s*:)(?:\s+(?P<value>.*?))?\s*$")
# Not "pin": in ESPHome it is a GPIO (pin: GPIO4), needed to diagnose and not secret.
_SECRET_KEYS = frozenset({"password", "passwd", "pass", "key", "token", "secret", "api_key", "apikey",
                          "client_secret", "private_key", "psk", "access_token", "refresh_token",
                          "webhook_id", "encryption_key", "auth_token", "code"})
_SECRET_SUFFIXES = ("_password", "_passwd", "_key", "_psk", "_token", "_secret")
# Ids of Home Assistant itself: long, random-looking, needed to diagnose, not secret
_ID_KEYS = frozenset({"id", "device_id", "entity_id", "unique_id", "config_entry_id", "area_id", "floor_id",
                      "label_id", "agent_id", "conversation_id", "context_id", "event_id", "trigger_id"})
# A long random-looking value (API keys, base64 keys) whatever its key
_TOKEN_LIKE = re.compile(r"^[\"']?(?=[A-Za-z0-9+/=_\-]*\d)(?=[A-Za-z0-9+/=_\-]*[A-Za-z])"
                         r"[A-Za-z0-9+/=_\-]{32,}[\"']?$")


# URLs: webhook ids, tokens in the query and user:password@ are often left out of secrets.yaml
_URL = re.compile(r"\b([A-Za-z][A-Za-z0-9+.\-]*://)([^\s\"'<>`]+)")
_URL_PARAM = re.compile(r"([?&;#])([^=&;#]+)=([^&;#]*)")
_URL_SECRET_PARAMS = frozenset({"token", "key", "apikey", "api_key", "access_token", "secret", "password", "sig",
                                "signature", "auth"})
_HOOK_SEGMENTS = frozenset({"hook", "hooks", "webhook", "webhooks"})
_URL_MASK = "[MASKED]"


def secret_key(key: str) -> bool:
    key = key.strip().lower().replace("-", "_").replace(" ", "_")
    return key in _SECRET_KEYS or key.endswith(_SECRET_SUFFIXES)


def _random_segment(segment: str) -> bool:
    """A long path segment of letters and digits that is not made of words (webhook ids, tokens)."""
    if len(segment) < 16 or not re.fullmatch(r"[A-Za-z0-9_\-]+", segment):
        return False
    if not (re.search(r"\d", segment) and re.search(r"[A-Za-z]", segment)):
        return False
    return not any(len(part) >= 4 and part.isalpha() for part in re.split(r"[-_]", segment))


def _mask_url(match: re.Match) -> str:
    scheme, rest = match.group(1), match.group(2)
    cut = min([i for i in (rest.find("?"), rest.find("#")) if i >= 0], default=len(rest))
    base, tail = rest[:cut], rest[cut:]
    authority, slash, path = base.partition("/")
    userinfo, at, host = authority.rpartition("@")
    if at and ":" in userinfo:
        authority = f"{_URL_MASK}@{host}"  # user:password@host
    segments, after_hook = [], False
    for segment in path.split("/") if slash else []:
        segments.append(_URL_MASK if segment and (after_hook or _random_segment(segment)) else segment)
        after_hook = segment.lower() in _HOOK_SEGMENTS
    tail = _URL_PARAM.sub(lambda p: f"{p.group(1)}{p.group(2)}={_URL_MASK}"
                          if p.group(3) and (p.group(2).lower() in _URL_SECRET_PARAMS or secret_key(p.group(2)))
                          else p.group(0), tail)
    return scheme + authority + slash + "/".join(segments) + tail


def mask_urls(line: str) -> str:
    """Mask the secrets found in the URLs of a line; a URL without a secret stays as it is."""
    return _URL.sub(_mask_url, line) if "://" in line else line


def mask(text: str) -> str:
    """Mask the values that look secret. !secret references stay: they only name the secret."""
    return "\n".join(mask_urls(line) for line in _mask_values(text))


def _mask_values(text: str) -> list[str]:
    out = []
    block_indent = None  # inside a masked block scalar (password: |) deeper than this indent
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        if block_indent is not None:
            if not line.strip() or indent > block_indent:
                continue
            block_indent = None
        m = _KEY_VALUE.match(line)
        if not m or m.group("value") is None:
            out.append(line)
            continue
        value = m.group("value")
        if value.startswith("!secret") or value.startswith("#"):
            out.append(line)
            continue
        if secret_key(m.group("key")):
            if value[:1] in ("|", ">"):
                block_indent = indent
            out.append(f"{m.group('lead')}{m.group('q')}{m.group('key')}{m.group('q')}{m.group('sep')} {MASK}")
            continue
        if m.group("key").strip().lower() not in _ID_KEYS and _TOKEN_LIKE.match(value.split(" #")[0].strip()):
            out.append(f"{m.group('lead')}{m.group('q')}{m.group('key')}{m.group('q')}{m.group('sep')} {MASK}")
            continue
        out.append(line)
    return out


class ConfigFiles:
    """The closed list of configuration files Claude may read, under the configuration folder."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _denied(self, rel: Path) -> bool:
        """True when a relative path may never be read, whatever list it comes from."""
        parts = rel.parts
        if not parts or rel.is_absolute() or ".." in parts:
            return True
        if any(p.startswith(".") for p in parts):
            return True  # .storage, .cloud, .git, .esphome, backups…
        if parts[-1].lower() in DENIED_NAMES or not parts[-1].lower().endswith(SUFFIXES):
            return True
        try:
            real = (self.root / rel).resolve()
            root = self.root.resolve()
            inside = real.relative_to(root)
        except (OSError, ValueError):
            return True  # outside the configuration folder (link, ../)
        return any(p.startswith(".") for p in inside.parts) or real.name.lower() in DENIED_NAMES \
            or not real.name.lower().endswith(SUFFIXES)

    def _yaml_under(self, folder: Path, found: set):
        if not folder.is_dir():
            return
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                if len(found) >= MAX_FILES:
                    return
                if name.lower().endswith(SUFFIXES):
                    found.add(Path(dirpath, name).relative_to(self.root))

    def _includes(self) -> list[tuple[str, str]]:
        """The (!include kind, target) pairs written in configuration.yaml."""
        try:
            text = (self.root / "configuration.yaml").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [(kind, target.strip("\"'")) for kind, target in _INCLUDE.findall(text)]

    def allowed_files(self) -> list[str]:
        found: set[Path] = set()
        for name in ROOT_FILES:
            if (self.root / name).is_file():
                found.add(Path(name))
        for name in ROOT_DIRS:
            self._yaml_under(self.root / name, found)
        for kind, target in self._includes():
            rel = Path(target)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            if kind == "include":
                if (self.root / rel).is_file():
                    found.add(rel)
            else:
                self._yaml_under(self.root / rel, found)
        return sorted(p.as_posix() for p in found if not self._denied(p))[:MAX_FILES]

    def read(self, path: str, start_line: int = 1, max_lines: int = MAX_LINES) -> tuple[str, bool]:
        """Return (text, is_error)."""
        rel = Path(str(path or "").strip().replace("\\", "/").removeprefix("/config/").lstrip("/"))
        if self._denied(rel) or rel.as_posix() not in self.allowed_files():
            return (f"Refused: {path} is not in the list of readable files. secrets.yaml and hidden "
                    "folders are never read. Use list_config_files."), True
        full = self.root / rel
        try:
            if full.stat().st_size > MAX_FILE_BYTES:
                return f"Refused: {rel.as_posix()} is larger than 1 MB.", True
            lines = mask(full.read_text(encoding="utf-8", errors="replace")).splitlines()
        except OSError as exc:
            return f"Could not read {rel.as_posix()}: {exc.__class__.__name__}", True
        start = max(1, int(start_line or 1))
        count = max(1, min(int(max_lines or MAX_LINES), MAX_LINES))
        part, size = [], 0
        for number in range(start, min(len(lines), start + count - 1) + 1):
            line = lines[number - 1]
            if size + len(line) + 1 > MAX_CHARS and part:
                break
            part.append(line)
            size += len(line) + 1
        end = start + len(part) - 1
        log.info("Config file read: %s (lines %d-%d)", rel.as_posix(), start, max(start, end))
        head = f"{rel.as_posix()}, lines {start}-{max(start, end)} of {len(lines)}"
        if end < len(lines):
            head += f" (more: start_line={end + 1})"
        return head + " (values that look secret are masked):\n" + "\n".join(part), False


# --------------------------------------------------------------------------
# MCP server: the tools Claude uses (Streamable HTTP, JSON answers, no session)
# --------------------------------------------------------------------------

TOOLS = [
    {
        "name": "list_config_files",
        "description": "List the Home Assistant configuration files you may read (YAML only; secrets.yaml "
                       "and hidden folders are never readable).",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "read_config_file",
        "description": "Read one configuration file from list_config_files, to diagnose a problem. Values "
                       "that look secret are replaced by [MASKED]: never try to guess them. At most "
                       f"{MAX_LINES} lines per call; ask for the next part with start_line.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Path as given by list_config_files, e.g. configuration.yaml"},
            "start_line": {"type": "integer", "description": "First line to return (default 1)."},
            "max_lines": {"type": "integer", "description": f"Lines to return (default and maximum {MAX_LINES})."}},
            "required": ["path"]},
        "annotations": {"readOnlyHint": True},
    },
]


class ConfigServer:
    """Answers the JSON-RPC requests Claude Code sends to the config MCP server."""

    def __init__(self, files: ConfigFiles):
        self.files = files

    def tool(self, name: str, args: dict) -> tuple[str, bool]:
        if name == "list_config_files":
            names = self.files.allowed_files()
            return ("\n".join(names) if names else "No readable configuration file found."), False
        if name == "read_config_file":
            try:
                start = int(args.get("start_line") or 1)
                count = int(args.get("max_lines") or MAX_LINES)
            except (TypeError, ValueError):
                return "start_line and max_lines must be numbers.", True
            return self.files.read(str(args.get("path") or ""), start, count)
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
            return None
        params = message.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "domaestro-config-files", "version": "1"}}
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
