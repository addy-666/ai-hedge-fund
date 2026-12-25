"""Unit tests for the ExitReplay-style counterfactual exit harness (hand-derived paths)."""

from __future__ import annotations

import pytest

from aifund.domain.enums import CloseReason, Side, Timeframe
from aifund.research.basket.candles import Candles
from aifund.research.exit_replay import EntryRecord, ExitRule, compare_exit, replay_entry, verify_control


def _path(*rows: tuple[float, float, float, float], spread: float = 0.0, step: int = 1) -> Candles:
    t = [i * step for i in range(len(rows))]
    return Candles.of(Timeframe.M1, t, *([r[k] for r in rows] for k in range(4)), [spread] * len(rows))


def test_exit_rule_validation() -> None:
    with pytest.raises(ValueError, match="stop_r"):
        ExitRule("bad", stop_r=0.0)
    with pytest.raises(ValueError, match="partial_fraction"):
        ExitRule("bad", partial_at_r=1.0, partial_fraction=1.0)
    with pytest.raises(ValueError, match="donchian_exit_bars"):
        ExitRule("bad", donchian_exit_bars=0)


def test_replay_missing_or_bad_entry_returns_none() -> None:
    p = _path((100, 101, 99, 100))
    assert replay_entry(EntryRecord(0, Side.BUY, 100.0, 0.0, 0.0), p, ExitRule("x")) is None
    assert replay_entry(EntryRecord(99, Side.BUY, 100.0, 1.0, 0.0), p, ExitRule("x")) is None
    assert replay_entry(EntryRecord(0, Side.BUY, 100.0, 1.0, 0.0), _path(), ExitRule("x")) is None


def test_break_even_and_trail_are_causal_for_buy_and_sell() -> None:
    # BUY: entry 100, dist 2.0. Bar 0 touches +1R (high 102) -> BE arms for bar 1; bar 1 low 99.8 hits 100.
    p = _path((100, 102.2, 99.5, 101.0), (101.0, 101.2, 99.8, 100.5))
    e = EntryRecord(0, Side.BUY, 100.0, 2.0, -1.0)
    out = replay_entry(e, p, ExitRule("be", break_even_at_r=1.0))
    assert out is not None
    assert (out.exit_minute, out.exit_reason, out.r) == (1, CloseReason.SL, pytest.approx(0.0))

    # SELL with spread 0.2: entry 100, dist 2.0, trail 1.0R (2.0). Bar 0 closes 97 -> sl=99.2 (ask).
    # Bar 1 bid high 99.1 -> ask high 99.3 >= 99.2 -> exits 99.2 (+0.4R).
    ps = _path((100, 100.2, 96.5, 97.0), (97.0, 99.1, 96.8, 98.0), spread=0.2)
    es = EntryRecord(0, Side.SELL, 100.0, 2.0, -1.0)
    be_s = replay_entry(es, ps, ExitRule("be", break_even_at_r=1.0, trail_r=1.0))
    assert be_s is not None
    assert (be_s.exit_minute, be_s.exit_reason, be_s.r) == (1, CloseReason.SL, pytest.approx(0.4))


def test_partial_close_and_sl_wins_ties_and_tp_completes() -> None:
    # BUY: partial 0.5 at +1R (102), TP at +2R (104).
    # Bar 0 hits +1R only (102.5) -> closes 0.5 (+0.5R); bar 1 hits TP 104 (+1.0R) -> total +1.5R.
    p = _path((100, 102.5, 99.0, 101.5), (101.5, 104.2, 101.0, 104.0))
    e = EntryRecord(0, Side.BUY, 100.0, 2.0, 2.0, original_tp_distance=4.0)
    out = replay_entry(e, p, ExitRule("partial_tp", tp_r=2.0, partial_at_r=1.0, partial_fraction=0.5))
    assert out is not None
    assert out.partial_taken is True
    assert (out.exit_reason, out.r) == (CloseReason.TP, pytest.approx(1.5))

    # Same bar touches both SL (98) and partial (102): SL wins first, no partial taken (-1.0R).
    pt = _path((100, 103.0, 97.0, 100.0))
    t = replay_entry(e, pt, ExitRule("tie", tp_r=2.0, partial_at_r=1.0, partial_fraction=0.5))
    assert t is not None
    assert t.partial_taken is False
    assert (t.exit_reason, t.r) == (CloseReason.SL, pytest.approx(-1.0))

    # SELL partial hit without touching SL, then bar 1 triggers time stop at ask open
    ps = _path((100, 100.5, 97.5, 98.5), (98.5, 99.0, 98.0, 98.5), spread=0.1)
    es = EntryRecord(0, Side.SELL, 100.0, 2.0, 0.5)
    ts = replay_entry(es, ps, ExitRule("s_part", partial_at_r=1.0, partial_fraction=0.5, max_hold_minutes=1))
    assert ts is not None
    assert ts.partial_taken is True
    assert (ts.exit_reason, ts.r) == (CloseReason.TIME_STOP, pytest.approx(0.5 * 1.0 + 0.5 * 0.7))

    # Partial not touched on bar 0 -> continues to open-at-end mark (BUY and SELL)
    pe = _path((100, 100.5, 99.5, 101.0), spread=0.2)
    oe_b = replay_entry(e, pe, ExitRule("open_b", partial_at_r=1.0))
    assert oe_b is not None
    assert (oe_b.open_at_end, oe_b.partial_taken, oe_b.r) == (True, False, pytest.approx(0.5))
    oe_s = replay_entry(es, pe, ExitRule("open_s"))
    assert oe_s is not None
    assert (oe_s.open_at_end, oe_s.r) == (True, pytest.approx(-0.6))  # ask close = 101.2


