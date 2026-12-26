"""Tests for deterministic exit upgrades in research/basket/exits.py (roadmap 12.5)."""

from __future__ import annotations

import pytest

from aifund.domain.enums import CloseReason, Side, Timeframe
from aifund.research.basket import harness
from aifund.research.basket.candles import Candles
from aifund.research.basket.exits import (
    BASELINE_EXIT,
    ExitPolicy,
    evaluate_exit_policies,
    run_exit_policy,
    simulate_with_exit,
)
from aifund.research.signals import CostModel
from tests.unit.risk.test_stops import XAU as SPEC


def _bars(rows: list[tuple[float, float, float, float]], *, step: int = 15, spread: float = 0.0) -> Candles:
    times = [i * step for i in range(len(rows))]
    o, h, lo, c = ([r[j] for r in rows] for j in range(4))
    return Candles.of(Timeframe.M15, times, o, h, lo, c, [spread] * len(rows))


def test_exit_policy_validation() -> None:
    with pytest.raises(ValueError, match="partial_tp_r"):
        ExitPolicy(name="bad", partial_tp_r=0.0)
    with pytest.raises(ValueError, match="partial_tp_fraction"):
        ExitPolicy(name="bad", partial_tp_r=1.0, partial_tp_fraction=1.0)
    with pytest.raises(ValueError, match="swing_side"):
        ExitPolicy(name="bad", swing_side=0)
    with pytest.raises(ValueError, match="swing_buffer_r"):
        ExitPolicy(name="bad", swing_buffer_r=-0.1)
    with pytest.raises(ValueError, match="invalidation_r"):
        ExitPolicy(name="bad", invalidation_r=0.0)


def test_baseline_matches_harness_simulate_exactly() -> None:
    path = _bars(
        [
            (100.0, 101.0, 99.5, 100.5),
            (100.5, 104.0, 100.0, 103.5),
            (103.5, 105.0, 102.0, 104.5),
        ],
        spread=0.2,
    )
    sig = harness.Signal(decided_at=0, side=Side.BUY, setup_tag="t", stop_distance=2.0, take_profit_r=2.0)
    expected = harness.simulate(sig, path)
    actual = simulate_with_exit(sig, path, BASELINE_EXIT)
    assert isinstance(expected, harness.Trade)
    assert not isinstance(actual, harness.Skip)
    assert actual.trade == expected
    assert actual.partial_filled is False
    assert actual.partial_minute is None
    assert actual.partial_r is None


