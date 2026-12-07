"""Tolerant value parsers. Every parser raises ValueError on bad input."""
import math
import re
from datetime import date, datetime

NULL_TOKENS = {"", "null", "none", "n/a", "na", "nan", "-", "--", "nil", "undefined"}
TRUE_TOKENS = {"true", "t", "yes", "y"}
FALSE_TOKENS = {"false", "f", "no", "n"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-']+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

_ISO_FORMATS = ["%Y-%m-%d", "%Y/%m/%d"]
_DAY_FIRST = ["%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%m/%d/%Y", "%m-%d-%Y"]
_MONTH_FIRST = ["%m/%d/%Y", "%m-%d-%Y", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"]
_TEXT_FORMATS = ["%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y"]


def is_null(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip().lower() in NULL_TOKENS)


def parse_str(v) -> str:
    return str(v).strip()


def parse_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in TRUE_TOKENS or s == "1":
        return True
    if s in FALSE_TOKENS or s == "0":
        return False
    raise ValueError(f"not a boolean: {v!r}")


def parse_float(v) -> float:
    if isinstance(v, bool):
        raise ValueError("bool is not a number")
    if isinstance(v, (int, float)):
        out = float(v)
    else:
        s = str(v).strip()
        neg = s.startswith("(") and s.endswith(")")
        if neg:
            s = s[1:-1]
        s = re.sub(r"(?i)\b(usd|eur|gbp|inr)\b", "", s)
        s = re.sub(r"[\s$€£₹¥]", "", s)
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s):
            s = s.replace(",", "")
        elif re.fullmatch(r"-?\d+,\d{1,2}", s):  # European decimal comma
            s = s.replace(",", ".")
        try:
            out = float(s)
        except ValueError:
            raise ValueError(f"not a number: {v!r}") from None
        if neg:
            out = -out
    if not math.isfinite(out):
        raise ValueError(f"not finite: {v!r}")
    return out


def parse_int(v) -> int:
    f = parse_float(v)
    if f != int(f):
        raise ValueError(f"not an integer: {v!r}")
    return int(f)


def parse_date(v, dayfirst: bool = False) -> str:
    """Returns ISO date string YYYY-MM-DD."""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    formats = _ISO_FORMATS + (_DAY_FIRST if dayfirst else _MONTH_FIRST) + _TEXT_FORMATS
    for fmt in formats:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date: {v!r}")


def parse_email(v) -> str:
    s = str(v).strip().lower()
    if not EMAIL_RE.match(s):
        raise ValueError(f"invalid email: {v!r}")
    return s


def parse_phone(v) -> str:
    """Normalises to E.164. Assumes US (+1) for 10-digit numbers."""
    s = str(v).strip()
    if not re.fullmatch(r"\+?[\d\s().\-]{7,22}", s):
        raise ValueError(f"invalid phone: {v!r}")
    digits = re.sub(r"\D", "", s)
    if s.startswith("+"):
        if 8 <= len(digits) <= 15:
            return "+" + digits
    elif len(digits) == 10:
        return "+1" + digits
    elif len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    raise ValueError(f"invalid phone: {v!r}")


def coerce(type_name: str, value, dayfirst: bool = False):
    if type_name == "string":
        return parse_str(value)
    if type_name == "int":
        return parse_int(value)
    if type_name == "float":
        return parse_float(value)
    if type_name == "bool":
        return parse_bool(value)
    if type_name == "date":
        return parse_date(value, dayfirst)
    if type_name == "email":
        return parse_email(value)
    if type_name == "phone":
        return parse_phone(value)
    raise ValueError(f"unknown type {type_name}")
