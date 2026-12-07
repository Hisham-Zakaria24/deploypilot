import json
import tempfile
import unittest
from pathlib import Path

from app import db, service
from app.core import coerce as C
from app.core import drift, mapper, pipeline, profiler, readiness, webhooks
from app.core.schemas import load_schema

ROOT = Path(__file__).resolve().parent.parent
MESSY = (ROOT / "sample_data/customer_orders_messy.csv").read_text()
DRIFTED = (ROOT / "sample_data/customer_orders_drifted.csv").read_text()


class TestCoerce(unittest.TestCase):
    def test_float_formats(self):
        self.assertEqual(C.parse_float("$1,200.50"), 1200.5)
        self.assertEqual(C.parse_float("(45)"), -45.0)
        self.assertEqual(C.parse_float("12,5"), 12.5)
        with self.assertRaises(ValueError):
            C.parse_float("nan")

    def test_int(self):
        self.assertEqual(C.parse_int("3.0"), 3)
        with self.assertRaises(ValueError):
            C.parse_int("three")

    def test_dates(self):
        self.assertEqual(C.parse_date("2026-11-02"), "2026-11-02")
        self.assertEqual(C.parse_date("11/03/2026"), "2026-11-03")
        self.assertEqual(C.parse_date("03/11/2026", dayfirst=True), "2026-11-03")
        self.assertEqual(C.parse_date("25/12/2026"), "2026-12-25")
        self.assertEqual(C.parse_date("Nov 5 2026"), "2026-11-05")
        with self.assertRaises(ValueError):
            C.parse_date("2026-13-45")

    def test_phone_email(self):
        self.assertEqual(C.parse_phone("(555) 123-4567"), "+15551234567")
        self.assertEqual(C.parse_phone("+44 20 7123 4567"), "+442071234567")
        self.assertEqual(C.parse_email(" A@B.com "), "a@b.com")
        with self.assertRaises(ValueError):
            C.parse_email("nope")


class TestProfilerMapper(unittest.TestCase):
    def setUp(self):
        self.rows, self.cols = profiler.load_rows(MESSY, "x.csv")
        self.profile = profiler.profile_columns(self.rows, self.cols)
        self.schema = load_schema("orders")

    def test_profile_types(self):
        cols = self.profile["columns"]
        self.assertEqual(cols["Qty"]["type"], "int")  # 9/10 ints meets the 90% threshold
        self.assertEqual(cols["Order No"]["type"], "string")
        self.assertEqual(cols["Internal Notes"]["type"], "string")
        self.assertAlmostEqual(cols["Internal Notes"]["null_rate"], 0.3)

    def test_mapping(self):
        s = mapper.suggest_mapping(self.profile, self.rows, self.schema)
        m = {f: v["source"] for f, v in s["mappings"].items()}
        expected = {"order_id": "Order No", "customer_email": "Cust Email", "order_date": "Ordered On",
                    "amount": "Total ($)", "currency": "Curr", "status": "Order Status",
                    "quantity": "Qty", "phone": "Contact #"}
        self.assertEqual(m, expected)
        self.assertEqual(s["missing_required"], [])
        self.assertIn("Internal Notes", s["unused_columns"])

    def test_json_and_jsonl(self):
        rows, cols = profiler.load_rows('[{"a":1,"b":{"c":2}}]', "x.json")
        self.assertEqual(cols, ["a", "b.c"])
        rows, _ = profiler.load_rows('{"a":1}\n{"a":2}\n', "x.jsonl")
        self.assertEqual(len(rows), 2)


class TestPipeline(unittest.TestCase):
    def test_pipeline_quarantine(self):
        schema = load_schema("orders")
        rows, cols = profiler.load_rows(MESSY, "x.csv")
        s = mapper.suggest_mapping(profiler.profile_columns(rows, cols), rows, schema)
        res = pipeline.run_pipeline(rows, mapper.flat_mapping(s), schema)
        m = res["metrics"]
        self.assertEqual(m["total"], 10)
        bad_rows = {q["row_number"] for q in res["quarantined"]}
        # rows (csv line numbers): 4 bad email, 5 negative, 6 qty text, 7 duplicate, 9 missing email, 10 bad date
        self.assertEqual(bad_rows, {4, 5, 6, 7, 9, 10})
        self.assertEqual(m["clean"], 4)
        first = res["clean"][0]
        self.assertEqual(first["amount"], 1200.5)
        self.assertEqual(first["currency"], "USD")
        self.assertEqual(first["status"], "shipped")
        self.assertEqual(first["phone"], "+15551234567")
        self.assertTrue(0 < m["quality_score"] < 100)


