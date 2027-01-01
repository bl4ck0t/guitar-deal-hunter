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
            self.assertEqual({tuple(ranker._steps(t, cfg)) for t in ranker.PLAN if t != "research"}, {(("claude", "claude-opus-5-6"),)})
            self.assertEqual([p for p, _ in ranker._steps("research", cfg)][-1:] + [m for _, m in ranker._steps("research", cfg)][-1:], ["claude", "haiku"])  # solo copia datos de internet: va con los baratos
            self.assertNotIn(("claude", "claude-opus-5-6"), ranker._steps("research", cfg))
            mine = {"at": "2026-02", "por": "Claude · Opus 5.6"}
            self.assertEqual([ranker.outdated(x) for x in (mine, {**mine, "at": "2025"}, {**mine, "por": "ChatGPT · gpt-6.3-astra"})], [False, True, True])
        with ranker.heavy(None, "x"):  # light: cada agente con el suyo
            self.assertEqual(ranker._steps("quick", cfg)[0], ("gpt", "luna"))
        self.assertEqual((ranker._steps("vara", cfg)[0], ranker.outdated({})), (("gpt", "astra"), False))

    def test_what_counts_as_done(self):
        ai = {"at": "2026-12-31T05", "llm": "Claude · Opus 5.6", "verified": True, "analysis": "Texto"}
        done = lambda **k: catalogo._deep({"ai": {**ai, **k}}, "2026-12-31T04", "opus")
        self.assertTrue(done())
        for change in ({"at": "2026-12-31T03"}, {"llm": "ChatGPT · luna"}, {"analysis": ""}, {"verified": False}):
            self.assertFalse(done(**change), change)
        self.assertTrue(done(analysis_old=True))  # el texto que quedó atrás se reescribe aparte, sin quitarle el turno a las que faltan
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
        with patch.object(catalogo, "_step", side_effect=["sigue", ""]):
            catalogo.run(Mock())
        self.assertEqual((self.saved["estado"], self.saved["desde"]), ("listo", since))  # siguió, no partió de nuevo
        self.assertFalse(catalogo.resume_due())

    def test_important_ones_go_first_and_the_rest_in_small_batches(self):
        rows = {i: {"id": i, "ai_score": s, "ai": {}, "favorite": f} for i, s, f in [("fav", 20, 1), ("top", 80, 0), *[(f"r{n}", 30, 0) for n in range(100)]]}
        made = []

        def ranked(_log, ids):
            made.append(("puntaje", len(ids), "fav" in ids))
            for i in ids:
                rows[i]["ai"] = {"at": "z", "llm": "Claude · Opus 5.6"}
            return {"ranked": len(ids)}

        def looked(_log, part, lean):
            made.append(("fotos", len(part), any(l["id"] == "fav" for l in part)))
            for l in part:
                l["ai"].update(verified=True, at="z", llm="Claude · Opus 5.6")

        self.enterContext(patch.object(catalogo.portero, "clean"))
        jobs_ = Mock(rank_pending=ranked, verify_listings=looked, explain_one=lambda i, **_: rows[i]["ai"].update(analysis="Texto"))
        team = Mock(guarded=lambda fn, *_: fn)
        with patch.object(catalogo, "_rows", lambda: list(rows.values())), patch.object(catalogo, "_models", return_value=0), patch.object(db, "get_listing", rows.get), patch.object(db, "update_listing", lambda i, ai: rows[i].update(ai=ai)):
            go = lambda: catalogo._step(Mock(), "opus", "a", {"puntuadas": 0, "a_fondo": 0}, jobs_, team)
            self.assertEqual([go() for _ in range(4)], ["sigue", "sigue", "sigue", "descansa"])
            self.assertEqual(made, [("puntaje", 2, True), ("fotos", 2, True)])  # solo las importantes, y completas
            self.assertEqual(go(), "descansa")
            self.assertEqual(made[2:], [("puntaje", catalogo.SOME, False), ("fotos", catalogo.GROUP, False)])
            turns = 0
            while go():
                turns += 1
            self.assertEqual((turns, all(catalogo._deep(l, "a", "opus") for l in rows.values())), (12, True))

    def test_nonstop_skips_the_rest_but_not_the_quota(self):
        catalogo.begin("opus")
        catalogo._pause(catalogo.RESTING, 9e12)
        self.assertFalse(catalogo.resume_due())
        catalogo.pace(True)
        self.assertTrue(catalogo.resume_due())
        with patch.object(catalogo, "_quota", return_value=None), patch.object(catalogo, "_step", side_effect=["descansa", "descansa", ""]) as step:
            catalogo.run(Mock())
        self.assertEqual((step.call_count, catalogo.state()["estado"]), (3, "listo"))
        catalogo._pause("Se acabó la cuota de Claude de este rato.", 9e12)
        catalogo.pace(True)
        self.assertFalse(catalogo.resume_due())
        catalogo._set(estado="andando")
        catalogo.pace(False)
        with patch.object(catalogo, "_quota", return_value=None), patch.object(catalogo, "_step", return_value="descansa") as step:
            catalogo.run(Mock())
        self.assertEqual((step.call_count, catalogo.state()["motivo"]), (1, catalogo.RESTING))

    def test_when_finished_only_new_ones_are_studied_and_nothing_is_repeated(self):
        full = {"at": "2026-12-31T06", "llm": "Claude · Opus 5.6", "verified": True, "analysis": "Texto"}
        rows = {i: {"id": i, "ai_score": 30, "ai": ai, "first_seen": seen} for i, ai, seen in [
            ("lista", dict(full), "2026-12-01"), ("fallida", {}, "2026-12-01"), ("nueva", {}, "2027-01-03")]}
        self.saved.update(modo="opus", desde="2026-12-31T05", estado="listo", termino="2027-01-02", corrido=True, modelos=True, importantes=True)
        seen = []

        def ranked(_log, ids):
            for i in ids:
                rows[i]["ai"] = {"at": "2027-01-03", "llm": "Claude · Opus 5.6"}
            return {"ranked": len(ids)}

        def looked(_log, part, lean):
            seen.extend(l["id"] for l in part)
            for l in part:
                l["ai"].update(verified=True)

        for target, name, value in [(catalogo, "_rows", lambda: list(rows.values())), (db, "get_listing", rows.get), (db, "update_listing", lambda i, ai: rows[i].update(ai=ai)),
                                    (catalogo.portero, "clean", Mock()), (jobs, "rank_pending", ranked), (jobs, "verify_listings", looked), (catalogo, "_looked", 0.0),
                                    (catalogo, "_quota", lambda _m: None), (jobs, "explain_one", lambda i, **_: rows[i]["ai"].update(analysis="Texto"))]:
            self.enterContext(patch.object(target, name, value))
        models = self.enterContext(patch.object(catalogo, "_models"))
        self.assertTrue(catalogo.resume_due())
        catalogo.run(Mock())
        self.assertEqual((seen, self.saved["estado"], self.saved["termino"]), (["nueva"], "listo", "2027-01-02"))
        models.assert_not_called()
        # Si después la revisa el piloto con otro modelo o cambia su precio, no vuelve a la fila.
        for i in ("lista", "nueva"):
            self.assertEqual(rows[i]["ai"]["fondo"], "2026-12-31T05")
            rows[i]["ai"].update(llm="ChatGPT · luna", analysis_old=True)
        catalogo._looked = 0.0
        self.assertFalse(catalogo.resume_due())
        catalogo.stop()
        self.assertEqual(self.saved["estado"], "detenido")

    def test_only_mid_range_and_up_is_studied_and_not_paid_twice(self):
        row = lambda i, niv, **k: {"id": i, "ai_score": 20, "ai": {"parts": {"niv": niv}}, **k}
        rows = [row("rg320", 4.0), row("gio", 3.0), row("gio_favorita", 3.0, favorite=1), {**row("gio_arriba", 3.0), "ai_score": 70}, {"id": "sin_puntaje", "ai": None}]
        rows[0]["ai"]["level"] = {"niv": 4.5}
        self.assertEqual([l["id"] for l in rows if catalogo._worth(l)], ["rg320", "gio_favorita", "gio_arriba", "sin_puntaje"])
        self.assertFalse(catalogo._worth({"ai": {"parts": {"niv": 6}, "level": {"niv": 3}}}))  # manda la vara única, no la primera impresión
        scored = {}
        for mode in ("opus", "light"):
            catalogo._tried.clear()
            go = Mock(side_effect=lambda _log, ids: scored.update({mode: ids}) or {"ranked": len(ids)})
            catalogo._score(Mock(), rows, 9, mode, "z", {"puntuadas": 0}, Mock(rank_pending=go))
        self.assertEqual((scored["opus"], len(scored["light"])), (["gio", "sin_puntaje"], 5))
        looked = []
        with patch.object(db, "get_listing", lambda i: None):
            catalogo._study(Mock(), rows[:2], "opus", "z", {"a_fondo": 0}, Mock(verify_listings=lambda _l, part, lean: looked.extend(l["id"] for l in part)), Mock(guarded=lambda fn, *_: fn))
        self.assertEqual(looked, ["rg320"])

    def test_running_out_of_quota_is_not_a_failed_try(self):
        for quota, tries in ((("x", 1), 0), (None, 1)):
            catalogo._tried.clear()
            with patch.object(catalogo, "_quota", return_value=quota), self.assertRaises(ranker.ClaudeError):
                catalogo._score(Mock(), [{"id": "a", "ai": {}}], 5, "opus", "z", {"puntuadas": 0}, Mock(rank_pending=Mock(side_effect=ranker.ClaudeError("cuota"))))
            self.assertEqual(catalogo._tried["a"], tries)

    def test_outdated_texts_wait_until_everything_is_done(self):
        ai = {"at": "b", "llm": "Claude · Opus 5.6", "verified": True, "analysis": "Texto", "analysis_old": True}
        rows = {"vieja": {"id": "vieja", "ai": ai}}
        wrote = []
        team = Mock(guarded=lambda fn, *_: fn)
        with patch.object(db, "get_listing", rows.get), patch.object(db, "update_listing"):
            for final in (False, True):
                catalogo._study(Mock(), list(rows.values()), "opus", "a", {"a_fondo": 0}, Mock(explain_one=lambda i, **_: wrote.append(final)), team, final=final)
        self.assertEqual(wrote, [True])

    def test_a_new_evaluation_keeps_the_seal(self):
        row = {"id": "x", "title": "Ibanez RG", "ai": {"fondo": "s", "analysis": "Texto"}}
        with patch.object(db, "update_listing") as save, patch.object(db, "get_note_thread", return_value=[]), patch.object(jobs, "ficha_of", return_value=None):
            jobs._save_ai(row, {"score": 50, "verdict": "x", "at": "z"})
        self.assertEqual(save.call_args.kwargs["ai"]["fondo"], "s")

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
