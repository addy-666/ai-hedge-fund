"""Tests for portfolio-marginal E1 clone-rejection gate (roadmap 13.2)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

from aifund.domain.enums import CloseReason, Direction, Timeframe, VirtualStatus
from aifund.research.gates import daily_r_series, portfolio_marginal_check
from aifund.research.signals import SignalOutcome

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _out(day_offset: int, r: float) -> SignalOutcome:
    t = T0 + timedelta(days=day_offset)
    return SignalOutcome(
        symbol="XAUUSD",
        bar_time=t,
        entry_time=t,
        direction=Direction.LONG,
        setup_tag="s",
        detector="d@1",
        status=VirtualStatus.CLOSED,
        exit_reason=CloseReason.TP if r > 0 else CloseReason.SL,
        exit_time=t + timedelta(hours=1),
        entry_price=D("2000"),
        sl_distance=D("10"),
        tp_distance=D("20"),
        r_gross=D(str(r)),
        r_net=D(str(r)),
        mae_r=D("-0.5"),
        mfe_r=D("1.0"),
        resolution=Timeframe.M15,
        features={},
    )


def test_daily_r_series_sums_same_utc_day() -> None:
    s = daily_r_series([_out(0, 1.5), _out(0, -0.5), _out(1, 0.25)])
    assert s == {date(2026, 1, 1): 1.0, date(2026, 1, 2): 0.25}


def test_portfolio_marginal_check_rejects_clones_keeps_hedges_and_handles_edges() -> None:
    d0 = date(2026, 1, 1)
    cand = {d0 + timedelta(days=i): float((i % 5) - 2) for i in range(30)}

    # First survivor passes trivially
    assert portfolio_marginal_check(cand, {}).passed is True

    # Short overlap, zero variance -> skipped cleanly -> passes
    assert portfolio_marginal_check(cand, {"short": {d0: 1.0}}, min_overlap_days=5).passed is True
    assert portfolio_marginal_check(cand, {"flat": dict.fromkeys(cand, 1.0)}).passed is True

    # Clone (corr = +1.0) -> REJECTED
    clone = dict(cand)
    chk_clone = portfolio_marginal_check(cand, {"clone": clone}, max_corr=0.6)
    assert chk_clone.passed is False
    assert "clone" in chk_clone.detail

    # Anti-correlated hedge (corr = -1.0) -> ACCEPTED
    hedge = {d: -v for d, v in cand.items()}
    assert portfolio_marginal_check(cand, {"hedge": hedge}, max_corr=0.6).passed is True

    # Picks worst among multiple survivors
    chk_multi = portfolio_marginal_check(cand, {"hedge": hedge, "clone": clone}, max_corr=0.6)
    assert chk_multi.passed is False
    assert "clone" in chk_multi.detail
