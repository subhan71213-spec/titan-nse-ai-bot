"""
End-to-end pipeline: download -> parse -> analyze -> persist -> report.

This is the single entry point used by both the scheduler and the
Telegram command handlers, so behavior (and caching) is always
consistent regardless of trigger source.
"""

from __future__ import annotations

from datetime import date, datetime

from app.analysis.fii_analysis import analyze_fii_stats
from app.analysis.options_analysis import analyze_option_chain
from app.analysis.participant_analysis import analyze_participant_oi
from app.analysis.report_generator import FinalReport, generate_report
from app.analysis.smc_analysis import analyze_smc
from app.logger import get_logger
from app.nse import downloader, parser
from app.storage import data_store

logger = get_logger(__name__)


def _update_candle_history(trade_date: date, options_result, bhavcopy_df) -> None:
    """
    Build/refresh the daily OHLC candle used by the SMC engine.

    Preferred source: the futures row for the current-month NIFTY
    contract in the FO bhavcopy (has genuine OHLC). Fallback: synthesize
    a same-value OHLC candle from the option chain's underlying value so
    the pipeline still functions (with reduced SMC fidelity) if bhavcopy
    is temporarily unavailable.
    """
    symbol = "NIFTY"

    if bhavcopy_df is not None and not bhavcopy_df.empty:
        cols = {c.upper(): c for c in bhavcopy_df.columns}
        try:
            symbol_col = cols.get("SYMBOL") or cols.get("TCKRSYMB")
            instr_col = cols.get("INSTRUMENT") or cols.get("FININSTRMTP")
            open_col = cols.get("OPEN") or cols.get("OPNPRIC")
            high_col = cols.get("HIGH") or cols.get("HGHPRIC")
            low_col = cols.get("LOW") or cols.get("LWPRIC")
            close_col = cols.get("CLOSE") or cols.get("CLSPRIC")
            vol_col = cols.get("CONTRACTS") or cols.get("TTLTRADGVOL") or cols.get("VOLUME")

            if symbol_col and open_col and high_col and low_col and close_col:
                mask = bhavcopy_df[symbol_col].astype(str).str.upper() == symbol
                if instr_col and instr_col in bhavcopy_df.columns:
                    mask &= bhavcopy_df[instr_col].astype(str).str.upper().str.contains("FUT")
                subset = bhavcopy_df.loc[mask]
                if not subset.empty:
                    row = subset.iloc[0]
                    data_store.upsert_daily_candle(
                        trade_date,
                        symbol,
                        float(row[open_col]),
                        float(row[high_col]),
                        float(row[low_col]),
                        float(row[close_col]),
                        float(row[vol_col]) if vol_col and vol_col in row else 0.0,
                    )
                    logger.info("Daily candle updated from bhavcopy for %s", trade_date)
                    return
        except (KeyError, ValueError) as exc:
            logger.warning("Could not extract OHLC from bhavcopy: %s", exc)

    if options_result.underlying_value:
        v = float(options_result.underlying_value)
        data_store.upsert_daily_candle(trade_date, symbol, v, v, v, v, 0.0)
        logger.info("Daily candle synthesized from underlying value for %s", trade_date)


def run_full_pipeline(trade_date: date | None = None, download: bool = True) -> FinalReport:
    trade_date = trade_date or date.today()
    logger.info("Running full pipeline for %s (download=%s)", trade_date, download)

    if download:
        downloader.download_all(trade_date)

    parsed = parser.parse_all(trade_date)

    fii_result = analyze_fii_stats(parsed.fii_stats)
    participant_result = analyze_participant_oi(parsed.participant_oi)
    options_result = analyze_option_chain(parsed.option_chain_df, parsed.underlying_value)

    _update_candle_history(trade_date, options_result, parsed.bhavcopy)
    candles = data_store.get_recent_candles(limit=120)
    smc_result = analyze_smc(candles)

    report = generate_report(trade_date, fii_result, participant_result, options_result, smc_result)

    # Persist snapshot + report for instant retrieval by Telegram commands.
    data_store.save_analysis_snapshot(
        trade_date,
        {
            "fii": fii_result.__dict__,
            "participant": participant_result.__dict__,
            "options": {
                k: v for k, v in options_result.__dict__.items() if k != "buildups"
            },
            "smc": {
                k: v
                for k, v in smc_result.__dict__.items()
                if k not in ("order_blocks", "fair_value_gaps")
            },
            "generated_at": datetime.utcnow().isoformat(),
        },
    )
    data_store.save_report(trade_date, report.__dict__)

    logger.info(
        "Pipeline complete for %s: bias=%s decision=%s confidence=%s",
        trade_date,
        report.market_bias,
        report.decision,
        report.confidence_score,
    )
    return report
