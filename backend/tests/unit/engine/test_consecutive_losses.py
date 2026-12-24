"""Unit tests for consecutive-loss streak calculation (roadmap 12.1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from aifund.domain.enums import DealEntry, DealReason, Side
from aifund.domain.market import Deal
from aifund.engine.pipeline import consecutive_losses_from_history

T0 = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


def _deal(
    ticket: int,
    position_id: int,
    minutes: int,
    profit: str,
    *,
    entry: DealEntry = DealEntry.OUT,
    commission: str = "0",
) -> Deal:
    return Deal(
        ticket=ticket,
        order=ticket,
        position_id=position_id,
        time=T0 + timedelta(minutes=minutes),
        time_server_epoch=ticket,
        symbol="XAUUSD",
        side=Side.SELL,
        entry=entry,
        reason=DealReason.SL,
        magic=26092801,
        volume=D("0.10"),
        price=D("4150"),
        profit=D(profit),
        commission=D(commission),
    )


def test_consecutive_losses_counts_trailing_negative_positions() -> None:
    closed = [
        (103, T0 + timedelta(minutes=60), D("-10.00")),
        (102, T0 + timedelta(minutes=45), D("-5.00")),
        (101, T0 + timedelta(minutes=30), D("12.00")),
        (100, T0 + timedelta(minutes=15), D("-8.00")),
    ]
    assert consecutive_losses_from_history(closed, (), set()) == 2
    assert consecutive_losses_from_history([], (), set()) == 0


def test_breakeven_resets_the_streak() -> None:
    closed = [
        (103, T0 + timedelta(minutes=60), D("-10.00")),
        (102, T0 + timedelta(minutes=45), D("0.00")),
        (101, T0 + timedelta(minutes=30), D("-5.00")),
    ]
    assert consecutive_losses_from_history(closed, (), set()) == 1


def test_overlays_unreconciled_exits_and_aggregates_partials() -> None:
    closed = [
        (101, T0 + timedelta(minutes=10), D("-10.00")),
    ]
    deals = [
        _deal(1, 102, 20, "-4.00"),
        _deal(2, 102, 25, "6.00", commission="-1.00"),  # net +1.00
        _deal(3, 103, 30, "-1.00"),
        _deal(4, 103, 35, "-2.00"),  # net -3.00
        _deal(5, 104, 40, "-50.00"),  # still open
        _deal(6, 101, 11, "-99.00"),  # already reconciled in closed_trades -> not double-counted
    ]
    assert consecutive_losses_from_history(closed, deals, {104}) == 1
