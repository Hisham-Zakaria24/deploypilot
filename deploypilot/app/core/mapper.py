"""Schema mapper: matches messy source columns to a canonical schema.

Score = 0.55 * name similarity + 0.25 * value validity + 0.20 * type compatibility.
Assignment is one-to-one and greedy by descending score.
"""
import re
from difflib import SequenceMatcher

from .. import config
from . import coerce as C

ABBREV = {
    "cust": "customer", "qty": "quantity", "amt": "amount", "num": "number", "no": "number",
    "nbr": "number", "dt": "date", "ph": "phone", "tel": "phone", "curr": "currency",
    "ccy": "currency", "addr": "address", "desc": "description", "txn": "transaction",
    "ord": "order", "mob": "mobile", "stat": "status",
}
STOP = {"the", "of", "a", "an"}

TYPE_COMPAT = {
    ("string", "string"): 1.0, ("int", "int"): 1.0, ("float", "float"): 1.0,
    ("int", "float"): 0.9, ("float", "int"): 0.4, ("date", "date"): 1.0,
    ("email", "email"): 1.0, ("phone", "phone"): 1.0, ("int", "phone"): 0.7,
    ("bool", "bool"): 1.0, ("int", "string"): 0.6, ("float", "string"): 0.5,
    ("string", "email"): 0.5, ("string", "phone"): 0.4, ("string", "date"): 0.3,
    ("phone", "string"): 0.6, ("email", "string"): 0.6, ("date", "string"): 0.6,
    ("string", "int"): 0.2, ("string", "float"): 0.2, ("string", "bool"): 0.3,
    ("int", "bool"): 0.5,
}


def tokens(name: str) -> list[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    s = re.sub(r"[^A-Za-z0-9]+", " ", s.replace("#", " number ")).lower().split()
    return [ABBREV.get(t, t) for t in s if t not in STOP]


def norm(name: str) -> str:
    return " ".join(tokens(name))


def name_similarity(source: str, field: dict) -> float:
    s_norm = norm(source)
    s_tokens = set(s_norm.split())
    best = 0.0
    for cand in [field["name"].replace("_", " ")] + field.get("aliases", []):
        c_norm = norm(cand)
        if s_norm == c_norm:
            return 1.0
        c_tokens = set(c_norm.split())
        union = s_tokens | c_tokens
        jacc = len(s_tokens & c_tokens) / len(union) if union else 0.0
        seq = SequenceMatcher(None, s_norm, c_norm).ratio()
        best = max(best, 0.6 * jacc + 0.4 * seq)
    return min(best, 0.99)


def value_validity(samples: list, field: dict, dayfirst: bool) -> float:
    vals = [v for v in samples if not C.is_null(v)]
    if not vals:
        return 0.5
    ok = 0
    enum = {e.lower() for e in field.get("enum", [])}
    for v in vals:
        try:
            out = C.coerce(field["type"], v, dayfirst)
            if enum and str(out).lower() not in enum:
                continue
            ok += 1
        except ValueError:
            pass
    return ok / len(vals)


def suggest_mapping(profile: dict, rows: list[dict], schema: dict, dayfirst: bool = False) -> dict:
    cols = profile["columns"]
    fields = schema["fields"]
    sample_rows = rows[:200]
    pairs = []
    for fld in fields:
        for col, info in cols.items():
            samples = [r.get(col) for r in sample_rows]
            n = name_similarity(col, fld)
            v = value_validity(samples, fld, dayfirst)
            t = TYPE_COMPAT.get((info["type"], fld["type"]), 0.0)
            score = 0.55 * n + 0.25 * v + 0.20 * t
            # Strong name match with unusable values is suspicious; cap it.
            if n >= 0.9 and v < 0.5:
                score = min(score, 0.65)
            pairs.append((score, fld["name"], col, n, v, t))
    pairs.sort(reverse=True)
    used_f, used_c, result = set(), set(), {}
    for score, f, c, n, v, t in pairs:
        if f in used_f or c in used_c or score < config.REVIEW_THRESHOLD * 0.8:
            continue
        used_f.add(f)
        used_c.add(c)
        status = "auto" if score >= config.AUTO_THRESHOLD else "review" if score >= config.REVIEW_THRESHOLD else "weak"
        result[f] = {"source": c, "confidence": round(score, 3), "status": status,
                     "evidence": {"name": round(n, 2), "values": round(v, 2), "type": round(t, 2)}}
    unmapped_fields = [f["name"] for f in fields if f["name"] not in result]
    missing_required = [f["name"] for f in fields if f.get("required") and f["name"] not in result]
    unused_columns = [c for c in cols if c not in used_c]
    return {"mappings": result, "unmapped_fields": unmapped_fields,
            "missing_required": missing_required, "unused_columns": unused_columns}


def flat_mapping(suggestion: dict, min_status: str = "review") -> dict:
    """{'order_id': 'Order No', ...} from a suggestion, keeping auto (and optionally review) matches."""
    allowed = {"auto"} if min_status == "auto" else {"auto", "review"}
    return {f: m["source"] for f, m in suggestion["mappings"].items() if m["status"] in allowed}
