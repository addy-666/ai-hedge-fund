"""Unit tests for research robustness diagnostics and parameter sensitivity (roadmap 12.2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from aifund.research.diagnostics import (
    evaluate_diagnostics,
    parameter_sensitivity,
)
from aifund.stats import Summary, summarize

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def test_evaluate_diagnostics_handles_populated_and_degenerate_inputs() -> None:
    empty = evaluate_diagnostics([])
    assert empty.sortino is None
    assert empty.recovery_factor is None
    assert empty.monte_carlo is None
    rendered_empty = empty.render()
    assert "sortino=n/a" in rendered_empty
    assert "recovery=n/a" in rendered_empty
    assert "MC=n/a" in rendered_empty
    assert empty.to_dict()["monte_carlo"] is None

    r = [D("1.5"), D("-1.0"), D("2.0"), D("-1.0"), D("-1.0"), D("1.0")]
    times = [T0 + timedelta(days=d) for d in (0, 1, 2, 3, 4, 5)]
    d1 = evaluate_diagnostics(r, times=times, seed=7, resamples=200, ruin_threshold_r=3.0)
    d2 = evaluate_diagnostics(r, times=times, seed=7, resamples=200, ruin_threshold_r=3.0)
    assert d1 == d2
    assert d1.sortino is not None
    assert d1.recovery_factor is not None
    assert d1.monte_carlo is not None
    rendered = d1.render()
    assert "sortino=" in rendered
    assert "recovery=" in rendered
    assert "MC_DD p50=" in rendered
    as_json = d1.to_dict()
    assert as_json["monte_carlo"] is not None
    assert as_json["monte_carlo"]["ruin_threshold_r"] == 3.0

    # Time ordering changes observed drawdown & recovery factor
    shuffled_times = [T0 + timedelta(days=d) for d in (5, 0, 4, 1, 2, 3)]
    d_time = evaluate_diagnostics(r, times=shuffled_times, seed=7, resamples=200, ruin_threshold_r=3.0)
    assert d_time.monte_carlo is not None
    assert d1.monte_carlo.observed_max_dd != d_time.monte_carlo.observed_max_dd


def test_parameter_sensitivity_detects_robust_and_fragile_grids() -> None:
    empty = parameter_sensitivity({})
    assert empty.n_variants == 0
    assert empty.positive_share == 0.0
    assert empty.mean_spread == 0.0
    assert empty.mean_std == 0.0
    assert empty.median_mean == 0.0
    assert empty.fragile is False
    assert "no variants" in empty.render()

    robust = parameter_sensitivity(
        {
            "a": summarize([0.5, 0.2, -0.1, 0.4]),
            "b": summarize([0.4, 0.3, -0.2, 0.5]),
            "c": summarize([0.3, 0.1, -0.1, 0.3]),
        }
    )
    assert robust.n_variants == 3
    assert robust.positive_share == pytest.approx(1.0)
    assert robust.fragile is False
    assert robust.best_variant == "a"
    assert robust.worst_variant == "c"
    assert robust.mean_spread > 0.0
    assert "fragile=no" in robust.render()
    assert robust.to_dict()["best_variant"] == "a"

    fragile = parameter_sensitivity(
        {
            "lucky": summarize([2.0, -0.5, 0.5]),
            "v1": summarize([-0.5, -0.2, -0.1]),
            "v2": summarize([-0.3, -0.4, 0.1]),
        }
    )
    assert fragile.positive_share == pytest.approx(1 / 3)
    assert fragile.median_mean < 0
    assert fragile.fragile is True
    assert "fragile=yes" in fragile.render()


def test_parameter_sensitivity_skips_empty_variants_and_handles_single_variant() -> None:
    one = parameter_sensitivity({"frozen": summarize([1.0, -0.5, 0.5]), "empty": summarize([])})
    assert one.n_variants == 1
    assert one.best_variant == "frozen"
    assert one.mean_spread == 0.0
    assert one.mean_std == 0.0
    assert one.fragile is False

    # Passing pre-computed Summary objects with zero n leaves an empty sensitivity report
    none_populated = parameter_sensitivity({"a": Summary(0, 0, 0, 0, None, 0, 0, None, None, 1.0)})
    assert none_populated.n_variants == 0

    # Extra per-variant diagnostics attach cleanly when provided
    diag = evaluate_diagnostics([1.0, -0.5, 0.5], seed=1, resamples=100)
    with_diag = parameter_sensitivity(
        {"only": summarize([1.0, -0.5, 0.5])},
        variant_diagnostics={"only": diag},
    )
    assert with_diag.points[0].sortino == diag.sortino
    assert with_diag.points[0].recovery_factor == diag.recovery_factor
