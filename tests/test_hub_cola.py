"""Análisis gradual: qué se analiza primero, cuánto por día y qué pasos caros se saltan."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from hub import cola, db, equipo, fichas, jobs, provider_balances, ranker, scoring, scout
from tests.test_hub_cloud_sync import _TempDbMixin

PARTS = {"cal": 7.0, "niv": 8.0, "est": 8.0, "base": None, "riesgo": 0.0, "nota": 0.0, "tope": None, "sin_permuta": False}


class QueueTests(_TempDbMixin, unittest.TestCase):
    def setUp(self):
        self._setup_temp_db()
        self.addCleanup(self._teardown_temp_db)
        db.update_settings({"budget_max_clp": 2_000_000, "deep_per_day": 6, "my_guitars": [],
                            "buyer_profile": "YA TENGO: Ibanez RG8420ZD.\nHe escuchado malas experiencias de las marcas VOS y Vimana.\nPRIORIDAD DE MODELOS: ESP M-II."})
        self.quota = self.enterContext(mock.patch.object(ranker, "web_quota", return_value="ok"))
        self.enterContext(mock.patch.object(jobs, "progress"))
        self.n = 0

    def add(self, title, score, *, old_hours=500, brand="Ibanez", model=None, photos=3, looked=True, **fields):
        self.n += 1
        row = db.upsert_listing({"source": "facebook", "external_id": str(self.n), "url": f"https://www.facebook.com/marketplace/item/{self.n}",
                                 "title": title, "price": 900_000, "photos": [f"https://x.test/{self.n}-{i}.jpg" for i in range(photos)], "has_detail": True})[0]
        ai = {"parts": dict(PARTS), "verdict": "precio_justo", "brand": brand, "model": model or f"RG{1000 + self.n}", "score": score, "at": db.now(), **({"mirada": photos} if looked else {})}
        db.update_listing(row["id"], ai=ai, ai_score=float(score), ai_stale=False, **fields)
        at = (datetime.now(timezone.utc) - timedelta(hours=old_hours)).isoformat(timespec="seconds")
        db.conn().execute("UPDATE listings SET first_seen=? WHERE id=?", (at, row["id"]))
        return row["id"]

    def ids(self):
        return [x["row"]["id"] for x in cola.order(db.get_settings())]

    def test_most_important_first(self):
        plain, new = self.add("Ibanez RG652", 70), self.add("Ibanez RG752", 67, old_hours=3)
        wanted = self.add("Guitarra ESP M-II japonesa", 66, brand="ESP", model="M-II")
        fav, low = self.add("Ibanez RG350", 61, favorite=True), self.add("Ibanez RG370", 55)
        doubtful = self.add("Vimana Kepler", 71, brand="Vimana", model="Kepler")
        self.assertEqual(self.ids(), [fav, wanted, new, plain, doubtful])
        self.assertNotIn(low, self.ids())
        # Sin el vistazo a sus fotos todavía no le toca el análisis caro; si ya se intentó y no había fotos, sí.
        blind = self.add("Ibanez RG752", 74, looked=False)
        self.assertNotIn(blind, self.ids())
        db.log_deep(f"mirada:{blind}")
        self.assertIn(blind, self.ids())

    def test_same_model_takes_turns(self):
        same = [self.add("Ibanez RG550 Genesis", 70, model="RG550") for _ in range(3)]
        other = self.add("Suhr Modern", 68, brand="Suhr", model="Modern")
        self.assertEqual(self.ids().index(other), 1)
        self.assertEqual(set(self.ids()), {*same, other})

    def test_day_limit_is_spread_and_top_ones_do_not_wait(self):
        for i in range(8):
            self.add(f"Ibanez RG{600 + i}", 67 + i)
        plan = cola.plan(db.get_settings())
        self.assertEqual((len(plan["rows"]), plan["total"]), (2, 8))  # 6 al día, de a 2 por pasada
        for x in cola.order(db.get_settings())[:6]:
            db.log_deep(x["row"]["id"])
        self.assertEqual(cola.plan(db.get_settings())["rows"], [])
        sure = self.add("ESP Horizon", 82, brand="ESP", model="Horizon")
        self.assertEqual([x["row"]["id"] for x in cola.plan(db.get_settings())["rows"]], [sure])
        self.assertEqual(len(cola.plan(db.get_settings(), limit=15)["rows"]), 3)  # pedido a mano: no cuenta el tope

    def test_half_speed_on_claude_and_stop_without_quota(self):
        self.add("Ibanez RG652", 70)
        self.quota.return_value = "scarce"
        self.assertEqual(cola.allowance(db.get_settings())["per_day"], 3)
        self.quota.return_value = "none"
        self.assertEqual(cola.plan(db.get_settings())["rows"], [])
        db.update_settings({"deep_per_day": 0})
        self.quota.return_value = "ok"
        self.assertEqual(cola.plan(db.get_settings())["rows"], [])

    def pipeline(self, scores):
        """Corre analyze_top con agentes de mentira y devuelve qué pasos se usaron para cada aviso."""
        used = {"research": [], "price": [], "observe": [], "verify": []}

        def ensure(rows, settings, log, only_prices=False, *, retry_failed=False, prices=True):
            used["research"] += [] if only_prices else [r["id"] for r in rows]
            used["price"] += [r["id"] for r in rows] if prices else []

        def verify(batch, sheets, worth, settings, on_result):
            l = batch[0]
            used["verify"].append(l["id"])
            niv = scores[l["id"]]
            on_result(l, {**scoring.apply({"parts": {**PARTS, "niv": niv, "cal": niv}, "verdict": "precio_justo", "brand": "Ibanez", "model": l["ai"]["model"]}, l["price"], settings),
                          "verified": 1, "seen": {"cuerdas": 6}, "portada": 2, "at": db.now()})

        with (mock.patch.object(fichas, "ensure", side_effect=ensure), mock.patch.object(ranker, "verify", side_effect=verify),
              mock.patch.object(ranker, "observe", side_effect=lambda rows, s, cb: used["observe"].extend(r["id"] for r in rows))):
            n = jobs.analyze_top(lambda _m: None, read_missing=False)
        return n, used

    def test_expensive_steps_only_for_contenders(self):
        good, meh = self.add("Ibanez RG652", 70), self.add("Ibanez RG752", 69)
        n, used = self.pipeline({good: 9, meh: 5})
        self.assertEqual(n, 2)
        self.assertEqual(set(used["research"]), {good, meh})
        self.assertEqual((used["price"], used["observe"]), ([good], [good]))
        self.assertEqual(db.deep_today(), 2)
        self.assertEqual(self.ids(), [])
        cover = db.get_listing(good)["cover"]
        self.assertEqual((cover["url"], cover["n"]), ("https://x.test/1-1.jpg", 3))
        self.assertNotIn("portada", db.get_listing(good)["ai"])

    def test_sold_ones_do_not_spend(self):
        gone = self.add("Ibanez RG652", 70)
        db.conn().execute("UPDATE listings SET attributes=? WHERE id=?", (json.dumps({"Vendido": "Sí"}), gone))
        with mock.patch.object(ranker, "verify") as verify, mock.patch.object(fichas, "ensure") as ensure:
            self.assertEqual(jobs.verify_listings(lambda _m: None, [db.get_listing(gone)], read_missing=False, lean=True), 0)
        verify.assert_not_called(), ensure.assert_not_called()

    def test_quota_error_does_not_burn_the_turn(self):
        lid = self.add("Ibanez RG652", 70)
        with mock.patch.object(fichas, "ensure", side_effect=ranker.ClaudeError("Todos los modelos disponibles fallaron")):
            with self.assertRaises(ranker.ClaudeError):
                jobs.analyze_top(lambda _m: None, read_missing=False)
        self.assertEqual((db.deep_today(), self.ids()), (0, [lid]))

    def test_plain_cheap_listing_never_reaches_ai(self):
        def new(i, title, price):
            return db.upsert_listing({"source": "facebook", "external_id": f"p{i}", "url": f"https://www.facebook.com/marketplace/item/9{i}", "title": title, "price": price})[0]
        cheap = new(1, "Guitarra eléctrica negra con funda", 90_000)
        others = {new(2, "Guitarra eléctrica LTD", 90_000)["id"], new(3, "Guitarra eléctrica 7 cuerdas", 120_000)["id"],
                  new(4, "Guitarra eléctrica negra", 600_000)["id"], new(5, "Guitarra eléctrica", None)["id"]}
        with mock.patch.object(ranker, "rank_all", side_effect=lambda rows, *a: len(rows)) as ask:
            jobs.rank_pending(lambda _m: None, scope="local")
        self.assertEqual({l["id"] for l in ask.call_args.args[0]}, others)
        now = db.get_listing(cheap["id"])
        self.assertEqual((now["ai_stale"], now["ai"]["verdict"]), (0, "sin_datos"))
        self.assertLess(now["ai_score"], 40)
        # Si la descripción revela algo, pasa a la IA.
        db.upsert_listing({**cheap, "description": "Es una ESP japonesa con EMG, detalle en la foto", "has_detail": True})
        with mock.patch.object(ranker, "rank_all", side_effect=lambda rows, *a: len(rows)) as ask:
            jobs.rank_pending(lambda _m: None, scope="local")
        self.assertIn(cheap["id"], {l["id"] for l in ask.call_args.args[0]})

    def test_second_decision_only_with_news(self):
        lid = self.add("Ibanez RG652", 80)
        db.update_listing(lid, ai={**db.get_listing(lid)["ai"], "verified": 1, "parts": {**PARTS, "cal": 9.0, "niv": 9.0}})
        jobs.recompute()
        db.update_settings({"final_model": "x"})
        got = {lid: {"decision": "ver", "decision_why": "", "decided_rank": 1}}
        order = [{"id": lid, "agente": "modelo", "pregunta": "¿versión?"}]
        for answer, calls in (("No encontró el dato.", 1), ("Es la versión 2010.", 2)):
            with (mock.patch.object(ranker, "choose", return_value=(got, order)) as choose,
                  mock.patch.object(equipo, "_attend", return_value={"agente": "modelo", "pregunta": "¿versión?", "respuesta": answer})):
                equipo._decide_scope(lambda _m: None, "local")
            self.assertEqual(choose.call_count, calls)

    def test_a_comparison_made_before_you_changed_how_you_pay_is_not_worth(self):
        lid = self.add("Ibanez RG652, permuto", 80)
        db.update_listing(lid, ai={**db.get_listing(lid)["ai"], "verified": 1, "parts": {**PARTS, "cal": 9.0, "niv": 9.0}})
        jobs.recompute()
        db.update_settings({"final_model": "x"})
        with mock.patch.object(ranker, "choose", return_value=({lid: {"decision": "pasar", "decision_why": "", "decided_rank": 1}}, [])) as choose:
            equipo._decide_scope(lambda _m: None, "local")
            self.assertEqual(db.get_listing(lid)["ai"]["decision"], "pasar")
            self.assertFalse(equipo.undecided(scope="local"))
            # Ahora solo quieres permutas: esta sube y las finalistas se comparan de nuevo, una vez.
            db.update_settings({"trade_first": True})
            jobs.recompute()
            self.assertIsNone(db.get_listing(lid)["ai"].get("decision"))
            self.assertTrue(equipo.undecided(scope="local"))
            equipo._decide_scope(lambda _m: None, "local")
            jobs.recompute()
            self.assertEqual((db.get_listing(lid)["ai"]["decision"], db.get_listing(lid)["ai"]["decided_deal"], choose.call_count), ("pasar", 8, 2))
            self.assertFalse(equipo.undecided(scope="local"))

    def test_status_reports_queue_and_use(self):
        lid = self.add("Ibanez RG652", 70)
        db.note_ai_use("verify", "claude", 1000, 50), db.note_ai_use("verify", "claude", 500, 50)
        out = cola.status(db.get_settings())
        self.assertEqual((out["pending"], out["next"][0]["id"], out["per_day"]), (1, lid, 6))
        self.assertEqual((out["use"][0]["calls"], out["use"][0]["tokens_in"], out["use"][0]["tokens_today"]), (2, 1500, 1600))


class QuotaTests(unittest.TestCase):
    def test_web_quota_reads_who_can_pay(self):
        with (mock.patch.object(provider_balances, "min_remaining", side_effect=lambda who: left[who]), mock.patch.object(ranker, "_gemini_retry_at", 0.0),
              mock.patch.object(ranker, "codex_available", return_value=True) as ready, mock.patch.object(ranker, "codex_path", return_value="codex")):
            cfg, left = {"llm_provider": "smart", "chatgpt_enabled": True}, {"chatgpt": 50, "gemini": 0}
            self.assertEqual(ranker.web_quota(cfg), "ok")
            left["chatgpt"] = ranker.LOW - 1  # ese resto es para lo que pidas tú
            self.assertEqual(ranker.web_quota(cfg), "none")
            left["gemini"] = 40
            self.assertEqual(ranker.web_quota(cfg), "ok")
            left.update(chatgpt=50, gemini=0)
            ready.return_value = False
            self.assertEqual(ranker.web_quota(cfg), "none")

    def test_claude_pays_at_half_speed_and_only_if_allowed(self):
        cfg = {"llm_provider": "smart", "claude_enabled": True}
        with (mock.patch.object(provider_balances, "min_remaining", return_value=0) as left, mock.patch.object(ranker, "_gemini_retry_at", 0.0),
              mock.patch.object(ranker, "claude_available", return_value=True) as ready, mock.patch.object(ranker, "_claude_low", return_value=False) as low):
            self.assertEqual(ranker.web_quota(cfg), "scarce")
            low.return_value = True
            self.assertEqual(ranker.web_quota(cfg), "none")
            low.return_value, ready.return_value = False, False
            self.assertEqual(ranker.web_quota(cfg), "none")
            left.return_value = 40
            self.assertEqual(ranker.web_quota(cfg), "ok")
            self.assertEqual(ranker.web_quota({"llm_provider": "google"}), "ok")


if __name__ == "__main__":
    unittest.main()
