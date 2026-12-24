"""Statistics of R-multiples (docs/09 §3, docs/04 §3/§6). Pure numpy, deterministic given the seed. Shared by
research (hypotheses) and rules (the learning loop), so it sits at the bottom of the layers.

- expectancy (mean R), median, win rate (R > 0), profit factor, total, max drawdown of the cumulative R curve
  in time order, mean R per calendar month;
- a percentile **bootstrap CI of the mean** (``confidence``, default 90%) and a **one-sided p-value** for
  mean > 0 from the bootstrap of the centred sample: p = (#{centred means >= observed mean} + 1) / (B + 1).
- **clustered** (docs/09 §9.4): with ``clusters`` (one key per outcome, e.g. the decision date) the bootstrap
  resamples whole clusters, each carrying all its outcomes, and the mean is their total over their count —
  outcomes that move together (several symbols on one risk-on day) then count as one draw, not many;
  ``power`` gives the smallest mean the sample could have detected.

A 90% two-sided interval puts 5% in each tail, so "CI lower bound > 0" is a one-sided 5% test; with pure
noise it fires about 1 time in 20 — which is why the trial ledger corrects for how many hypotheses were tried.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

import numpy as np

CHUNK = 250  # bootstrap resamples per batch (bounds memory for large samples)


@dataclass(frozen=True)
class Summary:
    n: int
    mean: float
    median: float
    win_rate: float
    profit_factor: float | None  # None when there are no losing trades
    total: float
    max_drawdown: float  # >= 0, in R
    ci_low: float | None  # None below 2 samples
    ci_high: float | None
    p_value: float  # one-sided, mean > 0
    monthly: dict[str, float] = field(default_factory=dict)  # "YYYY-MM" -> mean R

    @property
    def significant(self) -> bool:
        """CI lower bound above zero (a one-sided test at (1 - confidence) / 2)."""
        return self.ci_low is not None and self.ci_low > 0

    def render(self) -> str:
        ci = "n/a" if self.ci_low is None else f"[{self.ci_low:+.3f}, {self.ci_high:+.3f}]"
        pf = "inf" if self.profit_factor is None else f"{self.profit_factor:.2f}"
        return (
            f"n={self.n} mean={self.mean:+.3f}R CI90={ci} p={self.p_value:.3f} win={self.win_rate:.0%} "
            f"PF={pf} total={self.total:+.2f}R maxDD={self.max_drawdown:.2f}R"
        )


EMPTY = Summary(0, 0.0, 0.0, 0.0, None, 0.0, 0.0, None, None, 1.0)


def _bootstrap_means(x: np.ndarray, resamples: int, rng: np.random.Generator) -> np.ndarray:
    out = np.empty(resamples)
    done = 0
    while done < resamples:
        k = min(CHUNK, resamples - done)
        idx = rng.integers(0, len(x), size=(k, len(x)))
        out[done : done + k] = x[idx].mean(axis=1)
        done += k
    return out


def _cluster_totals(x: np.ndarray, clusters: Sequence[Hashable]) -> tuple[np.ndarray, np.ndarray]:
    """(sum, count) of ``x`` per distinct cluster key, in first-seen order."""
    index: dict[Hashable, int] = {}
    keys = np.array([index.setdefault(k, len(index)) for k in clusters], dtype=np.int64)
    sums = np.bincount(keys, weights=x, minlength=len(index))
    counts = np.bincount(keys, minlength=len(index)).astype(float)
    return sums, counts


def _cluster_bootstrap_means(
    sums: np.ndarray, counts: np.ndarray, resamples: int, rng: np.random.Generator
) -> np.ndarray:
    out = np.empty(resamples)
    k_all = len(sums)
    done = 0
    while done < resamples:
        k = min(CHUNK, resamples - done)
        idx = rng.integers(0, k_all, size=(k, k_all))
        out[done : done + k] = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
        done += k
    return out


def cluster_bootstrap_mean_ci(
    x: Sequence[float] | np.ndarray,
    clusters: Sequence[Hashable],
    *,
    seed: int = 0,
    resamples: int = 2000,
    confidence: float = 0.90,
) -> tuple[float, float] | None:
    """Percentile CI of the mean, resampling whole clusters (None below 2 clusters)."""
    arr = np.asarray(x, dtype=float)
    if len(clusters) != len(arr):
        raise ValueError("clusters and x must have the same length")
    sums, counts = _cluster_totals(arr, clusters)
    if len(sums) < 2:
        return None
    means = _cluster_bootstrap_means(sums, counts, resamples, np.random.default_rng(seed))
    tail = (1 - confidence) / 2 * 100
    lo, hi = np.percentile(means, [tail, 100 - tail])
    return float(lo), float(hi)


@dataclass(frozen=True)
class Power:
    n: int
    clusters: int
    standard_error: float  # of the mean, from the clustered bootstrap
    min_detectable: float  # mean R the one-sided test could have told from zero
    annual_sharpe: float | None  # the same edge as the annual Sharpe of the per-cluster totals

    def render(self) -> str:
        sharpe = "n/a" if self.annual_sharpe is None else f"{self.annual_sharpe:.2f}"
        return (
            f"could detect mean >= {self.min_detectable:+.3f}R (SE {self.standard_error:.3f}, "
            f"{self.clusters} independent dates of {self.n} outcomes) = annual Sharpe >= {sharpe}"
        )


def power(
    r: Sequence[float | Decimal],
    clusters: Sequence[Hashable],
    *,
    clusters_per_year: float,
    seed: int = 0,
    resamples: int = 2000,
    z: float = 1.645,
) -> Power | None:
    """The smallest mean R a one-sided test at ``z`` could have detected on this sample (docs/09 §9.4), and
    that edge as the annual Sharpe of the per-cluster R totals (``clusters_per_year`` of them). None below 2
    clusters."""
    x = np.array([float(v) for v in r], dtype=float)
    if len(clusters) != len(x):
        raise ValueError("clusters and r must have the same length")
    sums, counts = _cluster_totals(x, clusters)
    if len(sums) < 2:
        return None
    se = float(np.std(_cluster_bootstrap_means(sums, counts, resamples, np.random.default_rng(seed)), ddof=1))
    mde = z * se
    spread = float(np.std(sums - x.mean() * counts, ddof=1))
    sharpe = mde * float(counts.mean()) / spread * math.sqrt(clusters_per_year) if spread > 0 else None
    return Power(len(x), len(sums), se, mde, sharpe)


def summarize(
    r: Sequence[float | Decimal],
    *,
    times: Sequence[datetime] | None = None,
    clusters: Sequence[Hashable] | None = None,
    seed: int = 0,
    resamples: int = 2000,
    confidence: float = 0.90,
) -> Summary:
    if not 0 < confidence < 1:
        raise ValueError(f"confidence must be in (0, 1), got {confidence}")
    if times is not None and len(times) != len(r):
        raise ValueError("times and r must have the same length")
    if clusters is not None and len(clusters) != len(r):
        raise ValueError("clusters and r must have the same length")
    x = np.array([float(v) for v in r], dtype=float)
    n = len(x)
    if n == 0:
        return EMPTY
    order = np.argsort(np.array([t.timestamp() for t in times])) if times is not None else np.arange(n)
    curve = np.cumsum(x[order])
    drawdown = float(np.max(np.maximum.accumulate(np.concatenate([[0.0], curve]))[1:] - curve))
    gains, losses = x[x > 0].sum(), -x[x < 0].sum()
    monthly: dict[str, float] = {}
    if times is not None:
        groups: defaultdict[str, list[float]] = defaultdict(list)
        for t, v in zip(times, x, strict=True):
            groups[f"{t:%Y-%m}"].append(float(v))
        monthly = {k: float(np.mean(v)) for k, v in sorted(groups.items())}
    mean = float(x.mean())
    ci_low = ci_high = None
    p_value = 1.0
    tail = (1 - confidence) / 2 * 100
    if clusters is not None:
        sums, counts = _cluster_totals(x, clusters)
        if len(sums) >= 2:
            rng = np.random.default_rng(seed)
            means = _cluster_bootstrap_means(sums, counts, resamples, rng)
            ci_low, ci_high = (float(v) for v in np.percentile(means, [tail, 100 - tail]))
            centred = _cluster_bootstrap_means(sums - mean * counts, counts, resamples, rng)
            p_value = float((np.sum(centred >= mean) + 1) / (resamples + 1))
    elif n >= 2:
        rng = np.random.default_rng(seed)
        means = _bootstrap_means(x, resamples, rng)
        ci_low, ci_high = (float(v) for v in np.percentile(means, [tail, 100 - tail]))
        centred = _bootstrap_means(x - mean, resamples, rng)
        p_value = float((np.sum(centred >= mean) + 1) / (resamples + 1))
    return Summary(
        n=n,
        mean=mean,
        median=float(np.median(x)),
        win_rate=float(np.mean(x > 0)),
        profit_factor=float(gains / losses) if losses > 0 else None,
        total=float(x.sum()),
        max_drawdown=max(drawdown, 0.0),
        ci_low=ci_low,
        ci_high=ci_high,
        p_value=p_value,
        monthly=monthly,
    )


def benjamini_hochberg(p_values: Mapping[str, float], q: float) -> set[str]:
    """Keys whose null is rejected at false-discovery rate ``q``."""
    if not 0 < q < 1:
        raise ValueError(f"q must be in (0, 1), got {q}")
    ranked = sorted(p_values.items(), key=lambda kv: (kv[1], kv[0]))
    m = len(ranked)
    cutoff = 0
    for k, (_, p) in enumerate(ranked, start=1):
        if p <= k / m * q:
            cutoff = k
    return {key for key, _ in ranked[:cutoff]}


def bootstrap_mean_ci(
    x: Sequence[float] | np.ndarray, *, seed: int = 0, resamples: int = 2000, confidence: float = 0.90
) -> tuple[float, float] | None:
    """Percentile bootstrap CI of the mean (None below 2 samples)."""
    arr = np.asarray(x, dtype=float)
    if len(arr) < 2:
        return None
    means = _bootstrap_means(arr, resamples, np.random.default_rng(seed))
    tail = (1 - confidence) / 2 * 100
    lo, hi = np.percentile(means, [tail, 100 - tail])
    return float(lo), float(hi)


def bootstrap_diff_ci(
    a: Sequence[float] | np.ndarray,
    b: Sequence[float] | np.ndarray,
    *,
    seed: int = 0,
    resamples: int = 2000,
    confidence: float = 0.90,
) -> tuple[float, float] | None:
    """Percentile bootstrap CI of mean(a) − mean(b), each group resampled on its own (None if either < 2)."""
    xa, xb = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if len(xa) < 2 or len(xb) < 2:
        return None
    rng = np.random.default_rng(seed)
    diffs = _bootstrap_means(xa, resamples, rng) - _bootstrap_means(xb, resamples, rng)
    tail = (1 - confidence) / 2 * 100
    lo, hi = np.percentile(diffs, [tail, 100 - tail])
    return float(lo), float(hi)


def permutation_z_p_lower(x: Sequence[float] | np.ndarray, mask: Sequence[bool] | np.ndarray) -> float:
    """One-sided p that mean(x[mask]) − mean(x[~mask]) is this low under random relabelling, from the exact
    permutation variance of the difference, σ²·n² / (k·(n−k)·(n−1)) (σ² with divisor n), and a normal tail
    with a continuity correction of half the smallest step the difference can take (trade outcomes cluster
    at a few R values; without it the tail is anti-conservative by a third at k = 20).

    Why not Monte Carlo: B permutations cannot resolve p below 1/(B+1), while Benjamini-Hochberg over m tests
    needs p <= q/m for its first discovery — with thousands of mined bins no pattern could ever survive.
    """
    arr = np.asarray(x, dtype=float)
    m = np.asarray(mask, dtype=bool)
    k, n = int(m.sum()), len(arr)
    if k == 0 or k == n or n < 3:
        return 1.0
    var_pop = float(arr.var())
    if var_pop == 0:
        return 1.0
    effect = float(arr[m].mean() - arr[~m].mean())
    scale = n / (k * (n - k))  # swapping two members of different value v, w moves the effect by |v−w|·scale
    sd = math.sqrt(var_pop * n * scale / (n - 1))
    gaps = np.diff(np.unique(arr))
    half_step = float(gaps.min()) * scale / 2  # continuity correction: R outcomes cluster at -1R, +rr...
    return 0.5 * math.erfc(-(effect + half_step) / sd / math.sqrt(2))  # Φ((effect + step/2) / sd)


# ---------------------------------------------------------------- robustness diagnostics (roadmap 12.2)


def _max_drawdown(x: np.ndarray) -> float:
    curve = np.cumsum(x)
    peaks = np.maximum(0.0, np.maximum.accumulate(curve))
    return float(np.max(peaks - curve))


def sortino_ratio(r: Sequence[float | Decimal], *, target: float = 0.0) -> float | None:
    """Per-trade Sortino ratio: ``(mean - target) / sqrt(mean(min(r - target, 0)^2))`` over all trades.

    Returns ``None`` when the sample is empty or downside deviation is zero.
    """
    x = np.array([float(v) for v in r], dtype=float)
    if len(x) == 0:
        return None
    excess = x - target
    downside = np.minimum(excess, 0.0)
    downside_dev = math.sqrt(float(np.mean(downside * downside)))
    if downside_dev == 0.0:
        return None
    return float(np.mean(excess) / downside_dev)


def recovery_factor(r: Sequence[float | Decimal], *, times: Sequence[datetime] | None = None) -> float | None:
    """Cumulative net R divided by max drawdown in R (in time order when ``times`` is given).

    Returns ``None`` when the sample is empty or max drawdown is zero.
    """
    if times is not None and len(times) != len(r):
        raise ValueError("times and r must have the same length")
    x = np.array([float(v) for v in r], dtype=float)
    if len(x) == 0:
        return None
    ordered = x[np.argsort(np.array([t.timestamp() for t in times]))] if times is not None else x
    dd = _max_drawdown(ordered)
    if dd == 0.0:
        return None
    return float(np.sum(ordered) / dd)


@dataclass(frozen=True)
class MonteCarlo:
    """Trade-order randomization envelope (sampling without replacement preserves total R)."""

    observed_max_dd: float
    dd_p50: float
    dd_p95: float
    dd_p99: float
    dd_max: float
    ruin_threshold_r: float
    ruin_prob: float  # share of shuffled paths hitting max DD >= ruin_threshold_r

    def render(self) -> str:
        return (
            f"MC_DD p50={self.dd_p50:.2f}R p95={self.dd_p95:.2f}R p99={self.dd_p99:.2f}R "
            f"max={self.dd_max:.2f}R ruin(>={self.ruin_threshold_r:.1f}R)={self.ruin_prob:.1%}"
        )


def monte_carlo_drawdown(
    r: Sequence[float | Decimal],
    *,
    seed: int = 0,
    resamples: int = 2000,
    ruin_threshold_r: float = 10.0,
) -> MonteCarlo | None:
    """Shuffle ``r`` without replacement ``resamples`` times to bound sequence-risk drawdown."""
    if resamples < 1:
        raise ValueError(f"resamples must be >= 1, got {resamples}")
    if ruin_threshold_r <= 0:
        raise ValueError(f"ruin_threshold_r must be > 0, got {ruin_threshold_r}")
    x = np.array([float(v) for v in r], dtype=float)
    n = len(x)
    if n < 2:
        return None
    observed = _max_drawdown(x)
    rng = np.random.default_rng(seed)
    dds = np.empty(resamples, dtype=float)
    done = 0
    while done < resamples:
        k = min(CHUNK, resamples - done)
        perms = rng.permuted(np.broadcast_to(x, (k, n)), axis=1)
        curves = np.cumsum(perms, axis=1)
        peaks = np.maximum(0.0, np.maximum.accumulate(curves, axis=1))
        dds[done : done + k] = np.max(peaks - curves, axis=1)
        done += k
    p50, p95, p99 = (float(v) for v in np.percentile(dds, [50, 95, 99]))
    return MonteCarlo(
        observed_max_dd=observed,
        dd_p50=p50,
        dd_p95=p95,
        dd_p99=p99,
        dd_max=float(np.max(dds)),
        ruin_threshold_r=ruin_threshold_r,
        ruin_prob=float(np.mean(dds >= ruin_threshold_r)),
    )
