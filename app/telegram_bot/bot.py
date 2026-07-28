"""
Telegram bot application builder.

Supports two run modes, controlled by TELEGRAM_USE_WEBHOOK:
  - Polling (default): simplest, works well on Render "Background Worker"
    or "Web Service" instances; no public URL required.
  - Webhook: for lower latency / lower resource usage, set
    TELEGRAM_USE_WEBHOOK=true and TELEGRAM_WEBHOOK_URL to your Render
    external URL. Requires the service to be a Render "Web Service" bound
    to $PORT.
"""

from __future__ import annotations

from telegram.ext import Application, CommandHandler

from app.config import settings
from app.logger import get_logger
from app.scheduler.scheduler import start_scheduler
from app.storage import data_store
from app.telegram_bot import handlers

logger = get_logger(__name__)


async def _post_init(application: Application) -> None:
    """Runs once inside the bot's own asyncio event loop, right before
    polling/webhook starts. Used to initialize the DB and start the
    APScheduler instance in the same loop so its async jobs work
    correctly regardless of run mode."""
    data_store.init_db()
    scheduler = start_scheduler(application.bot)
    application.bot_data["scheduler"] = scheduler


def build_application() -> Application:
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set; cannot start bot.")

    application = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .post_init(_post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", handlers.cmd_start))
    application.add_handler(CommandHandler("help", handlers.cmd_help))
    application.add_handler(CommandHandler("analysis", handlers.cmd_analysis))
    application.add_handler(CommandHandler("optionchain", handlers.cmd_optionchain))
    application.add_handler(CommandHandler("fii", handlers.cmd_fii))
    application.add_handler(CommandHandler("oi", handlers.cmd_oi))
    application.add_handler(CommandHandler("bhavcopy", handlers.cmd_bhavcopy))
    application.add_handler(CommandHandler("report", handlers.cmd_report))

    application.add_error_handler(handlers.error_handler)

    return application


def run_bot() -> None:
    application = build_application()

    if settings.telegram_use_webhook:
        logger.info("Starting Telegram bot in WEBHOOK mode on port %s", settings.telegram_webhook_port)
        application.run_webhook(
            listen="0.0.0.0",
            port=settings.telegram_webhook_port,
            url_path=settings.telegram_bot_token,
            webhook_url=f"{settings.telegram_webhook_url.rstrip('/')}/{settings.telegram_bot_token}",
        )
    else:
        logger.info("Starting Telegram bot in POLLING mode.")
        application.run_polling(drop_pending_updates=True)
