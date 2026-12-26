"""Correlation-aware risk parity and bounded Bayesian regime allocator (roadmap 13.5 / 11.8).

Pure layer (no I/O): combines inverse-volatility × correlation-shrinkage weights with a strongly shrunk
Bayesian posterior tilt conditioned on the current regime, per-strategy health factor (``engine/decay.py``),
and crisis heat scale (``market/market_state.py``). Every emitted factor is strictly bounded in ``[0, 1]``
and never upsizes beyond configured risk caps.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal

import numpy as np

Q4 = Decimal("0.0001")
ZERO = Decimal("0.0000")
ONE = Decimal("1.0000")


@dataclass(frozen=True)
class AllocatorConfig:
    shrinkage: float = 0.25
    prior_strength: float = 30.0
    prior_mean_r: float = 0.0
    min_factor: Decimal = Decimal("0.25")
    max_factor: Decimal = Decimal("1.0")
    tilt_slope: float = 2.0

    def __post_init__(self) -> None:
        if not 0.0 <= self.shrinkage <= 1.0:
            raise ValueError(f"shrinkage must be in [0, 1], got {self.shrinkage}")
        if self.prior_strength <= 0.0:
            raise ValueError(f"prior_strength must be > 0, got {self.prior_strength}")
        if self.min_factor < Decimal(0) or self.max_factor > Decimal(1) or self.min_factor > self.max_factor:
            raise ValueError("bounds must satisfy 0 <= min_factor <= max_factor <= 1")


DEFAULT_ALLOCATOR_CONFIG = AllocatorConfig()


@dataclass(frozen=True)
class AllocationResult:
    parity_weights: dict[str, Decimal]
    regime_tilts: dict[str, Decimal]
    factors: dict[str, Decimal]


def _q4(value: Decimal) -> Decimal:
    return value.quantize(Q4, rounding=ROUND_DOWN)


def _finite_unit(value: Decimal) -> Decimal:
    if not value.is_finite():
        return ZERO
    return min(ONE, max(ZERO, value))


def _pair_corr(a: Mapping[date, float], b: Mapping[date, float]) -> float:
    common = [d for d in sorted(a.keys() & b.keys()) if math.isfinite(a[d]) and math.isfinite(b[d])]
    if len(common) < 2:
        return 0.0
    x = np.array([a[d] for d in common], dtype=np.float64)
    y = np.array([b[d] for d in common], dtype=np.float64)
    if float(np.std(x)) == 0.0 or float(np.std(y)) == 0.0:
        return 0.0
    corr = float(np.corrcoef(x, y)[0, 1])
    return corr if math.isfinite(corr) else 0.0


def risk_parity_weights(
    daily_r_by_id: Mapping[str, Mapping[date, float]],
    *,
    shrinkage: float = 0.25,
) -> dict[str, Decimal]:
    """Inverse-vol × correlation-shrinkage weights quantized down so ``sum <= 1.0``."""
    ids = sorted(daily_r_by_id)
    if not ids:
        return {}
    if len(ids) == 1:
        return {ids[0]: ONE}

    raw_vols: list[float] = []
    for sid in ids:
        vals = [v for v in daily_r_by_id[sid].values() if math.isfinite(v)]
        std = float(np.std(np.array(vals, dtype=np.float64))) if len(vals) >= 2 else 0.0
        raw_vols.append(std)
    pos_vols = [v for v in raw_vols if v > 0.0]
    fallback_vol = float(np.median(pos_vols)) if pos_vols else 1.0
    vols = [v if v > 0.0 else fallback_vol for v in raw_vols]

    n = len(ids)
    raw_weights = np.empty(n, dtype=np.float64)
    for i in range(n):
        load = 1.0
        for j in range(n):
            if i == j:
                continue
            corr = _pair_corr(daily_r_by_id[ids[i]], daily_r_by_id[ids[j]])
            shrunk = (1.0 - shrinkage) * corr
            load += max(0.0, shrunk)
        raw_weights[i] = 1.0 / (vols[i] * load)

    total = float(np.sum(raw_weights))
    return {sid: _q4(Decimal(str(float(raw_weights[i]) / total))) for i, sid in enumerate(ids)}


def bayesian_regime_tilts(
    regime_r_by_id: Mapping[str, Sequence[float]],
    *,
    cfg: AllocatorConfig = DEFAULT_ALLOCATOR_CONFIG,
) -> dict[str, Decimal]:
    """Bounded shrunk posterior tilt per strategy in ``[min_factor, max_factor]``."""
    out: dict[str, Decimal] = {}
    min_f = float(cfg.min_factor)
    max_f = float(cfg.max_factor)
    for sid in sorted(regime_r_by_id):
        vals = [v for v in regime_r_by_id[sid] if math.isfinite(v)]
        post_mean = (cfg.prior_strength * cfg.prior_mean_r + sum(vals)) / (cfg.prior_strength + len(vals))
        raw = 0.5 + cfg.tilt_slope * post_mean
        clamped = min(max_f, max(min_f, raw))
        out[sid] = _q4(Decimal(str(clamped)))
    return out


def allocate_risk_factors(
    daily_r_by_id: Mapping[str, Mapping[date, float]],
    regime_r_by_id: Mapping[str, Sequence[float]],
    *,
    health_factors: Mapping[str, Decimal] | None = None,
    crisis_heat_scale: Decimal = Decimal("1.0"),
    cfg: AllocatorConfig = DEFAULT_ALLOCATOR_CONFIG,
) -> AllocationResult:
    """Compose parity weights, Bayesian regime tilts, decay health, and crisis brake (all <= 1.0)."""
    parity = risk_parity_weights(daily_r_by_id, shrinkage=cfg.shrinkage)
    tilts = bayesian_regime_tilts(regime_r_by_id, cfg=cfg)
    crisis = _finite_unit(crisis_heat_scale)
    factors: dict[str, Decimal] = {}
    for sid, w in parity.items():
        tilt = tilts.get(sid, cfg.min_factor)
        health = _finite_unit(health_factors.get(sid, ONE)) if health_factors is not None else ONE
        factors[sid] = _q4(min(cfg.max_factor, max(ZERO, w * tilt * health * crisis)))
    return AllocationResult(parity_weights=parity, regime_tilts=tilts, factors=factors)
