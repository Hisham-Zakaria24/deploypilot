"""Transformation + validation pipeline with quarantine and quality scoring."""
import re
from collections import defaultdict

from . import coerce as C


def run_pipeline(rows: list[dict], mapping: dict, schema: dict, dayfirst: bool = False) -> dict:
    """mapping: canonical field -> source column. Returns clean rows, quarantine, metrics."""
    fields = schema["fields"]
    clean, quarantined = [], []
    seen: dict[str, dict] = defaultdict(dict)
    field_valid = defaultdict(int)
    field_present = defaultdict(int)
    field_seen = defaultdict(int)
    error_types: dict[str, int] = defaultdict(int)

    for idx, raw in enumerate(rows, start=2):  # row 1 is the header in a CSV
        out, errors = {}, []
        for f in fields:
            name = f["name"]
            field_seen[name] += 1
            src = mapping.get(name)
            val = raw.get(src) if src else None
            if C.is_null(val):
                out[name] = None
                if f.get("required"):
                    errors.append({"field": name, "code": "missing_required", "msg": f"{name} is required"})
                continue
            field_present[name] += 1
            try:
                v = C.coerce(f["type"], val, dayfirst)
                if f.get("enum"):
                    lookup = {e.lower(): e for e in f["enum"]}
                    if str(v).lower() not in lookup:
                        raise ValueError(f"{v!r} not in {f['enum']}")
                    v = lookup[str(v).lower()]
                if "min" in f and v < f["min"]:
                    raise ValueError(f"{v} < min {f['min']}")
                if "max" in f and v > f["max"]:
                    raise ValueError(f"{v} > max {f['max']}")
                if f.get("regex") and not re.fullmatch(f["regex"], str(v)):
                    raise ValueError(f"{v!r} fails pattern")
                out[name] = v
                field_valid[name] += 1
            except ValueError as e:
                out[name] = None
                errors.append({"field": name, "code": "invalid_value", "msg": str(e)})
        for f in fields:
            if f.get("unique") and out.get(f["name"]) is not None:
                prev = seen[f["name"]].get(out[f["name"]])
                if prev:
                    errors.append({"field": f["name"], "code": "duplicate",
                                   "msg": f"duplicate of row {prev}"})
                else:
                    seen[f["name"]][out[f["name"]]] = idx
        if errors:
            for e in errors:
                error_types[e["code"]] += 1
            quarantined.append({"row_number": idx, "errors": errors, "raw": raw})
        else:
            clean.append(out)

    total = len(rows)
    completeness = {f["name"]: round(field_present[f["name"]] / total, 4) if total else 0 for f in fields}
    validity = {f["name"]: round(field_valid[f["name"]] / field_present[f["name"]], 4)
                if field_present[f["name"]] else 1.0 for f in fields}
    req = [f["name"] for f in fields if f.get("required")]
    avg_req_comp = sum(completeness[n] for n in req) / len(req) if req else 1.0
    avg_valid = sum(validity.values()) / len(validity) if validity else 1.0
    clean_ratio = len(clean) / total if total else 0.0
    score = round(100 * (0.6 * clean_ratio + 0.2 * avg_req_comp + 0.2 * avg_valid), 2)
    return {
        "clean": clean,
        "quarantined": quarantined,
        "metrics": {
            "total": total, "clean": len(clean), "quarantined": len(quarantined),
            "quality_score": score, "completeness": completeness, "validity": validity,
            "error_types": dict(error_types),
        },
    }
