"""Tests of Voice Agent Bridge error handling (no Claude, no Home Assistant needed).

Run: python tests/voice_agent_bridge/test_gateway.py voice_agent_bridge
"""

import json
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ADDON = Path(sys.argv.pop(1) if len(sys.argv) > 1 else "voice_agent_bridge").resolve()
TMP = Path(tempfile.mkdtemp())
os.environ["OPTIONS_FILE"] = str(TMP / "options.json")
os.environ["DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ADDON))

import gateway  # noqa: E402
import memory  # noqa: E402

HA = "mcp__homeassistant__"


def make_run(events, returncode=0, stderr=""):
    run = gateway.Run()
    sent = []
    for ev in events:
        run.feed(ev, sent.append, {})
    run.returncode = returncode
    run.stderr = stderr
    return run


def tool_use(name, uid):
    return {"type": "assistant", "session_id": "s1",
            "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": {}}]}}


def tool_error(uid, text):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": uid, "is_error": True,
         "content": [{"type": "text", "text": text}]}]}}


def text_delta(text):
    return {"type": "stream_event", "event": {"type": "content_block_delta",
                                              "delta": {"type": "text_delta", "text": text}}}


def result(is_error=False, subtype="success", **extra):
    ev = {"type": "result", "session_id": "s1", "is_error": is_error, "subtype": subtype,
          "num_turns": 3, "duration_ms": 4200}
    ev.update(extra)
    return ev


SUCCESS = [text_delta("La TV est allumée."), result(result="La TV est allumée.")]
FAILED_SEARCH = [tool_use(HA + "ha_search", "t1"),
                 tool_error("t1", "Invalid arguments: unexpected_keyword_argument"),
                 tool_use(HA + "ha_search", "t2"),
                 tool_error("t2", "Invalid arguments: unexpected_keyword_argument"),
                 result(is_error=True, subtype="error_during_execution")]


class Runner:
    """Plays prepared runs in order, as run_once would."""

    def __init__(self, *runs):
        self.runs = list(runs)
        self.calls = 0

    def __call__(self, prompt, resume, mcp_config, on_text):
        self.calls += 1
        events, rc, err = self.runs.pop(0)
        run = gateway.Run()
        for ev in events:
            run.feed(ev, on_text, {})
        run.returncode, run.stderr = rc, err
        return run


def ask(runner):
    spoken = []
    text, sid = gateway.run_claude("prompt", None, Path("mcp.json"), spoken.append, runner=runner)
    return text, sid, "".join(spoken)


