"""
Titan NSE AI Bot - entrypoint.

Run with:  python -m app.main
"""

from __future__ import annotations

import sys

from app.config import settings
from app.logger import get_logger
from app.telegram_bot.bot import run_bot

logger = get_logger(__name__)


def main() -> None:
    problems = settings.validate()
    if problems:
        for p in problems:
            logger.error("Config problem: %s", p)
        if not settings.telegram_bot_token:
            logger.critical("Cannot start without TELEGRAM_BOT_TOKEN. Exiting.")
            sys.exit(1)

    logger.info("Starting Titan NSE AI Bot v1.0.0 ...")
    run_bot()


if __name__ == "__main__":
    main()
