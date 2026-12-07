"""Schema / volume drift detection between two profiles of the same feed."""


_SPECIFIC = {"int", "float", "date", "email", "phone", "bool"}
_NUMERIC = {"int", "float"}


def _breaking_type_change(old: str, new: str) -> bool:
    """string->specific is data getting cleaner; int<->float is benign; the rest is breaking."""
    if old == new or old == "string" or {old, new} <= _NUMERIC:
        return False
    return True


def detect_drift(prev: dict | None, cur: dict, null_spike: float = 0.20,
                 mapped_columns: set | None = None) -> dict:
    """mapped_columns: source columns the deployment depends on (None = treat all as mapped)."""
    if not prev:
        return {"has_drift": False, "severity": "none", "findings": [], "baseline": True}
    findings = []
    pc, cc = prev["columns"], cur["columns"]
    def mapped(col):
        return mapped_columns is None or col in mapped_columns

    for col in pc.keys() - cc.keys():
        findings.append({"severity": "high" if mapped(col) else "low", "type": "column_removed", "column": col,
                         "msg": f"Column '{col}' disappeared from the feed" + ("" if mapped(col) else " (unmapped, ignored by pipeline)")})
    for col in cc.keys() - pc.keys():
        findings.append({"severity": "low", "type": "column_added", "column": col,
                         "msg": f"New column '{col}' appeared"})
    for col in pc.keys() & cc.keys():
        if _breaking_type_change(pc[col]["type"], cc[col]["type"]):
            findings.append({"severity": "high" if mapped(col) else "low", "type": "type_changed", "column": col,
                             "msg": f"'{col}' changed type {pc[col]['type']} -> {cc[col]['type']}"})
        delta = cc[col]["null_rate"] - pc[col]["null_rate"]
        if delta >= null_spike:
            findings.append({"severity": "medium", "type": "null_spike", "column": col,
                             "msg": f"Null rate of '{col}' rose by {delta:.0%}"})
    p_rows, c_rows = prev.get("row_count", 0), cur.get("row_count", 0)
    if p_rows and (c_rows / p_rows < 0.5 or c_rows / p_rows > 2.0):
        findings.append({"severity": "medium", "type": "volume_shift", "column": None,
                         "msg": f"Row count moved {p_rows} -> {c_rows}"})
    rank = {"none": 0, "low": 1, "medium": 2, "high": 3}
    worst = max((f["severity"] for f in findings), key=lambda s: rank[s], default="none")
    return {"has_drift": bool(findings), "severity": worst, "findings": findings, "baseline": False}
