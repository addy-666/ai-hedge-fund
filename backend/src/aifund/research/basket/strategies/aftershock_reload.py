"""Aftershock Reload: shock -> controlled pullback -> continuation (docs/09 §10.1).

Pre-registered 2026-12-25 (before any run), H1 and H4 variants on XAUUSD and BTCUSD. All decisions read only
closed bars (strictly causal):

- **Shock (3 bars ``[i-2..i]``):** ``|close[i] - open[i-2]| >= 2.0 * avg_range20`` where ``avg_range20`` is
  the mean ``high - low`` of the 20 bars strictly before the shock (``i-22..i-3``), **and** at least 1 of the
  3 shock bars has ``tick_volume >= 1.3 * avg_vol20`` (same 20 prior bars). Direction is
  ``sign(close[i] - open[i-2])``; origin is the 3-bar low (bull) / high (bear), extreme is the 3-bar high
  (bull) / low (bear). One active watch at a time per symbol.
- **Reload (next <= 18 closed bars ``j``):** cancel if ``close[j]`` breaks beyond the shock origin. Eligible
  once the running pullback extreme retraces 20%-80% of ``|extreme - origin|`` with >= 2 counter-closes
  (``close < open`` for bull, ``>`` for bear).
- **Trigger (bar ``j`` close):** ``close[j] > high[j-1]`` (bull) / ``< low[j-1]`` (bear) **and**
  ``close[j]`` on the trend side of ``EMA(200)[j]``.
- **Exit:** market entry at the next path bar open (``max_entry_delay = 3d``), initial stop at the running
  pullback extreme (ask side for SELL), floored at ``0.3 * ATR14`` and clamped to ``3.0 * ATR14`` (MetaTrader
  ``iATR``). No TP; causal tighten-only trailing stop at ``3.5 * ATR14`` (entry ATR). Weekday symbols
  (XAUUSD) flatten Friday ``23:50`` server time; BTCUSD trades weekends.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

import numpy as np

from aifund.domain.enums import Side, Timeframe
from aifund.research.basket.candles import Candles, atr_sma, ema, minute_of_day, weekday
from aifund.research.basket.harness import FlatRule, Signal
from aifund.research.basket.strategies.base import Params, hhmm


@dataclass(frozen=True)
class AftershockParams(Params):
    shock_bars: int = 3
    baseline_bars: int = 20
    shock_range_mult: float = 2.0
    volume_spike_mult: float = 1.3
    reload_max_bars: int = 18
    retrace_min: float = 0.20
    retrace_max: float = 0.80
    min_counter_closes: int = 2
    ema_period: int = 200
    atr_period: int = 14
    stop_floor_atr: float = 0.3
    stop_cap_atr: float = 3.0
    trail_atr: float = 3.5
    friday_flat: str = "23:50"
    max_entry_delay_min: int = 3 * 24 * 60


@dataclass
class _Watch:
    shock_idx: int
    sign: int  # +1 bull, -1 bear
    origin: float
    extreme: float
    pb_ext: float
    counter_closes: int = 0


class _AftershockReload:
    version: ClassVar[str] = "1.0"
    symbols: ClassVar[tuple[str, ...]] = ("XAUUSD", "BTCUSD")
    timeframe: ClassVar[Timeframe]
    max_trades_per_day: ClassVar[int | None] = None

    def __init__(self, p: AftershockParams | None = None) -> None:
        self.p = p or AftershockParams()

    def params(self) -> dict[str, Any]:
        return {"timeframe": self.timeframe.value, **self.p.asdict()}

    def signals(self, data: Mapping[Timeframe, Candles], tick: float, symbol: str = "") -> list[Signal]:
        bars = data.get(self.timeframe)
        if bars is None or bars.volume is None:
            return []
        p = self.p
        min_start = p.baseline_bars + p.shock_bars - 1
        if len(bars) <= min_start:
            return []
        vol = bars.volume
        atr = atr_sma(bars, p.atr_period)
        ema_trend = ema(bars.c, p.ema_period)
        ranges = bars.h - bars.low
        flats = () if symbol.upper().startswith("BTC") else (FlatRule(hhmm(p.friday_flat), weekday=4),)
        flat_min = hhmm(p.friday_flat)

        out: list[Signal] = []
        watch: _Watch | None = None
        for i in range(min_start, len(bars)):
            if watch is not None:
                if i - watch.shock_idx > p.reload_max_bars:
                    watch = None
                else:
                    sig, done = self._step_watch(bars, atr, ema_trend, i, watch, flats, flat_min)
                    if sig is not None:
                        out.append(sig)
                    if done:
                        watch = None
                    continue

            watch = self._detect_shock(bars, ranges, vol, i)
        return out

    def _detect_shock(
        self,
        bars: Candles,
        ranges: np.ndarray[Any, np.dtype[np.float64]],
        vol: np.ndarray[Any, np.dtype[np.float64]],
        i: int,
    ) -> _Watch | None:
        p = self.p
        s0 = i - p.shock_bars + 1
        b0 = s0 - p.baseline_bars
        avg_range = float(ranges[b0:s0].mean())
        avg_vol = float(vol[b0:s0].mean())
        if avg_range <= 0 or avg_vol <= 0:
            return None
        move = float(bars.c[i] - bars.o[s0])
        if abs(move) < p.shock_range_mult * avg_range:
            return None
        if float(vol[s0 : i + 1].max()) < p.volume_spike_mult * avg_vol:
            return None
        sign = 1 if move > 0 else -1
        if sign == 1:
            origin = float(bars.low[s0 : i + 1].min())
            extreme = float(bars.h[s0 : i + 1].max())
        else:
            origin = float(bars.h[s0 : i + 1].max())
            extreme = float(bars.low[s0 : i + 1].min())
        return _Watch(shock_idx=i, sign=sign, origin=origin, extreme=extreme, pb_ext=extreme)

    def _step_watch(
        self,
        bars: Candles,
        atr: np.ndarray[Any, np.dtype[np.float64]],
        ema_trend: np.ndarray[Any, np.dtype[np.float64]],
        j: int,
        w: _Watch,
        flats: tuple[FlatRule, ...],
        flat_min: int,
    ) -> tuple[Signal | None, bool]:
        p = self.p
        c_j = float(bars.c[j])
        o_j = float(bars.o[j])
        # Cancel if a close breaks beyond the shock origin
        if w.sign * (c_j - w.origin) < 0:
            return None, True
        if w.sign == 1:
            w.pb_ext = min(w.pb_ext, float(bars.low[j]))
            if c_j < o_j:
                w.counter_closes += 1
        else:
            w.pb_ext = max(w.pb_ext, float(bars.h[j]))
            if c_j > o_j:
                w.counter_closes += 1
        shock_range = abs(w.extreme - w.origin)
        retracement = w.sign * (w.extreme - w.pb_ext) / shock_range
        if not (p.retrace_min <= retracement <= p.retrace_max and w.counter_closes >= p.min_counter_closes):
            return None, False
        broke = c_j > float(bars.h[j - 1]) if w.sign == 1 else c_j < float(bars.low[j - 1])
        if not broke or j < p.ema_period - 1:
            return None, False
        if w.sign * (c_j - float(ema_trend[j])) <= 0:
            return None, False
        a = float(atr[j])
        if math.isnan(a) or a <= 0:
            return None, False
        decided = int(bars.t[j]) + bars.span
        if flats and weekday(decided) == 4 and minute_of_day(decided) >= flat_min:
            return None, True
        side = Side.BUY if w.sign == 1 else Side.SELL
        level = w.pb_ext if w.sign == 1 else w.pb_ext + float(bars.spread[j])
        return (
            Signal(
                decided_at=decided,
                side=side,
                setup_tag=f"aftershock_reload_{self.timeframe.value.lower()}",
                stop_level=level,
                stop_floor=p.stop_floor_atr * a,
                stop_cap=p.stop_cap_atr * a,
                trail_distance=p.trail_atr * a,
                flats=flats,
                max_entry_delay=p.max_entry_delay_min,
            ),
            True,
        )


class AftershockReloadH1(_AftershockReload):
    name: ClassVar[str] = "aftershock_reload_h1"
    setup_tag: ClassVar[str] = "aftershock_reload_h1"
    timeframe: ClassVar[Timeframe] = Timeframe.H1
    needs: ClassVar[tuple[Timeframe, ...]] = (Timeframe.H1,)


class AftershockReloadH4(_AftershockReload):
    name: ClassVar[str] = "aftershock_reload_h4"
    setup_tag: ClassVar[str] = "aftershock_reload_h4"
    timeframe: ClassVar[Timeframe] = Timeframe.H4
    needs: ClassVar[tuple[Timeframe, ...]] = (Timeframe.H4,)
