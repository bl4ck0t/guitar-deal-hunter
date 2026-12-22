"""Pruebas del enrutamiento con proveedores simulados y sin usar sesiones reales."""
import io
import json
import os
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import hub
from hub import config, db, provider_balances, ranker


class SmartRouterTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {"llm_provider": "smart", "chatgpt_enabled": True, "prefer_claude_via_google": True}
        self.enterContext(patch.dict(os.environ, {"GEMINI_API_KEY": ""}))
        self.enterContext(patch.object(config, "IS_CLOUD", False))
        self.enterContext(patch.object(db, "get_settings", return_value=self.cfg))
        self.use = self.enterContext(patch.object(db, "note_ai_use"))
        for name in ("_codex_retry_at", "_claude_retry_at", "_gemini_retry_at"):
            self.enterContext(patch.object(ranker, name, 0.0))
        self.enterContext(patch.object(ranker, "_claude_limits", {}))
        self.enterContext(patch.object(ranker, "claude_path", return_value="claude"))
        self.cli = self.enterContext(patch.object(ranker, "_call_claude", return_value={"result": "Claude"}))
        self.enterContext(patch.object(ranker, "stopping", Mock(is_set=Mock(return_value=False))))
        self.codex = self.enterContext(patch.object(ranker, "_call_codex", return_value={
            "_provider": "chatgpt", "_model": "gpt-demo", "result": "respuesta de prueba",
        }))
        self.quota = self.enterContext(patch.object(provider_balances, "codex_quota_exhausted", return_value=False))
        self.claude = self.enterContext(patch.object(ranker, "_claude_3p_healthy", return_value=True))
        self.google = self.enterContext(patch.object(ranker, "_call_agy", return_value={"result": "Google"}))
        self.api = self.enterContext(patch.object(ranker, "_call_gemini_api", return_value={"result": "API"}))
        self.bridge = self.enterContext(patch.object(hub, "ai_bridge", create=True))
        self.bridge.try_remote.return_value = None
        self.addCleanup(setattr, ranker._call_context, "label", None)

    def call(self, task, **kwargs):
        return ranker._call("ejemplo", model="gemini-helium-high", system="instrucciones", task=task, **kwargs)

    def test_smart_prefers_codex_for_analysis_and_labels_before_emitting(self):
        for task in ("final", "identify", "verify", "ask", "explain", "reco"):
            with self.subTest(task):
                chunks = []
                out = self.call(task, images=True, thinking=True,
                                on_text=lambda x: chunks.append((ranker.current_provider_label(), x)))
                self.assertEqual(out["_provider"], "chatgpt")
                self.assertEqual(chunks, [("ChatGPT · gpt-demo", "respuesta de prueba")])
                self.assertTrue(self.codex.call_args.kwargs["images"])
        self.google.assert_not_called()
        self.claude.assert_not_called()
        self.bridge.try_remote.assert_not_called()

    def test_quick_and_photo_work_use_google_then_chatgpt_if_needed(self):
        for task in ("quick", "observe", "cover", "parse", "count"):
            self.assertEqual(self.call(task)["result"], "Google")
        self.codex.assert_not_called()
        self.google.side_effect = ranker.ClaudeError("429")
        self.assertEqual(self.call("quick")["_provider"], "chatgpt")
        self.codex.assert_called_once()

    def test_quota_and_errors_switch_to_claude_or_gemini_without_repeated_attempts(self):
        self.quota.return_value = True
        self.call("final", thinking=True)
        self.assertTrue(self.google.call_args.kwargs["model"].startswith("claude-opus"))
        self.codex.assert_not_called()
        self.quota.return_value = False
        self.claude.return_value = False
        self.codex.side_effect = ranker.ClaudeError("Cuota de ChatGPT agotada temporalmente")
        for _ in range(2):
            self.call("final")
            self.assertTrue(ranker.current_provider_label().startswith("Google"))
        self.codex.assert_called_once()

    def test_no_paid_key_fallback_on_desktop_smart(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "ejemplo"}), patch.object(ranker, "agy_path", return_value=None):
            self.call("ask")
            self.google.side_effect = ranker.ClaudeError("No encontré Antigravity CLI")
            self.call("quick")
        self.assertEqual(self.codex.call_count, 2)
        self.api.assert_not_called()

    def test_without_both_choices_never_reads_codex_or_uses_it(self):
        for mode, enabled in (("google", True), ("google_hybrid", True), ("smart", False), ("smart", "true")):
            self.cfg.update(llm_provider=mode, chatgpt_enabled=enabled)
            self.call("ask")
        self.codex.assert_not_called()
        self.quota.assert_not_called()

    def test_three_plans_each_agent_has_its_first_choice(self):
        self.cfg["claude_enabled"] = True
        first = {"Claude": ("verify", "look", "explain"), "respuesta de prueba": ("final", "identify", "ask", "reco"),
                 "Google": ("quick", "cover", "observe", "observer", "parse", "count", "research", "price", "seller_msg", "ping")}
        for answer, tasks in first.items():
            for task in tasks:
                self.assertEqual(self.call(task)["result"], answer, task)
        self.assertEqual(set(ranker.PLAN), {t for ts in first.values() for t in ts})

    def test_spent_google_is_tried_once_and_bulk_goes_to_the_cheap_claude(self):
        self.cfg["claude_enabled"] = True
        self.google.side_effect = ranker.ClaudeError("Individual quota reached. Resets in 94h")
        for _ in range(3):
            self.call("quick")
            self.assertEqual(self.cli.call_args.kwargs["model"], "haiku")
        self.google.assert_called_once()
        self.call("research", tools="WebSearch")
        self.assertEqual((self.cli.call_args.kwargs["model"], self.cli.call_args.kwargs["tools"]), ("haiku", "WebSearch"))
        self.call("count", images=True)
        self.assertEqual(self.cli.call_args.kwargs["model"], "sonnet")
        self.codex.assert_not_called()

    def test_use_is_noted_with_the_hidden_web_queries(self):
        self.cfg["claude_enabled"] = True
        self.cli.return_value = {"result": "x", "usage": {"input_tokens": 5, "output_tokens": 1},
                                 "modelUsage": {"haiku": {"inputTokens": 900, "cacheReadInputTokens": 100, "outputTokens": 40, "costUSD": 0.1}}}
        self.call("verify")
        self.use.assert_called_with("verify", "claude", 1000, 40)
        self.cli.return_value = {"result": "x", "usage": {"input_tokens": 5, "cache_read_input_tokens": 2, "output_tokens": 1}}
        self.call("verify")
        self.use.assert_called_with("verify", "claude", 7, 1)

    def test_low_or_spent_claude_is_kept_for_last(self):
        self.cfg["claude_enabled"] = True
        week = {"status": "allowed_warning", "resetsAt": ranker.time.time() + 9999, "utilization": 0.8}
        ranker._claude_limits["seven_day"] = week
        self.call("verify")
        self.cli.assert_not_called()
        self.assertEqual(provider_balances._claude_status()[0]["windows"][0]["remaining_percent"], 20)
        self.codex.side_effect = self.google.side_effect = ranker.ClaudeError("429")
        self.assertEqual(self.call("verify")["result"], "Claude")
        week["status"] = "rejected"
        with self.assertRaisesRegex(ranker.ClaudeError, "Todos los modelos"):
            self.call("verify")
        self.cli.assert_called_once()
        week["resetsAt"] = 1
        self.assertEqual(self.call("verify")["result"], "Claude")

    def test_claude_limit_pauses_it_and_the_phone_never_reaches_google(self):
        self.cfg["claude_enabled"] = True
        self.cli.side_effect = ranker.ClaudeError("You've hit your weekly limit")
        for _ in range(2):
            self.assertEqual(self.call("verify")["_provider"], "chatgpt")
        self.cli.assert_called_once()
        self.codex.side_effect = ranker.ClaudeError("429")
        with self.assertRaises(ranker.ClaudeError):
            self.call("ask", only=("gpt", "claude"))
        self.google.assert_not_called()

    def test_no_replay_after_partial_output_or_cancel(self):
        def fail(*args, **kwargs):
            kwargs["on_text"]("primera parte")
            raise ranker.ClaudeError("429")

        self.google.side_effect = fail
        chunks = []
        with self.assertRaisesRegex(ranker.ClaudeError, "429"):
            self.call("quick", on_text=chunks.append)
        self.assertEqual(chunks, ["primera parte"])
        ranker.stopping.is_set.return_value = True
        with self.assertRaisesRegex(ranker.ClaudeError, "Detenido"):
            self.call("final")
        self.codex.assert_not_called()

    def test_research_cannot_fall_back_to_a_model_without_search(self):
        self.google.side_effect = ranker.ClaudeError("429")
        with self.assertRaises(ranker.ClaudeError):
            self.call("research", tools="WebSearch")
        self.codex.assert_not_called()

    def test_cloud_uses_the_bridge_then_gemini_without_running_a_local_cli(self):
        with patch.object(config, "IS_CLOUD", True), patch.dict(os.environ, {"GEMINI_API_KEY": "ejemplo"}):
            self.bridge.try_remote.return_value = {"result": "del PC", "_model": "ChatGPT · Codex automático"}
            chunks = []
            self.call("ask", on_text=chunks.append)
            self.assertEqual(chunks, ["del PC"])
            self.assertEqual(ranker.current_provider_label(), "ChatGPT · Codex automático")
            self.api.assert_not_called()
            self.bridge.try_remote.return_value = None
            self.assertEqual(self.call("ask")["result"], "API")
        self.google.assert_not_called()
        self.codex.assert_not_called()


