"""Tests for continuous multi-factor market state and crisis/execution-cost brake (roadmap 13.4)."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from aifund.market.market_state import (
    CrisisBrakeConfig,
    MarketStateVector,
    compute_market_state,
    evaluate_crisis_brake,
)


def test_compute_market_state_trend_vol_and_correlation() -> None:
    # Monotonic uptrend -> trend_persistence == 1.0, low chop
    closes = [100.0 + i * 0.5 for i in range(40)]
    s_trend = compute_market_state(closes, vol_window=5)
    assert s_trend.trend_persistence == pytest.approx(1.0)
    assert s_trend.realized_vol >= 0.0
    assert s_trend.vol_of_vol >= 0.0
    assert s_trend.cross_asset_corr is None

    # Perfectly correlated cross-asset matrix -> corr == +1.0
    r1 = [0.01, -0.02, 0.015, -0.005, 0.02, -0.01, 0.005, -0.015] * 2
    r2 = [v * 2.0 for v in r1]
    r3 = [0.0] * len(r1)  # constant zero-variance series skipped safely
    s_corr = compute_market_state(
        [100.0, 100.0],
        cross_returns=[r1, r2, r3],
        spread_atr_pct_rank=0.995,
        swap_spike_ratio=3.5,
        vol_window=5,
    )
    assert s_corr.cross_asset_corr == pytest.approx(1.0)
    assert s_corr.trend_persistence == 0.0  # zero price path
    assert s_corr.realized_vol == 0.0
    assert s_corr.vol_of_vol == 0.0

    # Short/flat inputs
    s_empty = compute_market_state([100.0], cross_returns=[[0.0, 0.0], [0.0, 0.0]], vol_window=5)
    assert s_empty.trend_persistence == 0.0
    assert s_empty.cross_asset_corr is None


def test_crisis_brake_takes_strictest_scale_and_validates() -> None:
    with pytest.raises(ValueError, match="vol_window"):
        compute_market_state([1.0, 2.0], vol_window=1)
    with pytest.raises(ValueError, match="max_cross_asset_corr"):
        CrisisBrakeConfig(max_cross_asset_corr=1.5)

    cfg = CrisisBrakeConfig(
        max_cross_asset_corr=0.85,
        max_spread_pct_rank=0.99,
        max_swap_spike_ratio=3.0,
        corr_heat_scale=D("0.5"),
        spread_heat_scale=D("0.25"),
        swap_heat_scale=D("0.5"),
    )

    calm = MarketStateVector(0.6, 0.01, 0.002, 0.2, 0.5, 1.0)
    v_calm = evaluate_crisis_brake(calm, cfg)
    assert v_calm.triggered is False
    assert v_calm.heat_scale == D("1.0")
    assert v_calm.reasons == ()

    # All three fire -> strictest (spread_heat_scale = 0.25) wins
    crisis = MarketStateVector(0.2, 0.05, 0.02, 0.92, 0.995, 4.0)
    v_crisis = evaluate_crisis_brake(crisis, cfg)
    assert v_crisis.triggered is True
    assert v_crisis.heat_scale == D("0.25")
    assert set(v_crisis.reasons) == {"corr_spike", "spread_p99", "swap_spike"}

    # Missing optional signals never crash or falsely trigger
    sparse = MarketStateVector(0.3, 0.01, 0.001, None, None, None)
    assert evaluate_crisis_brake(sparse, cfg).triggered is False
