"""Unit tests for research/stress.py (spread stress, delay, reversed/random placebos, phase sensitivity)."""

from __future__ import annotations

import pytest

from aifund.domain.enums import Side, Timeframe
from aifund.research.basket.candles import Candles
from aifund.research.basket.harness import Signal
from aifund.research.stress import (
    delay_stress,
    phase_sensitivity,
    random_entry_placebo,
    reversed_placebo,
    spread_stress,
)


def _bars() -> Candles:
    # 20 bars of 1-minute data rising cleanly with spread 0.2
    t = list(range(20))
    o = [100.0 + i * 0.5 for i in range(20)]
    h = [x + 1.0 for x in o]
    lo = [x - 0.5 for x in o]
    c = [x + 0.5 for x in o]
    return Candles.of(Timeframe.M1, t, o, h, lo, c, [0.2] * 20)


def test_spread_delay_and_reversed_stress() -> None:
    p = _bars()
    sig = [Signal(decided_at=1, side=Side.BUY, setup_tag="s", stop_distance=2.0, take_profit_r=1.0)]
    ss = spread_stress(sig, p, symbol="XAUUSD", start=0, end=19, factors=(0.0, 1.0, 2.0))
    assert set(ss) == {0.0, 1.0, 2.0}
    assert ss[0.0].mean >= ss[1.0].mean >= ss[2.0].mean

    d = delay_stress(sig, p, symbol="XAUUSD", start=0, end=19, delay_minutes=2)
    assert d.n == 1
    with pytest.raises(ValueError, match="delay_minutes"):
        delay_stress(sig, p, symbol="XAUUSD", start=0, end=19, delay_minutes=-1)

    rev = reversed_placebo(sig, p, symbol="XAUUSD", start=0, end=19)
    assert rev.n == 1
    assert rev.mean == pytest.approx(-1.0)


def test_random_entry_placebo_and_empty_guard() -> None:
    p = _bars()
    sig = [
        Signal(decided_at=15, side=Side.BUY, setup_tag="s", stop_distance=2.0, take_profit_r=1.0),
    ]
    dist = random_entry_placebo(
        sig, p, p, symbol="XAUUSD", start=0, end=19, seeds=5, atr_period=5, trail_atr=2.0
    )
    assert dist.seeds == 5
    assert "seeds=5" in dist.render()
    assert 0.0 <= dist.real_percentile <= 100.0

    # Empty trades / zero seeds returns zeroed distribution cleanly
    empty = random_entry_placebo([], p, p, symbol="XAUUSD", start=0, end=19, seeds=5, atr_period=5)
    assert empty.seeds == 0
    # Unfilled random signal (decided_at outside end) exercises `rs` empty branch
    far_sig = [Signal(decided_at=15, side=Side.BUY, setup_tag="s", stop_distance=2.0, max_hold=2)]
    d2 = random_entry_placebo(far_sig, p, p, symbol="XAUUSD", start=15, end=19, seeds=2, atr_period=5)
    assert d2.seeds == 2


def test_phase_sensitivity() -> None:
    rep = phase_sensitivity([1.0, 2.0, 3.0, 4.0], stride=2)
    assert rep.phase_means == {0: 2.0, 1: 3.0}
    assert rep.min_mean == 2.0
    assert rep.max_mean == 3.0
    assert rep.spread == 1.0
    assert "stride=2" in rep.render()
    with pytest.raises(ValueError, match="stride"):
        phase_sensitivity([1.0, 2.0], stride=1)
    with pytest.raises(ValueError, match="observations"):
        phase_sensitivity([1.0], stride=2)
