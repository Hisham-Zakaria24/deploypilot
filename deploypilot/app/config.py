"""Central configuration, all overridable via environment variables."""
import os

DB_PATH = os.getenv("DP_DB_PATH", "deploypilot.db")
MAX_ROWS = int(os.getenv("DP_MAX_ROWS", "200000"))
MAX_UPLOAD_MB = int(os.getenv("DP_MAX_UPLOAD_MB", "25"))
DAYFIRST = os.getenv("DP_DAYFIRST", "false").lower() == "true"
WEBHOOK_TOLERANCE_SEC = int(os.getenv("DP_WEBHOOK_TOLERANCE_SEC", "300"))
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.getenv("DP_LLM_MODEL", "claude-sonnet-4-5")

# Mapping confidence thresholds
AUTO_THRESHOLD = float(os.getenv("DP_AUTO_THRESHOLD", "0.80"))
REVIEW_THRESHOLD = float(os.getenv("DP_REVIEW_THRESHOLD", "0.50"))

STAGES = ["discovery", "integration", "uat", "go_live", "hypercare"]

# If set, every /api route except /api/health and signed webhooks requires header X-API-Key.
API_KEY = os.getenv("DP_API_KEY", "")