class ErrorHandling(unittest.TestCase):
    def setUp(self):
        gateway.OPTIONS.update({"claude_token": "", "anthropic_api_key": "", "gateway_api_key": "",
                                "timeout": 90})

    def test_cause_logged_and_safe_retry(self):
        """The 18:12 case: refused ha_search calls, error without text, exit code 1."""
        runner = Runner((FAILED_SEARCH, 1, ""), (SUCCESS, 0, ""))
        with self.assertLogs("voice_agent_bridge", level="WARNING") as logs:
            text, sid, spoken = ask(runner)
        out = "\n".join(logs.output)
        self.assertIn("Tool refused or failed: ha_search: Invalid arguments: unexpected_keyword_argument", out)
        self.assertIn("Claude error: error_during_execution, exit code 1, 3 turn(s), 4.2 s; "
                      "tools called: ha_search, ha_search", out)
        self.assertIn("Trying the request once more", out)
        self.assertEqual(runner.calls, 2)
        self.assertEqual(text, "La TV est allumée.")
        self.assertEqual(spoken, "La TV est allumée.")

    def test_no_retry_after_an_action(self):
        events = [tool_use(HA + "ha_call_service", "t1"),
                  result(is_error=True, subtype="error_during_execution")]
        runner = Runner((events, 1, ""), (SUCCESS, 0, ""))
        with self.assertLogs("voice_agent_bridge", level="ERROR"):
            text, _, spoken = ask(runner)
        self.assertEqual(runner.calls, 1)
        self.assertEqual(text, gateway.T["err_generic"])
        self.assertEqual(spoken, text)

    def test_unfinished(self):
        for subtype in ("error_max_turns", "error_max_budget_usd"):
            runner = Runner(([tool_use(HA + "ha_search", "t1"), result(True, subtype)], 1, ""))
            with self.assertLogs("voice_agent_bridge", level="ERROR") as logs:
                text, _, _ = ask(runner)
            self.assertEqual(runner.calls, 1)
            self.assertEqual(text, gateway.T["err_unfinished"])
            self.assertIn(subtype, "\n".join(logs.output))

    def test_partial_answer_kept_no_retry(self):
        events = [text_delta("Je cherche"), result(True, "error_during_execution")]
        runner = Runner((events, 1, ""), (SUCCESS, 0, ""))
        with self.assertLogs("voice_agent_bridge", level="ERROR"):
            text, _, spoken = ask(runner)
        self.assertEqual(runner.calls, 1)
        self.assertEqual(text, "Je cherche " + gateway.T["err_generic"])
        self.assertEqual(spoken, text)

    def test_timeout(self):
        runner = Runner(([], -9, ""), (SUCCESS, 0, ""))
        with self.assertLogs("voice_agent_bridge", level="ERROR") as logs:
            text, _, _ = ask(runner)
        self.assertEqual(runner.calls, 1)
        self.assertEqual(text, gateway.T["err_timeout"])
        self.assertIn("cause: timeout", "\n".join(logs.output))

    def test_errors_and_stderr_logged_auth_not_retried(self):
        events = [result(True, "error_during_execution", errors=["API Error: 401 invalid credentials"])]
        runner = Runner((events, 1, "some stderr line\n"), (SUCCESS, 0, ""))
        with self.assertLogs("voice_agent_bridge", level="ERROR") as logs:
            text, _, _ = ask(runner)
        out = "\n".join(logs.output)
        self.assertIn("API Error: 401 invalid credentials | some stderr line", out)
        self.assertEqual(runner.calls, 1)
        self.assertEqual(text, gateway.T["err_auth"])

    def test_retry_fails_again(self):
        runner = Runner(([result(True, "error_during_execution")], 1, ""),
                        ([result(True, "error_during_execution")], 1, ""))
        with self.assertLogs("voice_agent_bridge", level="ERROR") as logs:
            text, _, _ = ask(runner)
        self.assertEqual(runner.calls, 2)
        self.assertIn("Claude error again", "\n".join(logs.output))
        self.assertEqual(text, gateway.T["err_generic"])

    def test_no_result_event(self):
        runner = Runner(([], 1, ""), ([], 1, ""))
        with self.assertLogs("voice_agent_bridge", level="ERROR") as logs:
            ask(runner)
        self.assertIn("exit code 1; tools called: none; cause: exit code 1", "\n".join(logs.output))

    def test_stopped_before_tool_result(self):
        """The 22:53 case: budget reached after the first turn, the ha_search result never came."""
        events = [tool_use(HA + "ha_search", "t1"),
                  result(True, "error_max_budget_usd", num_turns=1, duration_ms=2100,
                         total_cost_usd=0.1112, errors=["Reached maximum budget ($0.1)"])]
        runner = Runner((events, 1, ""))
        with self.assertLogs("voice_agent_bridge", level="ERROR") as logs:
            text, _, _ = ask(runner)
        out = "\n".join(logs.output)
        self.assertIn("error_max_budget_usd, exit code 1, 1 turn(s), 2.1 s, $0.1112; tools called: ha_search; "
                      "no result for: ha_search; cause: Reached maximum budget ($0.1)", out)
        self.assertEqual(text, gateway.T["err_unfinished"])

    def test_cost_of_one_request_in_resumed_conversation(self):
        """Claude Code reports the conversation total on --resume: log the request's own cost."""
        first = [text_delta("Oui."), result(result="Oui.", session_id="cost-1", total_cost_usd=0.1115)]
        again = [text_delta("Fait."), result(result="Fait.", session_id="cost-1", total_cost_usd=0.1180)]
        with self.assertLogs("voice_agent_bridge", level="INFO") as logs:
            gateway.run_claude("p", None, Path("mcp.json"), lambda _: None, runner=Runner((first, 0, "")))
            gateway.run_claude("p", "cost-1", Path("mcp.json"), lambda _: None, runner=Runner((again, 0, "")))
        out = "\n".join(logs.output)
        self.assertIn("3 turn(s), $0.1115; tokens", out)
        self.assertIn("3 turn(s), $0.0065 (conversation $0.1180); tokens", out)

    def test_success_unchanged(self):
        runner = Runner((SUCCESS, 0, ""))
        text, sid, spoken = ask(runner)
        self.assertEqual((text, sid, spoken), ("La TV est allumée.", "s1", "La TV est allumée."))
        self.assertEqual(runner.calls, 1)


class Command(unittest.TestCase):
    def tools_arg(self, web_search, tool_search):
        gateway.OPTIONS.update({"web_search": web_search, "tool_search": tool_search})
        try:
            cmd = gateway.claude_command("p", None, Path("mcp.json"))
        finally:
            gateway.OPTIONS.update({"web_search": True, "tool_search": True})
        return cmd[cmd.index("--tools") + 1]

    def test_tool_search_kept_in_builtin_tools(self):
        """Without ToolSearch in --tools, Claude Code turns tool search off (all tools sent in full)."""
        self.assertEqual(self.tools_arg(True, True), "WebSearch,WebFetch,ToolSearch")
        self.assertEqual(self.tools_arg(False, True), "ToolSearch")
        self.assertEqual(self.tools_arg(True, False), "WebSearch,WebFetch")
        self.assertEqual(self.tools_arg(False, False), "")


