"""Research robustness diagnostics and grid parameter sensitivity (roadmap 12.2, docs/09 §3.1).

Pure diagnostics over R-multiples and per-variant summaries: Sortino ratio, recovery factor, Monte Carlo
trade-order drawdown/ruin envelope, and sensitivity across a declared parameter grid. Informational only —
never alters gate E1, ledger trials, or holdout rules.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import numpy as np

from aifund.stats import MonteCarlo, Summary, monte_carlo_drawdown, recovery_factor, sortino_ratio


@dataclass(frozen=True)
class DiagnosticsReport:
    sortino: float | None
    recovery_factor: float | None
    monte_carlo: MonteCarlo | None

    def render(self) -> str:
        s = "n/a" if self.sortino is None else f"{self.sortino:.2f}"
        rf = "n/a" if self.recovery_factor is None else f"{self.recovery_factor:.2f}"
        mc = "MC=n/a" if self.monte_carlo is None else self.monte_carlo.render()
        return f"sortino={s} recovery={rf} {mc}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "sortino": self.sortino,
            "recovery_factor": self.recovery_factor,
            "monte_carlo": None if self.monte_carlo is None else asdict(self.monte_carlo),
        }


def evaluate_diagnostics(
    r: Sequence[float | Decimal],
    *,
    times: Sequence[datetime] | None = None,
    seed: int = 0,
    resamples: int = 2000,
    ruin_threshold_r: float = 10.0,
) -> DiagnosticsReport:
    """Compute Sortino, recovery factor, and Monte Carlo sequence-risk drawdown in time order."""
    if times is not None and len(r) > 0:
        order = np.argsort(np.array([t.timestamp() for t in times]))
        ordered = [r[int(i)] for i in order]
    else:
        ordered = list(r)
    return DiagnosticsReport(
        sortino=sortino_ratio(ordered),
        recovery_factor=recovery_factor(ordered),
        monte_carlo=monte_carlo_drawdown(
            ordered, seed=seed, resamples=resamples, ruin_threshold_r=ruin_threshold_r
        ),
    )


@dataclass(frozen=True)
class ParameterPoint:
    name: str
    n: int
    mean: float
    profit_factor: float | None
    max_drawdown: float
    sortino: float | None = None
    recovery_factor: float | None = None


@dataclass(frozen=True)
class SensitivityReport:
    """Spread and sign consistency of in-sample mean R across a declared parameter grid."""

    points: tuple[ParameterPoint, ...]
    n_variants: int
    positive_share: float
    mean_spread: float  # max - min mean R across populated variants
    mean_std: float
    median_mean: float
    best_variant: str | None
    worst_variant: str | None
    fragile: bool  # >= 2 variants, < half positive, and median <= 0 (isolated winner warning)

    def render(self) -> str:
        if self.n_variants == 0:
            return "no variants with outcomes"
        flag = "yes" if self.fragile else "no"
        return (
            f"{self.n_variants} variants, positive={self.positive_share:.0%}, "
            f"spread={self.mean_spread:.3f}R, std={self.mean_std:.3f}R, "
            f"median={self.median_mean:+.3f}R, best={self.best_variant}, "
            f"worst={self.worst_variant}, fragile={flag}"
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parameter_sensitivity(
    variants: Mapping[str, Summary],
    *,
    variant_diagnostics: Mapping[str, DiagnosticsReport] | None = None,
) -> SensitivityReport:
    """Summarize parameter sensitivity across populated variants (``n > 0``)."""
    points: list[ParameterPoint] = []
    for name, s in variants.items():
        if s.n == 0:
            continue
        diag = variant_diagnostics.get(name) if variant_diagnostics else None
        points.append(
            ParameterPoint(
                name=name,
                n=s.n,
                mean=s.mean,
                profit_factor=s.profit_factor,
                max_drawdown=s.max_drawdown,
                sortino=diag.sortino if diag else None,
                recovery_factor=diag.recovery_factor if diag else None,
            )
        )
    if not points:
        return SensitivityReport((), 0, 0.0, 0.0, 0.0, 0.0, None, None, False)
    means = np.array([p.mean for p in points], dtype=float)
    best = max(points, key=lambda p: p.mean)
    worst = min(points, key=lambda p: p.mean)
    positive_share = float(np.mean(means > 0.0))
    median_mean = float(np.median(means))
    fragile = len(points) >= 2 and positive_share < 0.5 and median_mean <= 0.0
    return SensitivityReport(
        points=tuple(points),
        n_variants=len(points),
        positive_share=positive_share,
        mean_spread=float(np.max(means) - np.min(means)),
        mean_std=float(np.std(means)),
        median_mean=median_mean,
        best_variant=best.name,
        worst_variant=worst.name,
        fragile=fragile,
    )
