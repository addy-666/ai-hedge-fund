"""Meta-labeling (Model B) and expected-net-R candidate ranker (roadmap 12.4, docs/09 §3.2).

Pure-NumPy, zero-new-dependency baseline (ADR required before sklearn/XGBoost per AGENTS.md invariant 13):
- L2-regularized Logistic Regression (IRLS / Newton-Raphson) predicting ``P(net R > 0)``;
- Ridge Regression heads predicting ``E[net R]``, ``E[MAE in R]``, ``E[MFE in R]``, and ``E[hold minutes]``;
- Strictly chronological, purged & embargoed walk-forward evaluation where imputation, scaling, and model
  weights are fitted solely inside each fold's training set (zero future leakage);
- Deterministic expected-net-R candidate ranker and research promotion gate comparing filtered OOS outcomes
  against the unranked baseline on the exact same scored test windows.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from numpy.typing import NDArray

from aifund.domain.decision import FeatureValue
from aifund.market import feature_registry as reg
from aifund.market.feature_registry import FeatureType
from aifund.research.signals import SignalOutcome
from aifund.research.walkforward import boundaries
from aifund.stats import Summary, summarize
from aifund.strategies.dsl_detector import entry_feature

FloatArray = NDArray[np.float64]
_NUMERIC_TYPES = frozenset({FeatureType.FLOAT, FeatureType.INT, FeatureType.BOOL})
_LOGIT_CLIP = 30.0
_MIN_HESSIAN_WEIGHT = 1e-6


@dataclass(frozen=True)
class MetaConfig:
    """Hyperparameters and split/gate settings for Model B meta-labeling."""

    l2: float = 1.0
    min_train_signals: int = 30
    folds: int = 4
    embargo: timedelta = timedelta(0)
    max_iter: int = 50
    tol: float = 1e-7
    min_expected_net_r: float = 0.0
    min_win_prob: float = 0.0
    min_oos_signals: int = 30
    min_positive_fold_share: float = 0.5
    seed: int = 0

    def __post_init__(self) -> None:
        if self.l2 <= 0.0:
            raise ValueError(f"l2 must be > 0, got {self.l2}")
        if self.min_train_signals < 2:
            raise ValueError(f"min_train_signals must be >= 2, got {self.min_train_signals}")
        if self.folds < 1:
            raise ValueError(f"folds must be >= 1, got {self.folds}")
        if self.embargo < timedelta(0):
            raise ValueError(f"embargo must be >= 0, got {self.embargo}")


DEFAULT_META_CONFIG = MetaConfig()


@dataclass(frozen=True)
class MetaPrediction:
    p_win: float
    expected_net_r: float
    expected_mae_r: float | None
    expected_mfe_r: float | None
    expected_hold_minutes: float


@dataclass(frozen=True)
class MetaModel:
    """Fitted pure-NumPy Model B bundle with training-fold imputation and standardization state."""

    feature_names: tuple[str, ...]
    medians: FloatArray
    means: FloatArray
    stds: FloatArray
    win_weights: FloatArray
    win_const: float | None
    net_r_weights: FloatArray
    mae_r_weights: FloatArray | None
    mfe_r_weights: FloatArray | None
    hold_weights: FloatArray
    train_n: int

    def predict(self, features: Mapping[str, FeatureValue]) -> MetaPrediction:
        raw = np.array([[_to_float(features.get(name)) for name in self.feature_names]], dtype=np.float64)
        design = _transform(raw, self.medians, self.means, self.stds)[0]
        if self.win_const is not None:
            p_win = self.win_const
        else:
            p_win = float(_sigmoid(np.array([design @ self.win_weights], dtype=np.float64))[0])
        expected_net_r = float(design @ self.net_r_weights)
        expected_mae = None if self.mae_r_weights is None else min(0.0, float(design @ self.mae_r_weights))
        expected_mfe = None if self.mfe_r_weights is None else max(0.0, float(design @ self.mfe_r_weights))
        expected_hold = max(0.0, float(design @ self.hold_weights))
        return MetaPrediction(
            p_win=p_win,
            expected_net_r=expected_net_r,
            expected_mae_r=expected_mae,
            expected_mfe_r=expected_mfe,
            expected_hold_minutes=expected_hold,
        )


@dataclass(frozen=True)
class MetaGate:
    """Research promotion recommendation comparing meta-filtered OOS vs. unranked baseline."""

    promoted: bool
    baseline_mean: float
    filtered_mean: float
    mean_uplift: float
    total_r_uplift: float
    filtered_n: int
    positive_fold_share: float
    detail: str

    def render(self) -> str:
        verdict = "PROMOTE" if self.promoted else "HOLD"
        return (
            f"{verdict}: filtered n={self.filtered_n} mean={self.filtered_mean:+.3f}R "
            f"vs baseline={self.baseline_mean:+.3f}R (uplift={self.mean_uplift:+.3f}R, "
            f"sum_uplift={self.total_r_uplift:+.2f}R, pos_folds={self.positive_fold_share:.0%}) "
            f"[{self.detail}]"
        )


@dataclass(frozen=True)
class MetaFold:
    index: int
    test_start: datetime
    test_end: datetime
    train_n: int
    purged_n: int
    model: MetaModel | None
    predictions: tuple[tuple[SignalOutcome, MetaPrediction], ...]
    filtered: tuple[SignalOutcome, ...]

    @property
    def filtered_mean(self) -> float | None:
        if not self.filtered:
            return None
        return sum(float(o.r_net) for o in self.filtered) / len(self.filtered)


@dataclass(frozen=True)
class MetaWalkForwardResult:
    folds: tuple[MetaFold, ...]
    baseline_summary: Summary
    filtered_summary: Summary
    brier_score: float | None
    base_rate_brier: float | None
    retention: float
    gate: MetaGate


@dataclass(frozen=True)
class RankedCandidate:
    rank: int
    symbol: str
    setup_tag: str
    prediction: MetaPrediction


def select_feature_names(
    outcomes: Sequence[SignalOutcome], *, explicit: Sequence[str] | None = None
) -> tuple[str, ...]:
    """Return sorted numeric/bool scale-free entry-time feature names observed in ``outcomes``."""
    if explicit is not None:
        return tuple(explicit)
    seen: set[str] = set()
    for o in outcomes:
        seen.update(o.features.keys())
    usable: list[str] = []
    for name in sorted(seen):
        try:
            spec = reg.get(name)
        except KeyError:
            continue
        if spec.dtype in _NUMERIC_TYPES and entry_feature(spec) is None:
            usable.append(name)
    return tuple(usable)


def fit_meta_model(
    outcomes: Sequence[SignalOutcome],
    cfg: MetaConfig = DEFAULT_META_CONFIG,
    *,
    explicit_features: Sequence[str] | None = None,
) -> MetaModel | None:
    """Fit pure-NumPy L2 logistic + ridge heads strictly on ``outcomes``; ``None`` if insufficient."""
    if len(outcomes) < cfg.min_train_signals:
        return None
    names = select_feature_names(outcomes, explicit=explicit_features)
    if not names:
        return None

    raw = np.array([[_to_float(o.features.get(name)) for name in names] for o in outcomes], dtype=np.float64)
    medians, means, stds, design = _fit_design(raw)

    r_net = np.array([float(o.r_net) for o in outcomes], dtype=np.float64)
    y_win = (r_net > 0.0).astype(np.float64)
    win_const: float | None
    if bool(np.all(y_win == 1.0)):
        win_const = 1.0
        win_weights = np.zeros(design.shape[1], dtype=np.float64)
    elif bool(np.all(y_win == 0.0)):
        win_const = 0.0
        win_weights = np.zeros(design.shape[1], dtype=np.float64)
    else:
        win_const = None
        win_weights = _fit_logistic(design, y_win, l2=cfg.l2, max_iter=cfg.max_iter, tol=cfg.tol)

    net_r_weights = _fit_ridge(design, r_net, l2=cfg.l2)
    mae_r_weights = _fit_optional_ridge(
        design, [None if o.mae_r is None else float(o.mae_r) for o in outcomes], cfg.l2, cfg.min_train_signals
    )
    mfe_r_weights = _fit_optional_ridge(
        design, [None if o.mfe_r is None else float(o.mfe_r) for o in outcomes], cfg.l2, cfg.min_train_signals
    )
    hold_min = np.array(
        [max(0.0, (o.exit_time - o.entry_time).total_seconds() / 60.0) for o in outcomes], dtype=np.float64
    )
    hold_weights = _fit_ridge(design, hold_min, l2=cfg.l2)

    return MetaModel(
        feature_names=names,
        medians=medians,
        means=means,
        stds=stds,
        win_weights=win_weights,
        win_const=win_const,
        net_r_weights=net_r_weights,
        mae_r_weights=mae_r_weights,
        mfe_r_weights=mfe_r_weights,
        hold_weights=hold_weights,
        train_n=len(outcomes),
    )


def purged_meta_walk_forward(
    outcomes: Sequence[SignalOutcome],
    *,
    start: datetime,
    end: datetime,
    cfg: MetaConfig = DEFAULT_META_CONFIG,
    explicit_features: Sequence[str] | None = None,
) -> MetaWalkForwardResult:
    """Evaluate Model B with purged + embargoed anchored walk-forward splits."""
    edges = boundaries(start, end, cfg.folds)
    folds: list[MetaFold] = []
    scored_pairs: list[tuple[SignalOutcome, MetaPrediction]] = []
    filtered_all: list[SignalOutcome] = []

    for k in range(1, cfg.folds + 1):
        test_start, test_end = edges[k], edges[k + 1]
        cutoff = test_start - cfg.embargo
        train = [o for o in outcomes if start <= o.entry_time and o.exit_time < cutoff]
        purged_n = sum(1 for o in outcomes if start <= o.entry_time < test_start and o.exit_time >= cutoff)
        test = [o for o in outcomes if test_start <= o.entry_time < test_end]
        model = fit_meta_model(train, cfg, explicit_features=explicit_features)
        preds: list[tuple[SignalOutcome, MetaPrediction]] = []
        kept: list[SignalOutcome] = []
        if model is not None:
            for o in test:
                pred = model.predict(o.features)
                preds.append((o, pred))
                if pred.expected_net_r >= cfg.min_expected_net_r and pred.p_win >= cfg.min_win_prob:
                    kept.append(o)
            scored_pairs.extend(preds)
            filtered_all.extend(kept)
        folds.append(
            MetaFold(
                index=k,
                test_start=test_start,
                test_end=test_end,
                train_n=len(train),
                purged_n=purged_n,
                model=model,
                predictions=tuple(preds),
                filtered=tuple(kept),
            )
        )

    baseline_outcomes = [o for o, _ in scored_pairs]
    baseline_summary = summarize(
        [o.r_net for o in baseline_outcomes],
        times=[o.entry_time for o in baseline_outcomes],
        seed=cfg.seed,
    )
    filtered_summary = summarize(
        [o.r_net for o in filtered_all],
        times=[o.entry_time for o in filtered_all],
        seed=cfg.seed,
    )
    brier: float | None = None
    base_brier: float | None = None
    if scored_pairs:
        probs = np.array([p.p_win for _, p in scored_pairs], dtype=np.float64)
        ys = np.array([1.0 if o.r_net > 0 else 0.0 for o, _ in scored_pairs], dtype=np.float64)
        brier = float(np.mean((probs - ys) ** 2))
        base_rate = float(np.mean(ys))
        base_brier = float(np.mean((base_rate - ys) ** 2))

    retention = len(filtered_all) / len(scored_pairs) if scored_pairs else 0.0
    judged = [f.filtered_mean for f in folds if f.filtered_mean is not None]
    pos_share = sum(1 for m in judged if m > 0.0) / len(judged) if judged else 0.0
    gate = _evaluate_meta_gate(baseline_summary, filtered_summary, pos_share, cfg)
    return MetaWalkForwardResult(
        folds=tuple(folds),
        baseline_summary=baseline_summary,
        filtered_summary=filtered_summary,
        brier_score=brier,
        base_rate_brier=base_brier,
        retention=retention,
        gate=gate,
    )


def rank_candidates(
    candidates: Sequence[tuple[str, str, MetaPrediction]],
    *,
    min_expected_net_r: float = 0.0,
    min_win_prob: float = 0.0,
    dedupe_by_symbol: bool = True,
    max_picks: int | None = None,
) -> list[RankedCandidate]:
    """Filter and rank ``(symbol, setup_tag, prediction)`` candidates by expected net R descending."""
    eligible = [
        (sym, tag, pred)
        for sym, tag, pred in candidates
        if pred.expected_net_r >= min_expected_net_r and pred.p_win >= min_win_prob
    ]
    eligible.sort(key=lambda item: (-item[2].expected_net_r, -item[2].p_win, item[0], item[1]))
    seen: set[str] = set()
    picked: list[tuple[str, str, MetaPrediction]] = []
    for sym, tag, pred in eligible:
        if dedupe_by_symbol and sym in seen:
            continue
        seen.add(sym)
        picked.append((sym, tag, pred))
        if max_picks is not None and len(picked) >= max_picks:
            break
    return [
        RankedCandidate(rank=idx + 1, symbol=sym, setup_tag=tag, prediction=pred)
        for idx, (sym, tag, pred) in enumerate(picked)
    ]


# ------------------------------------------------------------------ pure-NumPy helpers


def _to_float(value: Any) -> float:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int | float):
        v = float(value)
        return v if math.isfinite(v) else math.nan
    return math.nan


def _fit_design(raw: FloatArray) -> tuple[FloatArray, FloatArray, FloatArray, FloatArray]:
    cols = raw.shape[1]
    medians = np.zeros(cols, dtype=np.float64)
    filled = raw.copy()
    for j in range(cols):
        valid = filled[:, j][np.isfinite(filled[:, j])]
        med = float(np.median(valid)) if valid.size > 0 else 0.0
        medians[j] = med
        filled[~np.isfinite(filled[:, j]), j] = med
    means = np.mean(filled, axis=0)
    stds = np.std(filled, axis=0)
    stds = np.where(stds == 0.0, 1.0, stds)
    scaled = (filled - means) / stds
    design = np.column_stack([np.ones(raw.shape[0], dtype=np.float64), scaled])
    return medians, means, stds, design


def _transform(raw: FloatArray, medians: FloatArray, means: FloatArray, stds: FloatArray) -> FloatArray:
    filled = np.where(np.isfinite(raw), raw, medians)
    scaled = (filled - means) / stds
    return np.column_stack([np.ones(raw.shape[0], dtype=np.float64), scaled])


def _sigmoid(z: FloatArray) -> FloatArray:
    clipped = np.clip(z, -_LOGIT_CLIP, _LOGIT_CLIP)
    return 1.0 / (1.0 + np.exp(-clipped))


def _reg_matrix(dim: int, l2: float) -> FloatArray:
    reg_mat = np.eye(dim, dtype=np.float64) * l2
    reg_mat[0, 0] = 0.0  # never penalize intercept
    return reg_mat


def _logistic_loss(design: FloatArray, y: FloatArray, w: FloatArray, reg_mat: FloatArray) -> float:
    z = np.clip(design @ w, -_LOGIT_CLIP, _LOGIT_CLIP)
    nll = float(np.sum(np.logaddexp(0.0, z) - y * z))
    return nll + 0.5 * float(w @ (reg_mat @ w))


def _fit_logistic(design: FloatArray, y: FloatArray, *, l2: float, max_iter: int, tol: float) -> FloatArray:
    reg_mat = _reg_matrix(design.shape[1], l2)
    w = np.zeros(design.shape[1], dtype=np.float64)
    for _ in range(max_iter):
        p = _sigmoid(design @ w)
        grad = design.T @ (p - y) + reg_mat @ w
        weights = np.maximum(p * (1.0 - p), _MIN_HESSIAN_WEIGHT)
        hessian = (design.T * weights) @ design + reg_mat
        step = np.linalg.solve(hessian, grad)
        base_loss = _logistic_loss(design, y, w, reg_mat)
        slope = float(grad @ step)
        alpha = 1.0
        w_next: FloatArray | None = None
        while alpha > 1e-6:
            cand = w - alpha * step
            if _logistic_loss(design, y, cand, reg_mat) <= base_loss - 1e-4 * alpha * slope:
                w_next = cand
                break
            alpha *= 0.5
        if w_next is None:
            break
        delta = alpha * step
        w = w_next
        if float(np.max(np.abs(delta))) < tol:
            break
    return w


def _fit_ridge(design: FloatArray, y: FloatArray, *, l2: float) -> FloatArray:
    reg_mat = _reg_matrix(design.shape[1], l2)
    return np.linalg.solve(design.T @ design + reg_mat, design.T @ y)


def _fit_optional_ridge(
    design: FloatArray, values: Sequence[float | None], l2: float, min_rows: int
) -> FloatArray | None:
    mask = np.array([v is not None and math.isfinite(v) for v in values], dtype=bool)
    if int(np.sum(mask)) < min_rows:
        return None
    y = np.array([float(v) for v in values if v is not None and math.isfinite(v)], dtype=np.float64)
    return _fit_ridge(design[mask], y, l2=l2)


def _evaluate_meta_gate(baseline: Summary, filtered: Summary, pos_share: float, cfg: MetaConfig) -> MetaGate:
    mean_uplift = filtered.mean - baseline.mean
    total_uplift = filtered.total - baseline.total
    checks: list[str] = []
    if filtered.n < cfg.min_oos_signals:
        checks.append(f"n={filtered.n}<{cfg.min_oos_signals}")
    if filtered.mean <= baseline.mean:
        checks.append("mean<=baseline")
    if filtered.mean <= 0.0:
        checks.append("mean<=0")
    if pos_share < cfg.min_positive_fold_share:
        checks.append(f"pos_folds={pos_share:.0%}<{cfg.min_positive_fold_share:.0%}")
    return MetaGate(
        promoted=not checks,
        baseline_mean=baseline.mean,
        filtered_mean=filtered.mean,
        mean_uplift=mean_uplift,
        total_r_uplift=total_uplift,
        filtered_n=filtered.n,
        positive_fold_share=pos_share,
        detail="ok" if not checks else ", ".join(checks),
    )
