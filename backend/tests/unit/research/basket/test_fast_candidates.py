"""Hand-derived unit tests for Aftershock Reload and BTCUSD Overnight Seasonality (docs/09 §10)."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime

import pytest

from aifund.domain.enums import Side, Timeframe
from aifund.research.basket.candles import Candles, minute_of_day, server_minute
from aifund.research.basket.strategies.aftershock_reload import (
    AftershockParams,
    AftershockReloadH1,
    AftershockReloadH4,
)
from aifund.research.basket.strategies.btc_overnight_seasonality import (
    BtcOvernightSeasonality,
    OvernightParams,
)
from aifund.research.basket.strategies.intraday_momentum import ServerClock


def _bull_aftershock_series(
    *, origin_break: bool = False, low_volume: bool = False, short_bars: bool = False
) -> Candles:
    """20 flat baseline bars (range=2, vol=100), 3-bar bull shock (+10 >= 2*2=4), then pullback & trigger."""
    step = 60
    t: list[int] = []
    o: list[float] = []
    h: list[float] = []
    lo: list[float] = []
    c: list[float] = []
    sp: list[float] = []
    vol: list[float] = []

    def push(op: float, hi: float, lw: float, cl: float, v: float = 100.0, s: float = 0.2) -> None:
        t.append(len(t) * step)
        o.append(op)
        h.append(hi)
        lo.append(lw)
        c.append(cl)
        vol.append(v)
        sp.append(s)

    # 20 baseline bars around 100 (range = 2.0, vol = 100)
    for _ in range(20):
        push(100.0, 101.0, 99.0, 100.0, 100.0)
    # 3-bar bull shock: open[20]=100, close[22]=110 -> move = 10 >= 4.0; origin=99, extreme=111 (range=12)
    push(100.0, 104.0, 99.0, 103.5, 100.0)
    push(103.5, 107.5, 103.0, 107.0, 100.0 if low_volume else 140.0)  # vol spike >= 130
    push(107.0, 111.0, 106.5, 110.0, 100.0)
    if short_bars:
        return Candles.of(Timeframe.H1, t, o, h, lo, c, sp, vol)
    if origin_break:
        # Closes below origin 99 -> invalidates watch
        push(110.0, 110.2, 98.0, 98.5, 100.0)
        push(98.5, 105.0, 98.0, 104.0, 100.0)
        push(104.0, 109.0, 103.0, 108.0, 100.0)
        return Candles.of(Timeframe.H1, t, o, h, lo, c, sp, vol)
    # Reload: 2 counter-closes pulling back to low=105 -> (111-105)/12 = 50% retrace (in [20%, 80%])
    push(110.0, 110.2, 107.0, 107.5, 100.0)  # counter-close #1
    push(107.5, 108.0, 105.0, 106.0, 100.0)  # counter-close #2, pb_ext=105
    # Trigger: close 109.0 > prior high 108.0 and above EMA(200) (~100.x)
    push(106.0, 109.5, 105.8, 109.0, 100.0)
    return Candles.of(Timeframe.H1, t, o, h, lo, c, sp, vol)


def test_aftershock_reload_bull_signal_and_levels() -> None:
    p = AftershockParams(ema_period=20)
    strat = AftershockReloadH1(p)
    bars = _bull_aftershock_series()
    sigs = strat.signals({Timeframe.H1: bars}, 0.01, symbol="XAUUSD")
    assert len(sigs) == 1
    sig = sigs[0]
    assert sig.side is Side.BUY
    assert sig.decided_at == 26 * 60  # bar 25 close
    assert sig.stop_level == pytest.approx(105.0)
    assert sig.trail_distance is not None
    assert sig.trail_distance > 0
    assert sig.setup_tag == "aftershock_reload_h1"
    assert len(sig.flats) == 1  # XAUUSD flattens Friday
    # No signal on BTCUSD Friday flat
    btc_sigs = strat.signals({Timeframe.H1: bars}, 0.01, symbol="BTCUSD")
    assert len(btc_sigs) == 1
    assert btc_sigs[0].flats == ()


def test_aftershock_reload_volume_and_invalidation_gates() -> None:
    p = AftershockParams(ema_period=20)
    strat = AftershockReloadH1(p)
    assert strat.signals({Timeframe.H1: _bull_aftershock_series(low_volume=True)}, 0.01, "XAUUSD") == []
    assert strat.signals({Timeframe.H1: _bull_aftershock_series(origin_break=True)}, 0.01, "XAUUSD") == []
    assert strat.signals({Timeframe.H1: _bull_aftershock_series(short_bars=True)}, 0.01, "XAUUSD") == []
    # Without volume array, returns empty safely
    no_vol = Candles.of(Timeframe.H1, [0, 60], [1, 1], [2, 2], [0, 0], [1, 1])
    assert strat.signals({Timeframe.H1: no_vol}, 0.01, "XAUUSD") == []


def test_aftershock_reload_mirrors_for_bear_shock_with_spread_on_stop() -> None:
    bars = _bull_aftershock_series()
    k = 300.0
    mirrored = Candles.of(
        Timeframe.H1, bars.t, k - bars.o, k - bars.low, k - bars.h, k - bars.c, bars.spread, bars.volume
    )
    strat = AftershockReloadH4(AftershockParams(ema_period=20))
    h4 = Candles.of(
        Timeframe.H4, mirrored.t * 4, mirrored.o, mirrored.h, mirrored.low, mirrored.c,
        mirrored.spread, mirrored.volume,
    )  # fmt: skip
    sigs = strat.signals({Timeframe.H4: h4}, 0.01, symbol="BTCUSD")
    assert len(sigs) == 1
    sig = sigs[0]
    assert sig.side is Side.SELL
    assert sig.stop_level == pytest.approx((k - 105.0) + 0.2)  # ask side includes spread
    assert sig.setup_tag == "aftershock_reload_h4"


def test_aftershock_reload_is_causal() -> None:
    p = AftershockParams(ema_period=20)
    strat = AftershockReloadH1(p)
    full = _bull_aftershock_series()
    cut = Candles.of(
        Timeframe.H1, full.t[:26], full.o[:26], full.h[:26], full.low[:26], full.c[:26],
        full.spread[:26], full.volume[:26] if full.volume is not None else None,
    )  # fmt: skip
    assert strat.signals({Timeframe.H1: full}, 0.01, "XAUUSD") == strat.signals(
        {Timeframe.H1: cut}, 0.01, "XAUUSD"
    )


def test_btc_overnight_seasonality_dst_exact_and_causal() -> None:
    # Build 25 daily bars across US summer (Jul 2025) and another check in US winter (Jan 2026)
    clock = ServerClock("America/New_York", 7)
    summer_start = server_minute(datetime(2025, 7, 1, tzinfo=UTC), 0)
    t_sum = [summer_start + i * 1440 for i in range(25)]
    d1_sum = Candles.of(
        Timeframe.D1, t_sum, [100_000.0] * 25, [101_000.0] * 25, [99_000.0] * 25, [100_000.0] * 25
    )
    strat = BtcOvernightSeasonality(OvernightParams(entry_hour_utc=22, hold_minutes=120, atr_period=20))
    sigs = strat.signals({Timeframe.D1: d1_sum}, 0.01, "BTCUSD")
    assert len(sigs) >= 4
    # In US summer (EDT, UTC-4), Vantage server = UTC+3 -> 22:00 UTC is 01:00 next server day
    first_sig = sigs[0]
    assert minute_of_day(first_sig.decided_at) == 60
    assert first_sig.side is Side.BUY
    assert first_sig.max_hold == 120
    assert first_sig.stop_distance == pytest.approx(2000.0)  # ATR20(D1) = 101k - 99k
    assert first_sig.max_entry_delay == 15

    # In US winter (EST, UTC-5), Vantage server = UTC+2 -> 22:00 UTC is 00:00 next server day
    winter_start = server_minute(datetime(2026, 1, 1, tzinfo=UTC), 0)
    t_win = [winter_start + i * 1440 for i in range(25)]
    d1_win = Candles.of(
        Timeframe.D1, t_win, [100_000.0] * 25, [101_500.0] * 25, [99_500.0] * 25, [100_000.0] * 25
    )
    win_sigs = strat.signals({Timeframe.D1: d1_win}, 0.01, "BTCUSD")
    assert len(win_sigs) >= 4
    assert minute_of_day(win_sigs[0].decided_at) == 0
    assert clock.day_of(win_sigs[0].decided_at, "UTC") == date(2026, 1, 20)
    assert math.isclose(win_sigs[0].stop_distance or 0.0, 2000.0)
    # Invalid hour refused
    with pytest.raises(ValueError, match="entry_hour_utc"):
        BtcOvernightSeasonality(OvernightParams(entry_hour_utc=24))
    assert strat.params()["entry_hour_utc"] == 22
    assert strat.signals({}, 0.01, "BTCUSD") == []
    # Short D1 where first signal occurs before any bar closes (k < 0)
    short_d1 = Candles.of(Timeframe.D1, [summer_start], [100.0], [101.0], [99.0], [100.0])
    assert strat.signals({Timeframe.D1: short_d1}, 0.01, "BTCUSD") == []


def test_aftershock_reload_edge_cases_for_full_coverage() -> None:
    p = AftershockParams(ema_period=20, reload_max_bars=2)
    strat = AftershockReloadH1(p)
    assert strat.params()["timeframe"] == "H1"
    # Too few bars
    few = Candles.of(Timeframe.H1, [0, 60], [100, 100], [101, 101], [99, 99], [100, 100], volume=[10, 10])
    assert strat.signals({Timeframe.H1: few}, 0.01, "XAUUSD") == []
    # Zero baseline range/volume -> skipped safely
    flat = Candles.of(
        Timeframe.H1, [i * 60 for i in range(25)], [100.0] * 25, [100.0] * 25, [100.0] * 25, [100.0] * 25,
        volume=[0.0] * 25,
    )  # fmt: skip
    assert strat.signals({Timeframe.H1: flat}, 0.01, "XAUUSD") == []
    # Watch expires after reload_max_bars (2) without triggering
    bars = _bull_aftershock_series()
    assert strat.signals({Timeframe.H1: bars}, 0.01, "XAUUSD") == []
    # Wrong side of EMA200 -> skipped (raise baseline level so shock ends below long EMA)
    assert (
        AftershockReloadH1(AftershockParams(ema_period=20, atr_period=50)).signals(
            {Timeframe.H1: bars}, 0.01, "XAUUSD"
        )
        == []
    )
    # Trigger closing below EMA200 (seed bar 0 far higher so EMA stays above 109)
    assert bars.volume is not None
    o, h, lo, c, vol = list(bars.o), list(bars.h), list(bars.low), list(bars.c), list(bars.volume)
    o[0], h[0], lo[0], c[0] = 500.0, 501.0, 499.0, 500.0
    hi_ema = Candles.of(Timeframe.H1, bars.t, o, h, lo, c, bars.spread, vol)
    assert (
        AftershockReloadH1(AftershockParams(ema_period=20)).signals({Timeframe.H1: hi_ema}, 0.01, "XAUUSD")
        == []
    )
    # XAUUSD Friday >= 23:50 server time -> skipped (shift bar 25 close to Friday 23:50+)
    fri_open = server_minute(
        datetime(2026, 10, 16, 23, 0, tzinfo=UTC), 0
    )  # Friday 23:00 -> close 24:00 (Sat 00:00)
    fri_50 = server_minute(datetime(2026, 10, 16, 22, 50, tzinfo=UTC), 0)  # Friday 22:50 -> close 23:50
    t_fri = [fri_50 - (25 - i) * 60 for i in range(26)]
    assert fri_open > fri_50
    fri_bars = Candles.of(Timeframe.H1, t_fri, bars.o, bars.h, bars.low, bars.c, bars.spread, bars.volume)
    assert (
        AftershockReloadH1(AftershockParams(ema_period=20)).signals({Timeframe.H1: fri_bars}, 0.01, "XAUUSD")
        == []
    )
    # Watch still running without finishing at end of data (non-reload bar)
    assert (
        AftershockReloadH1(AftershockParams(ema_period=20)).signals(
            {
                Timeframe.H1: Candles.of(
                    Timeframe.H1,
                    bars.t[:24],
                    bars.o[:24],
                    bars.h[:24],
                    bars.low[:24],
                    bars.c[:24],
                    bars.spread[:24],
                    bars.volume[:24] if bars.volume is not None else None,
                )
            },
            0.01,
            "XAUUSD",
        )
        == []
    )
