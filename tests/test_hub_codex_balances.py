"""Cuota de la suscripción con datos sintéticos. No se abren sesiones ni ejecutan proveedores."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from hub import config, db, provider_balances as balances


class CodexBalancesTest(unittest.TestCase):
    NOW = 1_800_000_000

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.home / "sessions" / "2027" / "01" / "15"
        self.folder.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(self.home)}))
        self.enterContext(patch.object(config, "IS_CLOUD", False))
        self.prefs = {"llm_provider": "smart", "chatgpt_enabled": True}
        self.enterContext(patch.object(db, "get_settings", return_value=self.prefs))
        self.clock = self.enterContext(patch.object(balances.time, "time", return_value=self.NOW))
        self.enterContext(patch.object(balances, "_cache", None))
        self.enterContext(patch.object(balances, "_cache_at", 0.0))
        self.enterContext(patch.object(balances, "_codex_saved", None))
        self.enterContext(patch.object(balances, "_agy_usage", return_value={
            "status": "ok", "message": "", "claude_google": {"windows": []},
            "gemini": {"provider": "Google Gemini", "status": "ok", "windows": [{"remaining_percent": 88}]},
        }))
        self.enterContext(patch.object(balances.subprocess, "Popen", side_effect=AssertionError("CLI no permitida")))

    def event(self, used=25, weekly=40, *, age=10, limit_id="codex", event_type="token_count"):
        stamp = datetime.fromtimestamp(self.NOW - age, timezone.utc).isoformat().replace("+00:00", "Z")
        return json.dumps({
            "timestamp": stamp, "type": "event_msg",
            "payload": {"type": event_type, "info": {"extra": "dato privado de prueba"}, "rate_limits": {
                "limit_id": limit_id, "plan_type": "plus",
                "primary": {"used_percent": used, "window_minutes": 300, "resets_at": self.NOW + 5},
                "secondary": {"used_percent": weekly, "window_minutes": 10080, "resets_at": self.NOW + 10000},
            }},
        })

    def write(self, *events, name="a", modified=None):
        path = self.folder / f"rollout-{name}.jsonl"
        path.write_text("\n".join(events) + "\n", encoding="utf8")
        os.utime(path, (self.NOW, self.NOW if modified is None else modified))

    def test_separate_balances_without_private_event_content(self):
        self.write(self.event())
        data = balances.get_provider_balances()
        account = data["chatgpt"]
        self.assertEqual(account["status"], "ok")
        self.assertEqual(account["plan"], "ChatGPT Plus")
        self.assertEqual([w["remaining_percent"] for w in account["windows"]], [75, 60])
        self.assertEqual([w["window_minutes"] for w in account["windows"]], [300, 10080])
        self.assertEqual(balances.min_remaining("gemini"), 88)
        self.assertEqual(balances.min_remaining("chatgpt"), 60)
        self.assertNotIn("dato privado", json.dumps(data))

    def test_no_records_or_expired_telemetry_is_unknown_not_zero(self):
        self.assertIsNone(balances.min_remaining("chatgpt"))
        self.write(self.event(100, age=balances._CODEX_MAX_AGE), self.event(100, age=-5),
                   self.event(100, event_type="user_message"), self.event(100, limit_id="not-codex"))
        account = balances.get_provider_balances(force=True)["chatgpt"]
        self.assertEqual(account["status"], "unavailable")
        self.assertEqual(account["windows"], [])
        self.assertFalse(balances.codex_quota_exhausted())

    def test_newest_measurement_wins_over_mtime_and_a_truncated_write(self):
        self.write(self.event(85, 87, age=40), name="touched-later")
        self.write("x" * 600000, self.event(15, 10), '{"type":', name="current", modified=self.NOW - 10)
        self.assertEqual(balances.min_remaining("chatgpt"), 85)

    def test_temporary_cache_refresh_and_window_reset(self):
        self.write(self.event(99.9, 24))
        self.assertFalse(balances.codex_quota_exhausted())
        self.write(self.event(100, 25))
        self.assertFalse(balances.codex_quota_exhausted())
        balances.get_provider_balances(force=True)
        self.assertTrue(balances.codex_quota_exhausted())
        self.clock.return_value = self.NOW + 5
        self.assertFalse(balances.codex_quota_exhausted())
        self.assertEqual(balances.min_remaining("chatgpt"), 75)

    def test_invalid_or_unknown_windows_never_block_the_router(self):
        self.write(self.event(True, "100"))
        self.assertIsNone(balances.min_remaining("chatgpt"))
        self.assertFalse(balances.codex_quota_exhausted())
        self.write(self.event(-2, 100))
        self.assertEqual(len(balances.get_provider_balances(force=True)["chatgpt"]["windows"]), 1)
        self.assertTrue(balances.codex_quota_exhausted())

    def test_opt_out_and_cloud_skip_local_lookup_even_with_cached_quota(self):
        self.write(self.event())
        self.assertEqual(balances.min_remaining("chatgpt"), 60)
        with patch.object(balances, "_codex_sample", side_effect=AssertionError("Lectura no permitida")):
            self.prefs["chatgpt_enabled"] = False
            self.assertIsNone(balances.min_remaining("chatgpt"))
            self.prefs.update(llm_provider="google_hybrid", chatgpt_enabled=True)
            self.assertIsNone(balances.min_remaining("chatgpt"))
            self.prefs["llm_provider"] = "smart"
            with patch.object(config, "IS_CLOUD", True):
                self.assertIsNone(balances.min_remaining("chatgpt"))
                self.assertFalse(balances.codex_quota_exhausted())