class TestDrift(unittest.TestCase):
    def test_drift(self):
        r1, c1 = profiler.load_rows(MESSY, "a.csv")
        r2, c2 = profiler.load_rows(DRIFTED, "b.csv")
        d = drift.detect_drift(profiler.profile_columns(r1, c1), profiler.profile_columns(r2, c2))
        types = {f["type"] for f in d["findings"]}
        self.assertIn("column_removed", types)
        self.assertIn("column_added", types)
        self.assertEqual(d["severity"], "high")
        self.assertTrue(drift.detect_drift(None, profiler.profile_columns(r1, c1))["baseline"])


class TestWebhooks(unittest.TestCase):
    def test_signature(self):
        body = b'{"a":1}'
        sig = webhooks.sign("s3cret", 1000, body)
        self.assertTrue(webhooks.verify("s3cret", "1000", sig, body, now=1100)[0])
        self.assertFalse(webhooks.verify("wrong", "1000", sig, body, now=1100)[0])
        self.assertFalse(webhooks.verify("s3cret", "1000", sig, body + b" ", now=1100)[0])
        self.assertFalse(webhooks.verify("s3cret", "1000", sig, body, now=5000)[0])  # replay

    def test_retry(self):
        calls = {"n": 0}
        delays = []

        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("x")
            return "ok"

        self.assertEqual(webhooks.retry(flaky, attempts=5, sleep=delays.append), "ok")
        self.assertEqual(len(delays), 2)

    def test_circuit_breaker(self):
        t = {"now": 0.0}
        cb = webhooks.CircuitBreaker(2, 10, clock=lambda: t["now"])

        def boom():
            raise RuntimeError

        for _ in range(2):
            with self.assertRaises(RuntimeError):
                cb.call(boom)
        self.assertEqual(cb.state, "open")
        with self.assertRaises(webhooks.CircuitOpen):
            cb.call(lambda: 1)
        t["now"] = 11
        self.assertEqual(cb.state, "half_open")
        self.assertEqual(cb.call(lambda: 1), 1)
        self.assertEqual(cb.state, "closed")


class TestEndToEnd(unittest.TestCase):
    def test_flow(self):
        with tempfile.TemporaryDirectory() as d:
            p = f"{d}/t.db"
            db.init(p)
            dep = db.create_deployment("Acme", "Orders feed", "orders", p)
            a = service.analyze(MESSY, "m.csv", "orders", use_llm=False)
            db.set_mapping(dep["id"], mapper.flat_mapping(a["suggestion"]), p)
            r1 = service.execute_run(dep["id"], MESSY, "m.csv", path=p)
            self.assertEqual(r1["status"], "success")
            self.assertTrue(r1["drift"]["baseline"])
            r2 = service.execute_run(dep["id"], DRIFTED, "d.csv", path=p)
            self.assertEqual(r2["status"], "drift_hold")
            rep = service.readiness_report(dep["id"], "go_live", p)
            self.assertFalse(rep["report"]["ready"])
            self.assertIn("NO-GO", rep["markdown"])
            self.assertEqual(len(db.latest_clean(dep["id"], p)), 4)  # drift_hold run is not published; last good run is
            db.idempotency_put("k1", dep["id"], {"ok": True}, p)
            self.assertEqual(db.idempotency_get("k1", dep["id"], p), {"ok": True})
            self.assertTrue(len(db.audit_list(dep["id"], 50, p)) >= 3)


if __name__ == "__main__":
    unittest.main()


class TestDriftRules(unittest.TestCase):
    def _p(self, cols):
        return {"row_count": 10, "columns": {c: {"type": t, "null_rate": 0.0, "unique_ratio": 1, "samples": []} for c, t in cols.items()}}

    def test_benign_type_changes_ignored(self):
        d = drift.detect_drift(self._p({"a": "string", "b": "float"}), self._p({"a": "email", "b": "int"}))
        self.assertFalse(d["has_drift"])

    def test_breaking_type_change(self):
        d = drift.detect_drift(self._p({"a": "date"}), self._p({"a": "string"}))
        self.assertEqual(d["severity"], "high")

    def test_unmapped_removal_is_low(self):
        d = drift.detect_drift(self._p({"a": "int", "notes": "string"}), self._p({"a": "int"}), mapped_columns={"a"})
        self.assertEqual(d["severity"], "low")
