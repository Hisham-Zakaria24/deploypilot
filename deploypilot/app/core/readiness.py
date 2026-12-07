"""Go-live readiness gates + Markdown runbook generation."""
from datetime import datetime, timezone

GATES_BY_STAGE = {
    "discovery": {"min_quality": 0, "min_runs": 0},
    "integration": {"min_quality": 80, "min_runs": 1},
    "uat": {"min_quality": 90, "min_runs": 2},
    "go_live": {"min_quality": 95, "min_runs": 3},
    "hypercare": {"min_quality": 95, "min_runs": 3},
}


def evaluate(deployment: dict, schema: dict, runs: list[dict], target_stage: str | None = None) -> dict:
    """runs: newest first."""
    stage = target_stage or deployment["stage"]
    cfg = GATES_BY_STAGE[stage]
    mapping = deployment.get("mapping", {})
    required = [f["name"] for f in schema["fields"] if f.get("required")]
    missing = [r for r in required if r not in mapping]
    latest = next((r for r in runs if r["status"] == "success"), None)  # last published run
    recent = runs[: max(cfg["min_runs"], 1)]
    gates = [
        {"name": "Required fields mapped", "passed": not missing,
         "detail": "all mapped" if not missing else f"missing: {', '.join(missing)}"},
        {"name": f"Quality >= {cfg['min_quality']}",
         "passed": bool(latest) and latest["quality_score"] >= cfg["min_quality"] if cfg["min_quality"] else True,
         "detail": f"last good run={latest['quality_score']}" if latest else "no successful run yet"},
        {"name": f"At least {cfg['min_runs']} successful run(s)",
         "passed": len([r for r in runs if r["status"] == "success"]) >= cfg["min_runs"],
         "detail": f"{len([r for r in runs if r['status'] == 'success'])} successful"},
        {"name": "No high-severity drift in recent runs",
         "passed": all((r.get("drift") or {}).get("severity") != "high" for r in recent),
         "detail": "clean" if all((r.get("drift") or {}).get("severity") != "high" for r in recent) else "high drift found"},
        {"name": "Quarantine rate < 5%",
         "passed": (not latest) or (latest["total"] == 0) or latest["quarantined"] / latest["total"] < 0.05,
         "detail": f"{latest['quarantined']}/{latest['total']}" if latest else "n/a"},
        {"name": "Webhook secret provisioned", "passed": bool(deployment.get("webhook_secret")), "detail": ""},
    ]
    passed = sum(g["passed"] for g in gates)
    return {"stage": stage, "ready": passed == len(gates), "score": round(100 * passed / len(gates)), "gates": gates}


def risks(report: dict, runs: list[dict]) -> list[dict]:
    out = []
    for g in report["gates"]:
        if not g["passed"]:
            out.append({"risk": g["name"], "impact": "high" if "drift" in g["name"] or "mapped" in g["name"] else "medium",
                        "mitigation": MITIGATIONS.get(g["name"].split(" >=")[0].split(" <")[0], "Investigate and re-run validation.")})
    return out


MITIGATIONS = {
    "Required fields mapped": "Review mapping with the customer's data owner; confirm column semantics.",
    "Quality": "Inspect top error types; agree cleansing rules or fix at source.",
    "No high-severity drift in recent runs": "Confirm upstream schema change; update mapping and re-baseline.",
    "Quarantine rate": "Review quarantined rows with the customer; decide fix-at-source vs. rule relaxation.",
    "Webhook secret provisioned": "Rotate and share secret via a secure channel.",
}


def to_markdown(deployment: dict, report: dict, runs: list[dict]) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"# Go-Live Readiness: {deployment['customer']} / {deployment['name']}",
             f"_Generated {now}_  ", f"**Stage:** `{report['stage']}`  |  **Readiness:** {report['score']}%  |  "
             f"**Decision:** {'GO' if report['ready'] else 'NO-GO'}", "", "## Gates", ""]
    for g in report["gates"]:
        lines.append(f"- [{'x' if g['passed'] else ' '}] **{g['name']}** {('- ' + g['detail']) if g['detail'] else ''}")
    rs = risks(report, runs)
    lines += ["", "## Risk register", ""]
    lines += [f"| {r['risk']} | {r['impact']} | {r['mitigation']} |" for r in rs] if rs else ["_No open risks._"]
    if rs:
        lines.insert(len(lines) - len(rs), "| Risk | Impact | Mitigation |\n|---|---|---|")
    lines += ["", "## Recent runs", "", "| # | Source | Status | Quality | Rows | Quarantined |", "|---|---|---|---|---|---|"]
    for r in runs[:10]:
        lines.append(f"| {r['id']} | {r['source']} | {r['status']} | {r['quality_score']} | {r['total']} | {r['quarantined']} |")
    lines += ["", "## Rollback plan", "",
              "1. Pause the inbound webhook (set stage back to `integration`).",
              "2. Revert mapping to the last version in the audit log.",
              "3. Re-run the last known-good file to confirm baseline.",
              "4. Notify the customer technical contact and open a post-incident review."]
    return "\n".join(lines)