class Clear(unittest.TestCase):
    """Panel "Clear": history deleted, no Claude session resumed, open panels told."""

    def setUp(self):
        gateway.HISTORY.clear()
        gateway.OPTIONS.update({"recent_context": 20, "recent_context_hours": 24})

    def test_history_and_sessions_cleared(self):
        gateway.HISTORY.add("c1", "assist", "", "Allume la TV", "C'est fait.")
        gateway.SESSIONS.put([("user", "Allume la TV"), ("assistant", "C'est fait.")], "s-old", "p")
        self.assertIn("Allume la TV", gateway.recent_exchanges())
        gateway.OPTIONS["spontaneous_max_per_hour"] = 1
        now = time.time()
        gateway.SPEAK_LIMIT.clear()
        self.assertTrue(gateway.SPEAK_LIMIT.take(now))
        self.assertFalse(gateway.SPEAK_LIMIT.take(now))  # limit reached before Clear
        before = gateway.HISTORY.next_id
        server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with self.assertLogs("voice_agent_bridge", level="INFO"):
                req = urllib.request.Request(base + "/api/clear", data=b"", method="POST")
                cleared = json.loads(urllib.request.urlopen(req, timeout=5).read())
            history = json.loads(urllib.request.urlopen(base + "/api/history?after=0", timeout=5).read())
        finally:
            server.shutdown()
            server.server_close()
        self.assertTrue(cleared["ok"])
        self.assertEqual(history["items"], [])
        self.assertEqual(history["cleared"], cleared["cleared"])
        self.assertEqual(gateway.recent_exchanges(), "")
        self.assertIsNone(gateway.SESSIONS.get([("user", "Allume la TV"), ("assistant", "C'est fait.")], "p"))
        self.assertEqual(gateway.HISTORY.path.read_text(), "")
        # Clear deletes the history the hourly limit of Domaestro speaks first comes from: it starts again
        self.assertTrue(gateway.SPEAK_LIMIT.take(now))
        gateway.SPEAK_LIMIT.clear()
        new = gateway.HISTORY.add("c2", "assist", "", "Bonjour", "Bonjour !")
        self.assertGreaterEqual(new["id"], before)  # ids keep growing for the open panels

    def test_older_local_answers_not_imported_again(self):
        gateway.HISTORY.clear()
        old = gateway.HISTORY.add("c", "local", "", "Allume", "Allumé", run="r1",
                                  ts=gateway.HISTORY.cleared_at - 60)
        self.assertIsNone(old)
        self.assertIsNotNone(gateway.HISTORY.add("c", "local", "", "Éteins", "Éteint", run="r2"))

    def test_clear_kept_after_restart(self):
        gateway.HISTORY.add("c", "assist", "", "a", "b")
        cleared = gateway.HISTORY.clear()
        next_id = gateway.HISTORY.next_id
        again = gateway.History(gateway.HISTORY.path)
        again.load()
        self.assertAlmostEqual(again.cleared_at, cleared, places=2)
        self.assertEqual(again.next_id, next_id)
        self.assertEqual(again.items, [])


class Helpers(unittest.TestCase):
    def test_read_only_tools(self):
        for name in ("ha_search", "ha_get_state", "ha_list_services", "ha_config_get_automation",
                     "ha_eval_template", "ToolSearch", "WebSearch"):
            self.assertTrue(gateway.is_read_only_tool(HA + name) or gateway.is_read_only_tool(name), name)
        for name in ("ha_call_service", "ha_bulk_control", "ha_config_set_automation", "ha_searchx",
                     "ha_restart", "?"):
            self.assertFalse(gateway.is_read_only_tool(HA + name), name)

    def test_redact(self):
        gateway.OPTIONS["claude_token"] = "sk-ant-oat01-SECRETSECRET"
        try:
            text = gateway.one_line("token sk-ant-oat01-SECRETSECRET at http://127.0.0.1:9583/mcp-AbC_d-9 "
                                    "and sk-ant-api03-OTHER", 500)
        finally:
            gateway.OPTIONS["claude_token"] = ""
        self.assertNotIn("SECRET", text)
        self.assertNotIn("AbC_d-9", text)
        self.assertNotIn("OTHER", text)
        self.assertIn("/mcp-***", text)

    def test_api_key_comes_before_the_plan_token(self):
        saved = {k: gateway.OPTIONS.get(k, "") for k in ("claude_token", "anthropic_api_key")}
        try:
            gateway.OPTIONS.update({"claude_token": "tok", "anthropic_api_key": "key"})
            env = gateway.claude_env()
            self.assertEqual(env.get("ANTHROPIC_API_KEY"), "key")
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env)
            gateway.OPTIONS.update({"claude_token": "tok", "anthropic_api_key": " "})
            env = gateway.claude_env()
            self.assertEqual(env.get("CLAUDE_CODE_OAUTH_TOKEN"), "tok")
            self.assertNotIn("ANTHROPIC_API_KEY", env)
        finally:
            gateway.OPTIONS.update(saved)

    def test_messages_exist_in_both_languages(self):
        import prompts
        for lang in ("en", "fr"):
            for key in ("err_unfinished", "memory_rules", "memory_header"):
                self.assertTrue(prompts.TEXT[lang][key], (lang, key))


class LocalServer:
    """The gateway HTTP server on a free local port."""

    def __enter__(self):
        self.server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, json.loads(raw) if raw else None


