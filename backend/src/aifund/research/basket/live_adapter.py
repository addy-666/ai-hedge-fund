"""Closed-bar adapter bridging ``BasketStrategy`` to ``SetupCandidate`` objects (roadmap 13.1 / 11.6-11.7).

Enforces Invariant 5 (closed bars only: rejects any bar closing after ``as_of``) and guarantees parity with
the research harness by invoking the exact same ``strategy.signals(...)`` method and keeping only signals
decided at the latest closed trigger bar's server-clock close time.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from aifund.domain.decision import SetupCandidate
from aifund.domain.enums import Direction, Side, Timeframe
from aifund.domain.market import Bar
from aifund.research.basket.candles import Candles, server_minute
from aifund.research.basket.harness import Signal
from aifund.research.basket.strategies.base import BasketStrategy


def bars_to_candles(
    bars: Sequence[Bar],
    tf: Timeframe,
    *,
    point: float,
    as_of: datetime,
    server_offset_minutes: int,
) -> Candles:
    """Convert closed ``Bar`` objects into server-time ``Candles``; rejects unclosed bars."""
    span = timedelta(minutes=tf.minutes)
    times: list[int] = []
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    spreads: list[float] = []
    for b in bars:
        if b.time + span > as_of:
            raise ValueError(f"{tf}: unclosed bar {b.time} closes after {as_of}")
        times.append(server_minute(b.time, server_offset_minutes))
        opens.append(float(b.open))
        highs.append(float(b.high))
        lows.append(float(b.low))
        closes.append(float(b.close))
        spreads.append(float(b.spread_points) * point)
    return Candles.of(tf, times, opens, highs, lows, closes, spreads)


def _to_candidate(strategy: BasketStrategy, sig: Signal, last_close: Decimal) -> SetupCandidate:
    levels: dict[str, Decimal] = {}
    if sig.stop_level is not None:
        levels["invalidation"] = Decimal(str(round(sig.stop_level, 8)))
    elif sig.stop_distance is not None:
        sign = 1 if sig.side is Side.BUY else -1
        inv = float(last_close) - sign * sig.stop_distance
        levels["invalidation"] = Decimal(str(round(inv, 8)))
    if sig.take_profit_level is not None:
        levels["target"] = Decimal(str(round(sig.take_profit_level, 8)))
    elif sig.take_profit_r is not None:
        levels["target_r"] = Decimal(str(round(sig.take_profit_r, 4)))
    if sig.limit_price is not None:
        levels["limit_price"] = Decimal(str(round(sig.limit_price, 8)))
    if sig.stop_price is not None:
        levels["stop_price"] = Decimal(str(round(sig.stop_price, 8)))
    notes = f"{strategy.name}@{strategy.version}"
    if sig.max_hold is not None:
        notes += f" max_hold={sig.max_hold}m"
    return SetupCandidate(
        setup_tag=sig.setup_tag,
        playbook_id=f"{strategy.name}@{strategy.version}",
        direction_hint=Direction.LONG if sig.side is Side.BUY else Direction.SHORT,
        key_levels=levels,
        strength=1.0,
        notes=notes[:300],
    )


def evaluate_closed_bar_strategy(
    strategy: BasketStrategy,
    bars_by_tf: Mapping[Timeframe, Sequence[Bar]],
    *,
    trigger_tf: Timeframe,
    point: float,
    as_of: datetime,
    server_offset_minutes: int,
    symbol: str,
) -> list[SetupCandidate]:
    """Run a ``BasketStrategy`` on closed bars and emit candidates decided at the latest trigger close."""
    if trigger_tf not in bars_by_tf or not bars_by_tf[trigger_tf]:
        return []
    if any(tf not in bars_by_tf or not bars_by_tf[tf] for tf in strategy.needs):
        return []
    data = {
        tf: bars_to_candles(
            bars_by_tf[tf], tf, point=point, as_of=as_of, server_offset_minutes=server_offset_minutes
        )
        for tf in strategy.needs
    }
    trig_bars = bars_by_tf[trigger_tf]
    last_bar = trig_bars[-1]
    expected_close = server_minute(last_bar.time, server_offset_minutes) + trigger_tf.minutes
    sigs = strategy.signals(data, point, symbol=symbol)
    return [_to_candidate(strategy, s, last_bar.close) for s in sigs if s.decided_at == expected_close]
