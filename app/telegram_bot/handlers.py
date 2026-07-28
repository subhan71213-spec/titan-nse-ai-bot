"""
Telegram command handlers for Titan NSE AI Bot.

Commands:
    /start        - Welcome + command list
    /help         - Command list
    /analysis     - Full combined analysis (FII + Participant + Options + SMC)
    /optionchain  - Option chain summary (PCR, Max Pain, S/R, ATM)
    /fii          - FII derivatives statistics summary
    /oi           - Participant-wise OI summary
    /bhavcopy     - FO Bhavcopy summary
    /report       - Final trading report (bias, entry, SL, targets, confidence)
"""

from __future__ import annotations

import asyncio
from datetime import date

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from app.analysis.report_generator import format_report_text
from app.config import settings
from app.logger import get_logger
from app.nse import downloader, parser
from app.pipeline import run_full_pipeline
from app.storage import data_store

logger = get_logger(__name__)

_HELP_TEXT = (
    "*Titan NSE AI Bot - Commands*\n\n"
    "/start - Welcome message\n"
    "/help - Show this help\n"
    "/analysis - Full combined market analysis\n"
    "/optionchain - Option chain summary (PCR, Max Pain, S/R)\n"
    "/fii - FII derivatives statistics\n"
    "/oi - Participant-wise Open Interest\n"
    "/bhavcopy - FO Bhavcopy summary\n"
    "/report - Final trading report with entry/SL/targets\n"
)


def _is_authorized(update: Update) -> bool:
    """If TELEGRAM_ADMIN_IDS is configured, restrict command usage to those
    user IDs. If empty, the bot is open (useful for personal/small-group use)."""
    if not settings.telegram_admin_ids:
        return True
    user_id = str(update.effective_user.id) if update.effective_user else ""
    return user_id in settings.telegram_admin_ids


async def _unauthorized_reply(update: Update) -> None:
    await update.message.reply_text("You are not authorized to use this bot.")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return await _unauthorized_reply(update)
    await update.message.reply_text(
        "Welcome to *Titan NSE AI Bot* \U0001F4C8\n\n"
        "I track FII derivatives data, participant-wise OI, the NIFTY "
        "option chain and FO bhavcopy every trading day, combine it with "
        "Smart Money Concepts structure analysis, and generate a daily "
        "trading report.\n\n" + _HELP_TEXT,
        parse_mode=ParseMode.MARKDOWN,
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return await _unauthorized_reply(update)
    await update.message.reply_text(_HELP_TEXT, parse_mode=ParseMode.MARKDOWN)


async def _run_pipeline_async(trade_date: date, download: bool = True):
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, run_full_pipeline, trade_date, download)


