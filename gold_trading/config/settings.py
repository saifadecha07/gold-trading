"""All environment-based configuration in one place."""
import os

# ── Database ──────────────────────────────────────────────────────────────────
DB_FILE: str = os.getenv("DB_PATH", "trade_history.db")
DATABASE_URL: str | None = os.getenv("DATABASE_URL")
DB_IS_POSTGRES: bool = bool(DATABASE_URL)

# ── External API keys ─────────────────────────────────────────────────────────
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
FINNHUB_API_KEY: str = os.getenv("FINNHUB_API_KEY", "")
TWELVE_DATA_API_KEY: str = os.getenv("TWELVE_DATA_API_KEY", "")
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

# ── Trade Log ─────────────────────────────────────────────────────────────────
TRADE_LOG_API_KEY: str = os.getenv("TRADE_LOG_API_KEY", "")
TRADE_LOG_BASE_URL: str = (
    os.getenv("TRADE_LOG_BASE_URL") or "https://goldtrade-logs-api.poonnatuch.workers.dev"
).rstrip("/")
TRADE_LOG_TIMEOUT_SEC: int = max(3, int(os.getenv("TRADE_LOG_TIMEOUT_SEC", "10")))
TRADE_LOG_ENABLED: bool = os.getenv("TRADE_LOG_ENABLED", "true").strip().lower() not in (
    "0", "false", "no", "off",
)

# ── LLM ───────────────────────────────────────────────────────────────────────
LLM_MAX_RETRIES: int = max(1, int(os.getenv("LLM_MAX_RETRIES", "3")))
TD_MAX_WAIT_SEC: int = int(os.getenv("TD_MAX_WAIT_SEC", "120"))
GEMINI_SENTIMENT_MODEL: str = os.getenv("GEMINI_SENTIMENT_MODEL", "gemini-2.5-flash")
GEMINI_TRADING_MODEL: str = os.getenv("GEMINI_TRADING_MODEL", "gemini-3-flash-preview")
GEMINI_FALLBACK_MODEL: str = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash")
GEMINI_THINKING_LEVEL: str = os.getenv("GEMINI_THINKING_LEVEL", "medium")
GEMINI_FALLBACK_THINKING_LEVEL: str = os.getenv("GEMINI_FALLBACK_THINKING_LEVEL", "low")

# ── Session / Quota ───────────────────────────────────────────────────────────
QUOTA_MIN_TRADES: int = int(os.getenv("QUOTA_MIN_TRADES", "2"))
ALPHA_SCORE_THRESHOLD: int = int(os.getenv("ALPHA_SCORE_THRESHOLD", "4"))
QUOTA_SCORE_THRESHOLD: int = int(os.getenv("QUOTA_SCORE_THRESHOLD", "3"))
SPREAD_LIMIT_THB: int = int(os.getenv("SPREAD_LIMIT_THB", "125"))

# ── Emergency ─────────────────────────────────────────────────────────────────
EMERGENCY_MINUTES: int = int(os.getenv("EMERGENCY_MINUTES", "60"))
HARD_EMERGENCY_MINUTES: int = int(os.getenv("HARD_EMERGENCY_MINUTES", "30"))
FINAL_EMERGENCY_MINUTES: int = int(os.getenv("FINAL_EMERGENCY_MINUTES", "10"))
EMERGENCY_SCORE_THRESHOLD: int = int(os.getenv("EMERGENCY_SCORE_THRESHOLD", "2"))
EMERGENCY_MIN_SCORE: int = int(os.getenv("EMERGENCY_MIN_SCORE", "1"))

# ── SL / TP ───────────────────────────────────────────────────────────────────
MIN_SL_DISTANCE_THB: int = int(os.getenv("MIN_SL_DISTANCE_THB", "150"))
MIN_TP_DISTANCE_THB: int = int(os.getenv("MIN_TP_DISTANCE_THB", "200"))
EMERGENCY_SL_THB: int = int(os.getenv("EMERGENCY_SL_THB", "150"))
EMERGENCY_TP_THB: int = int(os.getenv("EMERGENCY_TP_THB", "200"))
FINAL_SL_THB: int = int(os.getenv("FINAL_SL_THB", "100"))
FINAL_TP_THB: int = int(os.getenv("FINAL_TP_THB", "100"))

# ── Time Exit ─────────────────────────────────────────────────────────────────
TIME_EXIT_MINUTES: int = int(os.getenv("TIME_EXIT_MINUTES", "150"))
TIME_EXIT_EXTEND_MIN: int = int(os.getenv("TIME_EXIT_EXTEND_MIN", "180"))
TIME_EXIT_LOSS_PCT: float = float(os.getenv("TIME_EXIT_LOSS_PCT", "40"))
PRE_CLOSE_MINUTES: int = int(os.getenv("PRE_CLOSE_MINUTES", "10"))

# ── Risk / Sizing ─────────────────────────────────────────────────────────────
MIN_TRADE_AMOUNT_THB: int = int(os.getenv("MIN_TRADE_AMOUNT_THB", "1000"))
CASH_BUFFER_THB: int = int(os.getenv("CASH_BUFFER_THB", "0"))
MAX_DAILY_LOSS_THB: int = int(os.getenv("MAX_DAILY_LOSS_THB", "150"))
MAX_SESSION_LOSS_THB: int = int(os.getenv("MAX_SESSION_LOSS_THB", "50"))
TRAILING_STOP_PCT: float = float(os.getenv("TRAILING_STOP_PCT", "0.5"))
SL_COOLDOWN_MINUTES: int = int(os.getenv("SL_COOLDOWN_MINUTES", "60"))
RISK_PER_TRADE_PCT: float = float(os.getenv("RISK_PER_TRADE_PCT", "3.0"))
SL_ROUND_BUFFER_THB: int = int(os.getenv("SL_ROUND_BUFFER_THB", "20"))
SL_ROUND_SHIFT_THB: int = int(os.getenv("SL_ROUND_SHIFT_THB", "30"))
RANGING_SCORE_THRESHOLD: int = int(os.getenv("RANGING_SCORE_THRESHOLD", "4"))
NEWS_BLACKOUT_MINUTES: int = int(os.getenv("NEWS_BLACKOUT_MINUTES", "5"))
CONSEC_SL_TRIGGER: int = int(os.getenv("CONSEC_SL_TRIGGER", "2"))
CONSEC_SL_THRESHOLD: int = int(os.getenv("CONSEC_SL_THRESHOLD", "5"))


def validate_required() -> None:
    """Crash early with clear message if required keys are missing."""
    missing = [
        k for k, v in [
            ("GEMINI_API_KEY", GEMINI_API_KEY),
            ("FINNHUB_API_KEY", FINNHUB_API_KEY),
            ("TWELVE_DATA_API_KEY", TWELVE_DATA_API_KEY),
        ] if not v
    ]
    if missing:
        raise EnvironmentError(f"Missing required env vars: {', '.join(missing)}")
