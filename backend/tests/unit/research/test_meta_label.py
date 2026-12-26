"""Tests for pure-NumPy meta-labeling (Model B), purged walk-forward, and candidate ranker (roadmap 12.4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import numpy as np
import pytest

from aifund.domain.enums import CloseReason, Direction, Timeframe, VirtualStatus
from aifund.research.meta_label import (
    MetaConfig,
    MetaModel,
    MetaPrediction,
    fit_meta_model,
    purged_meta_walk_forward,
    rank_candidates,
    select_feature_names,
)
from aifund.research.signals import SignalOutcome

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _outcome(
    i: int,
    *,
    symbol: str = "XAUUSD",
    r_net: float,
    features: dict[str, float | int | bool | str | None],
    mae_r: float | None = None,
    mfe_r: float | None = None,
    hold_minutes: float = 60.0,
    entry_offset_hours: float | None = None,
    setup_tag: str = "mtf_pullback",
    direction: Direction = Direction.LONG,
) -> SignalOutcome:
    entry = T0 + timedelta(hours=entry_offset_hours if entry_offset_hours is not None else i * 4)
    exit_t = entry + timedelta(minutes=hold_minutes)
    mae = mae_r if mae_r is not None else (0.0 if r_net > 0 else -1.0)
    mfe = mfe_r if mfe_r is not None else (r_net if r_net > 0 else 0.2)
    return SignalOutcome(
        symbol=symbol,
        bar_time=entry - timedelta(minutes=15),
        entry_time=entry,
        direction=direction,
        setup_tag=setup_tag,
        detector="d@1",
        status=VirtualStatus.CLOSED,
        exit_reason=CloseReason.TP if r_net > 0 else CloseReason.SL,
        exit_time=exit_t,
        entry_price=D("2000"),
        sl_distance=D("10"),
        tp_distance=D("20"),
        r_gross=D(str(round(r_net, 4))),
        r_net=D(str(round(r_net, 4))),
        mae_r=None if mae_r is None and r_net == -999 else D(str(round(mae, 4))),
        mfe_r=None if mfe_r is None and r_net == -999 else D(str(round(mfe, 4))),
        resolution=Timeframe.M15,
        features=features,
    )


def _synthetic_edge(n: int = 240, *, seed: int = 7) -> list[SignalOutcome]:
    rng = np.random.default_rng(seed)
    out: list[SignalOutcome] = []
    for i in range(n):
        sig = float(rng.normal())
        noise = float(rng.normal(scale=0.35))
        good = sig > 0.0
        # Negative average overall (-0.15R) unless filtered by the latent feature.
        r = (1.3 if good else -1.6) + noise
        hold = 45.0 if good else 150.0
        mae = -0.25 if good else -1.05
        mfe = 1.65 if good else 0.2
        out.append(
            _outcome(
                i,
                r_net=r,
                mae_r=mae,
                mfe_r=mfe,
                hold_minutes=hold,
                features={
                    "m15.rsi14": 50.0 + 15.0 * sig,
                    "m15.dist_ema50_atr": sig,
                    "m15.close_above_ema200": good,
                    "m15.close": 2000.0 + i,  # raw price: auto-selection must exclude
                    "ctx.session": "LONDON",  # string: excluded
                    "prop.llm_confidence": 99.0,  # proposal feature: excluded
                    "unknown.leak": r,  # unregistered: excluded
                },
            )
        )
    return out


def test_select_feature_names_filters_to_safe_entry_numeric_features() -> None:
    sample = _synthetic_edge(10)
    names = select_feature_names(sample)
    assert names == ("m15.close_above_ema200", "m15.dist_ema50_atr", "m15.rsi14")
    # Explicit override is sorted/preserved as passed and empty input returns empty tuple
    assert select_feature_names([]) == ()
    assert select_feature_names(sample, explicit=["m15.rsi14", "m15.dist_ema50_atr"]) == (
        "m15.rsi14",
        "m15.dist_ema50_atr",
    )


def test_fit_meta_model_and_predict_recovers_signal_and_heads() -> None:
    data = _synthetic_edge(180, seed=11)
    model = fit_meta_model(data, MetaConfig(l2=1.0, min_train_signals=20))
    assert model is not None
    assert model.feature_names == ("m15.close_above_ema200", "m15.dist_ema50_atr", "m15.rsi14")

    hi = model.predict({"m15.rsi14": 75.0, "m15.dist_ema50_atr": 2.0, "m15.close_above_ema200": True})
    lo = model.predict({"m15.rsi14": 25.0, "m15.dist_ema50_atr": -2.0, "m15.close_above_ema200": False})
    assert hi.p_win > lo.p_win
    assert hi.p_win > 0.8
    assert lo.p_win < 0.2
    assert hi.expected_net_r > 0.8
    assert lo.expected_net_r < -0.8
    assert hi.expected_mae_r is not None
    assert lo.expected_mae_r is not None
    assert lo.expected_mae_r < hi.expected_mae_r <= 0.0
    assert hi.expected_mfe_r is not None
    assert lo.expected_mfe_r is not None
    assert hi.expected_mfe_r > lo.expected_mfe_r >= 0.0
    assert lo.expected_hold_minutes > hi.expected_hold_minutes >= 0.0

    # Missing/non-finite/bool-vs-str values impute safely to training medians without raising
    imputed = model.predict(
        {"m15.rsi14": None, "m15.dist_ema50_atr": float("nan"), "m15.close_above_ema200": "BAD"}
    )
    assert 0.0 <= imputed.p_win <= 1.0


def test_fit_meta_model_edge_cases_constant_missing_single_class_and_empty_excursions() -> None:
    # Insufficient samples or zero usable features -> None
    few = _synthetic_edge(5)
    assert fit_meta_model(few, MetaConfig(min_train_signals=10)) is None
    no_feat = [_outcome(i, r_net=1.0, features={"ctx.session": "ASIA"}) for i in range(25)]
    assert fit_meta_model(no_feat, MetaConfig(min_train_signals=10)) is None

    # All-missing column, constant column, single class (all wins), and missing MAE/MFE
    rows: list[SignalOutcome] = []
    for i in range(30):
        o = _outcome(
            i,
            r_net=1.0,
            features={"m15.rsi14": None, "m15.dist_ema50_atr": 0.5, "m15.ema50_slope_atr": float(i % 3)},
        )
        rows.append(
            SignalOutcome(
                **{
                    **o.__dict__,
                    "mae_r": None,
                    "mfe_r": None,
                }
            )
        )
    model = fit_meta_model(rows, MetaConfig(min_train_signals=10))
    assert model is not None
    pred = model.predict({"m15.rsi14": None, "m15.dist_ema50_atr": 0.5, "m15.ema50_slope_atr": 1.0})
    assert pred.p_win == pytest.approx(1.0)
    assert pred.expected_mae_r is None
    assert pred.expected_mfe_r is None

    # All-loss single class -> p_win == 0.0
    losses = [_outcome(i, r_net=-1.0, features={"m15.dist_ema50_atr": float(i % 4)}) for i in range(25)]
    loss_model = fit_meta_model(losses, MetaConfig(min_train_signals=10))
    assert loss_model is not None
    assert loss_model.predict({"m15.dist_ema50_atr": 1.0}).p_win == pytest.approx(0.0)


def test_fit_meta_model_validates_config_and_handles_sparse_excursion_heads() -> None:
    with pytest.raises(ValueError, match="l2"):
        MetaConfig(l2=0.0)
    with pytest.raises(ValueError, match="min_train_signals"):
        MetaConfig(min_train_signals=1)
    with pytest.raises(ValueError, match="folds"):
        MetaConfig(folds=0)
    with pytest.raises(ValueError, match="embargo"):
        MetaConfig(embargo=timedelta(seconds=-1))

    # Sparse non-None mae_r / mfe_r (< min_train_signals) -> None regression head
    rows: list[SignalOutcome] = []
    for i in range(25):
        o = _outcome(i, r_net=1.0 if i % 2 == 0 else -1.0, features={"m15.dist_ema50_atr": float(i % 5)})
        if i >= 3:
            o = SignalOutcome(**{**o.__dict__, "mae_r": None, "mfe_r": None})
        rows.append(o)
    model = fit_meta_model(rows, MetaConfig(min_train_signals=10))
    assert model is not None
    pred = model.predict({"m15.dist_ema50_atr": 2.0})
    assert pred.expected_mae_r is None
    assert pred.expected_mfe_r is None
    assert isinstance(model, MetaModel)


def test_fit_meta_model_logistic_convergence_cap_and_non_finite_train_values() -> None:
    # Extreme linearly separable data exercises bounded logits / step-size stability
    rows = [
        _outcome(
            i,
            r_net=2.0 if i % 2 == 0 else -2.0,
            features={"m15.dist_ema50_atr": 100.0 if i % 2 == 0 else -100.0},
        )
        for i in range(40)
    ]
    model = fit_meta_model(rows, MetaConfig(l2=1e-4, min_train_signals=10, max_iter=3))
    assert model is not None
    assert model.predict({"m15.dist_ema50_atr": 100.0}).p_win > 0.5
    assert model.predict({"m15.dist_ema50_atr": -100.0}).p_win < 0.5


def test_purged_walk_forward_prevents_boundary_and_embargo_leakage() -> None:
    start = T0
    end = T0 + timedelta(hours=4 * 120)
    cfg = MetaConfig(folds=2, embargo=timedelta(hours=8), min_train_signals=15, l2=1.0)
    # Fold 1 test starts at start + 1/3 * (end - start) = T0 + 160h
    fold1_start = start + (end - start) / 3
    base = _synthetic_edge(120, seed=3)

    # Plant two boundary trades: one exits inside fold 1, one exits inside the 8h embargo window
    overlap = _outcome(
        901,
        r_net=2.0,
        hold_minutes=600.0,  # exits 9h after fold1_start
        entry_offset_hours=(fold1_start - T0).total_seconds() / 3600 - 1.0,
        features={"m15.rsi14": 99.0, "m15.dist_ema50_atr": 10.0, "m15.close_above_ema200": True},
    )
    embargoed = _outcome(
        902,
        r_net=2.0,
        hold_minutes=120.0,  # exits 2h before fold1_start -> inside 8h embargo
        entry_offset_hours=(fold1_start - T0).total_seconds() / 3600 - 4.0,
        features={"m15.rsi14": 99.0, "m15.dist_ema50_atr": 10.0, "m15.close_above_ema200": True},
    )
    poisoned_overlap = SignalOutcome(**{**overlap.__dict__, "r_net": D("-500.0")})
    poisoned_embargo = SignalOutcome(**{**embargoed.__dict__, "r_net": D("500.0")})

    res_a = purged_meta_walk_forward([*base, overlap, embargoed], start=start, end=end, cfg=cfg)
    res_b = purged_meta_walk_forward(
        [*base, poisoned_overlap, poisoned_embargo], start=start, end=end, cfg=cfg
    )

    f1_a = res_a.folds[0]
    f1_b = res_b.folds[0]
    assert f1_a.train_n == f1_b.train_n
    assert f1_a.purged_n >= 2  # planted overlap + embargoed (plus any base trades exiting in the 8h embargo)
    assert f1_a.model is not None
    assert f1_b.model is not None
    # Fold 1 weights must be BIT-FOR-BIT identical despite +/-500R poisoning inside purge/embargo
    assert np.allclose(f1_a.model.win_weights, f1_b.model.win_weights)
    assert np.allclose(f1_a.model.net_r_weights, f1_b.model.net_r_weights)


def test_purged_walk_forward_beats_baseline_on_edge_and_rejects_noise() -> None:
    edge_data = _synthetic_edge(240, seed=7)
    start = T0
    end = T0 + timedelta(hours=4 * 240)
    cfg = MetaConfig(folds=4, embargo=timedelta(hours=4), min_train_signals=20, l2=1.0)

    res1 = purged_meta_walk_forward(edge_data, start=start, end=end, cfg=cfg)
    res2 = purged_meta_walk_forward(edge_data, start=start, end=end, cfg=cfg)
    assert res1.filtered_summary.render() == res2.filtered_summary.render()  # deterministic
    assert res1.baseline_summary.mean < 0.0
    assert res1.filtered_summary.mean > 0.5
    assert res1.filtered_summary.mean > res1.baseline_summary.mean
    assert res1.brier_score is not None
    assert res1.base_rate_brier is not None
    assert res1.brier_score < res1.base_rate_brier
    assert res1.gate.promoted is True
    assert res1.retention > 0.0
    assert "PROMOTE" in res1.gate.render()

    # Pure random outcomes (features independent of r_net) -> gate must NOT promote
    rng = np.random.default_rng(42)
    noise = [
        _outcome(
            i,
            r_net=float(rng.choice([-1.0, 1.0])) - 0.1,
            features={"m15.rsi14": float(rng.normal(50, 10)), "m15.dist_ema50_atr": float(rng.normal())},
        )
        for i in range(240)
    ]
    noise_res = purged_meta_walk_forward(noise, start=start, end=end, cfg=cfg)
    assert noise_res.gate.promoted is False
    assert "HOLD" in noise_res.gate.render()

    # Insufficient training signals in all folds -> model None, no predictions, not promoted
    sparse = _synthetic_edge(10, seed=5)
    sparse_res = purged_meta_walk_forward(
        sparse, start=start, end=T0 + timedelta(hours=40), cfg=MetaConfig(folds=2, min_train_signals=50)
    )
    assert all(f.model is None for f in sparse_res.folds)
    assert sparse_res.brier_score is None
    assert sparse_res.base_rate_brier is None
    assert sparse_res.gate.promoted is False
    assert sparse_res.retention == 0.0


def test_rank_candidates_filters_dedupes_and_respects_max_picks() -> None:
    def _pred(p: float, er: float) -> MetaPrediction:
        return MetaPrediction(p, er, -0.3, 1.5, 60.0)

    cands = [
        ("XAUUSD", "a_low", _pred(0.60, 0.20)),
        ("XAUUSD", "b_high", _pred(0.70, 0.55)),
        ("NAS100.r", "c_neg", _pred(0.80, -0.05)),
        ("NAS100.r", "d_low_p", _pred(0.45, 0.40)),
        ("BTCUSD", "e_tie", _pred(0.65, 0.30)),
        ("GER40", "f_tie_hi_p", _pred(0.75, 0.30)),
    ]
    ranked = rank_candidates(cands, min_expected_net_r=0.0, min_win_prob=0.50, dedupe_by_symbol=True)
    assert [(r.symbol, r.setup_tag) for r in ranked] == [
        ("XAUUSD", "b_high"),
        ("GER40", "f_tie_hi_p"),
        ("BTCUSD", "e_tie"),
    ]
    assert [r.rank for r in ranked] == [1, 2, 3]

    # Without dedupe and with max_picks=2
    no_dedupe = rank_candidates(
        cands, min_expected_net_r=0.0, min_win_prob=0.50, dedupe_by_symbol=False, max_picks=2
    )
    assert [(r.symbol, r.setup_tag) for r in no_dedupe] == [
        ("XAUUSD", "b_high"),
        ("GER40", "f_tie_hi_p"),
    ]


def test_fit_logistic_line_search_backtracks_and_stops_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    from aifund.research import meta_label

    design = np.array([[1.0, -2.0], [1.0, -1.0], [1.0, 1.0], [1.0, 2.0]], dtype=np.float64)
    y = np.array([0.0, 0.0, 1.0, 1.0], dtype=np.float64)

    # First real step decreases loss (and with tiny l2 converges cleanly)
    w = meta_label._fit_logistic(design, y, l2=1e-6, max_iter=30, tol=1e-9)
    assert w[1] > 0.0

    # If the objective refuses to improve for every candidate step, line search exits safely at w = 0
    monkeypatch.setattr(
        meta_label,
        "_logistic_loss",
        lambda _d, _y, w_vec, _r: 0.0 if np.all(w_vec == 0) else 1e9,
    )
    w_zero = meta_label._fit_logistic(design, y, l2=1.0, max_iter=5, tol=1e-9)
    assert np.all(w_zero == 0.0)
