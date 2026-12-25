"""Unit tests for research/spread_profile.py (hand-derived percentiles and commission conversion)."""

from __future__ import annotations

import pytest

from aifund.research.spread_profile import (
    SpreadStatus,
    build_hour_profile,
    commission_price,
    costliest_hours,
    rate_spread,
)


def test_commission_price_and_validation() -> None:
    # $7/lot round-turn on XAUUSD (tick_size=0.01, tick_value=1.0) -> 0.07 price units (7 pts)
    assert commission_price(7.0, 0.01, 1.0) == pytest.approx(0.07)
    assert commission_price(0.0, 0.01, 1.0) == 0.0
    with pytest.raises(ValueError, match="commission"):
        commission_price(-1.0, 0.01, 1.0)
    with pytest.raises(ValueError, match="tick_size"):
        commission_price(7.0, 0.0, 1.0)


def test_build_hour_profile_rating_and_costliest() -> None:
    # Hour 0: 10..100 step 10 (10 samples), Hour 23: 100..190 step 10 (costlier), Hour 5: only 2 (ignored)
    hours = [0] * 10 + [23] * 10 + [5, 5] + [24]
    spreads = (
        [float(10 * i) for i in range(1, 11)] + [float(100 + 10 * i) for i in range(10)] + [1.0, 2.0, 9.0]
    )
    profile = build_hour_profile(hours, spreads, min_samples=10)
    assert sorted(profile) == [0, 23]
    assert profile[0].p50 == pytest.approx(55.0)
    assert profile[0].mean == pytest.approx(55.0)
    assert profile[23].max == pytest.approx(190.0)
    assert [s.hour for s in costliest_hours(profile, 2)] == [23, 0]

    # Mid-rank percentile ratings
    assert rate_spread(profile, 0, 50.0).status is SpreadStatus.NORMAL
    assert rate_spread(profile, 0, 85.0).status is SpreadStatus.ELEVATED
    assert rate_spread(profile, 0, 100.0).status is SpreadStatus.EXTREME
    assert rate_spread(profile, 5, 50.0).status is SpreadStatus.NA


def test_weekday_filter_and_validation_errors() -> None:
    hours = [0] * 4 + [0] * 4
    spreads = [10.0] * 4 + [30.0] * 4
    weekdays = [0] * 4 + [4] * 4  # Monday vs Friday
    fri = build_hour_profile(hours, spreads, weekdays=weekdays, weekday_filter=4, min_samples=4)
    assert list(fri) == [0]
    assert fri[0].mean == pytest.approx(30.0)
    with pytest.raises(ValueError, match="same length"):
        build_hour_profile([0], [1.0, 2.0])
    with pytest.raises(ValueError, match="weekdays"):
        build_hour_profile([0], [1.0], weekday_filter=4)
    with pytest.raises(ValueError, match=r"0\.\.6"):
        build_hour_profile([0], [1.0], weekdays=[0], weekday_filter=7)
