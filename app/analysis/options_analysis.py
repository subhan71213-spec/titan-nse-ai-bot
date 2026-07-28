"""
Option chain analysis.

Computes, from a single option-chain snapshot:
  - Put-Call Ratio (PCR) by OI and by volume
  - Max Pain strike
  - Support & Resistance levels (from OI concentration)
  - Per-strike OI build-up classification:
        Long Build-up, Short Build-up, Long Unwinding, Short Covering
  - ATM / ITM / OTM classification and aggregate Greeks-free stats
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from app.logger import get_logger

logger = get_logger(__name__)


@dataclass
class StrikeBuildup:
    strike_price: float
    side: str  # "CE" or "PE"
    oi: float
    change_oi: float
    price_change_proxy: float  # LTP as a proxy signal (no prior-close available in snapshot)
    classification: str  # LONG_BUILDUP / SHORT_BUILDUP / LONG_UNWINDING / SHORT_COVERING / NEUTRAL


@dataclass
class OptionsAnalysisResult:
    underlying_value: float | None = None
    atm_strike: float | None = None
    pcr_oi: float = 0.0
    pcr_volume: float = 0.0
    max_pain_strike: float | None = None
    resistance_levels: list[float] = field(default_factory=list)  # from CE OI concentration
    support_levels: list[float] = field(default_factory=list)  # from PE OI concentration
    buildups: list[StrikeBuildup] = field(default_factory=list)
    atm_analysis: dict = field(default_factory=dict)
    itm_otm_summary: dict = field(default_factory=dict)
    total_ce_oi: float = 0.0
    total_pe_oi: float = 0.0
    bias_from_pcr: str = "NEUTRAL"


def _nearest_strike(df: pd.DataFrame, value: float) -> float:
    idx = (df["strike_price"] - value).abs().idxmin()
    return float(df.loc[idx, "strike_price"])


def _classify_buildup(change_oi: float, ltp_change_proxy: float) -> str:
    """
    Classic OI build-up matrix:
        Price Up   + OI Up   -> Long Build-up
        Price Down + OI Up   -> Short Build-up
        Price Down + OI Down -> Long Unwinding
        Price Up   + OI Down -> Short Covering
    `ltp_change_proxy` should be the option premium's change (positive =
    premium rising).
    """
    price_up = ltp_change_proxy > 0
    oi_up = change_oi > 0

    if price_up and oi_up:
        return "LONG_BUILDUP"
    if not price_up and oi_up:
        return "SHORT_BUILDUP"
    if not price_up and not oi_up:
        return "LONG_UNWINDING"
    if price_up and not oi_up:
        return "SHORT_COVERING"
    return "NEUTRAL"


def compute_max_pain(df: pd.DataFrame) -> float | None:
    """Max pain = strike at which total option-writer payout is minimized."""
    if df.empty:
        return None

    strikes = df["strike_price"].tolist()
    min_pain_value = None
    min_pain_strike = None

    for expiry_strike in strikes:
        total_payout = 0.0
        for _, row in df.iterrows():
            k = row["strike_price"]
            ce_oi = row.get("ce_oi", 0) or 0
            pe_oi = row.get("pe_oi", 0) or 0
            # CE writers lose if settlement > strike
            if expiry_strike > k:
                total_payout += (expiry_strike - k) * ce_oi
            # PE writers lose if settlement < strike
            if expiry_strike < k:
                total_payout += (k - expiry_strike) * pe_oi
        if min_pain_value is None or total_payout < min_pain_value:
            min_pain_value = total_payout
            min_pain_strike = expiry_strike

    return float(min_pain_strike) if min_pain_strike is not None else None


def analyze_option_chain(
    df: pd.DataFrame | None, underlying_value: float | None, strike_step: float = 50.0
) -> OptionsAnalysisResult:
    if df is None or df.empty:
        logger.warning("Option chain dataframe is empty; returning neutral result.")
        return OptionsAnalysisResult(underlying_value=underlying_value)

    df = df.copy()

    # Guarantee every column the rest of this function relies on exists,
    # even if the upstream schema is missing one (defensive against NSE
    # API/CSV format changes).
    required_cols = [
        "strike_price", "ce_oi", "ce_change_oi", "ce_volume", "ce_iv", "ce_ltp", "ce_p_change",
        "pe_oi", "pe_change_oi", "pe_volume", "pe_iv", "pe_ltp", "pe_p_change",
    ]
    for col in required_cols:
        if col not in df.columns:
            df[col] = 0

    df["strike_price"] = pd.to_numeric(df["strike_price"], errors="coerce")
    df = df.dropna(subset=["strike_price"]).sort_values("strike_price").reset_index(drop=True)

    total_ce_oi = float(df["ce_oi"].sum())
    total_pe_oi = float(df["pe_oi"].sum())
    total_ce_vol = float(df["ce_volume"].sum())
    total_pe_vol = float(df["pe_volume"].sum())

    pcr_oi = round(total_pe_oi / total_ce_oi, 3) if total_ce_oi else 0.0
    pcr_volume = round(total_pe_vol / total_ce_vol, 3) if total_ce_vol else 0.0

    bias_from_pcr = "NEUTRAL"
    if pcr_oi >= 1.3:
        bias_from_pcr = "BULLISH"  # heavy put writing relative to calls
    elif pcr_oi <= 0.7:
        bias_from_pcr = "BEARISH"  # heavy call writing relative to puts

    max_pain_strike = compute_max_pain(df)

    atm_strike = None
    if underlying_value is not None and not df.empty:
        atm_strike = _nearest_strike(df, underlying_value)

    # Support/Resistance from top OI concentration strikes.
    resistance_levels = (
        df.nlargest(3, "ce_oi")["strike_price"].astype(float).round(2).tolist()
        if "ce_oi" in df.columns
        else []
    )
    support_levels = (
        df.nlargest(3, "pe_oi")["strike_price"].astype(float).round(2).tolist()
        if "pe_oi" in df.columns
        else []
    )

    # Per-strike build-up classification (uses change in OI + option LTP
    # direction as the best available proxy within a single snapshot;
    # a true previous-close diff can be layered in once two consecutive
    # snapshots are stored).
    buildups: list[StrikeBuildup] = []
    for _, row in df.iterrows():
        strike = float(row["strike_price"])
        ce_change_oi = float(row.get("ce_change_oi", 0) or 0)
        pe_change_oi = float(row.get("pe_change_oi", 0) or 0)
        # pChange = % change in the option's own premium vs previous close,
        # the correct signal for the classic OI build-up matrix (price
        # here refers to the option premium, not the underlying).
        ce_p_change = float(row.get("ce_p_change", 0) or 0)
        pe_p_change = float(row.get("pe_p_change", 0) or 0)

        buildups.append(
            StrikeBuildup(
                strike_price=strike,
                side="CE",
                oi=float(row.get("ce_oi", 0) or 0),
                change_oi=ce_change_oi,
                price_change_proxy=ce_p_change,
                classification=_classify_buildup(ce_change_oi, ce_p_change),
            )
        )
        buildups.append(
            StrikeBuildup(
                strike_price=strike,
                side="PE",
                oi=float(row.get("pe_oi", 0) or 0),
                change_oi=pe_change_oi,
                price_change_proxy=pe_p_change,
                classification=_classify_buildup(pe_change_oi, pe_p_change),
            )
        )

    # ATM / ITM / OTM analysis
    atm_analysis = {}
    itm_otm_summary = {"ITM_CE_OI": 0.0, "OTM_CE_OI": 0.0, "ITM_PE_OI": 0.0, "OTM_PE_OI": 0.0}
    if underlying_value is not None:
        for _, row in df.iterrows():
            strike = float(row["strike_price"])
            ce_oi = float(row.get("ce_oi", 0) or 0)
            pe_oi = float(row.get("pe_oi", 0) or 0)
            if strike < underlying_value:
                itm_otm_summary["ITM_CE_OI"] += ce_oi
                itm_otm_summary["OTM_PE_OI"] += pe_oi
            elif strike > underlying_value:
                itm_otm_summary["OTM_CE_OI"] += ce_oi
                itm_otm_summary["ITM_PE_OI"] += pe_oi

        if atm_strike is not None:
            atm_row = df.loc[df["strike_price"] == atm_strike]
            if not atm_row.empty:
                r = atm_row.iloc[0]
                atm_analysis = {
                    "strike": atm_strike,
                    "ce_oi": float(r.get("ce_oi", 0) or 0),
                    "pe_oi": float(r.get("pe_oi", 0) or 0),
                    "ce_iv": float(r.get("ce_iv", 0) or 0),
                    "pe_iv": float(r.get("pe_iv", 0) or 0),
                    "ce_ltp": float(r.get("ce_ltp", 0) or 0),
                    "pe_ltp": float(r.get("pe_ltp", 0) or 0),
                    "straddle_premium": float(r.get("ce_ltp", 0) or 0) + float(r.get("pe_ltp", 0) or 0),
                }

    return OptionsAnalysisResult(
        underlying_value=underlying_value,
        atm_strike=atm_strike,
        pcr_oi=pcr_oi,
        pcr_volume=pcr_volume,
        max_pain_strike=max_pain_strike,
        resistance_levels=sorted(resistance_levels),
        support_levels=sorted(support_levels),
        buildups=buildups,
        atm_analysis=atm_analysis,
        itm_otm_summary=itm_otm_summary,
        total_ce_oi=total_ce_oi,
        total_pe_oi=total_pe_oi,
        bias_from_pcr=bias_from_pcr,
    )