async def _download_async(download_fn, trade_date: date):
    """Run a single blocking `downloader.download_*` call off the event
    loop, so per-command handlers can fetch fresh data on demand instead
    of depending on /analysis or /report having already run today."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, download_fn, trade_date)


async def cmd_analysis(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return await _unauthorized_reply(update)

    await update.message.reply_text("Running full analysis, please wait...")
    try:
        report = await _run_pipeline_async(date.today())
        text = format_report_text(report)
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except Exception as exc:  # noqa: BLE001 - surface any failure to the user
        logger.exception("cmd_analysis failed")
        await update.message.reply_text(f"Analysis failed: {exc}")


async def cmd_optionchain(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return await _unauthorized_reply(update)

    trade_date = date.today()
    try:
        dl = await _download_async(downloader.download_option_chain, trade_date)
        if not dl.success:
            await update.message.reply_text(f"Could not fetch option chain: {dl.error}")
            return

        oc_raw, oc_df, underlying = parser.parse_option_chain(trade_date)
        from app.analysis.options_analysis import analyze_option_chain

        result = analyze_option_chain(oc_df, underlying)
        text = (
            f"*Option Chain Summary ({trade_date})*\n\n"
            f"Underlying: {result.underlying_value}\n"
            f"ATM Strike: {result.atm_strike}\n"
            f"PCR (OI): {result.pcr_oi}\n"
            f"PCR (Volume): {result.pcr_volume}\n"
            f"Max Pain: {result.max_pain_strike}\n"
            f"Bias (PCR): {result.bias_from_pcr}\n"
            f"Resistance levels: {result.resistance_levels}\n"
            f"Support levels: {result.support_levels}\n"
        )
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except Exception as exc:  # noqa: BLE001
        logger.exception("cmd_optionchain failed")
        await update.message.reply_text(f"Could not fetch option chain: {exc}")


async def cmd_fii(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return await _unauthorized_reply(update)

    trade_date = date.today()
    try:
        dl = await _download_async(downloader.download_fii_derivatives_stats, trade_date)
        if not dl.success:
            await update.message.reply_text(f"Could not fetch FII stats: {dl.error}")
            return

        df = parser.parse_fii_stats(trade_date)
        from app.analysis.fii_analysis import analyze_fii_stats

        result = analyze_fii_stats(df)
        lines = [f"*FII Derivatives Stats ({trade_date})*", ""]
        for stat in result.per_instrument:
            lines.append(
                f"{stat.instrument}: net {stat.net_contracts:,.0f} contracts "
                f"({stat.bias}), net amount {stat.net_amount_cr:,.1f} Cr"
            )
        lines.append("")
        lines.append(f"Overall bias: {result.overall_bias} (score {result.weighted_bias_score})")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
    except Exception as exc:  # noqa: BLE001
        logger.exception("cmd_fii failed")
        await update.message.reply_text(f"Could not fetch FII stats: {exc}")


async def cmd_oi(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return await _unauthorized_reply(update)

    trade_date = date.today()
    try:
        dl = await _download_async(downloader.download_participant_oi, trade_date)
        if not dl.success:
            await update.message.reply_text(f"Could not fetch participant OI: {dl.error}")
            return

        df = parser.parse_participant_oi(trade_date)
        from app.analysis.participant_analysis import analyze_participant_oi

        result = analyze_participant_oi(df)
        lines = [f"*Participant-wise OI ({trade_date})*", ""]
        for stat in result.stats:
            lines.append(f"{stat.client_type}: net total {stat.net_total:,.0f} ({stat.lean})")
        lines.append("")
        lines.append(
            f"Smart money net: {result.smart_money_net:,.0f} | "
            f"Retail net: {result.retail_net:,.0f}"
        )
        lines.append(f"Signal: {result.signal}")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
    except Exception as exc:  # noqa: BLE001
        logger.exception("cmd_oi failed")
        await update.message.reply_text(f"Could not fetch participant OI: {exc}")


async def cmd_bhavcopy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return await _unauthorized_reply(update)

    trade_date = date.today()
    try:
        dl = await _download_async(downloader.download_fo_bhavcopy, trade_date)
        if not dl.success:
            await update.message.reply_text(
                "FO Bhavcopy not available yet for today "
                f"(NSE may not have published it, or the request failed: {dl.error})."
            )
            return

        df = parser.parse_fo_bhavcopy(trade_date)
        if df is None or df.empty:
            await update.message.reply_text("FO Bhavcopy downloaded but could not be parsed.")
            return
        await update.message.reply_text(
            f"*FO Bhavcopy ({trade_date})*\n\n"
            f"Rows: {len(df)}\n"
            f"Columns: {', '.join(df.columns[:12])}"
            + ("..." if len(df.columns) > 12 else ""),
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("cmd_bhavcopy failed")
        await update.message.reply_text(f"Could not fetch bhavcopy: {exc}")


async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_authorized(update):
        return await _unauthorized_reply(update)

    trade_date = date.today()
    try:
        cached = data_store.get_report(trade_date)
        if cached:
            from app.analysis.report_generator import FinalReport

            report = FinalReport(**cached)
            text = format_report_text(report)
            await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
            return

        await update.message.reply_text("No report cached yet today; generating now...")
        report = await _run_pipeline_async(trade_date)
        text = format_report_text(report)
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except Exception as exc:  # noqa: BLE001
        logger.exception("cmd_report failed")
        await update.message.reply_text(f"Could not generate report: {exc}")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Unhandled exception in Telegram handler", exc_info=context.error)
