"""File loading + column profiling (type inference, null rates, samples)."""
import csv
import io
import json
from typing import Any

from . import coerce as C

PRIORITY = [
    ("bool", {"bool"}),
    ("int", {"int"}),
    ("float", {"int", "float"}),
    ("date", {"date"}),
    ("email", {"email"}),
    ("phone", {"phone"}),
]
TYPE_THRESHOLD = 0.90


def _flatten(obj: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in obj.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        elif isinstance(v, list):
            out[key] = json.dumps(v)
        else:
            out[key] = v
    return out


def load_rows(content, filename: str = "", max_rows: int = 200000):
    """Parse CSV / JSON / JSONL into (rows, columns). Raises ValueError on garbage."""
    if isinstance(content, bytes):
        content = content.decode("utf-8-sig", errors="replace")
    text = content.lstrip("\ufeff")
    stripped = text.lstrip()
    name = filename.lower()
    rows: list[dict] = []
    if name.endswith(".jsonl") or (stripped.startswith("{") and "\n{" in stripped):
        for line in text.splitlines():
            if line.strip():
                rows.append(_flatten(json.loads(line)))
    elif name.endswith(".json") or stripped[:1] in "[{":
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("records") or data.get("data") or [data]
        if not isinstance(data, list):
            raise ValueError("JSON must be a list of objects")
        rows = [_flatten(r) for r in data if isinstance(r, dict)]
    else:
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        for r in reader:
            rows.append({(k or "").strip(): v for k, v in r.items() if k is not None})
    if not rows:
        raise ValueError("no rows found")
    if len(rows) > max_rows:
        raise ValueError(f"too many rows ({len(rows)} > {max_rows})")
    columns: list[str] = []
    for r in rows:
        for k in r:
            if k not in columns:
                columns.append(k)
    return rows, columns


def detect_value_type(v: Any, dayfirst: bool = False) -> str:
    s = str(v).strip()
    if s.lower() in {"true", "false", "yes", "no", "y", "n", "t", "f"}:
        return "bool"
    for name, fn in (
        ("int", C.parse_int),
        ("float", C.parse_float),
        ("date", lambda x: C.parse_date(x, dayfirst)),
        ("email", C.parse_email),
        ("phone", C.parse_phone),
    ):
        try:
            fn(s)
            return name
        except ValueError:
            continue
    return "string"


def profile_columns(rows: list[dict], columns: list[str], dayfirst: bool = False) -> dict:
    total = len(rows)
    profile = {}
    for col in columns:
        values = [r.get(col) for r in rows]
        non_null = [v for v in values if not C.is_null(v)]
        counts: dict[str, int] = {}
        for v in non_null[:2000]:
            t = detect_value_type(v, dayfirst)
            counts[t] = counts.get(t, 0) + 1
        sampled = sum(counts.values())
        col_type = "string"
        if sampled:
            for tname, accept in PRIORITY:
                if sum(counts.get(a, 0) for a in accept) / sampled >= TYPE_THRESHOLD:
                    col_type = tname
                    break
        uniq = len({str(v).strip() for v in non_null})
        profile[col] = {
            "type": col_type,
            "null_rate": round(1 - len(non_null) / total, 4) if total else 0.0,
            "unique_ratio": round(uniq / len(non_null), 4) if non_null else 0.0,
            "samples": [str(v) for v in non_null[:5]],
        }
    return {"row_count": total, "columns": profile}