def test_partial_tp_books_half_moves_to_be_and_sl_wins_tie() -> None:
    # BUY entry at 100, dist=2 -> SL=98, partial=+1R (102), TP=+3R (106).
    # Bar 1 hits partial (102.5) without hitting SL or TP.
    # Bar 2 starts with BE stop active (100) and drops to 99.5 -> exits BE at 100!
    # Blended R = 0.5 * 1.0 + 0.5 * 0.0 = +0.5R.
    path = _bars(
        [
            (100.0, 100.8, 99.5, 100.5),
            (100.5, 102.5, 100.2, 102.0),
            (101.8, 102.0, 99.5, 100.0),
        ]
    )
    sig = harness.Signal(decided_at=0, side=Side.BUY, setup_tag="p", stop_distance=2.0, take_profit_r=3.0)
    pol = ExitPolicy(name="p1", partial_tp_r=1.0, partial_tp_fraction=0.5, move_sl_to_be_after_partial=True)
    res = simulate_with_exit(sig, path, pol)
    assert not isinstance(res, harness.Skip)
    assert res.partial_filled is True
    assert res.partial_minute == 15
    assert res.partial_price == pytest.approx(102.0)
    assert res.partial_r == pytest.approx(1.0)
    assert res.trade.exit_reason is CloseReason.SL
    assert res.trade.exit_price == pytest.approx(100.0)
    assert res.trade.r == pytest.approx(0.5)

    # Without move_sl_to_be, bar 2 survives (low 99.5 > SL 98) and bar 3 hits TP 106 -> 0.5*1 + 0.5*3 = 2.0R
    path2 = _bars(
        [
            (100.0, 100.8, 99.5, 100.5),
            (100.5, 102.5, 100.2, 102.0),
            (101.8, 102.0, 99.5, 101.0),
            (101.0, 106.5, 100.5, 106.0),
        ]
    )
    pol_no_be = ExitPolicy(
        name="p_no_be", partial_tp_r=1.0, partial_tp_fraction=0.5, move_sl_to_be_after_partial=False
    )
    res_tp = simulate_with_exit(sig, path2, pol_no_be)
    assert not isinstance(res_tp, harness.Skip)
    assert res_tp.trade.exit_reason is CloseReason.TP
    assert res_tp.trade.r == pytest.approx(2.0)

    # Both SL and partial touched on the same bar before partial fired -> SL fires first (-1.0R)
    tie_path = _bars([(100.0, 103.0, 97.5, 101.0)])
    res_tie = simulate_with_exit(sig, tie_path, pol)
    assert not isinstance(res_tie, harness.Skip)
    assert res_tie.partial_filled is False
    assert res_tie.trade.exit_reason is CloseReason.SL
    assert res_tie.trade.r == pytest.approx(-1.0)

    # Partial and full TP both reached on same bar (SL untouched) -> blended 0.5*1 + 0.5*3 = 2.0R
    both_tp = _bars([(100.0, 107.0, 99.5, 106.5)])
    res_both = simulate_with_exit(sig, both_tp, pol)
    assert not isinstance(res_both, harness.Skip)
    assert res_both.partial_filled is True
    assert res_both.trade.exit_reason is CloseReason.TP
    assert res_both.trade.r == pytest.approx(2.0)

    # SELL side partial TP + BE exit on ask
    sell_path = _bars(
        [
            (100.0, 100.5, 99.2, 99.5),
            (99.5, 99.8, 97.5, 98.0),
            (98.2, 100.5, 98.0, 100.0),
        ],
        spread=0.0,
    )
    sell_sig = harness.Signal(
        decided_at=0, side=Side.SELL, setup_tag="ps", stop_distance=2.0, take_profit_r=3.0
    )
    res_sell = simulate_with_exit(sell_sig, sell_path, pol)
    assert not isinstance(res_sell, harness.Skip)
    assert res_sell.partial_filled is True
    assert res_sell.trade.exit_reason is CloseReason.SL
    assert res_sell.trade.r == pytest.approx(0.5)


