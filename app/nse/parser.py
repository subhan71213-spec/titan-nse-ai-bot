"""
Parses the raw files saved by `app.nse.downloader` into clean, typed
pandas structures ready for the analysis layer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from app.config import settings
from app.logger import get_logger

logger = get_logger(__name__)


def _raw_dir_for(trade_date: date) -> Path:
    return settings.data_dir / "raw" / trade_date.isoformat()


@dataclass
class ParsedMarketData:
    trade_date: date
    fii_stats: pd.DataFrame | None
    participant_oi: pd.DataFrame | None
    option_chain_raw: dict | None
    option_chain_df: pd.DataFrame | None
    underlying_value: float | None
    bhavcopy: pd.DataFrame | None


# ---------------------------------------------------------------------
# FII Derivatives Statistics
# ---------------------------------------------------------------------
def parse_fii_stats(trade_date: date) -> pd.DataFrame | None:
    path = _raw_dir_for(trade_date) / "fii_derivatives_stats.json"
    if not path.exists():
        logger.warning("FII stats file missing for %s", trade_date)
        return None
    try:
        raw = json.loads(path.read_text())
        rows = raw if isinstance(raw, list) else raw.get("data", raw)
        df = pd.DataFrame(rows)
        # Normalize commonly-seen column names across NSE API versions.
        rename_map = {
            "instrument": "instrument",
            "buyContracts": "buy_contracts",
            "buyAmount": "buy_amount",
            "sellContracts": "sell_contracts",
            "sellAmount": "sell_amount",
            "openInterest": "open_interest",
        }
        df = df.rename(columns={k: v for k, v in rename_map.items() if k in df.columns})
        for col in ("buy_contracts", "sell_contracts", "buy_amount", "sell_amount", "open_interest"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        return df
    except (json.JSONDecodeError, ValueError) as exc:
        logger.error("Failed to parse FII stats: %s", exc)
        return None


# ---------------------------------------------------------------------
# Participant Wise Open Interest
# ---------------------------------------------------------------------
def parse_participant_oi(trade_date: date) -> pd.DataFrame | None:
    path = _raw_dir_for(trade_date) / "participant_oi.csv"
    if not path.exists():
        logger.warning("Participant OI file missing for %s", trade_date)
        return None
    try:
        # NSE's participant OI CSV has a title row then a header row.
        df = pd.read_csv(path, skiprows=1)
        df.columns = [c.strip() for c in df.columns]
        df = df.rename(columns={"Client Type": "client_type"})
        numeric_cols = [c for c in df.columns if c != "client_type"]
        for col in numeric_cols:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        return df
    except (pd.errors.ParserError, ValueError) as exc:
        logger.error("Failed to parse participant OI CSV: %s", exc)
        return None


# ---------------------------------------------------------------------
# Option Chain
# ---------------------------------------------------------------------
def parse_option_chain(
    trade_date: date, symbol: str | None = None
) -> tuple[dict | None, pd.DataFrame | None, float | None]:
    symbol = symbol or settings.option_chain_symbol
    path = _raw_dir_for(trade_date) / f"option_chain_{symbol}.json"
    if not path.exists():
        logger.warning("Option chain file missing for %s", trade_date)
        return None, None, None
    try:
        raw = json.loads(path.read_text())
        records = raw.get("records", {})
        underlying_value = records.get("underlyingValue")
        data = records.get("data", [])

        rows = []
        for entry in data:
            strike = entry.get("strikePrice")
            expiry = entry.get("expiryDate")
            ce = entry.get("CE", {})
            pe = entry.get("PE", {})
            rows.append(
                {
                    "strike_price": strike,
                    "expiry_date": expiry,
                    "ce_oi": ce.get("openInterest", 0),
                    "ce_change_oi": ce.get("changeinOpenInterest", 0),
                    "ce_volume": ce.get("totalTradedVolume", 0),
                    "ce_iv": ce.get("impliedVolatility", 0),
                    "ce_ltp": ce.get("lastPrice", 0),
                    "ce_p_change": ce.get("pChange", 0),
                    "ce_bid_qty": ce.get("bidQty", 0),
                    "ce_ask_qty": ce.get("askQty", 0),
                    "pe_oi": pe.get("openInterest", 0),
                    "pe_change_oi": pe.get("changeinOpenInterest", 0),
                    "pe_volume": pe.get("totalTradedVolume", 0),
                    "pe_iv": pe.get("impliedVolatility", 0),
                    "pe_ltp": pe.get("lastPrice", 0),
                    "pe_p_change": pe.get("pChange", 0),
                    "pe_bid_qty": pe.get("bidQty", 0),
                    "pe_ask_qty": pe.get("askQty", 0),
                }
            )
        df = pd.DataFrame(rows)
        if not df.empty:
            df = df.sort_values("strike_price").reset_index(drop=True)
        return raw, df, underlying_value
    except (json.JSONDecodeError, ValueError, KeyError) as exc:
        logger.error("Failed to parse option chain: %s", exc)
        return None, None, None


# ---------------------------------------------------------------------
# FO Bhavcopy
# ---------------------------------------------------------------------
def parse_fo_bhavcopy(trade_date: date) -> pd.DataFrame | None:
    raw_dir = _raw_dir_for(trade_date)
    csv_candidates = sorted(raw_dir.glob("*.csv"))
    # Exclude participant_oi.csv which lives in the same directory.
    csv_candidates = [p for p in csv_candidates if "participant_oi" not in p.name]
    if not csv_candidates:
        logger.warning("No FO bhavcopy CSV found for %s", trade_date)
        return None
    try:
        df = pd.read_csv(csv_candidates[0])
        df.columns = [c.strip() for c in df.columns]
        return df
    except (pd.errors.ParserError, ValueError) as exc:
        logger.error("Failed to parse FO bhavcopy CSV: %s", exc)
        return None


# ---------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------
def parse_all(trade_date: date, symbol: str | None = None) -> ParsedMarketData:
    fii_stats = parse_fii_stats(trade_date)
    participant_oi = parse_participant_oi(trade_date)
    oc_raw, oc_df, underlying = parse_option_chain(trade_date, symbol)
    bhavcopy = parse_fo_bhavcopy(trade_date)

    return ParsedMarketData(
        trade_date=trade_date,
        fii_stats=fii_stats,
        participant_oi=participant_oi,
        option_chain_raw=oc_raw,
        option_chain_df=oc_df,
        underlying_value=underlying,
        bhavcopy=bhavcopy,
    )
