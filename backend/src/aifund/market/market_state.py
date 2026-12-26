"""Continuous multi-factor market state vector and crisis/execution-cost brake (roadmap 13.4).

Pure NumPy state estimator covering trend persistence, realized volatility, volatility-of-volatility,
cross-asset correlation convergence, spread/ATR percentile rank, and swap spike ratio, paired with a
deterministic crisis brake that strictly scales portfolio heat down (``heat_scale <= 1.0``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

import numpy as np


@dataclass(frozen=True)
class MarketStateVector:
    trend_persistence: float  # Kaufman efficiency ratio in [0, 1]
    realized_vol: float  # std of log returns
    vol_of_vol: float  # std of rolling realized volatility windows
    cross_asset_corr: float | None  # mean pairwise off-diagonal correlation across instruments
    spread_atr_pct_rank: float | None  # [0, 1]
    swap_spike_ratio: float | None  # current swap / historical baseline median swap


@dataclass(frozen=True)
class CrisisBrakeConfig:
    max_cross_asset_corr: float = 0.85
    max_spread_pct_rank: float = 0.99
    max_swap_spike_ratio: float = 3.0
    corr_heat_scale: Decimal = Decimal("0.5")
    spread_heat_scale: Decimal = Decimal("0.0")
    swap_heat_scale: Decimal = Decimal("0.5")

    def __post_init__(self) -> None:
        if not 0.0 < self.max_cross_asset_corr <= 1.0:
            raise ValueError(f"max_cross_asset_corr must be in (0, 1], got {self.max_cross_asset_corr}")


DEFAULT_CRISIS_BRAKE_CONFIG = CrisisBrakeConfig()


@dataclass(frozen=True)
class CrisisBrakeVerdict:
    triggered: bool
    heat_scale: Decimal  # in [0, 1], strictest active brake
    reasons: tuple[str, ...]


def _mean_pairwise_corr(cross_returns: Sequence[Sequence[float]]) -> float | None:
    valid = []
    for series in cross_returns:
        arr = np.asarray(series, dtype=np.float64)
        if arr.size >= 2 and float(np.std(arr)) > 0.0:
            valid.append(arr)
    if len(valid) < 2:
        return None
    corr = np.atleast_2d(np.corrcoef(np.vstack(valid)))
    n = corr.shape[0]
    upper = corr[np.triu_indices(n, k=1)]
    return float(np.mean(upper))


def compute_market_state(
    closes: Sequence[float],
    *,
    cross_returns: Sequence[Sequence[float]] = (),
    spread_atr_pct_rank: float | None = None,
    swap_spike_ratio: float | None = None,
    vol_window: int = 10,
) -> MarketStateVector:
    """Compute a continuous causal market-state vector from closed-bar series."""
    if vol_window < 2:
        raise ValueError(f"vol_window must be >= 2, got {vol_window}")
    px = np.asarray(closes, dtype=np.float64)
    if px.size < 2:
        return MarketStateVector(
            trend_persistence=0.0,
            realized_vol=0.0,
            vol_of_vol=0.0,
            cross_asset_corr=_mean_pairwise_corr(cross_returns),
            spread_atr_pct_rank=spread_atr_pct_rank,
            swap_spike_ratio=swap_spike_ratio,
        )
    diffs = np.diff(px)
    path_len = float(np.sum(np.abs(diffs)))
    efficiency = float(abs(px[-1] - px[0]) / path_len) if path_len > 0.0 else 0.0
    rets = np.diff(np.log(px))
    r_vol = float(np.std(rets))
    if rets.size >= vol_window * 2:
        windows = np.lib.stride_tricks.sliding_window_view(rets, vol_window)
        vov = float(np.std(np.std(windows, axis=1)))
    else:
        vov = 0.0
    return MarketStateVector(
        trend_persistence=efficiency,
        realized_vol=r_vol,
        vol_of_vol=vov,
        cross_asset_corr=_mean_pairwise_corr(cross_returns),
        spread_atr_pct_rank=spread_atr_pct_rank,
        swap_spike_ratio=swap_spike_ratio,
    )


def evaluate_crisis_brake(
    state: MarketStateVector, cfg: CrisisBrakeConfig = DEFAULT_CRISIS_BRAKE_CONFIG
) -> CrisisBrakeVerdict:
    """Scale gross heat down under correlation spikes, spread blow-outs, or swap spikes."""
    scale = Decimal("1.0")
    reasons: list[str] = []
    if state.cross_asset_corr is not None and state.cross_asset_corr >= cfg.max_cross_asset_corr:
        scale = min(scale, cfg.corr_heat_scale)
        reasons.append("corr_spike")
    if state.spread_atr_pct_rank is not None and state.spread_atr_pct_rank >= cfg.max_spread_pct_rank:
        scale = min(scale, cfg.spread_heat_scale)
        reasons.append("spread_p99")
    if state.swap_spike_ratio is not None and state.swap_spike_ratio >= cfg.max_swap_spike_ratio:
        scale = min(scale, cfg.swap_heat_scale)
        reasons.append("swap_spike")
    return CrisisBrakeVerdict(triggered=bool(reasons), heat_scale=scale, reasons=tuple(reasons))
