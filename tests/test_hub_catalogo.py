"""El catálogo completo, light o pesado: un solo modelo, sin repetir lo hecho y con pausa cuando se acaba la cuota. Sin IA real."""
import time
import unittest
from unittest.mock import Mock, patch

from hub import catalogo, db, jobs, ranker


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.saved = {}
        self.enterContext(patch.object(catalogo, "state", lambda: dict(self.saved)))
        self.enterContext(patch.object(catalogo, "_set", lambda **k: self.saved.update(k)))
        self.enterContext(patch.object(ranker, "_claude_limits", {}))
        catalogo._tried.clear()

    def test_heavy_uses_one_model_for_every_agent_and_only_while_it_runs(self):
        cfg = {"llm_provider": "smart", "chatgpt_enabled": True}
        with ranker.heavy("opus", "2026-01-01"):
            self.assertEqual({tuple(ranker._steps(t, cfg)) for t in ranker.PLAN}, {(("claude", "claude-opus-5-6"),)})
            self.assertEqual(ranker.redo_since(), "2026-01-01")
        with ranker.heavy(None, "x"):  # light: cada agente con el suyo
            self.assertEqual(ranker._steps("quick", cfg)[0], ("gpt", "luna"))
        self.assertEqual((ranker._steps("vara", cfg)[0], ranker.redo_since()), (("gpt", "astra"), ""))

    def test_what_counts_as_done(self):
        ai = {"at": "2026-12-31T05", "llm": "Claude · Opus 5.6", "verified": True, "analysis": "Texto"}
        done = lambda **k: catalogo._deep({"ai": {**ai, **k}}, "2026-12-31T04", "opus")
        self.assertTrue(done())
        for change in ({"at": "2026-12-31T03"}, {"llm": "ChatGPT · luna"}, {"analysis_old": True}, {"analysis": ""}, {"verified": False}):
            self.assertFalse(done(**change), change)
        self.assertTrue(catalogo._scored({"ai": {"verified": True}}, "z", "light"))  # el light no rehace lo ya visto con fotos

    def test_waits_for_the_quota_and_keeps_a_weekly_reserve(self):
        catalogo.begin("opus")
        since, soon = self.saved["desde"], time.time() + 3000
        for kind, state in (("five_hour", "rejected"), ("seven_day", "allowed_warning")):
            ranker._claude_limits.clear()
            ranker._claude_limits[kind] = {"status": state, "resetsAt": soon}
            with patch.object(catalogo, "_step") as step:
                catalogo.run(Mock())
            step.assert_not_called()
            self.assertEqual((self.saved["estado"], self.saved["vuelve"] > soon, catalogo.resume_due()), ("pausa", True, False), kind)
        ranker._claude_limits.clear()
        self.saved["vuelve"] = 1
        self.assertTrue(catalogo.resume_due())
        with patch.object(catalogo, "_step", side_effect=[True, False]):
            catalogo.run(Mock())
        self.assertEqual((self.saved["estado"], self.saved["desde"]), ("listo", since))  # siguió, no partió de nuevo
        self.assertFalse(catalogo.resume_due())

    def test_stopping_does_not_come_back_by_itself(self):
        catalogo.begin("astra")
        catalogo.stop()
        self.assertFalse(catalogo.resume_due())
        since = self.saved["desde"]
        catalogo.begin("astra")
        self.assertEqual((self.saved["estado"], self.saved["desde"]), ("andando", since))
        catalogo.begin("opus")
        self.assertEqual(self.saved["modo"], "opus")


if __name__ == "__main__":
    unittest.main()
