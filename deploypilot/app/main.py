"""DeployPilot API (FastAPI)."""
import csv
import hmac
import io
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db, service
from .core import webhooks
from .core.schemas import list_schemas, load_schema

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    yield


app = FastAPI(title="DeployPilot", version="1.0.0",
              description="Forward-deployed engineering toolkit: onboard messy customer data safely.",
              lifespan=lifespan)


@app.middleware("http")
async def api_key_guard(request: Request, call_next):
    path = request.url.path
    if config.API_KEY and path.startswith("/api/") and path != "/api/health" and not path.startswith("/api/webhooks/"):
        supplied = request.headers.get("x-api-key", "")
        if not hmac.compare_digest(supplied, config.API_KEY):
            return JSONResponse({"detail": "invalid or missing X-API-Key"}, status_code=401)
    return await call_next(request)


class DeploymentIn(BaseModel):
    customer: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    schema_name: str = "orders"


class MappingIn(BaseModel):
    mapping: dict[str, str]


class StageIn(BaseModel):
    stage: str


def _dep_or_404(dep_id: int) -> dict:
    dep = db.get_deployment(dep_id)
    if not dep:
        raise HTTPException(404, "deployment not found")
    return dep


async def _read_upload(file: UploadFile) -> bytes:
    data = await file.read()
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"file exceeds {config.MAX_UPLOAD_MB} MB")
    return data


@app.get("/api/health")
def health():
    return {"status": "ok", "schemas": list_schemas(), "llm_enabled": bool(config.ANTHROPIC_API_KEY)}


@app.get("/api/schemas/{name}")
def schema(name: str):
    try:
        return load_schema(name)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.post("/api/deployments", status_code=201)
def create_deployment(body: DeploymentIn):
    if body.schema_name not in list_schemas():
        raise HTTPException(422, f"schema_name must be one of {list_schemas()}")
    return db.create_deployment(body.customer, body.name, body.schema_name)


@app.get("/api/deployments")
def deployments():
    return db.list_deployments()


@app.get("/api/deployments/{dep_id}")
def deployment(dep_id: int):
    dep = _dep_or_404(dep_id)
    dep["webhook_secret"] = dep["webhook_secret"][:4] + "…"  # full secret only via /secret
    return dep


@app.get("/api/deployments/{dep_id}/secret")
def webhook_secret(dep_id: int):
    return {"webhook_secret": _dep_or_404(dep_id)["webhook_secret"]}


@app.patch("/api/deployments/{dep_id}/stage")
def change_stage(dep_id: int, body: StageIn):
    _dep_or_404(dep_id)
    if body.stage not in config.STAGES:
        raise HTTPException(422, f"stage must be one of {config.STAGES}")
    if body.stage in ("go_live", "hypercare"):
        rep = service.readiness_report(dep_id, body.stage)["report"]
        if not rep["ready"]:
            raise HTTPException(409, {"error": "readiness gates not met", "gates": rep["gates"]})
    db.set_stage(dep_id, body.stage)
    return {"stage": body.stage}


@app.post("/api/deployments/{dep_id}/analyze")
async def analyze(dep_id: int, file: UploadFile = File(...)):
    dep = _dep_or_404(dep_id)
    data = await _read_upload(file)
    try:
        return service.analyze(data, file.filename or "", dep["schema_name"])
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.put("/api/deployments/{dep_id}/mapping")
def save_mapping(dep_id: int, body: MappingIn):
    dep = _dep_or_404(dep_id)
    valid = {f["name"] for f in load_schema(dep["schema_name"])["fields"]}
    bad = set(body.mapping) - valid
    if bad:
        raise HTTPException(422, f"unknown canonical fields: {sorted(bad)}")
    db.set_mapping(dep_id, body.mapping)
    return {"mapping": body.mapping}


@app.post("/api/deployments/{dep_id}/runs")
async def run(dep_id: int, file: UploadFile = File(...)):
    _dep_or_404(dep_id)
    data = await _read_upload(file)
    try:
        return service.execute_run(dep_id, data, file.filename or "", source="upload")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/deployments/{dep_id}/runs")
def runs(dep_id: int):
    _dep_or_404(dep_id)
    out = db.list_runs(dep_id)
    for r in out:
        r.pop("profile", None)
        r["quarantine"] = (r["quarantine"] or [])[:20]
    return out


@app.get("/api/deployments/{dep_id}/audit")
def audit(dep_id: int):
    _dep_or_404(dep_id)
    return db.audit_list(dep_id)


@app.get("/api/deployments/{dep_id}/readiness")
def readiness(dep_id: int, target_stage: str | None = None):
    _dep_or_404(dep_id)
    if target_stage and target_stage not in config.STAGES:
        raise HTTPException(422, f"stage must be one of {config.STAGES}")
    return service.readiness_report(dep_id, target_stage)


@app.get("/api/deployments/{dep_id}/readiness.md", response_class=PlainTextResponse)
def readiness_md(dep_id: int, target_stage: str | None = None):
    _dep_or_404(dep_id)
    return service.readiness_report(dep_id, target_stage)["markdown"]


@app.get("/api/deployments/{dep_id}/export.csv")
def export_csv(dep_id: int):
    dep = _dep_or_404(dep_id)
    rows = db.latest_clean(dep_id)
    cols = [f["name"] for f in load_schema(dep["schema_name"])["fields"]]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="deployment_{dep_id}_clean.csv"'})


@app.post("/api/webhooks/{dep_id}")
async def webhook(dep_id: int, request: Request,
                  x_dp_timestamp: str = Header(...), x_dp_signature: str = Header(...),
                  x_dp_idempotency_key: str = Header(...)):
    dep = _dep_or_404(dep_id)
    body = await request.body()
    if len(body) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, "payload too large")
    ok, reason = webhooks.verify(dep["webhook_secret"], x_dp_timestamp, x_dp_signature, body,
                                 config.WEBHOOK_TOLERANCE_SEC)
    if not ok:
        raise HTTPException(401, reason)
    cached = db.idempotency_get(x_dp_idempotency_key, dep_id)
    if cached:
        return JSONResponse({**cached, "idempotent_replay": True})
    if dep["stage"] == "discovery":
        raise HTTPException(409, "deployment is still in discovery; move to integration first")
    try:
        result = service.execute_run(dep_id, body, "webhook.json", source="webhook")
    except ValueError as e:
        raise HTTPException(422, str(e))
    response = {"run_id": result["run_id"], "status": result["status"],
                "clean": result["metrics"]["clean"], "quarantined": result["metrics"]["quarantined"]}
    db.idempotency_put(x_dp_idempotency_key, dep_id, response)
    return response


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
