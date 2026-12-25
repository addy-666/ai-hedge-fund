"""Hour-of-day spread cost profiler (inspired by MQL5 Spread Cost Profiler). Research & diagnostics.

Computes per-hour-of-day spread distributions (optionally filtered to one weekday) and converts round-turn
commission to price units so ``spread + commission`` can be evaluated against ATR(14) consistently on both
standard (spread-only) and raw-spread (commission-bearing) accounts.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

import numpy as np


class SpreadStatus(StrEnum):
    NORMAL = "NORMAL"
    ELEVATED = "ELEVATED"
    EXTREME = "EXTREME"
    NA = "NA"


@dataclass(frozen=True)
class HourStats:
    hour: int
    n: int
    mean: float
    p50: float
    p75: float
    p95: float
    max: float
    samples: tuple[float, ...]


@dataclass(frozen=True)
class SpreadRating:
    spread_points: float
    hour: int
    percentile: float | None
    status: SpreadStatus
    hour_mean: float | None
    n: int


def commission_price(commission_per_lot: float, tick_size: float, tick_value: float) -> float:
    """Round-turn commission converted to a price distance (matches ``CostModel.cost_price``)."""
    if commission_per_lot < 0 or tick_size <= 0 or tick_value <= 0:
        raise ValueError("commission must be >= 0 and tick_size/tick_value must be > 0")
    return commission_per_lot * tick_size / tick_value


def build_hour_profile(
    hours: Sequence[int],
    spreads: Sequence[float],
    *,
    weekdays: Sequence[int] | None = None,
    weekday_filter: int | None = None,
    min_samples: int = 10,
) -> dict[int, HourStats]:
    """Distribution of spread (points) for each hour ``0..23`` with at least ``min_samples`` readings."""
    if len(hours) != len(spreads):
        raise ValueError("hours and spreads must have the same length")
    if weekday_filter is not None:
        if weekdays is None or len(weekdays) != len(hours):
            raise ValueError("weekdays matching hours is required when weekday_filter is set")
        if not 0 <= weekday_filter <= 6:
            raise ValueError(f"weekday_filter must be in 0..6, got {weekday_filter}")
    buckets: dict[int, list[float]] = {h: [] for h in range(24)}
    for i, (h, s) in enumerate(zip(hours, spreads, strict=True)):
        if weekday_filter is not None and weekdays is not None and weekdays[i] != weekday_filter:
            continue
        if 0 <= h <= 23:
            buckets[h].append(float(s))
    profile: dict[int, HourStats] = {}
    for h, vals in buckets.items():
        if len(vals) < min_samples:
            continue
        arr = np.sort(np.asarray(vals, dtype=np.float64))
        profile[h] = HourStats(
            hour=h,
            n=len(arr),
            mean=float(arr.mean()),
            p50=float(np.percentile(arr, 50)),
            p75=float(np.percentile(arr, 75)),
            p95=float(np.percentile(arr, 95)),
            max=float(arr[-1]),
            samples=tuple(float(v) for v in arr),
        )
    return profile


def rate_spread(
    profile: dict[int, HourStats],
    hour: int,
    spread_points: float,
    *,
    elevated_pct: float = 75.0,
    extreme_pct: float = 95.0,
) -> SpreadRating:
    """Rate ``spread_points`` against the historical distribution for ``hour`` (mid-rank percentile)."""
    stats = profile.get(hour)
    if stats is None:
        return SpreadRating(spread_points, hour, None, SpreadStatus.NA, None, 0)
    arr = np.asarray(stats.samples, dtype=np.float64)
    below = int(np.sum(arr < spread_points))
    equal = int(np.sum(arr == spread_points))
    pct = 100.0 * (below + 0.5 * equal) / len(arr)
    if pct >= extreme_pct:
        status = SpreadStatus.EXTREME
    elif pct >= elevated_pct:
        status = SpreadStatus.ELEVATED
    else:
        status = SpreadStatus.NORMAL
    return SpreadRating(spread_points, hour, round(pct, 1), status, stats.mean, stats.n)


def costliest_hours(profile: dict[int, HourStats], top_n: int = 3) -> list[HourStats]:
    """Top ``top_n`` hours ordered by mean spread descending."""
    return sorted(profile.values(), key=lambda s: (-s.mean, s.hour))[:top_n]