class MemoryTests(unittest.TestCase):
    """Long-term memory: facts saved on request, never secrets, visible and erasable."""

    def setUp(self):
        gateway.OPTIONS["memory"] = True
        gateway.MEMORY.clear()

    def tearDown(self):
        gateway.MEMORY.clear()

    def test_add_forget_and_reload(self):
        with self.assertLogs("voice_agent_bridge", level="INFO") as logs:
            item, reason = gateway.MEMORY.add("La chaudière s'entretient en mars 2027.")
        self.assertEqual(reason, "")
        self.assertIn("Memory: entry", "\n".join(logs.output))
        self.assertNotIn("chaudière", "\n".join(logs.output))  # the log never holds the fact itself
        again = memory.Memory(gateway.MEMORY.path)
        again.load()
        self.assertEqual([i["text"] for i in again.items], ["La chaudière s'entretient en mars 2027."])
        self.assertEqual(again.next_id, item["id"] + 1)
        self.assertEqual(gateway.MEMORY.forget([item["id"], 999]), [item["id"]])
        self.assertEqual(gateway.MEMORY.all(), [])

    def test_refusals(self):
        self.assertEqual(gateway.MEMORY.add("   ")[1], "empty")
        self.assertEqual(gateway.MEMORY.add("x" * (memory.MAX_TEXT + 1))[1], "too_long")
        for secret in ("Le code de l'alarme est 1234", "mot de passe wifi : abc123", "0470 12 34 56 78",
                       "my PIN is 4321"):
            self.assertEqual(gateway.MEMORY.add(secret)[1], "secret", secret)
        for fine in ("Le 12/03/2027, entretien de la chaudière", "Louise a 14 ans", "Le sapin est au salon"):
            self.assertEqual(gateway.MEMORY.add(fine)[1], "", fine)
        self.assertEqual(gateway.MEMORY.add("louise a 14 ANS")[1], "duplicate")
        saved = memory.MAX_ITEMS
        memory.MAX_ITEMS = len(gateway.MEMORY.all())
        try:
            self.assertEqual(gateway.MEMORY.add("Un fait de plus")[1], "full")
        finally:
            memory.MAX_ITEMS = saved

    def test_prompt_and_session(self):
        """Saved facts reach the system prompt, but saving one does not start a new Claude session."""
        before = gateway.system_prompt(with_memories=False)
        gateway.MEMORY.add("Le chat s'appelle Moka")
        self.assertIn("Le chat s'appelle Moka", gateway.system_prompt())
        self.assertIn(gateway.T["memory_header"], gateway.system_prompt())
        self.assertEqual(gateway.system_prompt(with_memories=False), before)
        gateway.OPTIONS["memory"] = False
        try:
            self.assertNotIn("Moka", gateway.system_prompt())
            self.assertNotIn(gateway.T["memory_rules"], gateway.system_prompt())
        finally:
            gateway.OPTIONS["memory"] = True

    def test_command_and_mcp_config(self):
        cmd = gateway.claude_command("p", None, Path("mcp.json"))
        allowed = cmd[cmd.index("--allowedTools") + 1:cmd.index("--permission-mode")]
        self.assertIn("mcp__memory", allowed)
        config = json.loads(gateway.write_mcp_config(None).read_text())
        self.assertEqual(config["mcpServers"]["memory"]["url"],
                         f"http://127.0.0.1:{gateway.HTTP_PORT}{gateway.MEMORY_PATH}")
        gateway.OPTIONS["memory"] = False
        try:
            cmd = gateway.claude_command("p", None, Path("mcp.json"))
            self.assertNotIn("mcp__memory", cmd)
            self.assertNotIn("memory", json.loads(gateway.write_mcp_config(None).read_text())["mcpServers"])
        finally:
            gateway.OPTIONS["memory"] = True

    def test_mcp_server(self):
        """What Claude Code sends: initialize, a notification, tools/list, tools/call."""
        p = gateway.MEMORY_PATH
        with LocalServer() as s, self.assertLogs("voice_agent_bridge", level="INFO"):
            code, init = s.post(p, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "test", "version": "0"}}})
            self.assertEqual((code, init["result"]["protocolVersion"]), (200, "2025-06-18"))
            self.assertIn("tools", init["result"]["capabilities"])
            self.assertEqual(s.post(p, {"jsonrpc": "2.0", "method": "notifications/initialized"}), (202, None))
            _, tools = s.post(p, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.assertEqual([t["name"] for t in tools["result"]["tools"]],
                             ["remember", "forget", "list_memories", "search_history"])
            _, saved = s.post(p, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                  "params": {"name": "remember", "arguments": {"text": "Le chat s'appelle Moka"}}})
            self.assertFalse(saved["result"]["isError"])
            self.assertEqual(gateway.MEMORY.all()[0]["text"], "Le chat s'appelle Moka")
            _, secret = s.post(p, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                   "params": {"name": "remember", "arguments": {"text": "Le code du portail est 2468"}}})
            self.assertTrue(secret["result"]["isError"])
            _, listed = s.post(p, {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                   "params": {"name": "list_memories", "arguments": {}}})
            self.assertIn("Moka", listed["result"]["content"][0]["text"])
            ident = gateway.MEMORY.all()[0]["id"]
            _, gone = s.post(p, {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                 "params": {"name": "forget", "arguments": {"ids": [ident]}}})
            self.assertFalse(gone["result"]["isError"])
            self.assertEqual(gateway.MEMORY.all(), [])
            _, unknown = s.post(p, {"jsonrpc": "2.0", "id": 7, "method": "nope"})
            self.assertEqual(unknown["error"]["code"], -32601)
            with self.assertRaises(urllib.error.HTTPError) as get:
                urllib.request.urlopen(s.base + p, timeout=5)
            self.assertEqual(get.exception.code, 405)
            self.assertEqual(s.post("/memory-wrong", {"jsonrpc": "2.0", "id": 8, "method": "ping"})[0], 404)
            gateway.OPTIONS["memory"] = False
            try:
                self.assertEqual(s.post(p, {"jsonrpc": "2.0", "id": 9, "method": "ping"})[0], 404)
            finally:
                gateway.OPTIONS["memory"] = True

    def test_history_search(self):
        now = 2_000_000_000
        items = [{"ts": now - 3 * 86400, "user": "Quelle température au salon ?", "assistant": "21 degrés"},
                 {"ts": now - 40 * 86400, "user": "Et la chaudière ?", "assistant": "Elle est éteinte"},
                 {"ts": now - 3600, "user": "Allume la lumière", "assistant": "C'est fait"}]
        self.assertEqual([i["assistant"] for i in memory.search_history(items, "temperature SALON", 30, now)],
                         ["21 degrés"])
        self.assertEqual(memory.search_history(items, "chaudière", 30, now), [])
        self.assertEqual(len(memory.search_history(items, "chaudière", 60, now)), 1)
        self.assertEqual([i["assistant"] for i in memory.search_history(items, "", 30, now)],
                         ["C'est fait", "21 degrés"])  # newest first

    def test_panel(self):
        with LocalServer() as s, self.assertLogs("voice_agent_bridge", level="INFO"):
            self.assertEqual(s.post("/api/memory", {"action": "add", "text": "Louise aime le bleu"})[0], 200)
            code, refused = s.post("/api/memory", {"action": "add", "text": "Code alarme 1234"})
            self.assertEqual((code, refused["reason"]), (400, "secret"))
            listed = json.loads(urllib.request.urlopen(s.base + "/api/memory", timeout=5).read())
            self.assertTrue(listed["enabled"])
            self.assertEqual([i["text"] for i in listed["items"]], ["Louise aime le bleu"])
            self.assertEqual(s.post("/api/memory", {"action": "delete", "id": listed["items"][0]["id"]})[0], 200)
            self.assertEqual(s.post("/api/memory", {"action": "delete", "id": 12345})[0], 404)
            s.post("/api/memory", {"action": "add", "text": "Un"})
            s.post("/api/memory", {"action": "add", "text": "Deux"})
            self.assertEqual(s.post("/api/memory", {"action": "clear"}), (200, {"ok": True, "deleted": 2}))
            self.assertEqual(s.post("/api/memory", {"action": "?"})[0], 400)

    def test_memory_reads_are_retry_safe(self):
        self.assertTrue(gateway.is_read_only_tool("mcp__memory__list_memories"))
        self.assertTrue(gateway.is_read_only_tool("mcp__memory__search_history"))
        self.assertFalse(gateway.is_read_only_tool("mcp__memory__remember"))
        self.assertFalse(gateway.is_read_only_tool("mcp__memory__forget"))

    def test_memory_path_redacted(self):
        self.assertNotIn(gateway.MEMORY_PATH, gateway.one_line("url " + gateway.MEMORY_PATH, 200))


