"""Tests for unified closed-bar live adapter bridging BasketStrategy to SetupCandidate (roadmap 13.1)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import Any, ClassVar

import pytest

from aifund.domain.enums import Direction, Side, Timeframe
from aifund.domain.market import Bar
from aifund.research.basket.candles import Candles, server_minute
from aifund.research.basket.harness import Signal
from aifund.research.basket.live_adapter import bars_to_candles, evaluate_closed_bar_strategy

T0 = datetime(2026, 7, 15, 10, 0, tzinfo=UTC)


def _bar(i: int, c: str = "100.5", *, tf: Timeframe = Timeframe.M15, spread: int = 10) -> Bar:
    return Bar(
        symbol="XAUUSD",
        timeframe=tf,
        time=T0 + timedelta(minutes=i * tf.minutes),
        open=D("100.0"),
        high=D("101.0"),
        low=D("99.5"),
        close=D(c),
        tick_volume=50,
        spread_points=spread,
    )


class _StubStrategy:
    name: ClassVar[str] = "stub"
    version: ClassVar[str] = "1"
    setup_tag: ClassVar[str] = "stub_setup"
    symbols: ClassVar[tuple[str, ...]] = ("XAUUSD",)
    needs: ClassVar[tuple[Timeframe, ...]] = (Timeframe.M15,)
    max_trades_per_day: ClassVar[int | None] = 2

    def params(self) -> dict[str, Any]:
        return {}

    def signals(self, data: Mapping[Timeframe, Candles], tick: float, symbol: str = "") -> list[Signal]:
        c = data[Timeframe.M15]
        last_close = int(c.t[-1]) + c.span
        old_close = int(c.t[0]) + c.span
        return [
            # Old signal: must be ignored (not decided at latest closed bar)
            Signal(decided_at=old_close, side=Side.SELL, setup_tag="old_sig", stop_distance=2.0),
            # Current bar signal with stop_level + take_profit_r + max_hold + limit_price
            Signal(
                decided_at=last_close,
                side=Side.BUY,
                setup_tag="stub_buy",
                stop_level=98.0,
                take_profit_r=2.0,
                limit_price=99.5,
                max_hold=60,
            ),
            # Current bar SELL with stop_distance + take_profit_level + stop_price
            Signal(
                decided_at=last_close,
                side=Side.SELL,
                setup_tag="stub_sell",
                stop_distance=3.0,
                take_profit_level=94.0,
                stop_price=99.0,
            ),
            # Current bar signal without stop or target hints
            Signal(decided_at=last_close, side=Side.BUY, setup_tag="stub_bare"),
        ]


def test_bars_to_candles_rejects_forming_bar_and_converts_spread() -> None:
    bars = [_bar(0, spread=20), _bar(1, spread=15)]
    as_of = T0 + timedelta(minutes=30)
    candles = bars_to_candles(bars, Timeframe.M15, point=0.01, as_of=as_of, server_offset_minutes=180)
    assert len(candles) == 2
    assert candles.t[0] == server_minute(T0, 180)
    assert candles.spread[0] == pytest.approx(0.20)

    # Forming bar (closes after as_of) must raise ValueError (Invariant 5)
    with pytest.raises(ValueError, match="unclosed"):
        bars_to_candles(
            bars, Timeframe.M15, point=0.01, as_of=T0 + timedelta(minutes=25), server_offset_minutes=180
        )


def test_evaluate_closed_bar_strategy_matches_latest_bar_only() -> None:
    bars = [_bar(0), _bar(1)]
    as_of = T0 + timedelta(minutes=30)
    cands = evaluate_closed_bar_strategy(
        _StubStrategy(),
        {Timeframe.M15: bars},
        trigger_tf=Timeframe.M15,
        point=0.01,
        as_of=as_of,
        server_offset_minutes=180,
        symbol="XAUUSD",
    )
    assert [c.setup_tag for c in cands] == ["stub_buy", "stub_sell", "stub_bare"]
    assert cands[2].key_levels == {}
    assert cands[0].direction_hint is Direction.LONG
    assert cands[0].key_levels["invalidation"] == D("98.0")
    assert cands[0].key_levels["target_r"] == D("2.0")
    assert cands[0].key_levels["limit_price"] == D("99.5")
    assert "max_hold=60m" in cands[0].notes
    assert cands[1].direction_hint is Direction.SHORT
    assert cands[1].key_levels["invalidation"] == D("103.5")
    assert cands[1].key_levels["target"] == D("94.0")
    assert cands[1].key_levels["stop_price"] == D("99.0")

    # Missing trigger or missing required timeframe -> returns []
    assert (
        evaluate_closed_bar_strategy(
            _StubStrategy(),
            {},
            trigger_tf=Timeframe.M15,
            point=0.01,
            as_of=as_of,
            server_offset_minutes=180,
            symbol="XAUUSD",
        )
        == []
    )
    assert (
        evaluate_closed_bar_strategy(
            _StubStrategy(),
            {Timeframe.H1: bars},
            trigger_tf=Timeframe.H1,
            point=0.01,
            as_of=as_of,
            server_offset_minutes=180,
            symbol="XAUUSD",
        )
        == []
    )


def test_bars_to_candles_forwards_tick_volume_and_uses_dst_clock() -> None:
    from aifund.domain.market import Bar
    from aifund.research.basket.strategies.intraday_momentum import ServerClock

    winter = Bar(
        symbol="XAUUSD",
        timeframe=Timeframe.H1,
        time=datetime(2026, 3, 7, 12, 0, tzinfo=UTC),
        open=D("100"),
        high=D("102"),
        low=D("99"),
        close=D("101"),
        tick_volume=1234,
        spread_points=10,
    )
    summer = Bar(
        symbol="XAUUSD",
        timeframe=Timeframe.H1,
        time=datetime(2026, 3, 9, 12, 0, tzinfo=UTC),
        open=D("101"),
        high=D("103"),
        low=D("100"),
        close=D("102"),
        tick_volume=5678,
        spread_points=12,
    )
    clock = ServerClock("America/New_York", 7)
    candles = bars_to_candles(
        [winter, summer],
        Timeframe.H1,
        point=0.01,
        as_of=datetime(2026, 3, 10, 0, 0, tzinfo=UTC),
        server_offset_minutes=0,
        clock=clock,
    )
    assert candles.volume is not None
    assert list(candles.volume) == [1234.0, 5678.0]
    assert (int(candles.t[1]) - int(candles.t[0])) / 60.0 == 49.0  # 48h UTC + 1h US spring-forward
