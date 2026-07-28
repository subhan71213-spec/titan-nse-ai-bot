"""
Final report generator.

Combines:
  - FII derivatives bias
  - Participant-wise OI (smart money vs retail) signal
  - Options analysis (PCR, Max Pain, support/resistance)
  - SMC structural bias (BOS/CHoCH/OB/FVG/sweeps/premium-discount)

into one coherent trade recommendation: bias, BUY CALL / BUY PUT /
NO TRADE, entry, stop-loss, two targets, risk-reward, and a 0-100
confidence score.

IMPORTANT: this produces a systematic, rules-based read of public market
data. It is not investment advice, and every report explicitly says so.
It should be treated as one input among many in a trader's own process.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from app.analysis.fii_analysis import FIIAnalysisResult
from app.analysis.options_analysis import OptionsAnalysisResult
from app.analysis.participant_analysis import ParticipantAnalysisResult
from app.analysis.smc_analysis import SMCResult, Trend
from app.config import settings
from app.logger import get_logger

logger = get_logger(__name__)

_DIRECTION_WEIGHTS = {
    "fii": 0.25,
    "participant": 0.20,
    "options": 0.25,
    "smc": 0.30,
}


@dataclass
class FinalReport:
    trade_date: str
    market_bias: str = "NEUTRAL"  # BULLISH / BEARISH / NEUTRAL
    decision: str = "NO TRADE"  # "BUY CALL" / "BUY PUT" / "NO TRADE"
    entry: float | None = None
    stop_loss: float | None = None
    target_1: float | None = None
    target_2: float | None = None
    risk_reward: str | None = None
    confidence_score: float = 0.0
    component_scores: dict = field(default_factory=dict)
    rationale: list[str] = field(default_factory=list)
    disclaimer: str = (
        "This report is generated automatically from public NSE data using a "
        "rules-based model. It is for informational purposes only and is NOT "
        "investment advice. Please apply your own risk management and "
        "consult a licensed financial advisor before trading."
    )


def _score_to_signed(bias: str) -> float:
    return {"BULLISH": 1.0, "LONG": 1.0, "BEARISH": -1.0, "SHORT": -1.0}.get(bias, 0.0)


def generate_report(
    trade_date: date,
    fii_result: FIIAnalysisResult,
    participant_result: ParticipantAnalysisResult,
    options_result: OptionsAnalysisResult,
    smc_result: SMCResult,
) -> FinalReport:
    rationale: list[str] = []

    # --- Component directional scores (-1..+1) ---
    fii_signed = _score_to_signed(fii_result.overall_bias) * (
        abs(fii_result.weighted_bias_score) / 100
    )
    rationale.append(
        f"FII derivatives bias: {fii_result.overall_bias} "
        f"(weighted score {fii_result.weighted_bias_score})."
    )

    participant_signed = _score_to_signed(participant_result.signal)
    rationale.append(
        f"Participant OI signal: {participant_result.signal} "
        f"(smart money net {participant_result.smart_money_net:,.0f}, "
        f"retail net {participant_result.retail_net:,.0f})."
    )

    options_signed = _score_to_signed(options_result.bias_from_pcr)
    rationale.append(
        f"Options PCR bias: {options_result.bias_from_pcr} "
        f"(PCR OI {options_result.pcr_oi}, Max Pain {options_result.max_pain_strike})."
    )

    smc_bias_str = smc_result.bias.value if isinstance(smc_result.bias, Trend) else str(smc_result.bias)
    smc_signed = _score_to_signed(smc_bias_str)
    smc_signed *= smc_result.confidence / 100
    rationale.append(
        f"SMC structural bias: {smc_bias_str}, internal confidence "
        f"{smc_result.confidence:.0f}/100."
    )
    if smc_result.last_bos:
        rationale.append(f"Last BOS at index {smc_result.last_bos['index']} ({smc_result.last_bos['type']}).")
    if smc_result.last_choch:
        rationale.append(
            f"Last CHoCH at index {smc_result.last_choch['index']} ({smc_result.last_choch['type']})."
        )
    if smc_result.premium_discount:
        rationale.append(f"Price currently in {smc_result.premium_discount.get('zone')} zone.")

    weighted_total = (
        _DIRECTION_WEIGHTS["fii"] * fii_signed
        + _DIRECTION_WEIGHTS["participant"] * participant_signed
        + _DIRECTION_WEIGHTS["options"] * options_signed
        + _DIRECTION_WEIGHTS["smc"] * smc_signed
    )

    # Confidence: how much the components agree (reduces disagreement
    # noise) combined with the magnitude of the weighted signal.
    signals = [fii_signed, participant_signed, options_signed, smc_signed]
    agreement = sum(1 for s in signals if (s > 0) == (weighted_total > 0) and s != 0)
    agreement_ratio = agreement / len(signals)
    magnitude = min(abs(weighted_total), 1.0)
    confidence_score = round(100 * (0.6 * magnitude + 0.4 * agreement_ratio), 1)

    if weighted_total > 0.12:
        market_bias = "BULLISH"
    elif weighted_total < -0.12:
        market_bias = "BEARISH"
    else:
        market_bias = "NEUTRAL"

    decision = "NO TRADE"
    if market_bias == "BULLISH" and confidence_score >= settings.min_confidence_to_trade:
        decision = "BUY CALL"
    elif market_bias == "BEARISH" and confidence_score >= settings.min_confidence_to_trade:
        decision = "BUY PUT"
    else:
        rationale.append(
            f"Confidence {confidence_score}% is below the minimum trade threshold "
            f"({settings.min_confidence_to_trade}%) or bias is neutral -> NO TRADE."
        )

    entry = stop_loss = target_1 = target_2 = None
    risk_reward = None

    underlying = options_result.underlying_value
    dealing_range = smc_result.dealing_range or {}
    range_high = dealing_range.get("high")
    range_low = dealing_range.get("low")

    if decision != "NO TRADE" and underlying:
        entry = round(underlying, 2)
        if decision == "BUY CALL":
            # Stop below the nearest structural support / discount low.
            candidates = [x for x in [range_low, options_result.max_pain_strike] if x]
            sl_base = min(candidates) if candidates else underlying * 0.99
            stop_loss = round(min(sl_base, underlying * 0.995), 2)
            risk = entry - stop_loss
            target_1 = round(entry + risk * 1.5, 2)
            target_2 = round(entry + risk * 2.5, 2)
        else:  # BUY PUT
            candidates = [x for x in [range_high, options_result.max_pain_strike] if x]
            sl_base = max(candidates) if candidates else underlying * 1.01
            stop_loss = round(max(sl_base, underlying * 1.005), 2)
            risk = stop_loss - entry
            target_1 = round(entry - risk * 1.5, 2)
            target_2 = round(entry - risk * 2.5, 2)

        if stop_loss and entry and stop_loss != entry:
            risk_amt = abs(entry - stop_loss)
            reward_amt = abs(target_1 - entry) if target_1 else 0
            risk_reward = f"1:{round(reward_amt / risk_amt, 2)}" if risk_amt else None

    component_scores = {
        "fii_signed": round(fii_signed, 3),
        "participant_signed": round(participant_signed, 3),
        "options_signed": round(options_signed, 3),
        "smc_signed": round(smc_signed, 3),
        "weighted_total": round(weighted_total, 3),
        "agreement_ratio": round(agreement_ratio, 3),
    }

    return FinalReport(
        trade_date=trade_date.isoformat(),
        market_bias=market_bias,
        decision=decision,
        entry=entry,
        stop_loss=stop_loss,
        target_1=target_1,
        target_2=target_2,
        risk_reward=risk_reward,
        confidence_score=confidence_score,
        component_scores=component_scores,
        rationale=rationale,
    )


def format_report_text(report: FinalReport) -> str:
    lines = [
        f"*Titan NSE AI Bot - Daily Report ({report.trade_date})*",
        "",
        f"*Market Bias:* {report.market_bias}",
        f"*Decision:* {report.decision}",
    ]
    if report.decision != "NO TRADE":
        lines += [
            f"*Entry:* {report.entry}",
            f"*Stop Loss:* {report.stop_loss}",
            f"*Target 1:* {report.target_1}",
            f"*Target 2:* {report.target_2}",
            f"*Risk:Reward:* {report.risk_reward}",
        ]
    lines += [
        f"*Confidence Score:* {report.confidence_score}/100",
        "",
        "*Rationale:*",
    ]
    lines += [f"- {r}" for r in report.rationale]
    lines += ["", f"_{report.disclaimer}_"]
    return "\n".join(lines)
