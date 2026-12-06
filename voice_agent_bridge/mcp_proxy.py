# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Local relay between Claude Code and ha-mcp that marks a few tools as always loaded.

With tool search on, Claude Code defers every MCP tool: the model must call ToolSearch before
it can use one, one more call to the model. Tools marked with _meta "anthropic/alwaysLoad" in
the tools/list answer are loaded at once. ha-mcp does not mark any, so this relay adds the mark
to ALWAYS_LOAD in tools/list answers and passes everything else through unchanged.

It listens on 127.0.0.1 only and forwards only the secret path of ha-mcp (and what is under it).
It changes no tool call: the tools Claude may use are still decided by --allowedTools.
"""

import json
import logging
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("voice_agent_bridge")

ALWAYS_LOAD = ("ha_search", "ha_get_state", "ha_call_service")
META_KEY = "anthropic/alwaysLoad"
_SKIP_HEADERS = {"host", "content-length", "connection", "transfer-encoding", "keep-alive",
                 "accept-encoding"}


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


class Relay(BaseHTTPRequestHandler):
    upstream = ""  # http://127.0.0.1:<ha-mcp port>
    secret_path = ""  # /mcp-<secret>

    def log_message(self, fmt, *args):
        log.debug("MCP relay: " + fmt, *args)

    def _allowed(self) -> bool:
        path = self.path.split("?")[0]
        if self.secret_path and (path == self.secret_path or path.startswith(self.secret_path + "/")):
            return True
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _forward(self, method: str):
        if not self._allowed():
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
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
