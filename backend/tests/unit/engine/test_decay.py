"""Tests for per-strategy decay monitor and reversible hibernation ladder (roadmap 12.6)."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from aifund.engine.decay import (
    DecayConfig,
    StrategyDecayState,
    StrategyHealth,
    allows_virtual_trades,
    cusum_downward,
    evaluate_strategy_health,
    page_hinkley_downward,
    risk_factor_of,
    slippage_drift_check,
)


def test_decay_config_validation() -> None:
    with pytest.raises(ValueError, match="cusum_allowance"):
        DecayConfig(cusum_allowance=-0.1)
    with pytest.raises(ValueError, match="cusum_threshold"):
        DecayConfig(cusum_threshold=0.0)
    with pytest.raises(ValueError, match="ph_delta"):
        DecayConfig(ph_delta=-0.01)
    with pytest.raises(ValueError, match="ph_threshold"):
        DecayConfig(ph_threshold=0.0)
    with pytest.raises(ValueError, match="max_slippage_drift_r"):
        DecayConfig(max_slippage_drift_r=0.0)
    with pytest.raises(ValueError, match="min_live_trades"):
        DecayConfig(min_live_trades=0)
    with pytest.raises(ValueError, match="min_shadow_recovery_trades"):
        DecayConfig(min_shadow_recovery_trades=0)
    with pytest.raises(ValueError, match="max_hibernate_cycles"):
        DecayConfig(max_hibernate_cycles=0)


def test_cusum_and_page_hinkley_detect_planted_decay_and_ignore_healthy() -> None:
    healthy = [0.4, 0.2, -0.3, 0.5, 0.1, 0.3, -0.1, 0.2] * 3
    assert cusum_downward(healthy, target=0.1, allowance=0.1, threshold=2.5).triggered is False
    assert page_hinkley_downward(healthy, delta=0.05, threshold=3.0).triggered is False
    assert cusum_downward([], target=0.1, allowance=0.1, threshold=2.5).trigger_index is None
    assert page_hinkley_downward([], delta=0.05, threshold=3.0).trigger_index is None

    # Regime shifts sharply from +0.4R winners to -0.8R losers
    decayed = [0.4] * 10 + [-0.8] * 10
    cu = cusum_downward(decayed, target=0.1, allowance=0.1, threshold=2.5)
    assert cu.triggered is True
    assert cu.trigger_index is not None
    assert cu.trigger_index >= 10
    assert cu.max_score >= 2.5

    ph = page_hinkley_downward(decayed, delta=0.05, threshold=3.0)
    assert ph.triggered is True
    assert ph.trigger_index is not None
    assert ph.trigger_index >= 10
    assert ph.max_score >= 3.0


def test_slippage_drift_check() -> None:
    empty = slippage_drift_check([], [], max_drift_r=0.15)
    assert empty.triggered is False
    assert empty.drift == 0.0

    ok = slippage_drift_check([0.05, 0.07], [0.02, 0.02], max_drift_r=0.15)
    assert ok.triggered is False
    assert ok.drift == pytest.approx(0.04)

    bad = slippage_drift_check([0.25, 0.30], [0.05, 0.05], max_drift_r=0.15)
    assert bad.triggered is True
    assert bad.drift == pytest.approx(0.225)


def test_reversible_hibernation_ladder_and_retirement() -> None:
    cfg = DecayConfig(
        baseline_mean_r=0.1,
        cusum_allowance=0.1,
        cusum_threshold=2.0,
        ph_delta=0.05,
        ph_threshold=3.0,
        max_slippage_drift_r=0.15,
        min_live_trades=5,
        min_shadow_recovery_trades=6,
        recovery_mean_r=0.1,
        max_hibernate_cycles=2,
    )
    state = StrategyDecayState(strategy_id="s1")
    assert state.status is StrategyHealth.ACTIVE
    assert risk_factor_of(state.status) == D("1.0")
    assert allows_virtual_trades(state.status) is True

    # Too few live trades -> stays ACTIVE even with negative R
    still_active = evaluate_strategy_health(state, live_r=[-1.0, -1.0], cfg=cfg)
    assert still_active.status is StrategyHealth.ACTIVE

    # Healthy live trades -> stays ACTIVE
    healthy_ev = evaluate_strategy_health(state, live_r=[0.4, 0.2, 0.1, 0.3, 0.2], cfg=cfg)
    assert healthy_ev.status is StrategyHealth.ACTIVE

    # 1. ACTIVE -> THROTTLED (0.5x) via CUSUM/PH decay
    throttled = evaluate_strategy_health(state, live_r=[-0.8] * 6, cfg=cfg)
    assert throttled.status is StrategyHealth.THROTTLED
    assert risk_factor_of(throttled.status) == D("0.5")
    assert allows_virtual_trades(throttled.status) is True
    assert "cusum" in throttled.reason or "page_hinkley" in throttled.reason

    # 2. THROTTLED -> ACTIVE on clean recovery sample
    recovered = evaluate_strategy_health(throttled, live_r=[0.3] * 6, cfg=cfg)
    assert recovered.status is StrategyHealth.ACTIVE

    # THROTTLED stays THROTTLED when enough non-decayed live trades are still below recovery_mean_r
    neutral_t = evaluate_strategy_health(throttled, live_r=[0.05] * 6, cfg=cfg)
    assert neutral_t.status is StrategyHealth.THROTTLED

    # Page-Hinkley triggers even when CUSUM stays below threshold (sharp shift from +2R to +0.2R)
    ph_only_cfg = DecayConfig(
        baseline_mean_r=0.0,
        cusum_allowance=0.1,
        cusum_threshold=100.0,
        ph_delta=0.05,
        ph_threshold=3.0,
        min_live_trades=5,
    )
    ph_trig = evaluate_strategy_health(state, live_r=[2.0] * 10 + [-0.5] * 10, cfg=ph_only_cfg)
    assert ph_trig.status is StrategyHealth.THROTTLED
    assert "page_hinkley" in ph_trig.reason

    # 3. THROTTLED -> unchanged hold when sample is too small
    hold_t = evaluate_strategy_health(throttled, live_r=[0.0] * 3, cfg=cfg)
    assert hold_t.status is StrategyHealth.THROTTLED

    # 4. THROTTLED -> SHADOW_HIBERNATION (0.0x, virtual trades CONTINUE!) via slippage drift
    hib1 = evaluate_strategy_health(
        throttled,
        live_r=[0.1] * 6,
        live_slippage_r=[0.30] * 6,
        sim_slippage_r=[0.05] * 6,
        cfg=cfg,
    )
    assert hib1.status is StrategyHealth.SHADOW_HIBERNATION
    assert hib1.hibernate_count == 1
    assert risk_factor_of(hib1.status) == D("0.0")
    assert allows_virtual_trades(hib1.status) is True
    assert "slippage" in hib1.reason

    # Insufficient shadow evidence -> stays hibernated
    hib_wait = evaluate_strategy_health(hib1, shadow_r=[0.5, 0.4], cfg=cfg)
    assert hib_wait.status is StrategyHealth.SHADOW_HIBERNATION

    # Neutral/weak shadow evidence below cycle cap -> stays hibernated
    hib_flat = evaluate_strategy_health(hib1, shadow_r=[-0.1] * 6, cfg=cfg)
    assert hib_flat.status is StrategyHealth.SHADOW_HIBERNATION

    # Shadow recovers -> re-enters THROTTLED (not straight to ACTIVE)
    reentered = evaluate_strategy_health(hib1, shadow_r=[0.4] * 6, cfg=cfg)
    assert reentered.status is StrategyHealth.THROTTLED
    assert reentered.hibernate_count == 1

    # Second decay -> SHADOW_HIBERNATION cycle 2
    hib2 = evaluate_strategy_health(reentered, live_r=[-0.9] * 6, cfg=cfg)
    assert hib2.status is StrategyHealth.SHADOW_HIBERNATION
    assert hib2.hibernate_count == 2

    # Failing shadow trades after max_hibernate_cycles -> RETIRED (virtual trades stop)
    retired = evaluate_strategy_health(hib2, shadow_r=[-0.5] * 6, cfg=cfg)
    assert retired.status is StrategyHealth.RETIRED
    assert risk_factor_of(retired.status) == D("0.0")
    assert allows_virtual_trades(retired.status) is False

    # RETIRED is terminal
    stays_retired = evaluate_strategy_health(retired, shadow_r=[2.0] * 10, live_r=[2.0] * 10, cfg=cfg)
    assert stays_retired.status is StrategyHealth.RETIRED
