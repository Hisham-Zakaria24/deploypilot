# 🛫 DeployPilot: Forward-Deployed Engineer Toolkit

A Forward Deployed Engineer (FDE) sits at the customer, turns messy real-world data and systems into a
working production integration, and has to prove it's safe to go live. DeployPilot automates that loop:

**Discover → Map → Validate → Monitor → Gate go-live → Hand over a runbook.**

## Features
| Capability | What it does |
|---|---|
| **File profiler** | CSV / JSON / JSONL loader, type inference (int, float, date, email, phone, bool), null rates, samples |
| **Auto schema mapper** | Maps messy columns (`Cust Email`, `Total ($)`, `Contact #`) to a canonical schema with a confidence score (name + value-validity + type), one-to-one assignment, auto / review / weak tiers |
| **Optional LLM assist** | If `ANTHROPIC_API_KEY` is set, unresolved fields are suggested by Claude (fails safe to `{}`) |
| **Validation pipeline** | Tolerant coercion (`$1,200.50`, `(45)`, `11/03/2026`, `(555) 123-4567` → E.164), enums, ranges, regex, uniqueness; bad rows go to **quarantine with reasons** |
| **Quality score** | 0–100 from clean ratio, required-field completeness and validity |
| **Drift detection** | Removed/added columns, breaking type changes, null spikes, volume shifts; severity depends on whether the column is actually mapped |
| **Safe publishing** | A run with high drift becomes `drift_hold`: metrics are kept, **data is not published** |
| **Signed webhooks** | HMAC-SHA256 + timestamp (replay protection) + idempotency keys |
| **Reliability primitives** | Exponential backoff w/ jitter, circuit breaker |
| **Go-live gates** | Stage-specific gates; stage change to `go_live` is **blocked (409)** until gates pass |
| **Runbook generator** | Markdown readiness report, risk register, rollback plan |
| **Audit log** | Every mapping change, stage change and run is recorded |
| **Dashboard** | Single-page UI at `/` (no build step) |

## Quick start
```bash
# zero-dependency demo of the whole engine (Python 3.10+)
python scripts/demo.py
python -m unittest discover -s tests -v

# full API + dashboard
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload        # http://localhost:8000  (docs at /docs)

# or Docker
docker compose up --build
```

## Typical FDE workflow
1. Create a deployment (customer + canonical schema: `orders` or `customers`).
2. Upload a sample file to `/analyze`, then review the suggested mapping and save it (`PUT /mapping`).
3. Upload files to `/runs`, then inspect quality score, quarantine reasons and drift.
4. Move stage `discovery → integration → uat`; the customer system starts pushing to the signed webhook.
5. `GET /readiness` or `readiness.md` for the go/no-go report; `go_live` is only allowed when all gates pass.

## API
| Method | Path | Purpose |
|---|---|---|
| POST/GET | `/api/deployments` | create / list |
| GET | `/api/deployments/{id}` , `/secret` | details / webhook secret |
| PATCH | `/api/deployments/{id}/stage` | change stage (gated) |
| POST | `/api/deployments/{id}/analyze` | profile file + suggest mapping |
| PUT | `/api/deployments/{id}/mapping` | save mapping |
| POST/GET | `/api/deployments/{id}/runs` | run pipeline / history |
| GET | `/api/deployments/{id}/readiness(.md)` | gates + runbook |
| GET | `/api/deployments/{id}/export.csv` | latest published clean data |
| GET | `/api/deployments/{id}/audit` | audit trail |
| POST | `/api/webhooks/{id}` | signed ingestion (idempotent) |

If `DP_API_KEY` is set, all `/api/*` routes except `/api/health` and the webhook need header `X-API-Key`.

### Calling the webhook
```python
import hmac, hashlib, json, time, requests
secret = "<GET /api/deployments/1/secret>"
body = json.dumps([{"Order No": "W-1", "Cust Email": "x@y.com", "Ordered On": "2026-12-01", "Total ($)": "5"}]).encode()
ts = str(int(time.time()))
sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
requests.post("http://localhost:8000/api/webhooks/1", data=body, headers={
    "X-DP-Timestamp": ts, "X-DP-Signature": sig, "X-DP-Idempotency-Key": "evt-001"})
```

## Layout
```
app/core/   coerce · profiler · mapper · pipeline · drift · webhooks · readiness · llm   (pure stdlib)
app/        config · db (sqlite) · service (business logic) · main (FastAPI) · static/ (dashboard)
app/schemas canonical schemas as JSON, so add a customer type by dropping in a file
tests/      unit tests (stdlib) + API tests (need FastAPI)
```

## Design notes
- **Core is framework-free**, so it is fast to test and reusable from CLI, jobs or other services.
- **Fail closed:** drift holds publication, mapping gaps block go-live, bad signatures get 401.
- **Ambiguous dates:** `DP_DAYFIRST=true` for DD/MM customers, a classic FDE gotcha.
- **Idempotency:** retried webhooks return the original response with `idempotent_replay: true`.

## Extending
Postgres (swap `db.py`), background queue for big files, per-customer RBAC, Slack alerts on `drift_hold`,
more canonical schemas, SFTP / REST pull connectors, OpenTelemetry metrics.