def test_donchian_exit_and_time_stop_for_buy_and_sell() -> None:
    # BUY enters bar 2; prior 2 lows are 98 and 99 -> bar 2 closes 97.5 (< 98) -> exit bar 3 open 97.
    p = _path((100, 101, 98, 100), (100, 101, 99, 100), (100, 100.5, 97, 97.5), (97, 98, 96, 97))
    eb = EntryRecord(2, Side.BUY, 100.0, 5.0, -0.5)
    ob = replay_entry(eb, p, ExitRule("donch_b", donchian_exit_bars=2))
    assert ob is not None
    assert (ob.exit_minute, ob.exit_reason, ob.r) == (3, CloseReason.ENGINE, pytest.approx(-0.6))

    # SELL enters bar 2; prior 2 highs are 101 and 102 -> bar 2 closes 102.5 (> 102) -> exit bar 3 ask open.
    ps = _path(
        (100, 101, 99, 100), (100, 102, 99, 100), (100, 103, 99.5, 102.5), (102.5, 103, 102, 102), spread=0.5
    )
    es = EntryRecord(2, Side.SELL, 100.0, 5.0, -0.5)
    os_ = replay_entry(es, ps, ExitRule("donch_s", donchian_exit_bars=2))
    assert os_ is not None
    assert (os_.exit_minute, os_.exit_reason, os_.r) == (3, CloseReason.ENGINE, pytest.approx(-0.6))

    # Time stop for BUY exits at bid open; BE trigger not reached stays open
    tb = replay_entry(
        EntryRecord(0, Side.BUY, 100.0, 5.0, 0.5),
        p,
        ExitRule("time_b", break_even_at_r=5.0, max_hold_minutes=1),
    )
    assert tb is not None
    assert (tb.exit_minute, tb.exit_reason, tb.r) == (1, CloseReason.TIME_STOP, pytest.approx(0.0))


def test_verify_control_and_compare_exit_with_holdout_split() -> None:
    p = _path(
        (100, 102.5, 99.5, 102.0),
        (102.0, 104.5, 101.8, 104.0),
        (104.0, 104.5, 98.0, 99.0),
        (100, 100.5, 98.5, 99.0),
    )
    entries = [
        EntryRecord(0, Side.BUY, 100.0, 2.0, 2.0, original_exit_minute=1, original_tp_distance=4.0),
        EntryRecord(1, Side.BUY, 102.0, 2.0, -1.0, original_exit_minute=2, original_tp_distance=4.0),
        EntryRecord(2, Side.BUY, 104.0, 2.0, -1.0, original_exit_minute=2, original_tp_distance=4.0),
        EntryRecord(3, Side.BUY, 100.0, 2.0, -0.5, original_exit_minute=3, original_tp_distance=4.0),
        EntryRecord(99, Side.BUY, 100.0, 2.0, 0.0),  # skipped (no covering bar)
    ]
    ctrl = verify_control(entries, p)
    assert ctrl.n == 4
    assert ctrl.matched == 4
    assert ctrl.match_rate == 1.0
    assert ctrl.ok is True
    assert verify_control([], p).ok is False
    bad = [
        EntryRecord(
            0, Side.BUY, 100.0, 2.0, 9.0, original_exit_minute=1, original_exit_reason=CloseReason.TIME_STOP
        )
    ]
    assert verify_control(bad, p).ok is False

    cmp = compare_exit(entries, p, ExitRule("be", break_even_at_r=1.0), holdout_fraction=0.25)
    assert cmp.control.ok is True
    assert len(cmp.exits) == 4
    assert cmp.delta_in_sample.n == 3
    assert cmp.delta_holdout.n == 1
    assert cmp.open_at_end == 1
