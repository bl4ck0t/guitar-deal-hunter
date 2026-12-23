"""Cuota de ChatGPT con una CLI simulada. No se abren sesiones ni se ejecutan proveedores."""
import json
import os
import unittest
from unittest.mock import Mock, patch

from hub import config, db, provider_balances as balances, ranker

NOW = 1_800_000_000
REAL_READ = balances._codex_read


def limits(used=25, weekly=40, **extra):
    return {"planType": "plus", "primary": {"usedPercent": used, "windowDurationMins": 300, "resetsAt": NOW + 900},
            "secondary": {"usedPercent": weekly, "windowDurationMins": 10080, "resetsAt": NOW + 100_000}, **extra}


class CodexBalancesTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(config, "IS_CLOUD", False))
        self.prefs = {"llm_provider": "smart", "chatgpt_enabled": True}
        self.enterContext(patch.object(db, "get_settings", return_value=self.prefs))
        self.clock = self.enterContext(patch.object(balances.time, "time", return_value=NOW))
        self.enterContext(patch.object(balances, "_cache", None))
        self.enterContext(patch.object(balances, "_cache_at", 0.0))
        self.enterContext(patch.object(balances, "_codex_saved", None))
        self.enterContext(patch.object(balances, "_agy_usage", return_value={
            "status": "ok", "message": "", "claude_google": {"windows": []},
            "gemini": {"provider": "Google Gemini", "status": "ok", "windows": [{"remaining_percent": 88}]},
        }))
        self.enterContext(patch.object(balances.subprocess, "Popen", side_effect=AssertionError("CLI no permitida")))
        self.read = self.enterContext(patch.object(balances, "_codex_read", return_value=limits()))

    def test_asks_the_cli_only_for_the_limits_and_closes_it(self):
        proc = Mock(stdout=iter(["aviso suelto\n", '{"id":0,"result":{}}\n', '{"method":"otra/cosa"}\n',
                                 json.dumps({"id": 1, "result": {"rateLimits": limits(), "cuenta": "dato privado"}}) + "\n"]))
        with (patch.object(balances.subprocess, "Popen", return_value=proc) as run, patch.object(ranker, "codex_path", return_value="codex"),
              patch.dict(os.environ, {"OPENAI_API_KEY": "falsa"})):
            got = REAL_READ()
        self.assertEqual(got, limits())
        self.assertEqual(run.call_args.args[0], ["codex", "app-server"])
        self.assertNotIn("OPENAI_API_KEY", run.call_args.kwargs["env"])
        sent = [json.loads(c.args[0]) for c in proc.stdin.write.call_args_list]
        self.assertEqual([m["method"] for m in sent], ["initialize", "initialized", "account/rateLimits/read"])
        self.assertNotIn("guitar", json.dumps(sent).lower())  # a los servidores ajenos no se les dice qué app es
        proc.kill.assert_called()

    def test_shows_the_plan_and_what_is_left(self):
        account = balances.get_provider_balances()["chatgpt"]
        self.assertEqual((account["status"], account["plan"]), ("ok", "ChatGPT Plus"))
        self.assertEqual([(w["remaining_percent"], w["window_minutes"]) for w in account["windows"]], [(75, 300), (60, 10080)])
        self.assertEqual((balances.min_remaining("gemini"), balances.min_remaining("chatgpt")), (88, 60))

    def test_no_answer_is_unknown_not_zero(self):
        self.read.return_value = None
        self.assertIsNone(balances.min_remaining("chatgpt"))
        self.assertEqual(balances.get_provider_balances()["chatgpt"]["status"], "unavailable")
        self.assertFalse(balances.codex_quota_exhausted())

    def test_asks_every_five_minutes_and_keeps_the_last_answer_if_the_cli_fails(self):
        for _ in range(5):
            self.assertEqual(balances.min_remaining("chatgpt"), 60)
        self.read.assert_called_once()
        balances.get_provider_balances(force=True)
        self.read.assert_called_once()  # recién preguntado: ni el botón la repite
        self.clock.return_value = NOW + 20
        self.read.return_value = limits(100, 50)
        balances.get_provider_balances(force=True)
        self.assertTrue(balances.codex_quota_exhausted())
        self.read.return_value = None
        self.clock.return_value = NOW + 400
        self.assertTrue(balances.codex_quota_exhausted())
        self.clock.return_value = NOW + 901  # se renovó la ventana de 5 horas
        self.assertFalse(balances.codex_quota_exhausted())
        self.assertEqual(balances.min_remaining("chatgpt"), 50)
        self.clock.return_value = NOW + 20 + balances._CODEX_MAX_AGE
        self.assertIsNone(balances.min_remaining("chatgpt"))

    def test_invalid_or_rounded_windows_never_block_the_router(self):
        for bad in (limits(True, "100"), limits(99.9, 24), limits(-2, 24), {"primary": None}, {}):
            with patch.object(balances, "_codex_saved", None):
                self.read.return_value = bad
                self.assertFalse(balances.codex_quota_exhausted(), bad)

    def test_opt_out_and_cloud_never_ask(self):
        self.assertEqual(balances.min_remaining("chatgpt"), 60)
        self.read.side_effect = AssertionError("Lectura no permitida")
        self.prefs["chatgpt_enabled"] = False
        self.assertIsNone(balances.min_remaining("chatgpt"))
        self.prefs.update(llm_provider="google_hybrid", chatgpt_enabled=True)
        self.assertIsNone(balances.min_remaining("chatgpt"))
        self.prefs["llm_provider"] = "smart"
        with patch.object(config, "IS_CLOUD", True):
            self.assertIsNone(balances.min_remaining("chatgpt"))
            self.assertFalse(balances.codex_quota_exhausted())


if __name__ == "__main__":
    unittest.main()
