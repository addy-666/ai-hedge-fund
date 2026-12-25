"""Reusable stress, placebo, entry-delay, and phase-shift checks (research only).

Inspired by Papers With Backtest ``pwb-stress-test``, Navarro's placebo protocol, and Maymin, Maymin &
Fisher's starting-day sensitivity finding for periodic/momentum strategies.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from aifund.domain.enums import Side
from aifund.research.basket.candles import Candles, atr_sma, scale_spread
from aifund.research.basket.harness import FlatRule, Signal, run
from aifund.stats import Summary, summarize


@dataclass(frozen=True)
class PlaceboDist:
    seeds: int
    mean: float
    std: float
    p10: float
    p50: float
    p90: float
    real_mean: float
    real_percentile: float

    def render(self) -> str:
        return (
            f"seeds={self.seeds} mean={self.mean:+.3f}R std={self.std:.3f}R "
            f"[p10={self.p10:+.3f}, p50={self.p50:+.3f}, p90={self.p90:+.3f}] | "
            f"real={self.real_mean:+.3f}R ({self.real_percentile:.0f}th pct)"
        )


@dataclass(frozen=True)
class PhaseReport:
    stride: int
    phase_means: dict[int, float]
    min_mean: float
    max_mean: float
    spread: float

    def render(self) -> str:
        return (
            f"stride={self.stride} min={self.min_mean:+.3f}R max={self.max_mean:+.3f}R "
            f"spread={self.spread:.3f}R phases={self.phase_means}"
        )


def spread_stress(
    signals: Sequence[Signal],
    path: Candles,
    *,
    symbol: str,
    start: int,
    end: int,
    factors: Sequence[float] = (0.0, 1.0, 2.0, 3.0),
) -> dict[float, Summary]:
    """Replay ``signals`` across spread multipliers (0.0 = gross, 2.0/3.0 = cost stress)."""
    out: dict[float, Summary] = {}
    for f in factors:
        res = run(signals, scale_spread(path, f), symbol=symbol, start=start, end=end)
        out[f] = summarize([t.r for t in res.trades])
    return out


def delay_stress(
    signals: Sequence[Signal],
    path: Candles,
    *,
    symbol: str,
    start: int,
    end: int,
    delay_minutes: int,
) -> Summary:
    """Shift every signal's ``decided_at`` later by ``delay_minutes`` to test execution-delay sensitivity."""
    if delay_minutes < 0:
        raise ValueError(f"delay_minutes must be >= 0, got {delay_minutes}")
    delayed = [
        Signal(
            decided_at=s.decided_at + delay_minutes,
            side=s.side,
            setup_tag=s.setup_tag,
            stop_level=s.stop_level,
            stop_distance=s.stop_distance,
            stop_floor=s.stop_floor,
            stop_cap=s.stop_cap,
            cap_skips=s.cap_skips,
            take_profit_r=s.take_profit_r,
            take_profit_level=s.take_profit_level,
            limit_price=s.limit_price,
            stop_price=s.stop_price,
            max_chase=s.max_chase,
            limit_expires_at=None if s.limit_expires_at is None else s.limit_expires_at + delay_minutes,
            cancel_beyond=s.cancel_beyond,
            max_hold=s.max_hold,
            flats=s.flats,
            max_entry_delay=s.max_entry_delay,
            trail_distance=s.trail_distance,
        )
        for s in signals
    ]
    res = run(delayed, path, symbol=symbol, start=start, end=end)
    return summarize([t.r for t in res.trades])


