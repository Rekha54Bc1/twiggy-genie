import os


def _flag(name: str) -> bool:
    return os.getenv(name, "").lower() in {"1", "true", "yes"}


DATABASE_URL = os.getenv("DATABASE_URL") or "sqlite:///twiggy.db"  # an empty value also means SQLite
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_PRICE_IN = float(os.getenv("LLM_PRICE_IN_PER_MTOK", "0"))
LLM_PRICE_OUT = float(os.getenv("LLM_PRICE_OUT_PER_MTOK", "0"))
CONFIRM_TTL_SECONDS = int(os.getenv("CONFIRM_TTL_SECONDS", "300"))
HIGH_VALUE_LIMIT = 2000
SIM_STAGE_SECONDS = float(os.getenv("SIM_STAGE_SECONDS", "30"))
# The dataset README defines closed as is_open=false. Hour checks are opt-in.
ENFORCE_HOURS = _flag("ENFORCE_HOURS")
COOKIE_SECURE = _flag("COOKIE_SECURE")
ALLOWED_HOSTS = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()]
EVAL_TOKENS_PER_MINUTE = int(os.getenv("EVAL_TOKENS_PER_MINUTE", "120"))
SEED_DEMO = _flag("SEED_DEMO")