def test_swing_structure_trail_is_causal_and_tighten_only() -> None:
    # side=1 swing low at bar 2 (low=101.0) confirmed at bar 3 close (available starting bar 4!).
    # BUY entry at bar 0 open=100, dist=5 -> initial SL=95.
    # Bar 4 opens at 103.5 (> swing low 101.0), tightens SL to 101.0 - 0.1*5 = 100.5.
    # Bar 5 drops to 100.0 -> stopped at 100.5 (+0.1R instead of staying until -1R!).
    path = _bars(
        [
            (100.0, 103.0, 99.5, 102.5),  # 0: entry
            (102.5, 103.5, 102.0, 102.2),  # 1
            (102.2, 102.5, 101.0, 101.8),  # 2: pivot low = 101.0
            (101.8, 104.0, 101.5, 103.5),  # 3: confirms bar 2 pivot low at bar 3 close
            (103.5, 104.5, 103.0, 103.2),  # 4: trail active at 100.5
            (103.2, 103.4, 100.0, 100.2),  # 5: hits trailed SL 100.5
        ]
    )
    sig = harness.Signal(decided_at=0, side=Side.BUY, setup_tag="sw", stop_distance=5.0, take_profit_r=3.0)
    pol = ExitPolicy(name="sw1", swing_side=1, swing_buffer_r=0.1)
    res = simulate_with_exit(sig, path, pol)
    assert not isinstance(res, harness.Skip)
    assert res.trade.exit_reason is CloseReason.SL
    assert res.trade.exit_minute == 75
    assert res.trade.exit_price == pytest.approx(100.5)
    assert res.trade.r == pytest.approx(0.1)

    # SELL swing high trail adds spread + buffer and tightens only
    sell_path = _bars(
        [
            (100.0, 100.5, 97.0, 97.5),  # 0
            (97.5, 98.0, 96.5, 97.8),  # 1
            (97.8, 99.0, 97.5, 98.2),  # 2: pivot high = 99.0
            (98.2, 98.5, 96.0, 96.5),  # 3: confirms bar 2 pivot high
            (96.5, 97.0, 95.5, 96.8),  # 4: trail active at 99.0 + 0.1 + 0.5 = 99.6
            (96.8, 100.0, 96.6, 99.8),  # 5: ask high 100.1 >= 99.6 -> exit
        ],
        spread=0.1,
    )
    sell_sig = harness.Signal(
        decided_at=0, side=Side.SELL, setup_tag="sws", stop_distance=5.0, take_profit_r=3.0
    )
    res_s = simulate_with_exit(sell_sig, sell_path, pol)
    assert not isinstance(res_s, harness.Skip)
    assert res_s.trade.exit_reason is CloseReason.SL
    assert res_s.trade.exit_price == pytest.approx(99.6)
    assert res_s.trade.r == pytest.approx((100.0 - 99.6) / 5.0)

    # Candidate swing already crossed past bar open -> ignored (never sets SL on wrong side of market)
    crossed_path = _bars(
        [
            (100.0, 103.0, 99.5, 102.5),
            (102.5, 103.5, 102.0, 102.2),
            (102.2, 102.5, 101.0, 101.8),
            (101.8, 104.0, 101.5, 100.0),  # confirms low=101.0, closes at 100.0
            (100.0, 100.5, 99.0, 99.5),  # opens at 100.0 <= candidate 100.5 -> skipped
            (99.5, 100.0, 94.0, 94.5),  # hits original SL 95.0
        ]
    )
    res_x = simulate_with_exit(sig, crossed_path, pol)
    assert not isinstance(res_x, harness.Skip)
    assert res_x.trade.exit_price == pytest.approx(95.0)


def test_setup_invalidation_close_uses_prior_closed_bar_and_exits_at_next_open() -> None:
    # BUY entry at 100, dist=4 -> SL=96, invalidation_r=0.5 -> level=98.0.
    # Bar 1 closes at 97.5 (<= 98.0, never hits SL 96) -> bar 2 opens at 97.6 and exits ENGINE immediately!
    path = _bars(
        [
            (100.0, 101.0, 99.0, 99.5),
            (99.5, 99.8, 97.2, 97.5),
            (97.6, 105.0, 97.0, 104.0),
        ]
    )
    sig = harness.Signal(decided_at=0, side=Side.BUY, setup_tag="inv", stop_distance=4.0, take_profit_r=3.0)
    pol = ExitPolicy(name="inv05", invalidation_r=0.5)
    res = simulate_with_exit(sig, path, pol)
    assert not isinstance(res, harness.Skip)
    assert res.trade.exit_reason is CloseReason.ENGINE
    assert res.trade.exit_minute == 30
    assert res.trade.exit_price == pytest.approx(97.6)
    assert res.trade.r == pytest.approx(-0.6)

    # SELL invalidation checks bar i-1 close + spread >= entry + 0.5 * dist
    sell_path = _bars(
        [
            (100.0, 101.0, 99.0, 100.5),
            (100.5, 102.5, 100.0, 102.0),  # ask close = 102.2 >= 102.0
            (101.9, 98.0, 97.0, 97.5),  # exits at ask open 102.1
        ],
        spread=0.2,
    )
    sell_sig = harness.Signal(
        decided_at=0, side=Side.SELL, setup_tag="invs", stop_distance=4.0, take_profit_r=3.0
    )
    res_s = simulate_with_exit(sell_sig, sell_path, pol)
    assert not isinstance(res_s, harness.Skip)
    assert res_s.trade.exit_reason is CloseReason.ENGINE
    assert res_s.trade.exit_price == pytest.approx(102.1)


