"""
Centralized configuration for Titan NSE AI Bot.

All configuration is sourced from environment variables so the exact same
codebase can run locally, in Docker, or on Render without modification.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _get_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _get_int(name: str, default: int) -> int:
    val = os.getenv(name)
    try:
        return int(val) if val is not None else default
    except ValueError:
        return default


def _get_list(name: str, default: str = "") -> list[str]:
    val = os.getenv(name, default)
    return [x.strip() for x in val.split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    # --- Telegram ---
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    telegram_admin_ids: list[str] = field(default_factory=lambda: _get_list("TELEGRAM_ADMIN_IDS"))
    telegram_webhook_url: str = os.getenv("TELEGRAM_WEBHOOK_URL", "")
    telegram_use_webhook: bool = _get_bool("TELEGRAM_USE_WEBHOOK", False)
    telegram_webhook_port: int = _get_int("PORT", 10000)

    # --- NSE endpoints ---
    nse_base_url: str = "https://www.nseindia.com"
    nse_option_chain_index_url: str = (
        "https://www.nseindia.com/api/option-chain-indices?symbol={symbol}"
    )
    nse_fii_stats_url: str = "https://www.nseindia.com/api/fiidiiTradeReact"
    nse_participant_oi_url: str = (
        "https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{date}.csv"
    )
    nse_participant_vol_url: str = (
        "https://nsearchives.nseindia.com/content/nsccl/fao_participant_vol_{date}.csv"
    )
    nse_fo_bhavcopy_url: str = (
        "https://nsearchives.nseindia.com/content/historical/DERIVATIVES/{year}/{mon}/"
        "fo{ddmmyyyy}bhav.csv.zip"
    )
    nse_fo_bhavcopy_udiff_url: str = (
        "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"
    )

    # --- Networking / anti-bot handling ---
    request_timeout_seconds: int = _get_int("REQUEST_TIMEOUT_SECONDS", 20)
    max_retries: int = _get_int("MAX_RETRIES", 5)
    retry_backoff_base_seconds: float = float(os.getenv("RETRY_BACKOFF_BASE_SECONDS", "1.5"))
    session_refresh_minutes: int = _get_int("SESSION_REFRESH_MINUTES", 25)

    # --- Symbols / instruments ---
    option_chain_symbol: str = os.getenv("OPTION_CHAIN_SYMBOL", "NIFTY")
    index_symbol_for_bhavcopy: str = os.getenv("BHAVCOPY_INDEX_SYMBOL", "NIFTY")

    # --- Scheduling ---
    timezone: str = os.getenv("TIMEZONE", "Asia/Kolkata")
    pre_market_hour: int = _get_int("PRE_MARKET_HOUR", 8)
    pre_market_minute: int = _get_int("PRE_MARKET_MINUTE", 45)
    intraday_refresh_minutes: int = _get_int("INTRADAY_REFRESH_MINUTES", 15)

    # --- Storage ---
    data_dir: Path = Path(os.getenv("DATA_DIR", "./data")).resolve()
    db_path: Path = Path(os.getenv("DB_PATH", "./data/titan_nse.db")).resolve()

    # --- Logging ---
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    log_dir: Path = Path(os.getenv("LOG_DIR", "./logs")).resolve()

    # --- Risk / report defaults ---
    default_lot_size: int = _get_int("DEFAULT_LOT_SIZE", 25)
    min_confidence_to_trade: int = _get_int("MIN_CONFIDENCE_TO_TRADE", 60)

    def validate(self) -> list[str]:
        """Return a list of human-readable problems with the current config."""
        problems = []
        if not self.telegram_bot_token:
            problems.append("TELEGRAM_BOT_TOKEN is not set.")
        if not self.telegram_chat_id:
            problems.append("TELEGRAM_CHAT_ID is not set (needed for scheduled broadcasts).")
        if self.telegram_use_webhook and not self.telegram_webhook_url:
            problems.append("TELEGRAM_USE_WEBHOOK is true but TELEGRAM_WEBHOOK_URL is empty.")
        return problems


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.log_dir.mkdir(parents=True, exist_ok=True)
settings.db_path.parent.mkdir(parents=True, exist_ok=True)
