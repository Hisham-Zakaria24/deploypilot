"""Optional LLM assist for low-confidence mappings. Fully optional: returns {} on any failure."""
import json
import urllib.request

from .. import config


def suggest_with_llm(unmapped_fields: list[dict], unused_columns: dict, timeout: int = 20) -> dict:
    """unused_columns: {col: [sample values]}. Returns {field_name: source_column}."""
    if not config.ANTHROPIC_API_KEY or not unmapped_fields or not unused_columns:
        return {}
    prompt = (
        "You map messy customer columns to a canonical schema. Respond with ONLY a JSON object "
        "{canonical_field: source_column} using only the listed columns; omit fields you are unsure about.\n"
        f"Canonical fields: {json.dumps([{k: f.get(k) for k in ('name','type','aliases','enum')} for f in unmapped_fields])}\n"
        f"Source columns with samples: {json.dumps(unused_columns)}"
    )
    body = json.dumps({"model": config.ANTHROPIC_MODEL, "max_tokens": 600,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body, method="POST",
        headers={"content-type": "application/json", "x-api-key": config.ANTHROPIC_API_KEY,
                 "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        text = "".join(b.get("text", "") for b in data.get("content", []))
        start, end = text.find("{"), text.rfind("}")
        parsed = json.loads(text[start:end + 1])
        valid_f = {f["name"] for f in unmapped_fields}
        return {k: v for k, v in parsed.items() if k in valid_f and v in unused_columns}
    except Exception:
        return {}