def test_simulate_skips_expiry_open_at_end_and_run_exit_policy() -> None:
    sig_bad = harness.Signal(
        decided_at=0, side=Side.BUY, setup_tag="x", stop_distance=2.0, take_profit_level=99.0
    )
    path = _bars([(100.0, 101.0, 99.5, 100.5), (100.5, 101.0, 100.0, 100.8)])
    assert simulate_with_exit(sig_bad, path, BASELINE_EXIT) is harness.Skip.BAD_TARGET
    sig_late = harness.Signal(decided_at=900, side=Side.BUY, setup_tag="x", stop_distance=2.0)
    assert simulate_with_exit(sig_late, path, BASELINE_EXIT) is harness.Skip.NO_ENTRY
    sig_open = harness.Signal(decided_at=0, side=Side.BUY, setup_tag="x", stop_distance=5.0)
    assert simulate_with_exit(sig_open, path, BASELINE_EXIT) is harness.Skip.OPEN_AT_END
    sig_stop_wide = harness.Signal(
        decided_at=0, side=Side.BUY, setup_tag="x", stop_distance=5.0, stop_cap=2.0, cap_skips=True
    )
    assert simulate_with_exit(sig_stop_wide, path, BASELINE_EXIT) is harness.Skip.STOP_TOO_WIDE
    sig_pending = harness.Signal(
        decided_at=0, side=Side.BUY, setup_tag="x", stop_level=95.0, limit_price=100.0, take_profit_r=2.0
    )
    assert simulate_with_exit(sig_pending, path, BASELINE_EXIT) is harness.Skip.OPEN_AT_END
    sig_pending_cancel = harness.Signal(
        decided_at=0, side=Side.BUY, setup_tag="x", stop_level=105.0, limit_price=100.0
    )
    assert simulate_with_exit(sig_pending_cancel, path, BASELINE_EXIT) is harness.Skip.CANCELLED
    sig_pending_bad = harness.Signal(
        decided_at=0, side=Side.BUY, setup_tag="x", stop_level=105.0, stop_price=100.0
    )
    assert simulate_with_exit(sig_pending_bad, path, BASELINE_EXIT) is harness.Skip.BAD_STOP

    sig_tp_lvl = harness.Signal(
        decided_at=0, side=Side.BUY, setup_tag="x", stop_distance=5.0, take_profit_level=105.0
    )
    assert simulate_with_exit(sig_tp_lvl, path, BASELINE_EXIT) is harness.Skip.OPEN_AT_END

    sig_exp = harness.Signal(decided_at=0, side=Side.BUY, setup_tag="x", stop_distance=5.0, max_hold=15)
    res_exp = simulate_with_exit(sig_exp, path, BASELINE_EXIT)
    assert not isinstance(res_exp, harness.Skip)
    assert res_exp.trade.exit_reason is CloseReason.TIME_STOP

    # run_exit_policy enforces busy_until, daily cap, and skips
    sigs = [
        sig_exp,
        harness.Signal(decided_at=0, side=Side.BUY, setup_tag="busy", stop_distance=5.0, max_hold=15),
        harness.Signal(decided_at=15, side=Side.BUY, setup_tag="cap", stop_distance=5.0, max_hold=15),
    ]
    b_res, trades = run_exit_policy(
        sigs, path, BASELINE_EXIT, symbol="XAUUSD", start=0, end=100, max_trades_per_day=1
    )
    assert len(trades) == 1
    assert b_res.skipped[harness.Skip.BUSY] == 1
    assert b_res.skipped[harness.Skip.DAILY_CAP] == 1
    b_skip, t_skip = run_exit_policy(
        [
            harness.Signal(
                decided_at=15, side=Side.BUY, setup_tag="x", stop_distance=2.0, take_profit_level=99.0
            )
        ],
        path,
        BASELINE_EXIT,
        symbol="XAUUSD",
        start=0,
        end=100,
    )
    assert t_skip == []
    assert b_skip.skipped[harness.Skip.BAD_TARGET] == 1