def reversed_placebo(
    signals: Sequence[Signal],
    path: Candles,
    *,
    symbol: str,
    start: int,
    end: int,
) -> Summary:
    """Flip BUY <-> SELL on the real executed entries with the same stop/TP/trail distances."""
    real = run(signals, path, symbol=symbol, start=start, end=end)
    flipped = [
        Signal(
            decided_at=t.signal.decided_at,
            side=Side.SELL if t.signal.side is Side.BUY else Side.BUY,
            setup_tag="placebo_reversed",
            stop_distance=t.stop_distance,
            take_profit_r=t.signal.take_profit_r,
            max_hold=t.signal.max_hold,
            flats=t.signal.flats,
            max_entry_delay=t.signal.max_entry_delay,
            trail_distance=t.signal.trail_distance,
        )
        for t in real.trades
    ]
    res = run(flipped, path, symbol=symbol, start=start, end=end)
    return summarize([t.r for t in res.trades])


def random_entry_placebo(
    signals: Sequence[Signal],
    signal_bars: Candles,
    path: Candles,
    *,
    symbol: str,
    start: int,
    end: int,
    seeds: int = 30,
    atr_period: int = 14,
    stop_floor_atr: float = 0.3,
    stop_cap_atr: float = 3.0,
    trail_atr: float | None = None,
    flats: tuple[FlatRule, ...] = (),
) -> PlaceboDist:
    """Multi-seed coin-flip entries matching the real trade count and stop-distance distribution."""
    real = run(signals, path, symbol=symbol, start=start, end=end)
    real_mean = summarize([t.r for t in real.trades]).mean
    atr = atr_sma(signal_bars, atr_period)
    eligible = [
        i
        for i in range(len(signal_bars))
        if start <= int(signal_bars.t[i]) + signal_bars.span < end
        and not math.isnan(atr[i])
        and float(atr[i]) > 0
    ]
    if not real.trades or not eligible or seeds < 1:
        return PlaceboDist(0, 0.0, 0.0, 0.0, 0.0, 0.0, real_mean, 0.0)
    means: list[float] = []
    for seed in range(seeds):
        rng = np.random.default_rng(seed)
        picks = sorted(int(x) for x in rng.choice(eligible, size=len(real.trades), replace=True))
        rnd_sigs: list[Signal] = []
        for idx, tr in zip(picks, real.trades, strict=True):
            a = float(atr[idx])
            side = Side.BUY if bool(rng.integers(0, 2)) else Side.SELL
            rnd_sigs.append(
                Signal(
                    decided_at=int(signal_bars.t[idx]) + signal_bars.span,
                    side=side,
                    setup_tag="placebo_random",
                    stop_distance=max(stop_floor_atr * a, min(stop_cap_atr * a, tr.stop_distance)),
                    take_profit_r=tr.signal.take_profit_r,
                    max_hold=tr.signal.max_hold,
                    trail_distance=None if trail_atr is None else trail_atr * a,
                    flats=flats,
                    max_entry_delay=tr.signal.max_entry_delay,
                )
            )
        rs = [t.r for t in run(rnd_sigs, path, symbol=symbol, start=start, end=end).trades]
        means.append(float(np.mean(rs)) if rs else 0.0)
    arr = np.asarray(means, dtype=np.float64)
    pct = 100.0 * float(np.mean(arr < real_mean))
    return PlaceboDist(
        seeds=seeds,
        mean=float(arr.mean()),
        std=float(arr.std()),
        p10=float(np.percentile(arr, 10)),
        p50=float(np.percentile(arr, 50)),
        p90=float(np.percentile(arr, 90)),
        real_mean=real_mean,
        real_percentile=pct,
    )


def phase_sensitivity(r_values: Sequence[float], stride: int) -> PhaseReport:
    """Maymin-style starting-day sensitivity: mean return for each phase offset ``0..stride-1``."""
    if stride < 2:
        raise ValueError(f"stride must be >= 2, got {stride}")
    if len(r_values) < stride:
        raise ValueError("need at least `stride` observations")
    means = {k: float(np.mean(r_values[k::stride])) for k in range(stride)}
    lo, hi = min(means.values()), max(means.values())
    return PhaseReport(stride=stride, phase_means=means, min_mean=lo, max_mean=hi, spread=hi - lo)
