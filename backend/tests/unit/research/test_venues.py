"""Tests for venue cost-model comparison (roadmap 13.1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from aifund.domain.enums import CloseReason, Direction, Timeframe, VirtualStatus
from aifund.research.signals import SignalOutcome
from aifund.research.venues import VenueProfile, compare_venues
from tests.unit.risk.test_stops import XAU

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _outcome(i: int, r_gross: str, sl_dist: str = "10.0") -> SignalOutcome:
    t = T0 + timedelta(hours=i * 4)
    return SignalOutcome(
        symbol="XAUUSD",
        bar_time=t - timedelta(minutes=15),
        entry_time=t,
        direction=Direction.LONG,
        setup_tag="s",
        detector="d@1",
        status=VirtualStatus.CLOSED,
        exit_reason=CloseReason.SL if D(r_gross) < 0 else CloseReason.TP,
        exit_time=t + timedelta(hours=1),
        entry_price=D("2000"),
        sl_distance=D(sl_dist),
        tp_distance=D("20"),
        r_gross=D(r_gross),
        r_net=D(r_gross),
        mae_r=D("-0.5"),
        mfe_r=D("1.2"),
        resolution=Timeframe.M15,
        features={},
    )


def test_compare_venues_separates_retail_from_raw_spread_economics() -> None:
    # XAU: point=0.01, tick_size=0.01, tick_value=1.0 -> commission $7/lot = 0.07 price
    # Base spread already baked into r_gross: 30 points (0.30 price = 0.03R on 10.0 stop)
    outcomes = [_outcome(i, "0.20" if i % 2 == 0 else "-0.02") for i in range(40)]
    venues = [
        VenueProfile(name="retail", spread_points=80, commission_per_lot=D("0"), slippage_points=20),
        VenueProfile(name="raw_ecn", spread_points=10, commission_per_lot=D("7"), slippage_points=5),
    ]
    comp = compare_venues(outcomes, XAU, venues, base_spread_points=30)
    by_name = {r.name: r for r in comp.results}
    assert by_name["raw_ecn"].summary.mean > by_name["retail"].summary.mean
    assert by_name["raw_ecn"].cost_drag_r < by_name["retail"].cost_drag_r
    assert by_name["raw_ecn"].viable is True
    assert by_name["retail"].viable is False
    assert comp.best_venue == "raw_ecn"
    assert "raw_ecn" in comp.render()


def test_compare_venues_validation_and_empty_outcomes() -> None:
    with pytest.raises(ValueError, match="at least one venue"):
        compare_venues([], XAU, [])
    with pytest.raises(ValueError, match="negative"):
        VenueProfile(name="bad", spread_points=-1)
    comp = compare_venues([], XAU, [VenueProfile(name="raw", spread_points=10)])
    assert comp.results[0].summary.n == 0
    assert comp.results[0].cost_drag_r == 0.0
    assert comp.results[0].viable is False
    assert comp.best_venue is None
    bad = _outcome(0, D("1.0"), sl_dist=D("0"))
    with pytest.raises(ValueError, match="sl_distance"):
        compare_venues([bad], XAU, [VenueProfile(name="raw", spread_points=10)])
