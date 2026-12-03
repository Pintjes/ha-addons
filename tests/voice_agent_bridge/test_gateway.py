"""Tests of Voice Agent Bridge error handling (no Claude, no Home Assistant needed).

Run: python tests/voice_agent_bridge/test_gateway.py voice_agent_bridge
"""

import json
import logging
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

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


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    unittest.main(verbosity=2)
