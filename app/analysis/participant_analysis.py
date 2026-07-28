"""
Participant Wise Open Interest analysis.

The NSE `fao_participant_oi` CSV reports, per client type (FII, DII, Pro,
Client), OI held on the Future and Options (Call/Put) side. We derive:
  - Net long/short OI per participant category
  - A directional lean for each participant
  - A combined "smart money" signal (FII + Pro vs. Client/Retail)
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from app.logger import get_logger

logger = get_logger(__name__)

_SMART_MONEY = {"FII", "PRO"}
_RETAIL = {"CLIENT"}

# Column name variants seen across NSE CSV format changes over the years.
_COLUMN_ALIASES = {
    "Future Index Long": "future_index_long",
    "Future Index Short": "future_index_short",
    "Future Stock Long": "future_stock_long",
    "Future Stock Short": "future_stock_short",
    "Option Index Call Long": "option_index_call_long",
    "Option Index Put Long": "option_index_put_long",
    "Option Index Call Short": "option_index_call_short",
    "Option Index Put Short": "option_index_put_short",
    "Option Stock Call Long": "option_stock_call_long",
    "Option Stock Put Long": "option_stock_put_long",
    "Option Stock Call Short": "option_stock_call_short",
    "Option Stock Put Short": "option_stock_put_short",
    "Total Long Contracts": "total_long",
    "Total Short Contracts": "total_short",
}


@dataclass
class ParticipantStat:
    client_type: str
    future_index_long: float = 0.0
    future_index_short: float = 0.0
    option_index_call_long: float = 0.0
    option_index_put_long: float = 0.0
    option_index_call_short: float = 0.0
    option_index_put_short: float = 0.0
    net_future_index: float = 0.0
    net_option_index: float = 0.0
    net_total: float = 0.0
    lean: str = "NEUTRAL"


@dataclass
class ParticipantAnalysisResult:
    stats: list[ParticipantStat] = field(default_factory=list)
    smart_money_net: float = 0.0
    retail_net: float = 0.0
    smart_vs_retail_divergence: float = 0.0
    signal: str = "NEUTRAL"  # BULLISH / BEARISH / NEUTRAL


def analyze_participant_oi(df: pd.DataFrame | None) -> ParticipantAnalysisResult:
    if df is None or df.empty:
        logger.warning("Participant OI dataframe is empty; returning neutral result.")
        return ParticipantAnalysisResult()

    df = df.rename(columns={k: v for k, v in _COLUMN_ALIASES.items() if k in df.columns})

    stats: list[ParticipantStat] = []
    smart_money_net = 0.0
    retail_net = 0.0

    for _, row in df.iterrows():
        client_type_raw = str(row.get("client_type", "")).strip().upper()
        if not client_type_raw or client_type_raw in ("nan", "NAN"):
            continue

        fi_long = float(row.get("future_index_long", 0) or 0)
        fi_short = float(row.get("future_index_short", 0) or 0)
        oc_long = float(row.get("option_index_call_long", 0) or 0)
        op_long = float(row.get("option_index_put_long", 0) or 0)
        oc_short = float(row.get("option_index_call_short", 0) or 0)
        op_short = float(row.get("option_index_put_short", 0) or 0)

        net_future_index = fi_long - fi_short
        # Net "bullish option positioning" = (calls bought + puts sold) - (calls sold + puts bought)
        net_option_index = (oc_long + op_short) - (oc_short + op_long)
        net_total = net_future_index + net_option_index

        lean = "BULLISH" if net_total > 0 else "BEARISH" if net_total < 0 else "NEUTRAL"

        stat = ParticipantStat(
            client_type=client_type_raw,
            future_index_long=fi_long,
            future_index_short=fi_short,
            option_index_call_long=oc_long,
            option_index_put_long=op_long,
            option_index_call_short=oc_short,
            option_index_put_short=op_short,
            net_future_index=net_future_index,
            net_option_index=net_option_index,
            net_total=net_total,
            lean=lean,
        )
        stats.append(stat)

        if client_type_raw in _SMART_MONEY:
            smart_money_net += net_total
        elif client_type_raw in _RETAIL:
            retail_net += net_total

    divergence = smart_money_net - retail_net
    if divergence > 0 and smart_money_net > 0:
        signal = "BULLISH"
    elif divergence < 0 and smart_money_net < 0:
        signal = "BEARISH"
    else:
        signal = "NEUTRAL"

    return ParticipantAnalysisResult(
        stats=stats,
        smart_money_net=smart_money_net,
        retail_net=retail_net,
        smart_vs_retail_divergence=divergence,
        signal=signal,
    )