class SpeakFirstTests(unittest.TestCase):
    """Speak first ([HAL] marker): off = nothing at all; on = one sentence, guarded."""

    SAT = "assist_satellite.office"

    def setUp(self):
        self.saved = dict(gateway.OPTIONS)
        gateway.OPTIONS.update({"spontaneous_speech": True, "spontaneous_quiet_hours": "",
                                "spontaneous_max_per_hour": 1, "logbook": False})
        gateway.SPEAK_LIMIT = gateway.SpeakLimit()
        self.claude_calls = []
        self.posts = []
        self.spoken = []
        self.answer = ("La porte du garage est ouverte depuis 20 minutes. Je la ferme ?", False)
        self.patches = [
            mock.patch.object(gateway, "run_claude", self.fake_claude),
            mock.patch.object(gateway, "outward", self.fake_outward),
            mock.patch.object(gateway, "ha_get", lambda path, timeout=10: [
                {"entity_id": self.SAT}, {"entity_id": "light.office"}]),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        gateway.OPTIONS.clear()
        gateway.OPTIONS.update(self.saved)
        gateway.SPEAK_LIMIT = gateway.SpeakLimit()

    def fake_claude(self, prompt, resume, mcp_config, on_text, runner=None, status=None, read_only=False):
        self.assertTrue(read_only)  # Claude only reads when it speaks first
        self.claude_calls.append(prompt)
        text, failed = self.answer
        if status is not None:
            status["failed"] = failed
        return text, "s-hal"

    def fake_outward(self, kind, target, body=None, timeout=10):
        self.assertEqual(kind, "ha")
        self.posts.append((target, body))
        return None

    def hal(self, event="La porte du garage est ouverte depuis 20 minutes", satellites=None):
        done = threading.Event()

        def speak(sats, text, ev, taken_at):
            self.spoken.append((sats, text, ev))
            done.set()

        text = gateway.handle_hal(event, satellites or [], "", Path("mcp.json"), speak=speak)
        return text, done

    def test_parse_marker(self):
        self.assertEqual(gateway.parse_hal("[HAL] La porte est ouverte"), ("La porte est ouverte", []))
        self.assertEqual(gateway.parse_hal("[Domaestro] La porte est ouverte"), ("La porte est ouverte", []))
        self.assertEqual(gateway.parse_hal("[domaestro satellite=assist_satellite.office] x"),
                         ("x", ["assist_satellite.office"]))
        self.assertIsNone(gateway.parse_hal("[Domaestros] x"))
        self.assertEqual(gateway.HAL_SENSOR, "binary_sensor.voice_agent_bridge_hal")  # kept for automations
        self.assertEqual(gateway.parse_hal("  [hal satellite=assist_satellite.office,assist_satellite.kitchen] x"),
                         ("x", ["assist_satellite.office", "assist_satellite.kitchen"]))
        with self.assertLogs("voice_agent_bridge", level="WARNING"):
            self.assertEqual(gateway.parse_hal("[HAL satellite=light.office] x"), ("x", []))
        self.assertIsNone(gateway.parse_hal("Allume la lumière"))
        self.assertIsNone(gateway.parse_hal("[HALO] x"))
        self.assertIsNone(gateway.parse_hal("Dis [HAL] x"))

    def test_off_does_nothing(self):
        gateway.OPTIONS["spontaneous_speech"] = False
        text, _ = self.hal()
        self.assertEqual(text, gateway.T["hal_off"])
        self.assertEqual(self.claude_calls, [])
        self.assertEqual(self.spoken, [])

    def test_on_speaks_once_then_limit(self):
        text, done = self.hal()
        self.assertTrue(done.wait(2))
        self.assertEqual(text, self.answer[0])
        self.assertEqual(len(self.claude_calls), 1)
        self.assertIn("La porte du garage", self.claude_calls[0])
        self.assertEqual(self.spoken[0][0], [self.SAT])  # the only satellite found
        item = gateway.HISTORY.items[-1]
        self.assertEqual((item["source"], item["assistant"]), ("hal", self.answer[0]))
        self.assertIn(gateway.T["recent_event"], gateway.recent_exchanges())
        text, _ = self.hal()  # limit: 1 per hour
        self.assertEqual(text, gateway.T["hal_skipped"].format(reason=gateway.T["hal_reason_limit"]))
        self.assertEqual(len(self.claude_calls), 1)

    def test_limit_survives_a_restart(self):
        text, done = self.hal()
        self.assertTrue(done.wait(2))
        # Restart (changing an option restarts the app): the limit is taken back from the history
        gateway.SPEAK_LIMIT = gateway.SpeakLimit()
        gateway.SPEAK_LIMIT.restore(gateway.HISTORY.since(0, 100_000), time.time())
        text, _ = self.hal()
        self.assertEqual(text, gateway.T["hal_skipped"].format(reason=gateway.T["hal_reason_limit"]))
        self.assertEqual(len(self.claude_calls), 1)

    def test_restore_counts_the_last_hour_only(self):
        now = time.time()
        limit = gateway.SpeakLimit()
        limit.restore([{"source": "hal", "ts": now - 3700}, {"source": "assist", "ts": now - 60},
                       {"source": "hal", "ts": now + 600}], now)
        self.assertTrue(limit.take(now))  # an old speech, a normal request and a future time do not count
        self.assertFalse(limit.take(now))
        limit.restore([{"source": "hal", "ts": now - 60}], now)
        self.assertFalse(limit.take(now))

    def test_failed_answer_not_said_and_not_counted(self):
        self.answer = ("Désolé, Claude n'a pas pu répondre.", True)
        text, _ = self.hal()
        self.assertEqual(text, gateway.T["hal_skipped"].format(reason=gateway.T["hal_reason_failed"]))
        self.assertEqual(self.spoken, [])
        self.answer = ("La machine à laver a fini.", False)
        text, done = self.hal()
        self.assertTrue(done.wait(2))
        self.assertEqual(text, "La machine à laver a fini.")

    def test_quiet_hours(self):
        from datetime import datetime
        gateway.OPTIONS["spontaneous_quiet_hours"] = "22:00-07:00"
        self.assertTrue(gateway.in_quiet_hours(datetime(2026, 12, 4, 23, 30)))
        self.assertTrue(gateway.in_quiet_hours(datetime(2026, 12, 4, 6, 59)))
        self.assertFalse(gateway.in_quiet_hours(datetime(2026, 12, 4, 7, 0)))
        self.assertFalse(gateway.in_quiet_hours(datetime(2026, 12, 4, 12, 0)))
        gateway.OPTIONS["spontaneous_quiet_hours"] = "08:00-12:00"
        self.assertTrue(gateway.in_quiet_hours(datetime(2026, 12, 4, 9, 0)))
        gateway.OPTIONS["spontaneous_quiet_hours"] = "soon"
        with self.assertLogs("voice_agent_bridge", level="WARNING"):
            self.assertFalse(gateway.in_quiet_hours(datetime(2026, 12, 4, 23, 0)))

    def test_quiet_hours_block_before_claude(self):
        gateway.OPTIONS["spontaneous_quiet_hours"] = "00:00-23:59"
        text, _ = self.hal()
        self.assertEqual(text, gateway.T["hal_skipped"].format(reason=gateway.T["hal_reason_quiet"]))
        self.assertEqual(self.claude_calls, [])

    def test_several_satellites_need_a_name(self):
        with mock.patch.object(gateway, "ha_get", lambda path, timeout=10: [
                {"entity_id": self.SAT}, {"entity_id": "assist_satellite.kitchen"}]):
            with self.assertLogs("voice_agent_bridge", level="WARNING"):
                text, _ = self.hal()
            self.assertEqual(text, gateway.T["hal_skipped"].format(reason=gateway.T["hal_reason_satellite"]))
            self.assertEqual(self.claude_calls, [])
            text, done = self.hal(satellites=["assist_satellite.kitchen"])
            self.assertTrue(done.wait(2))
            self.assertEqual(self.spoken[0][0], ["assist_satellite.kitchen"])

    def test_question_listens_statement_announces(self):
        gateway.speak_on(self.SAT, "La porte est ouverte. Je la ferme ?", "porte")
        gateway.speak_on(self.SAT, "La machine a fini.", "machine")
        (p1, b1), (p2, b2) = self.posts
        self.assertEqual(p1, "services/assist_satellite/start_conversation")
        self.assertEqual(b1["start_message"], "La porte est ouverte. Je la ferme ?")
        self.assertIn("porte", b1["extra_system_prompt"])
        self.assertEqual((p2, b2), ("services/assist_satellite/announce",
                                    {"entity_id": self.SAT, "message": "La machine a fini."}))

    def test_state_sensor(self):
        gateway.publish_hal_state()
        gateway.OPTIONS["spontaneous_speech"] = False
        gateway.publish_hal_state()
        self.assertEqual([(p, b["state"]) for p, b in self.posts],
                         [("states/binary_sensor.voice_agent_bridge_hal", "on"),
                          ("states/binary_sensor.voice_agent_bridge_hal", "off")])

    def test_http_marker_with_option_off(self):
        gateway.OPTIONS["spontaneous_speech"] = False
        with LocalServer() as srv:
            code, body = srv.post("/v1/chat/completions",
                                  {"model": "claude", "messages": [{"role": "user", "content": "[HAL] test"}]})
        self.assertEqual(code, 200)
        self.assertEqual(body["choices"][0]["message"]["content"], gateway.T["hal_off"])
        self.assertEqual(self.claude_calls, [])

    def test_messages_exist_in_both_languages(self):
        import prompts
        keys = [k for k in prompts.TEXT["en"] if k.startswith("hal_")] + ["recent_event"]
        for lang in ("en", "fr"):
            for key in keys:
                self.assertTrue(prompts.TEXT[lang].get(key), (lang, key))
        self.assertIn("{event}", prompts.TEXT["fr"]["hal_request"])


class TimeTests(unittest.TestCase):
    """Times read in UTC from the tools must be said in local time (15:42 UTC is 16:42 in Brussels)."""

    def test_header_gives_the_utc_offset(self):
        from datetime import datetime, timedelta, timezone
        winter = datetime(2026, 12, 4, 10, 8, tzinfo=timezone(timedelta(hours=1), "CET"))
        self.assertEqual(gateway.local_now_header(winter), "[2026-12-04 10:08 CET, UTC+01:00]")
        summer = datetime(2026, 7, 1, 9, 5, tzinfo=timezone(timedelta(hours=2), "CEST"))
        self.assertEqual(gateway.local_now_header(summer), "[2026-07-01 09:05 CEST, UTC+02:00]")
        west = datetime(2026, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=-5, minutes=-30)))
        self.assertTrue(gateway.local_now_header(west).endswith("UTC-05:30]"))
        self.assertRegex(gateway.build_prompt("x", "", []).splitlines()[0], r"UTC[+-]\d\d:\d\d\]$")

    def test_rule_in_the_system_prompt(self):
        import prompts
        with mock.patch.dict(os.environ, {"TZ": "Europe/Brussels"}):
            prompt = gateway.system_prompt()
            self.assertIn(gateway.T["time_rule"].format(tz="Europe/Brussels"), prompt)
            saved = gateway.OPTIONS["read_only"]
            gateway.OPTIONS["read_only"] = True
            try:
                self.assertIn("Europe/Brussels", gateway.system_prompt())
            finally:
                gateway.OPTIONS["read_only"] = saved
        for lang in ("en", "fr"):
            self.assertIn("{tz}", prompts.TEXT[lang]["time_rule"])
            self.assertIn("UTC", prompts.TEXT[lang]["time_rule"])


