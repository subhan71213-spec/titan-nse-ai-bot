"""
Automatic scheduler.

Runs the full pipeline (download -> parse -> analyze -> report) every
trading day shortly before market open, and pushes the resulting report
to the configured Telegram chat. NSE holidays are respected via a simple
weekday check plus an optional holiday-list override; for full accuracy
you can populate NSE_HOLIDAYS with the official NSE trading holiday list
for the year.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from telegram import Bot
from telegram.constants import ParseMode

from app.analysis.report_generator import format_report_text
from app.config import settings
from app.logger import get_logger
from app.pipeline import run_full_pipeline

logger = get_logger(__name__)

# Populate with 'YYYY-MM-DD' strings for official NSE trading holidays to
# skip scheduled runs on those dates. Left empty by default; the weekday
# check alone covers weekends.
NSE_HOLIDAYS: set[str] = set()


def _is_trading_day(d: date) -> bool:
    if d.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    if d.isoformat() in NSE_HOLIDAYS:
        return False
    return True


async def _broadcast_report(bot: Bot, text: str) -> None:
    if not settings.telegram_chat_id:
        logger.warning("TELEGRAM_CHAT_ID not set; skipping broadcast.")
        return
    try:
        await bot.send_message(
            chat_id=settings.telegram_chat_id, text=text, parse_mode=ParseMode.MARKDOWN
        )
        logger.info("Morning report broadcast to chat %s", settings.telegram_chat_id)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to broadcast report to Telegram.")


async def run_morning_job(bot: Bot) -> None:
    today = date.today()
    if not _is_trading_day(today):
        logger.info("%s is not a trading day; skipping scheduled run.", today)
        return

    logger.info("Running scheduled pre-market pipeline for %s", today)
    try:
        loop = asyncio.get_event_loop()
        report = await loop.run_in_executor(None, run_full_pipeline, today, True)
        text = format_report_text(report)
        await _broadcast_report(bot, text)
    except Exception:  # noqa: BLE001
        logger.exception("Scheduled morning job failed.")
        await _broadcast_report(
            bot,
            f"*Titan NSE AI Bot*\n\nScheduled run failed for {today}. "
            "Check server logs / use /analysis to retry manually.",
        )


def start_scheduler(bot: Bot) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=settings.timezone)

    scheduler.add_job(
        run_morning_job,
        trigger=CronTrigger(
            hour=settings.pre_market_hour,
            minute=settings.pre_market_minute,
            day_of_week="mon-fri",
            timezone=settings.timezone,
        ),
        args=[bot],
        id="titan_morning_job",
        replace_existing=True,
        misfire_grace_time=60 * 30,
    )

    logger.info(
        "Scheduler configured: pre-market job at %02d:%02d %s on weekdays.",
        settings.pre_market_hour,
        settings.pre_market_minute,
        settings.timezone,
    )

    scheduler.start()
    return scheduler
