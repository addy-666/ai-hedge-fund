"""Tests for correlation-aware risk parity and bounded Bayesian regime allocator (roadmap 13.5 / 11.8)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aifund.risk.allocator import (
    AllocatorConfig,
    allocate_risk_factors,
    bayesian_regime_tilts,
    risk_parity_weights,
)


def _daily(vals: list[float]) -> dict[date, float]:
    d0 = date(2026, 1, 1)
    return {d0 + timedelta(days=i): v for i, v in enumerate(vals)}


def test_allocator_config_validation() -> None:
    with pytest.raises(ValueError, match="shrinkage"):
        AllocatorConfig(shrinkage=1.5)
    with pytest.raises(ValueError, match="prior_strength"):
        AllocatorConfig(prior_strength=0.0)
    with pytest.raises(ValueError, match="bounds"):
        AllocatorConfig(min_factor=D("0.8"), max_factor=D("0.5"))


def test_risk_parity_weights_penalizes_vol_and_correlation_and_caps_at_one() -> None:
    assert risk_parity_weights({}) == {}
    single = risk_parity_weights({"only": _daily([0.5, -0.5, 0.5, -0.5])})
    assert single == {"only": D("1.0000")}

    # Two clones + one uncorrelated strategy with matching vol -> uncorrelated gets MORE weight!
    base = [0.5, -0.4, 0.6, -0.3, 0.2, -0.5, 0.4, -0.2] * 3
    ortho = [-0.4, -0.5, 0.3, 0.6, -0.5, -0.2, 0.2, 0.4] * 3
    high_vol = [v * 3.0 for v in ortho]
    w = risk_parity_weights({"clone_a": _daily(base), "clone_b": _daily(base), "ortho": _daily(ortho)})
    assert sum(w.values()) <= D("1.0001")
    assert w["ortho"] > w["clone_a"]
    assert w["clone_a"] == w["clone_b"]

    w_vol = risk_parity_weights({"low": _daily(ortho), "high": _daily(high_vol)})
    assert w_vol["low"] > w_vol["high"]

    # Constant zero-variance strategy + empty history fall back safely
    w_flat = risk_parity_weights({"flat": _daily([0.0, 0.0, 0.0]), "live": _daily(base)})
    assert set(w_flat) == {"flat", "live"}
    assert sum(w_flat.values()) <= D("1.0001")

    # Non-overlapping dates default corr to identity safely
    d_late = {date(2026, 6, 1) + timedelta(days=i): v for i, v in enumerate(base)}
    w_disjoint = risk_parity_weights({"a": _daily(base), "b": d_late})
    assert set(w_disjoint) == {"a", "b"}


def test_bayesian_regime_tilts_shrink_small_streaks_and_stay_bounded() -> None:
    cfg = AllocatorConfig(prior_strength=30.0, min_factor=D("0.25"), max_factor=D("1.0"))
    # Lucky 3-trade streak (+2.0R) shrinks heavily toward prior (0.0R) -> not chasing noise
    tilts = bayesian_regime_tilts(
        {
            "lucky": [2.0, 2.0, 2.0],
            "proven_pos": [0.4] * 60,
            "proven_neg": [-0.5] * 60,
            "empty": [],
        },
        cfg=cfg,
    )
    assert tilts["proven_pos"] > tilts["lucky"]
    assert tilts["proven_pos"] <= D("1.0")
    assert tilts["proven_neg"] == D("0.25")
    assert D("0.25") <= tilts["empty"] <= D("1.0")


def test_allocate_risk_factors_composes_parity_tilt_health_and_crisis() -> None:
    d_a = _daily([0.5, -0.3, 0.4, -0.2, 0.6, -0.1] * 3)
    d_b = _daily([-0.3, 0.5, -0.2, 0.4, -0.1, 0.6] * 3)
    res = allocate_risk_factors(
        {"a": d_a, "b": d_b},
        {"a": [0.4] * 40, "b": [-0.4] * 40},
        health_factors={"a": D("1.0"), "b": D("0.0")},  # b hibernated
        crisis_heat_scale=D("0.5"),
    )
    assert D("0.0") < res.factors["a"] <= D("0.5")
    assert res.factors["b"] == D("0.0")
    assert all(D("0.0") <= v <= D("1.0") for v in res.factors.values())

    # Without health_factors defaults to 1.0; empty returns empty
    assert allocate_risk_factors({}, {}).factors == {}
    res_def = allocate_risk_factors({"a": d_a}, {"a": [0.3] * 10})
    assert D("0.0") < res_def.factors["a"] <= D("1.0")


def test_allocator_handles_non_finite_inputs() -> None:
    nan = float("nan")
    inf = float("inf")
    d_a = _daily([0.5, nan, -0.3, 0.4, inf])
    d_b = _daily([nan, 0.2, 0.1, -0.4, 0.3])
    res = allocate_risk_factors(
        {"a": d_a, "b": d_b},
        {"a": [0.2, nan, inf], "b": [nan]},
        health_factors={"a": D("NaN"), "b": D("Infinity")},
        crisis_heat_scale=D("NaN"),
    )
    assert res.factors["a"] == D("0.0000")
    assert res.factors["b"] == D("0.0000")
    assert all(w.is_finite() for w in res.parity_weights.values())
    assert all(t.is_finite() for t in res.regime_tilts.values())
