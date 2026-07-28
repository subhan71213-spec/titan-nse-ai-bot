"""
Application-wide logging configuration.

Provides a single `get_logger(name)` factory used across all modules so that
log format, rotation, and levels stay consistent, and so Render's log
collector (which reads stdout) always receives structured, readable output.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from app.config import settings

_CONFIGURED = False

_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def _configure_root() -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return

    root = logging.getLogger()
    root.setLevel(settings.log_level.upper())

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    # Stream handler -> stdout (Render captures this automatically)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    # Rotating file handler -> persists on disk for local/debug use.
    try:
        file_handler = RotatingFileHandler(
            settings.log_dir / "titan_nse_bot.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        # Filesystem might be read-only in some deployment targets; stdout
        # logging above is sufficient in that case.
        pass

    # Quiet down noisy third-party libraries.
    for noisy in ("httpx", "httpcore", "apscheduler", "telegram", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    _configure_root()
    return logging.getLogger(name)
