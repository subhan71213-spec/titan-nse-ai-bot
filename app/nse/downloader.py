"""
Downloads the four required datasets for a given trading date:

  1. FII Derivatives Statistics
  2. Participant Wise Open Interest
  3. NIFTY Option Chain
  4. FO Bhavcopy

All downloads go through `nse_session`, which already handles cookies,
headers and retries. Each downloader saves the raw payload to disk (under
DATA_DIR/raw/<date>/) so re-runs are idempotent and so parsing can be
retried without re-hitting the network.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from app.config import settings
from app.logger import get_logger
from app.nse.session import NSESessionError, nse_session

logger = get_logger(__name__)


@dataclass
class DownloadResult:
    name: str
    success: bool
    path: Path | None = None
    error: str | None = None


def _raw_dir_for(trade_date: date) -> Path:
    d = settings.data_dir / "raw" / trade_date.isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------
# 1. FII Derivatives Statistics
# ---------------------------------------------------------------------
def download_fii_derivatives_stats(trade_date: date) -> DownloadResult:
    name = "fii_derivatives_stats"
    try:
        data = nse_session.get_json(settings.nse_fii_stats_url)
        out_path = _raw_dir_for(trade_date) / "fii_derivatives_stats.json"
        import json

        out_path.write_text(json.dumps(data, indent=2, default=str))
        logger.info("Downloaded FII derivatives stats -> %s", out_path)
        return DownloadResult(name, True, out_path)
    except (NSESessionError, ValueError) as exc:
        logger.error("Failed to download FII derivatives stats: %s", exc)
        return DownloadResult(name, False, error=str(exc))


# ---------------------------------------------------------------------
# 2. Participant Wise Open Interest
# ---------------------------------------------------------------------
def download_participant_oi(trade_date: date) -> DownloadResult:
    name = "participant_oi"
    ddmmyyyy = trade_date.strftime("%d%m%Y")
    url = settings.nse_participant_oi_url.format(date=ddmmyyyy)
    try:
        raw_bytes = nse_session.get_bytes(url)
        out_path = _raw_dir_for(trade_date) / "participant_oi.csv"
        out_path.write_bytes(raw_bytes)
        logger.info("Downloaded participant-wise OI -> %s", out_path)
        return DownloadResult(name, True, out_path)
    except NSESessionError as exc:
        logger.error("Failed to download participant OI: %s", exc)
        return DownloadResult(name, False, error=str(exc))


# ---------------------------------------------------------------------
# 3. NIFTY Option Chain
# ---------------------------------------------------------------------
def download_option_chain(trade_date: date, symbol: str | None = None) -> DownloadResult:
    name = "option_chain"
    symbol = symbol or settings.option_chain_symbol
    url = settings.nse_option_chain_index_url.format(symbol=symbol)
    try:
        data = nse_session.get_json(url)
        out_path = _raw_dir_for(trade_date) / f"option_chain_{symbol}.json"
        import json

        out_path.write_text(json.dumps(data, indent=2, default=str))
        logger.info("Downloaded option chain for %s -> %s", symbol, out_path)
        return DownloadResult(name, True, out_path)
    except NSESessionError as exc:
        logger.error("Failed to download option chain: %s", exc)
        return DownloadResult(name, False, error=str(exc))


# ---------------------------------------------------------------------
# 4. FO Bhavcopy
# ---------------------------------------------------------------------
def download_fo_bhavcopy(trade_date: date) -> DownloadResult:
    """
    NSE has changed its bhavcopy URL scheme more than once. We try the
    modern UDiFF endpoint first and fall back to the legacy archive path.
    """
    name = "fo_bhavcopy"
    out_dir = _raw_dir_for(trade_date)

    yyyymmdd = trade_date.strftime("%Y%m%d")
    modern_url = settings.nse_fo_bhavcopy_udiff_url.format(yyyymmdd=yyyymmdd)

    year = trade_date.strftime("%Y")
    mon = trade_date.strftime("%b").upper()
    ddmmyyyy = trade_date.strftime("%d%m%Y")
    legacy_url = settings.nse_fo_bhavcopy_url.format(year=year, mon=mon, ddmmyyyy=ddmmyyyy)

    for url in (modern_url, legacy_url):
        try:
            raw_bytes = nse_session.get_bytes(url)
            zpath = out_dir / "fo_bhavcopy.zip"
            zpath.write_bytes(raw_bytes)

            # Extract the CSV(s) inside for downstream parsing.
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                zf.extractall(out_dir)

            logger.info("Downloaded FO bhavcopy from %s -> %s", url, zpath)
            return DownloadResult(name, True, zpath)
        except (NSESessionError, zipfile.BadZipFile) as exc:
            logger.warning("FO bhavcopy attempt failed for %s: %s", url, exc)
            continue

    err = "All FO bhavcopy URL variants failed."
    logger.error(err)
    return DownloadResult(name, False, error=err)


# ---------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------
def download_all(trade_date: date) -> dict[str, DownloadResult]:
    """Download all four datasets for the given trade date. Each dataset
    is independent, so one failing does not block the others."""
    logger.info("Starting full download cycle for %s", trade_date.isoformat())

    results = {
        "fii_derivatives_stats": download_fii_derivatives_stats(trade_date),
        "participant_oi": download_participant_oi(trade_date),
        "option_chain": download_option_chain(trade_date),
        "fo_bhavcopy": download_fo_bhavcopy(trade_date),
    }

    ok = sum(1 for r in results.values() if r.success)
    logger.info("Download cycle complete: %d/%d datasets succeeded.", ok, len(results))
    return results
