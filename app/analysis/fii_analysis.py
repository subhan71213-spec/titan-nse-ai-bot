"""
FII (Foreign Institutional Investor) derivatives statistics analysis.

Computes net long/short positioning per instrument (Index Futures, Index
Options, Stock Futures, Stock Options) from the daily FII trade react
statistics, plus an overall directional bias score.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from app.logger import get_logger

logger = get_logger(__name__)

# Index futures/options carry the most weight for a NIFTY-directional read.
_INSTRUMENT_WEIGHTS = {
    "FUTIDX": 1.0,
    "OPTIDX": 0.8,
    "FUTSTK": 0.4,
    "OPTSTK": 0.3,
}


@dataclass
class FIIInstrumentStat:
    instrument: str
    buy_contracts: float
    sell_contracts: float
    buy_amount: float
    sell_amount: float
    net_contracts: float
    net_amount_cr: float
    bias: str  # "LONG", "SHORT", "NEUTRAL"


@dataclass
class FIIAnalysisResult:
    per_instrument: list[FIIInstrumentStat] = field(default_factory=list)
    overall_net_contracts: float = 0.0
    overall_net_amount_cr: float = 0.0
    weighted_bias_score: float = 0.0  # -100..+100 ; +ve = long bias
    overall_bias: str = "NEUTRAL"


def _bias_from_net(net: float, threshold: float = 0.0) -> str:
    if net > threshold:
        return "LONG"
    if net < -threshold:
        return "SHORT"
    return "NEUTRAL"


def analyze_fii_stats(df: pd.DataFrame | None) -> FIIAnalysisResult:
    if df is None or df.empty:
        logger.warning("FII stats dataframe is empty; returning neutral result.")
        return FIIAnalysisResult()

    per_instrument: list[FIIInstrumentStat] = []
    weighted_sum = 0.0
    weight_total = 0.0
    total_net_contracts = 0.0
    total_net_amount = 0.0

    for _, row in df.iterrows():
        instrument = str(row.get("instrument", "UNKNOWN")).strip().upper()
        buy_c = float(row.get("buy_contracts", 0) or 0)
        sell_c = float(row.get("sell_contracts", 0) or 0)
        buy_a = float(row.get("buy_amount", 0) or 0)
        sell_a = float(row.get("sell_amount", 0) or 0)

        net_c = buy_c - sell_c
        net_a = buy_a - sell_a

        stat = FIIInstrumentStat(
            instrument=instrument,
            buy_contracts=buy_c,
            sell_contracts=sell_c,
            buy_amount=buy_a,
            sell_amount=sell_a,
            net_contracts=net_c,
            net_amount_cr=net_a,
            bias=_bias_from_net(net_c),
        )
        per_instrument.append(stat)

        total_net_contracts += net_c
        total_net_amount += net_a

        weight = _INSTRUMENT_WEIGHTS.get(instrument, 0.2)
        weighted_sum += weight * (1 if net_c > 0 else -1 if net_c < 0 else 0) * min(abs(net_c), 50000)
        weight_total += weight * 50000

    weighted_bias_score = 0.0
    if weight_total > 0:
        weighted_bias_score = max(-100.0, min(100.0, (weighted_sum / weight_total) * 100))

    overall_bias = _bias_from_net(weighted_bias_score, threshold=5.0)

    return FIIAnalysisResult(
        per_instrument=per_instrument,
        overall_net_contracts=total_net_contracts,
        overall_net_amount_cr=total_net_amount,
        weighted_bias_score=round(weighted_bias_score, 2),
        overall_bias=overall_bias,
    )
