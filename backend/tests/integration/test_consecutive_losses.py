"""Integration test for TradeRepository.recent_closed and family scoping (roadmap 12.1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from sqlalchemy.orm import Session, sessionmaker

from aifund.adapters.clock import FakeClock
from aifund.domain.enums import CloseReason, Side, TradeOutcome, TradeStatus
from aifund.domain.ids import new_id
from aifund.engine.pipeline import consecutive_losses_from_history
from aifund.persistence.db import unit_of_work
from aifund.persistence.repositories.trades import TradeRepository

T0 = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


def test_trade_repository_recent_closed_orders_and_scopes_families(
    factory: sessionmaker[Session], clock: FakeClock
) -> None:
    def _add_closed(
        pid: int,
        minutes: int,
        net: str,
        tag: str | None,
        *,
        status: TradeStatus = TradeStatus.CLOSED,
        sym: str = "XAUUSD",
    ) -> None:
        with unit_of_work(factory) as s:
            repo = TradeRepository(s, clock)
            open_status = TradeStatus.ORPHAN_OPEN if status is TradeStatus.ORPHAN_CLOSED else TradeStatus.OPEN
            repo.add(
                id=new_id(),
                account_id="acct-1",
                position_id=pid,
                symbol=sym,
                side=Side.BUY,
                setup_tag=tag,
                status=open_status,
                open_time=T0,
                open_price=D("4150"),
                volume_opened=D("0.10"),
                volume_open_now=D("0.10"),
            )
            net_d = D(net)
            outcome = (
                TradeOutcome.WIN if net_d > 0 else TradeOutcome.LOSS if net_d < 0 else TradeOutcome.BREAKEVEN
            )
            repo.close(
                pid,
                status,
                close_time=T0 + timedelta(minutes=minutes),
                close_price_vwap=D("4149"),
                close_reason=CloseReason.SL,
                gross_profit=net_d,
                commission=D(0),
                swap=D(0),
                fee=D(0),
                net_pnl=net_d,
                r_multiple=None if status is TradeStatus.ORPHAN_CLOSED else D("-1"),
                outcome=None if status is TradeStatus.ORPHAN_CLOSED else outcome,
            )

    _add_closed(1, 10, "-10", "mtf_trend_pullback")
    _add_closed(2, 20, "20", "nr7_breakout")
    _add_closed(3, 30, "-15", None)  # legacy trade without tag: counted conservatively under family filter
    _add_closed(4, 40, "-99", "mtf_trend_pullback", status=TradeStatus.ORPHAN_CLOSED)  # excluded
    _add_closed(5, 50, "-50", "mtf_trend_pullback", sym="BTCUSD")  # different symbol

    with unit_of_work(factory) as s:
        repo = TradeRepository(s, clock)
        all_sym = repo.recent_closed("XAUUSD")
        assert [pid for pid, _, _ in all_sym] == [3, 2, 1]
        trend = repo.recent_closed("XAUUSD", setup_tags=["mtf_trend_pullback"])
        assert [pid for pid, _, _ in trend] == [3, 1]
        assert consecutive_losses_from_history(all_sym, (), set()) == 1
        assert consecutive_losses_from_history(trend, (), set()) == 2
