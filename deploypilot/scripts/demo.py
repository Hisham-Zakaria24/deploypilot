"""End-to-end demo with zero dependencies:  python scripts/demo.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, service  # noqa: E402
from app.core import mapper, webhooks  # noqa: E402

messy = (ROOT / "sample_data/customer_orders_messy.csv").read_text()
drifted = (ROOT / "sample_data/customer_orders_drifted.csv").read_text()

with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "demo.db")
    db.init(p)
    dep = db.create_deployment("Acme Corp", "Orders feed", "orders", p)
    print(f"== Deployment #{dep['id']} created for {dep['customer']}")

    a = service.analyze(messy, "messy.csv", "orders", use_llm=False)
    print("\n== Auto-suggested mapping")
    for f, m in a["suggestion"]["mappings"].items():
        print(f"  {f:15s} <- {m['source']:14s} conf={m['confidence']} [{m['status']}]")
    print("  unused columns:", a["suggestion"]["unused_columns"])
    db.set_mapping(dep["id"], mapper.flat_mapping(a["suggestion"]), p)

    r = service.execute_run(dep["id"], messy, "messy.csv", path=p)
    print(f"\n== Run 1: {r['status']}  quality={r['metrics']['quality_score']}  "
          f"clean={r['metrics']['clean']} quarantined={r['metrics']['quarantined']}")
    for q in r["quarantine_preview"]:
        print(f"  row {q['row_number']}: " + "; ".join(e["msg"] for e in q["errors"]))

    r2 = service.execute_run(dep["id"], drifted, "drifted.csv", path=p)
    print(f"\n== Run 2 (schema changed upstream): {r2['status']}")
    for f in r2["drift"]["findings"]:
        print(f"  [{f['severity']}] {f['msg']}")

    print("\n== Readiness for go_live")
    print(service.readiness_report(dep["id"], "go_live", p)["markdown"])

    body = json.dumps([{"Order No": "W-1", "Cust Email": "x@y.com", "Ordered On": "2026-12-01", "Total ($)": "5"}]).encode()
    ts = 1_700_000_000
    sig = webhooks.sign(dep["webhook_secret"], ts, body)
    print("\n== Webhook signature verifies:", webhooks.verify(dep["webhook_secret"], str(ts), sig, body, now=ts + 5))
