"""Webhook security & reliability primitives: HMAC signing, retry/backoff, circuit breaker."""
import hashlib
import hmac
import random
import time


def sign(secret: str, timestamp: int | str, body: bytes) -> str:
    msg = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def verify(secret: str, timestamp: str, signature: str, body: bytes,
           tolerance: int = 300, now: float | None = None) -> tuple[bool, str]:
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False, "invalid timestamp"
    now = time.time() if now is None else now
    if abs(now - ts) > tolerance:
        return False, "timestamp outside tolerance (possible replay)"
    expected = sign(secret, ts, body)
    sig = (signature or "").removeprefix("sha256=")
    if not hmac.compare_digest(expected, sig):
        return False, "signature mismatch"
    return True, "ok"


def retry(fn, attempts: int = 5, base: float = 0.5, max_delay: float = 30.0,
          jitter: float = 0.2, retry_on=(Exception,), sleep=time.sleep):
    """Exponential backoff with jitter. Re-raises the last error."""
    last = None
    for i in range(attempts):
        try:
            return fn()
        except retry_on as e:  # noqa: PERF203
            last = e
            if i == attempts - 1:
                break
            delay = min(max_delay, base * (2 ** i))
            delay *= 1 + random.uniform(-jitter, jitter)
            sleep(delay)
    raise last


class CircuitOpen(Exception):
    pass


class CircuitBreaker:
    """closed -> open after N consecutive failures -> half-open after reset_timeout."""

    def __init__(self, failure_threshold: int = 5, reset_timeout: float = 30.0, clock=time.monotonic):
        self.threshold, self.reset_timeout, self.clock = failure_threshold, reset_timeout, clock
        self.failures, self.opened_at = 0, None

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half_open" if self.clock() - self.opened_at >= self.reset_timeout else "open"

    def call(self, fn):
        if self.state == "open":
            raise CircuitOpen("circuit open; downstream is failing")
        try:
            out = fn()
        except Exception:
            self.failures += 1
            if self.failures >= self.threshold or self.state == "half_open":
                self.opened_at = self.clock()
            raise
        self.failures, self.opened_at = 0, None
        return out
