"""
Smart Money Concepts (SMC) engine.

Operates on a chronological list of daily OHLC candles (persisted in
SQLite by app.storage.data_store) and detects:

  - Swing highs / lows (fractal-based)
  - BOS   (Break of Structure)
  - CHoCH (Change of Character)
  - Order Blocks (last opposite candle before an impulsive move)
  - Fair Value Gaps (FVG) - 3-candle imbalance
  - Liquidity Sweeps (stop-hunt beyond a swing point followed by reversal)
  - Premium / Discount zones (relative to the latest dealing range)
  - IDM (Inducement) - a minor liquidity grab before the real move
  - Breaker Blocks (failed order block that flips role after BOS)
  - Mitigation Blocks (last supply/demand candle before a shallower
    retracement than a breaker)

This is a rule-based (non-ML) implementation of widely used discretionary
SMC heuristics, adapted for a daily-candle swing/positional context, which
is the appropriate timeframe given the data available (EOD bhavcopy /
option-chain underlying snapshots rather than intraday tick data).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from app.logger import get_logger

logger = get_logger(__name__)


class Trend(str, Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"


@dataclass
class SwingPoint:
    index: int
    price: float
    kind: str  # "HIGH" or "LOW"


@dataclass
class OrderBlock:
    index: int
    top: float
    bottom: float
    kind: str  # "BULLISH" or "BEARISH"
    mitigated: bool = False


@dataclass
class FairValueGap:
    start_index: int
    end_index: int
    top: float
    bottom: float
    kind: str  # "BULLISH" or "BEARISH"
    filled: bool = False


@dataclass
class SMCResult:
    trend: Trend = Trend.NEUTRAL
    last_bos: dict | None = None
    last_choch: dict | None = None
    order_blocks: list[OrderBlock] = field(default_factory=list)
    fair_value_gaps: list[FairValueGap] = field(default_factory=list)
    liquidity_sweeps: list[dict] = field(default_factory=list)
    breaker_blocks: list[dict] = field(default_factory=list)
    mitigation_blocks: list[dict] = field(default_factory=list)
    idm_events: list[dict] = field(default_factory=list)
    premium_discount: dict = field(default_factory=dict)
    dealing_range: dict = field(default_factory=dict)
    bias: Trend = Trend.NEUTRAL
    confidence: float = 0.0  # 0..100, internal SMC-only confidence


def _find_swings(candles: list[dict], left: int = 2, right: int = 2) -> list[SwingPoint]:
    """Fractal swing detection: a candle is a swing high/low if its
    high/low is the most extreme within `left` bars before and `right`
    bars after it."""
    swings: list[SwingPoint] = []
    n = len(candles)
    for i in range(left, n - right):
        window = candles[i - left : i + right + 1]
        highs = [c["high"] for c in window]
        lows = [c["low"] for c in window]
        if candles[i]["high"] == max(highs):
            swings.append(SwingPoint(i, candles[i]["high"], "HIGH"))
        if candles[i]["low"] == min(lows):
            swings.append(SwingPoint(i, candles[i]["low"], "LOW"))
    return swings


def _detect_bos_choch(candles: list[dict], swings: list[SwingPoint]) -> tuple[
    Trend, dict | None, dict | None
]:
    """
    Walk swings chronologically, tracking the prevailing trend.
    BOS   = price breaks the most recent swing in the direction of the
            existing trend (continuation).
    CHoCH = price breaks a swing against the existing trend (the first
            sign of a potential reversal).
    """
    trend = Trend.NEUTRAL
    last_bos: dict | None = None
    last_choch: dict | None = None

    highs = [s for s in swings if s.kind == "HIGH"]
    lows = [s for s in swings if s.kind == "LOW"]
    if len(highs) < 2 or len(lows) < 2:
        return trend, last_bos, last_choch

    last_high = highs[0]
    last_low = lows[0]

    for i in range(1, len(candles)):
        close = candles[i]["close"]

        # Update tracked swing extremes as we walk forward.
        candidate_highs = [s for s in highs if s.index <= i]
        candidate_lows = [s for s in lows if s.index <= i]
        if candidate_highs:
            last_high = candidate_highs[-1]
        if candidate_lows:
            last_low = candidate_lows[-1]

        if close > last_high.price:
            event = {
                "index": i,
                "type": "break_of_high",
                "level": last_high.price,
                "close": close,
            }
            if trend in (Trend.BULLISH, Trend.NEUTRAL):
                trend = Trend.BULLISH
                last_bos = {**event, "label": "BOS"}
            else:
                trend = Trend.BULLISH
                last_choch = {**event, "label": "CHoCH"}

        elif close < last_low.price:
            event = {
                "index": i,
                "type": "break_of_low",
                "level": last_low.price,
                "close": close,
            }
            if trend in (Trend.BEARISH, Trend.NEUTRAL):
                trend = Trend.BEARISH
                last_bos = {**event, "label": "BOS"}
            else:
                trend = Trend.BEARISH
                last_choch = {**event, "label": "CHoCH"}

    return trend, last_bos, last_choch


def _detect_order_blocks(candles: list[dict], trend: Trend) -> list[OrderBlock]:
    """
    A bullish order block = the last bearish (down) candle before a
    strong impulsive up move; a bearish order block = the last bullish
    (up) candle before a strong impulsive down move. "Strong" is defined
    as a move whose range exceeds 1.5x the trailing 5-candle average
    range.
    """
    obs: list[OrderBlock] = []
    n = len(candles)
    if n < 8:
        return obs

    ranges = [c["high"] - c["low"] for c in candles]

    for i in range(5, n - 1):
        avg_range = sum(ranges[i - 5 : i]) / 5 if sum(ranges[i - 5 : i]) else 1e-9
        this_range = ranges[i]
        is_impulsive = this_range > 1.5 * avg_range
        if not is_impulsive:
            continue

        candle = candles[i]
        prev = candles[i - 1]
        bullish_impulse = candle["close"] > candle["open"]
        bearish_impulse = candle["close"] < candle["open"]

        if bullish_impulse and prev["close"] < prev["open"]:
            obs.append(
                OrderBlock(index=i - 1, top=prev["high"], bottom=prev["low"], kind="BULLISH")
            )
        elif bearish_impulse and prev["close"] > prev["open"]:
            obs.append(
                OrderBlock(index=i - 1, top=prev["high"], bottom=prev["low"], kind="BEARISH")
            )

    # Mark mitigation: has price returned into the block since it formed?
    for ob in obs:
        for c in candles[ob.index + 2 :]:
            if ob.bottom <= c["close"] <= ob.top:
                ob.mitigated = True
                break

    return obs[-10:]  # keep most recent 10 for relevance


def _detect_fvgs(candles: list[dict]) -> list[FairValueGap]:
    """3-candle Fair Value Gap: candle[i-1].high < candle[i+1].low (bullish
    imbalance) or candle[i-1].low > candle[i+1].high (bearish imbalance),
    with candle[i] being the strong displacement candle in the middle."""
    fvgs: list[FairValueGap] = []
    n = len(candles)
    for i in range(1, n - 1):
        c_prev, c_next = candles[i - 1], candles[i + 1]
        if c_prev["high"] < c_next["low"]:
            fvgs.append(
                FairValueGap(
                    start_index=i - 1,
                    end_index=i + 1,
                    top=c_next["low"],
                    bottom=c_prev["high"],
                    kind="BULLISH",
                )
            )
        elif c_prev["low"] > c_next["high"]:
            fvgs.append(
                FairValueGap(
                    start_index=i - 1,
                    end_index=i + 1,
                    top=c_prev["low"],
                    bottom=c_next["high"],
                    kind="BEARISH",
                )
            )

    # Mark filled if a later candle has traded back through the gap.
    for fvg in fvgs:
        for c in candles[fvg.end_index + 1 :]:
            if c["low"] <= fvg.top and c["high"] >= fvg.bottom:
                fvg.filled = True
                break

    return fvgs[-15:]


def _detect_liquidity_sweeps(candles: list[dict], swings: list[SwingPoint]) -> list[dict]:
    """A liquidity sweep occurs when price wicks beyond a prior swing
    high/low (grabbing resting stop-loss/breakout orders) but closes back
    on the other side of that level within the same or next candle."""
    sweeps: list[dict] = []
    highs = [s for s in swings if s.kind == "HIGH"]
    lows = [s for s in swings if s.kind == "LOW"]

    for s in highs:
        for j in range(s.index + 1, min(s.index + 4, len(candles))):
            c = candles[j]
            if c["high"] > s.price and c["close"] < s.price:
                sweeps.append(
                    {
                        "type": "SELL_SIDE_SWEEP_OF_HIGH",
                        "swing_index": s.index,
                        "swing_price": s.price,
                        "sweep_index": j,
                        "sweep_high": c["high"],
                        "close": c["close"],
                    }
                )
                break

    for s in lows:
        for j in range(s.index + 1, min(s.index + 4, len(candles))):
            c = candles[j]
            if c["low"] < s.price and c["close"] > s.price:
                sweeps.append(
                    {
                        "type": "BUY_SIDE_SWEEP_OF_LOW",
                        "swing_index": s.index,
                        "swing_price": s.price,
                        "sweep_index": j,
                        "sweep_low": c["low"],
                        "close": c["close"],
                    }
                )
                break

    return sweeps[-10:]


def _detect_idm(candles: list[dict], swings: list[SwingPoint], trend: Trend) -> list[dict]:
    """
    Inducement (IDM): a minor/internal swing point that gets swept just
    before price makes the "real" move toward the next major structural
    level. We approximate this as a minor swing (opposite the prevailing
    trend) that is swept within the most recent leg.
    """
    events: list[dict] = []
    if trend == Trend.NEUTRAL or len(candles) < 6:
        return events

    recent_swings = [s for s in swings if s.index >= len(candles) - 15]
    target_kind = "LOW" if trend == Trend.BULLISH else "HIGH"
    minor_points = [s for s in recent_swings if s.kind == target_kind]

    for s in minor_points:
        for j in range(s.index + 1, min(s.index + 5, len(candles))):
            c = candles[j]
            if target_kind == "LOW" and c["low"] < s.price and c["close"] > s.price:
                events.append({"index": j, "swept_level": s.price, "type": "IDM_LOW_SWEPT"})
                break
            if target_kind == "HIGH" and c["high"] > s.price and c["close"] < s.price:
                events.append({"index": j, "swept_level": s.price, "type": "IDM_HIGH_SWEPT"})
                break

    return events[-5:]


def _detect_breaker_and_mitigation(
    candles: list[dict], order_blocks: list[OrderBlock], trend: Trend
) -> tuple[list[dict], list[dict]]:
    """
    Breaker Block: an order block that failed (price closed through it,
    invalidating the original directional premise) and which now acts as
    support/resistance in the opposite direction after a BOS.

    Mitigation Block: the last opposing candle before a move, similar to
    an order block, but where price only returns to it for a shallow
    "mitigation" retest rather than a full re-entry (used as a lower-risk
    continuation entry zone).
    """
    breakers: list[dict] = []
    mitigations: list[dict] = []

    for ob in order_blocks:
        # Check subsequent price action after the OB formed.
        after = candles[ob.index + 1 :]
        if not after:
            continue

        breached = any(
            (ob.kind == "BULLISH" and c["close"] < ob.bottom)
            or (ob.kind == "BEARISH" and c["close"] > ob.top)
            for c in after
        )

        if breached:
            flipped_kind = "BEARISH" if ob.kind == "BULLISH" else "BULLISH"
            breakers.append(
                {
                    "original_kind": ob.kind,
                    "flipped_kind": flipped_kind,
                    "top": ob.top,
                    "bottom": ob.bottom,
                    "index": ob.index,
                }
            )
        elif ob.mitigated:
            mitigations.append(
                {
                    "kind": ob.kind,
                    "top": ob.top,
                    "bottom": ob.bottom,
                    "index": ob.index,
                }
            )

    return breakers[-5:], mitigations[-5:]


def _premium_discount(candles: list[dict]) -> dict:
    """Divide the most recent dealing range (last 20 candles) into
    discount (lower 50%), equilibrium, and premium (upper 50%) zones, and
    report where the current close sits."""
    lookback = candles[-20:] if len(candles) >= 20 else candles
    if not lookback:
        return {}

    range_high = max(c["high"] for c in lookback)
    range_low = min(c["low"] for c in lookback)
    mid = (range_high + range_low) / 2
    current_close = candles[-1]["close"]

    if current_close > mid:
        zone = "PREMIUM"
    elif current_close < mid:
        zone = "DISCOUNT"
    else:
        zone = "EQUILIBRIUM"

    return {
        "range_high": range_high,
        "range_low": range_low,
        "equilibrium": mid,
        "current_close": current_close,
        "zone": zone,
    }


def analyze_smc(candles: list[dict]) -> SMCResult:
    if len(candles) < 10:
        logger.warning(
            "Not enough candle history (%d) for reliable SMC analysis; "
            "need at least 10 daily candles. Result will be low-confidence.",
            len(candles),
        )
        return SMCResult(confidence=0.0)

    swings = _find_swings(candles)
    trend, last_bos, last_choch = _detect_bos_choch(candles, swings)
    order_blocks = _detect_order_blocks(candles, trend)
    fvgs = _detect_fvgs(candles)
    sweeps = _detect_liquidity_sweeps(candles, swings)
    idm_events = _detect_idm(candles, swings, trend)
    breakers, mitigations = _detect_breaker_and_mitigation(candles, order_blocks, trend)
    pd_zone = _premium_discount(candles)
    dealing_range = {
        "high": pd_zone.get("range_high"),
        "low": pd_zone.get("range_low"),
    }

    # Confidence heuristic: more corroborating structure = higher
    # confidence in the derived bias.
    score = 0.0
    if last_bos:
        score += 25
    if last_choch:
        score += 10  # a fresh CHoCH slightly tempers confidence in the old trend
    if order_blocks:
        score += 15
    if fvgs:
        score += 15
    if sweeps:
        score += 15
    if idm_events:
        score += 10
    if breakers:
        score += 10

    bias = trend if trend != Trend.NEUTRAL else Trend.NEUTRAL

    # A very fresh CHoCH against the dominant trend downgrades confidence
    # and can flip the near-term bias.
    if last_choch and last_bos and last_choch["index"] > last_bos["index"]:
        bias = Trend.BULLISH if last_choch["type"] == "break_of_high" else Trend.BEARISH
        score = max(score - 20, 10)

    return SMCResult(
        trend=trend,
        last_bos=last_bos,
        last_choch=last_choch,
        order_blocks=order_blocks,
        fair_value_gaps=fvgs,
        liquidity_sweeps=sweeps,
        breaker_blocks=breakers,
        mitigation_blocks=mitigations,
        idm_events=idm_events,
        premium_discount=pd_zone,
        dealing_range=dealing_range,
        bias=bias,
        confidence=min(score, 100.0),
    )
