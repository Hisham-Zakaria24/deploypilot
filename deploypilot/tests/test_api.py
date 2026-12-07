"""API tests. Skipped automatically if FastAPI isn't installed (pip install -r requirements.txt)."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
    HAVE = True
except Exception:  # pragma: no cover
    HAVE = False

ROOT = Path(__file__).resolve().parent.parent
MESSY = (ROOT / "sample_data/customer_orders_messy.csv").read_bytes()


@unittest.skipUnless(HAVE, "fastapi not installed")
class TestAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["DP_DB_PATH"] = f"{cls.tmp.name}/api.db"
        from app import config
        config.DB_PATH = os.environ["DP_DB_PATH"]
        from app.main import app
        cls.client = TestClient(app).__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.tmp.cleanup()

    def test_full_flow(self):
        c = self.client
        dep = c.post("/api/deployments", json={"customer": "Acme", "name": "Orders"}).json()
        did = dep["id"]
        files = {"file": ("messy.csv", MESSY, "text/csv")}
        a = c.post(f"/api/deployments/{did}/analyze", files=files).json()
        mapping = {f: m["source"] for f, m in a["suggestion"]["mappings"].items()}
        self.assertEqual(c.put(f"/api/deployments/{did}/mapping", json={"mapping": mapping}).status_code, 200)
        r = c.post(f"/api/deployments/{did}/runs", files={"file": ("messy.csv", MESSY, "text/csv")}).json()
        self.assertEqual(r["metrics"]["clean"], 4)
        self.assertIn("order_id", c.get(f"/api/deployments/{did}/export.csv").text)
        # go_live gate must block
        self.assertEqual(c.patch(f"/api/deployments/{did}/stage", json={"stage": "go_live"}).status_code, 409)

    def test_webhook_security_and_idempotency(self):
        from app import db
        from app.core import webhooks
        c = self.client
        did = c.post("/api/deployments", json={"customer": "W", "name": "hook"}).json()["id"]
        c.put(f"/api/deployments/{did}/mapping", json={"mapping": {"order_id": "id", "customer_email": "email",
                                                                  "order_date": "date", "amount": "amt"}})
        c.patch(f"/api/deployments/{did}/stage", json={"stage": "integration"})
        secret = c.get(f"/api/deployments/{did}/secret").json()["webhook_secret"]
        body = json.dumps([{"id": "1", "email": "a@b.com", "date": "2026-12-01", "amt": "9"}]).encode()
        ts = str(int(time.time()))
        h = {"X-DP-Timestamp": ts, "X-DP-Signature": webhooks.sign(secret, ts, body), "X-DP-Idempotency-Key": "k1",
             "content-type": "application/json"}
        r1 = c.post(f"/api/webhooks/{did}", content=body, headers=h)
        self.assertEqual(r1.status_code, 200, r1.text)
        r2 = c.post(f"/api/webhooks/{did}", content=body, headers=h)
        self.assertTrue(r2.json().get("idempotent_replay"))
        bad = {**h, "X-DP-Signature": "deadbeef", "X-DP-Idempotency-Key": "k2"}
        self.assertEqual(c.post(f"/api/webhooks/{did}", content=body, headers=bad).status_code, 401)


if __name__ == "__main__":
    unittest.main()
