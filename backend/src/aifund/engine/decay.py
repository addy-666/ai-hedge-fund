"""Per-strategy decay monitor and reversible hibernation ladder (roadmap 12.6, docs/04).

Detects edge decay via three pure, deterministic checks over realized R and execution drift:
- downward CUSUM against the strategy's baseline expectancy;
- downward Page-Hinkley change-point test against its running mean;
- live-vs-simulated slippage drift in R.

Reversible lifecycle ladder:
    ACTIVE (1.0x) -> THROTTLED (0.5x) -> SHADOW_HIBERNATION (0.0x, virtual trades continue) -> RETIRED

A hibernated strategy continues collecting virtual trade outcomes (``allows_virtual_trades`` is True) and
can re-enter ``THROTTLED`` once its shadow sample recovers without decay. Once ``max_hibernate_cycles`` is
reached and shadow expectancy remains negative, the strategy moves terminally to ``RETIRED``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class StrategyHealth(StrEnum):
    ACTIVE = "ACTIVE"
    THROTTLED = "THROTTLED"
    SHADOW_HIBERNATION = "SHADOW_HIBERNATION"
    RETIRED = "RETIRED"


HEALTH_RISK_FACTOR: dict[StrategyHealth, Decimal] = {
    StrategyHealth.ACTIVE: Decimal("1.0"),
    StrategyHealth.THROTTLED: Decimal("0.5"),
    StrategyHealth.SHADOW_HIBERNATION: Decimal("0.0"),
    StrategyHealth.RETIRED: Decimal("0.0"),
}


def risk_factor_of(status: StrategyHealth) -> Decimal:
    return HEALTH_RISK_FACTOR[status]


def allows_virtual_trades(status: StrategyHealth) -> bool:
    """Hibernated strategies keep scoring signals in shadow; only RETIRED stops."""
    return status is not StrategyHealth.RETIRED


@dataclass(frozen=True)
class DecayConfig:
    baseline_mean_r: float = 0.0
    cusum_allowance: float = 0.1
    cusum_threshold: float = 2.5
    ph_delta: float = 0.05
    ph_threshold: float = 3.0
    max_slippage_drift_r: float = 0.15
    min_live_trades: int = 10
    min_shadow_recovery_trades: int = 20
    recovery_mean_r: float = 0.05
    max_hibernate_cycles: int = 2

    def __post_init__(self) -> None:
        if self.cusum_allowance < 0.0:
            raise ValueError(f"cusum_allowance must be >= 0, got {self.cusum_allowance}")
        if self.cusum_threshold <= 0.0:
            raise ValueError(f"cusum_threshold must be > 0, got {self.cusum_threshold}")
        if self.ph_delta < 0.0:
            raise ValueError(f"ph_delta must be >= 0, got {self.ph_delta}")
        if self.ph_threshold <= 0.0:
            raise ValueError(f"ph_threshold must be > 0, got {self.ph_threshold}")
        if self.max_slippage_drift_r <= 0.0:
            raise ValueError(f"max_slippage_drift_r must be > 0, got {self.max_slippage_drift_r}")
        if self.min_live_trades < 1:
            raise ValueError(f"min_live_trades must be >= 1, got {self.min_live_trades}")
        if self.min_shadow_recovery_trades < 1:
            raise ValueError(
                f"min_shadow_recovery_trades must be >= 1, got {self.min_shadow_recovery_trades}"
            )
        if self.max_hibernate_cycles < 1:
            raise ValueError(f"max_hibernate_cycles must be >= 1, got {self.max_hibernate_cycles}")


DEFAULT_DECAY_CONFIG = DecayConfig()


@dataclass(frozen=True)
class CusumResult:
    score: float
    max_score: float
    triggered: bool
    trigger_index: int | None


@dataclass(frozen=True)
class PageHinkleyResult:
    score: float
    max_score: float
    triggered: bool
    trigger_index: int | None


@dataclass(frozen=True)
class SlippageDriftResult:
    mean_live: float
    mean_sim: float
    drift: float
    triggered: bool


@dataclass(frozen=True)
class StrategyDecayState:
    strategy_id: str
    status: StrategyHealth = StrategyHealth.ACTIVE
    hibernate_count: int = 0
    reason: str = "healthy"


def cusum_downward(
    r_values: Sequence[float | Decimal], *, target: float, allowance: float, threshold: float
) -> CusumResult:
    """One-sided lower CUSUM accumulating negative shortfall below ``target - allowance``."""
    s = 0.0
    max_s = 0.0
    trigger_idx: int | None = None
    for idx, raw in enumerate(r_values):
        s = max(0.0, s + (target - float(raw) - allowance))
        if s > max_s:
            max_s = s
        if trigger_idx is None and s >= threshold:
            trigger_idx = idx
    return CusumResult(score=s, max_score=max_s, triggered=trigger_idx is not None, trigger_index=trigger_idx)


def page_hinkley_downward(
    r_values: Sequence[float | Decimal], *, delta: float, threshold: float
) -> PageHinkleyResult:
    """Downward Page-Hinkley change-point detector relative to the running mean."""
    mean = 0.0
    u = 0.0
    max_u = 0.0
    max_score = 0.0
    trigger_idx: int | None = None
    for idx, raw in enumerate(r_values):
        x = float(raw)
        n = idx + 1
        mean += (x - mean) / n
        u += x - mean + delta
        if u > max_u:
            max_u = u
        score = max_u - u
        if score > max_score:
            max_score = score
        if trigger_idx is None and score >= threshold:
            trigger_idx = idx
    last_score = max_u - u if r_values else 0.0
    return PageHinkleyResult(
        score=last_score, max_score=max_score, triggered=trigger_idx is not None, trigger_index=trigger_idx
    )


def slippage_drift_check(
    live_slippage_r: Sequence[float | Decimal],
    sim_slippage_r: Sequence[float | Decimal],
    *,
    max_drift_r: float,
) -> SlippageDriftResult:
    """Flag when realized mean live slippage exceeds simulated slippage by ``>= max_drift_r``."""
    if not live_slippage_r or not sim_slippage_r:
        return SlippageDriftResult(mean_live=0.0, mean_sim=0.0, drift=0.0, triggered=False)
    mean_live = sum(float(v) for v in live_slippage_r) / len(live_slippage_r)
    mean_sim = sum(float(v) for v in sim_slippage_r) / len(sim_slippage_r)
    drift = mean_live - mean_sim
    return SlippageDriftResult(
        mean_live=mean_live, mean_sim=mean_sim, drift=drift, triggered=drift >= max_drift_r
    )


def _decay_reasons(
    r_values: Sequence[float | Decimal],
    live_slippage_r: Sequence[float | Decimal],
    sim_slippage_r: Sequence[float | Decimal],
    cfg: DecayConfig,
) -> list[str]:
    reasons: list[str] = []
    if cusum_downward(
        r_values,
        target=cfg.baseline_mean_r,
        allowance=cfg.cusum_allowance,
        threshold=cfg.cusum_threshold,
    ).triggered:
        reasons.append("cusum")
    if page_hinkley_downward(r_values, delta=cfg.ph_delta, threshold=cfg.ph_threshold).triggered:
        reasons.append("page_hinkley")
    if slippage_drift_check(live_slippage_r, sim_slippage_r, max_drift_r=cfg.max_slippage_drift_r).triggered:
        reasons.append("slippage_drift")
    return reasons


def evaluate_strategy_health(
    state: StrategyDecayState,
    *,
    live_r: Sequence[float | Decimal] = (),
    shadow_r: Sequence[float | Decimal] = (),
    live_slippage_r: Sequence[float | Decimal] = (),
    sim_slippage_r: Sequence[float | Decimal] = (),
    cfg: DecayConfig = DEFAULT_DECAY_CONFIG,
) -> StrategyDecayState:
    """Advance one strategy along the reversible decay/hibernation ladder."""
    if state.status is StrategyHealth.RETIRED:
        return state

    if state.status is StrategyHealth.SHADOW_HIBERNATION:
        if len(shadow_r) < cfg.min_shadow_recovery_trades:
            return state
        shadow_mean = sum(float(v) for v in shadow_r) / len(shadow_r)
        shadow_cusum = cusum_downward(
            shadow_r,
            target=cfg.baseline_mean_r,
            allowance=cfg.cusum_allowance,
            threshold=cfg.cusum_threshold,
        )
        if shadow_mean >= cfg.recovery_mean_r and not shadow_cusum.triggered:
            return StrategyDecayState(
                strategy_id=state.strategy_id,
                status=StrategyHealth.THROTTLED,
                hibernate_count=state.hibernate_count,
                reason=f"shadow recovery ({shadow_mean:+.3f}R over {len(shadow_r)} trades)",
            )
        if state.hibernate_count >= cfg.max_hibernate_cycles and shadow_mean < 0.0:
            return StrategyDecayState(
                strategy_id=state.strategy_id,
                status=StrategyHealth.RETIRED,
                hibernate_count=state.hibernate_count,
                reason=f"retired after {state.hibernate_count} hibernation cycles ({shadow_mean:+.3f}R)",
            )
        return state

    if len(live_r) < cfg.min_live_trades:
        return state

    reasons = _decay_reasons(live_r, live_slippage_r, sim_slippage_r, cfg)
    if reasons:
        detail = "+".join(reasons)
        if state.status is StrategyHealth.ACTIVE:
            return StrategyDecayState(
                strategy_id=state.strategy_id,
                status=StrategyHealth.THROTTLED,
                hibernate_count=state.hibernate_count,
                reason=f"decay: {detail}",
            )
        return StrategyDecayState(
            strategy_id=state.strategy_id,
            status=StrategyHealth.SHADOW_HIBERNATION,
            hibernate_count=state.hibernate_count + 1,
            reason=f"hibernated: {detail}",
        )

    if state.status is StrategyHealth.THROTTLED and len(live_r) >= cfg.min_shadow_recovery_trades:
        live_mean = sum(float(v) for v in live_r) / len(live_r)
        if live_mean >= cfg.recovery_mean_r:
            return StrategyDecayState(
                strategy_id=state.strategy_id,
                status=StrategyHealth.ACTIVE,
                hibernate_count=state.hibernate_count,
                reason=f"recovered ({live_mean:+.3f}R over {len(live_r)} trades)",
            )
    return state