class CodexBoundaryTest(unittest.TestCase):
    def test_explicit_local_opt_in_and_strict_boolean_settings(self):
        self.assertFalse(config.DEFAULT_SETTINGS["chatgpt_enabled"])
        self.assertFalse(config.DEFAULT_SETTINGS["cloud_ai_bridge"])
        self.assertFalse(config.DEFAULT_SETTINGS["mobile_refresh_enabled"])
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        with patch.object(db, "conn", return_value=conn), patch.object(db, "_commit"):
            saved = db.update_settings({
                "llm_provider": "smart", "chatgpt_enabled": True, "cloud_ai_bridge": "true", "mobile_refresh_enabled": 1,
            })
        self.assertEqual(saved["llm_provider"], "smart")
        self.assertTrue(saved["chatgpt_enabled"])
        self.assertFalse(saved["cloud_ai_bridge"])
        self.assertFalse(saved["mobile_refresh_enabled"])

    def test_rejects_sessions_using_api_keys(self):
        with patch.object(config, "IS_CLOUD", False), patch.object(ranker, "codex_path", return_value="mock"), \
                patch.object(ranker.subprocess, "run", return_value=Mock(returncode=0, stdout="Logged in using an API key", stderr="")), \
                patch.object(ranker.subprocess, "Popen") as execute:
            with self.assertRaisesRegex(ranker.ClaudeError, "sesión"):
                ranker._call_codex("ejemplo", model="", system="prueba")
            execute.assert_not_called()

    def test_sandbox_flags_model_and_schema_with_a_fake_process(self):
        def execute(cmd, **kwargs):
            self.assertIn("--ignore-user-config", cmd)
            self.assertIn("--ephemeral", cmd)
            self.assertIn("--no-subagents", cmd)
            self.assertIn('web_search="disabled"', cmd)
            self.assertEqual(cmd[cmd.index("--sandbox") + 1], "read-only")
            disabled = {cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--disable"}
            self.assertTrue({"shell_tool", "unified_exec", "apps", "computer_use", "plugins"} <= disabled)
            self.assertFalse({"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "DATABASE_URL"} & kwargs["env"].keys())
            schema = json.loads(Path(cmd[cmd.index("--output-schema") + 1]).read_text(encoding="utf8"))
            self.assertFalse(schema["additionalProperties"])
            self.assertFalse(schema["properties"]["picks"]["items"]["additionalProperties"])
            Path(cmd[cmd.index("--output-last-message") + 1]).write_text('{"answer":"ok","picks":[]}', encoding="utf8")
            return Mock(returncode=0, stdin=io.StringIO(), stdout=['{"type":"turn.started","model":"gpt-prueba"}'])

        with (
            patch.object(config, "IS_CLOUD", False),
            patch.dict(os.environ, {"OPENAI_API_KEY": "fake", "CODEX_API_KEY": "fake", "CODEX_ACCESS_TOKEN": "fake",
                                    "DATABASE_URL": "fake", "GUITAR_HUB_CODEX_MODEL": ""}),
            patch.object(ranker, "codex_path", return_value="mock"),
            patch.object(ranker, "codex_status", return_value={"connected": True}),
            patch.object(ranker.subprocess, "Popen", side_effect=execute),
        ):
            out = ranker._call_codex("ejemplo", model="", system="s", schema=ranker.ASK_SCHEMA)
            self.assertEqual(out["structured_output"]["answer"], "ok")
            self.assertEqual(out["_model"], "gpt-prueba")
            self.assertNotIn("additionalProperties", ranker.ASK_SCHEMA)