class OutwardTests(unittest.TestCase):
    """One gate for every write to the outside; Speak first runs Claude with reading tools only."""

    def setUp(self):
        self.saved = dict(gateway.OPTIONS)
        gateway.OPTIONS.update({"memory": True, "web_search": True, "tool_search": True})

    def tearDown(self):
        gateway.OPTIONS.clear()
        gateway.OPTIONS.update(self.saved)

    @staticmethod
    def allowed(cmd):
        i = cmd.index("--allowedTools") + 1
        out = []
        while i < len(cmd) and not cmd[i].startswith("--"):
            out.append(cmd[i])
            i += 1
        return out

    def test_normal_request_gets_every_tool(self):
        allowed = self.allowed(gateway.claude_command("p", None, Path("mcp.json")))
        self.assertIn("mcp__homeassistant", allowed)
        self.assertIn("mcp__memory", allowed)

    def test_read_only_request_gets_reading_tools_only(self):
        allowed = self.allowed(gateway.claude_command("p", None, Path("mcp.json"), read_only=True))
        self.assertNotIn("mcp__homeassistant", allowed)
        self.assertNotIn("mcp__memory", allowed)
        self.assertIn(HA + "ha_get_state", allowed)
        self.assertIn(HA + "ha_search", allowed)
        for tool in ("ha_call_service", "ha_bulk_control", "ha_config_set_automation", "ha_remove_entity",
                     "ha_restart", "ha_manage_backup", "ha_set_entity", "ha_get_camera_image"):
            self.assertNotIn(HA + tool, allowed)
        self.assertEqual([t for t in allowed if t.startswith("mcp__memory")],
                         ["mcp__memory__list_memories", "mcp__memory__search_history"])
        for tool in allowed:
            if tool.startswith(HA):
                self.assertTrue(gateway.is_read_only_tool(tool), tool)

    def test_read_only_reaches_the_runner(self):
        seen = []

        def runner(prompt, resume, mcp_config, on_text, read_only=False):
            seen.append(read_only)
            run = gateway.Run()
            for ev in SUCCESS:
                run.feed(ev, on_text, {})
            run.returncode, run.stderr = 0, ""
            return run

        gateway.run_claude("p", None, Path("mcp.json"), lambda _: None, runner=runner, read_only=True)
        gateway.run_claude("p", None, Path("mcp.json"), lambda _: None, runner=runner)
        self.assertEqual(seen, [True, False])

    @staticmethod
    def config_of(cmd):
        return Path(cmd[cmd.index("--mcp-config") + 1])

    def test_read_only_request_uses_the_readonly_address(self):
        url = "http://127.0.0.1:9583/mcp-secret"
        path = gateway.write_mcp_config(url)
        normal = json.loads(path.read_text())["mcpServers"]
        self.assertEqual(normal["homeassistant"]["url"], url)
        # A normal request keeps the normal address
        self.assertEqual(self.config_of(gateway.claude_command("p", None, path)), path)
        # Speak first: the same server and secret path, plus /readonly; nothing else changes
        cmd = gateway.claude_command("p", None, path, read_only=True)
        read_path = self.config_of(cmd)
        self.assertNotEqual(read_path, path)
        read = json.loads(read_path.read_text())["mcpServers"]
        self.assertEqual(read["homeassistant"], {"type": "http", "url": url + "/readonly"})
        self.assertEqual(read["memory"], normal["memory"])
        self.assertEqual(json.loads(gateway.write_mcp_config(url + "/").read_text())["mcpServers"]
                         ["homeassistant"]["url"], url + "/")
        self.assertEqual(json.loads(read_path.read_text())["mcpServers"]["homeassistant"]["url"],
                         url + "/readonly")
        # The closed list of tools stays, on top of the /readonly address
        self.assertNotIn("mcp__homeassistant", self.allowed(cmd))

    def test_no_home_assistant_no_readonly_server(self):
        path = gateway.write_mcp_config(None)
        read = json.loads(path.with_name(gateway.READ_MCP_CONFIG).read_text())["mcpServers"]
        self.assertNotIn("homeassistant", read)

    def test_one_place_writes_to_home_assistant(self):
        source = (ADDON / "gateway.py").read_text(encoding="utf-8")
        self.assertEqual(source.count('method="POST"'), 1)  # inside outward() only
        self.assertEqual(source.count('"mcp__homeassistant"'), 1)  # every HA tool comes from outward()
        self.assertEqual(source.count("urllib.request.urlopen(req"), 2)  # outward() write, ha_get() read
        with self.assertRaises(ValueError):
            gateway.outward("mqtt", "x")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SUPERVISOR_TOKEN", None)
            self.assertEqual(gateway.outward("ha", "services/logbook/log", {}), "no Home Assistant access")


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    unittest.main(verbosity=2)
