"""SQLite persistence (stdlib). One short-lived connection per operation; WAL for concurrency."""
import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

DDL = """
CREATE TABLE IF NOT EXISTS deployments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, customer TEXT NOT NULL, name TEXT NOT NULL,
  stage TEXT NOT NULL DEFAULT 'discovery', schema_name TEXT NOT NULL DEFAULT 'orders',
  mapping_json TEXT NOT NULL DEFAULT '{}', webhook_secret TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id INTEGER NOT NULL, source TEXT NOT NULL,
  status TEXT NOT NULL, total INTEGER, clean INTEGER, quarantined INTEGER, quality_score REAL,
  metrics_json TEXT, profile_json TEXT, drift_json TEXT, quarantine_json TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clean_records(
  id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id INTEGER NOT NULL, run_id INTEGER NOT NULL, data_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS webhook_events(
  idempotency_key TEXT NOT NULL, deployment_id INTEGER NOT NULL, response_json TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(idempotency_key, deployment_id));
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id INTEGER, action TEXT NOT NULL, detail_json TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_runs_dep ON runs(deployment_id, id DESC);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conn(path: str | None = None):
    c = sqlite3.connect(path or config.DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init(path: str | None = None):
    with conn(path) as c:
        c.executescript(DDL)


def audit(c, deployment_id, action, detail=None):
    c.execute("INSERT INTO audit_log(deployment_id, action, detail_json, created_at) VALUES(?,?,?,?)",
              (deployment_id, action, json.dumps(detail or {}), now()))


def _dep(row) -> dict | None:
    if not row:
        return None
    d = dict(row)
    d["mapping"] = json.loads(d.pop("mapping_json"))
    return d


def create_deployment(customer: str, name: str, schema_name: str, path=None) -> dict:
    with conn(path) as c:
        cur = c.execute(
            "INSERT INTO deployments(customer,name,schema_name,webhook_secret,created_at) VALUES(?,?,?,?,?)",
            (customer, name, schema_name, secrets.token_hex(24), now()))
        audit(c, cur.lastrowid, "deployment_created", {"customer": customer, "schema": schema_name})
        return _dep(c.execute("SELECT * FROM deployments WHERE id=?", (cur.lastrowid,)).fetchone())


def get_deployment(dep_id: int, path=None) -> dict | None:
    with conn(path) as c:
        return _dep(c.execute("SELECT * FROM deployments WHERE id=?", (dep_id,)).fetchone())


def list_deployments(path=None) -> list[dict]:
    with conn(path) as c:
        rows = c.execute("""SELECT d.*, (SELECT quality_score FROM runs r WHERE r.deployment_id=d.id ORDER BY id DESC LIMIT 1) AS last_quality
                            FROM deployments d ORDER BY id DESC""").fetchall()
        return [{**_dep(r), "webhook_secret": "***"} for r in rows]


def set_mapping(dep_id: int, mapping: dict, path=None):
    with conn(path) as c:
        c.execute("UPDATE deployments SET mapping_json=? WHERE id=?", (json.dumps(mapping), dep_id))
        audit(c, dep_id, "mapping_updated", mapping)


def set_stage(dep_id: int, stage: str, path=None):
    with conn(path) as c:
        c.execute("UPDATE deployments SET stage=? WHERE id=?", (stage, dep_id))
        audit(c, dep_id, "stage_changed", {"stage": stage})


def save_run(dep_id: int, source: str, status: str, result: dict, profile: dict, drift: dict, path=None,
             persist_clean: bool = True) -> int:
    m = result["metrics"]
    with conn(path) as c:
        cur = c.execute(
            """INSERT INTO runs(deployment_id,source,status,total,clean,quarantined,quality_score,
               metrics_json,profile_json,drift_json,quarantine_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (dep_id, source, status, m["total"], m["clean"], m["quarantined"], m["quality_score"],
             json.dumps(m), json.dumps(profile), json.dumps(drift),
             json.dumps(result["quarantined"][:500]), now()))
        run_id = cur.lastrowid
        if persist_clean:  # drift_hold / failed runs keep metrics but never publish data
            c.executemany("INSERT INTO clean_records(deployment_id,run_id,data_json) VALUES(?,?,?)",
                          [(dep_id, run_id, json.dumps(r)) for r in result["clean"]])
        audit(c, dep_id, "run_completed", {"run_id": run_id, "source": source, "quality": m["quality_score"]})
        return run_id


def _run(row) -> dict:
    d = dict(row)
    for k in ("metrics", "profile", "drift", "quarantine"):
        d[k] = json.loads(d.pop(f"{k}_json") or "null")
    return d


def list_runs(dep_id: int, limit: int = 20, path=None) -> list[dict]:
    with conn(path) as c:
        rows = c.execute("SELECT * FROM runs WHERE deployment_id=? ORDER BY id DESC LIMIT ?", (dep_id, limit)).fetchall()
        return [_run(r) for r in rows]


def latest_clean(dep_id: int, path=None) -> list[dict]:
    with conn(path) as c:
        row = c.execute("SELECT id FROM runs WHERE deployment_id=? AND status='success' ORDER BY id DESC LIMIT 1",
                        (dep_id,)).fetchone()
        if not row:
            return []
        rows = c.execute("SELECT data_json FROM clean_records WHERE run_id=?", (row["id"],)).fetchall()
        return [json.loads(r["data_json"]) for r in rows]


def idempotency_get(key: str, dep_id: int, path=None):
    with conn(path) as c:
        r = c.execute("SELECT response_json FROM webhook_events WHERE idempotency_key=? AND deployment_id=?",
                      (key, dep_id)).fetchone()
        return json.loads(r["response_json"]) if r else None


def idempotency_put(key: str, dep_id: int, response: dict, path=None):
    with conn(path) as c:
        c.execute("INSERT OR IGNORE INTO webhook_events VALUES(?,?,?,?)", (key, dep_id, json.dumps(response), now()))


def audit_list(dep_id: int, limit: int = 50, path=None) -> list[dict]:
    with conn(path) as c:
        rows = c.execute("SELECT * FROM audit_log WHERE deployment_id=? ORDER BY id DESC LIMIT ?", (dep_id, limit)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail_json"] or "{}")} for r in rows]
