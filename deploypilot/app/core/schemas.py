import json
from functools import lru_cache
from pathlib import Path

_DIR = Path(__file__).resolve().parent.parent / "schemas"


@lru_cache(maxsize=None)
def load_schema(name: str) -> dict:
    path = _DIR / f"{name}.json"
    if not path.exists():
        raise KeyError(f"unknown schema '{name}'")
    return json.loads(path.read_text())


def list_schemas() -> list[str]:
    return sorted(p.stem for p in _DIR.glob("*.json"))
