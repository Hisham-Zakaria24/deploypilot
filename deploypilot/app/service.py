"""Business logic shared by the API, the CLI demo and the tests (no web framework needed)."""
from . import config, db
from .core import drift as drift_mod
from .core import llm, mapper, pipeline, profiler, readiness
from .core.schemas import load_schema


def analyze(content, filename: str, schema_name: str, use_llm: bool = True, dayfirst: bool | None = None) -> dict:
    dayfirst = config.DAYFIRST if dayfirst is None else dayfirst
    schema = load_schema(schema_name)
    rows, cols = profiler.load_rows(content, filename, config.MAX_ROWS)
    profile = profiler.profile_columns(rows, cols, dayfirst)
    suggestion = mapper.suggest_mapping(profile, rows, schema, dayfirst)
    if use_llm and suggestion["unmapped_fields"]:
        wanted = [f for f in schema["fields"] if f["name"] in suggestion["unmapped_fields"]]
        spare = {c: profile["columns"][c]["samples"] for c in suggestion["unused_columns"]}
        for fname, col in llm.suggest_with_llm(wanted, spare).items():
            suggestion["mappings"][fname] = {"source": col, "confidence": 0.6, "status": "review",
                                             "evidence": {"llm": True}}
            suggestion["unmapped_fields"].remove(fname)
            if col in suggestion["unused_columns"]:
                suggestion["unused_columns"].remove(col)
        suggestion["missing_required"] = [f["name"] for f in schema["fields"]
                                          if f.get("required") and f["name"] not in suggestion["mappings"]]
    return {"profile": profile, "suggestion": suggestion}


def execute_run(dep_id: int, content, filename: str, source: str = "upload",
                dayfirst: bool | None = None, path=None) -> dict:
    dep = db.get_deployment(dep_id, path)
    if not dep:
        raise KeyError("deployment not found")
    if not dep["mapping"]:
        raise ValueError("mapping not configured; call analyze and save a mapping first")
    dayfirst = config.DAYFIRST if dayfirst is None else dayfirst
    schema = load_schema(dep["schema_name"])
    rows, cols = profiler.load_rows(content, filename, config.MAX_ROWS)
    profile = profiler.profile_columns(rows, cols, dayfirst)
    prev_runs = db.list_runs(dep_id, 1, path)
    drift = drift_mod.detect_drift(prev_runs[0]["profile"] if prev_runs else None, profile,
                                   mapped_columns=set(dep["mapping"].values()))
    result = pipeline.run_pipeline(rows, dep["mapping"], schema, dayfirst)
    status = "failed" if result["metrics"]["total"] and not result["clean"] else "success"
    if drift["severity"] == "high":
        status = "drift_hold" if status == "success" else status
    run_id = db.save_run(dep_id, source, status, result, profile, drift, path, persist_clean=(status == "success"))
    return {"run_id": run_id, "status": status, "metrics": result["metrics"], "drift": drift,
            "quarantine_preview": result["quarantined"][:20]}


def readiness_report(dep_id: int, target_stage: str | None = None, path=None) -> dict:
    dep = db.get_deployment(dep_id, path)
    if not dep:
        raise KeyError("deployment not found")
    schema = load_schema(dep["schema_name"])
    runs = db.list_runs(dep_id, 10, path)
    report = readiness.evaluate(dep, schema, runs, target_stage)
    return {"report": report, "markdown": readiness.to_markdown(dep, report, runs)}