def test_evaluate_exit_policies_walk_forward_promotes_winner_and_flags_loser() -> None:
    # Build 60 repeating 4-bar trades:
    # Bar +0: entry 100, SL=98 (-1R), TP=106 (+3R)
    # Bar +1: hits +1R (102.5)
    # Bar +2: reverses to 97.5 (hits original SL -1R! Under partial+BE -> 0.5*1 + 0.5*0 = +0.5R!)
    # Bar +3: flat spacer
    rows: list[tuple[float, float, float, float]] = []
    sigs: list[harness.Signal] = []
    for k in range(60):
        base_t = k * 4 * 15
        rows.extend(
            [
                (100.0, 100.5, 99.5, 100.2),
                (100.2, 102.5, 100.0, 102.0),
                (101.8, 102.0, 97.5, 98.0),
                (99.0, 100.0, 99.0, 99.5),
            ]
        )
        sigs.append(
            harness.Signal(
                decided_at=base_t, side=Side.BUY, setup_tag="rep", stop_distance=2.0, take_profit_r=3.0
            )
        )
    path = _bars(rows)
    good = ExitPolicy(name="partial_be", partial_tp_r=1.0, partial_tp_fraction=0.5)
    bad = ExitPolicy(name="tight_inv", invalidation_r=0.05)  # never improves vs partial

    with pytest.raises(ValueError, match="at least one"):
        evaluate_exit_policies(
            sigs, path, [], symbol="XAUUSD", start=0, end=60 * 60, spec=SPEC,
            costs=CostModel(), offset_minutes=0, detector="d@1",
        )  # fmt: skip
    with pytest.raises(ValueError, match="duplicate"):
        evaluate_exit_policies(
            sigs, path, [BASELINE_EXIT, BASELINE_EXIT], symbol="XAUUSD", start=0, end=60 * 60, spec=SPEC,
            costs=CostModel(), offset_minutes=0, detector="d@1",
        )  # fmt: skip
    with pytest.raises(ValueError, match="baseline"):
        evaluate_exit_policies(
            sigs, path, [good], symbol="XAUUSD", start=0, end=60 * 60, spec=SPEC,
            costs=CostModel(), offset_minutes=0, detector="d@1",
        )  # fmt: skip

    comp = evaluate_exit_policies(
        sigs, path, [BASELINE_EXIT, good, bad], symbol="XAUUSD", start=0, end=60 * 60,
        spec=SPEC, costs=CostModel(), offset_minutes=0, detector="d@1",
        folds=3, min_train_signals=5,
    )  # fmt: skip
    assert comp.baseline_summary.mean == pytest.approx(-1.0)
    by_name = {c.name: c for c in comp.candidates}
    assert by_name["partial_be"].summary.mean == pytest.approx(0.5)
    assert by_name["partial_be"].uplift_vs_baseline == pytest.approx(1.5)
    assert by_name["partial_be"].validated is True
    assert by_name["tight_inv"].validated is False
    assert comp.promoted == ("partial_be",)
    assert "partial_be" in comp.render()


def test_gap_through_stop_preserves_true_mae_below_minus_one_r() -> None:
    from aifund.research.basket.exits import ExitTrade

    path = _bars([(100.0, 100.5, 99.5, 100.0), (96.0, 96.5, 95.0, 95.5)])
    sig = harness.Signal(decided_at=0, side=Side.BUY, setup_tag="gap", stop_distance=2.0, take_profit_r=3.0)
    out = simulate_with_exit(sig, path, BASELINE_EXIT)
    assert isinstance(out, ExitTrade)
    assert out.trade.r < -1.0
    assert out.trade.mae_r < -1.0
