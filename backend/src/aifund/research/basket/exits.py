"""Deterministic exit upgrades tested in research before live promotion (roadmap 12.5, docs/09 §3.3).

Extends the basket simulator (``research/basket/harness.py``) with three strictly causal exit policies:
- **partial TP** (``partial_tp_r``, ``partial_tp_fraction``, ``move_sl_to_be_after_partial``): books a slice
  at ``+partial_tp_r`` after the SL-first check; when moving to break-even, the tightened stop takes effect
  starting on the *next* bar so no intrabar pullback sequence is guessed;
- **swing-structure trail** (``swing_side``, ``swing_buffer_r``): tightens the stop using confirmed fractal
  swings (``market/indicators.confirmed_swings``) from closed bars ``<= i - 1`` only, never loosening and
  never placing a stop on the wrong side of the current bar's open;
- **setup-invalidation close** (``invalidation_r``): closes at bar ``i``'s open when closed bar ``i - 1``
  finished adversely beyond ``invalidation_r × initial_stop_distance`` (``CloseReason.ENGINE``).

``evaluate_exit_policies`` runs anchored walk-forward comparisons against ``BASELINE_EXIT``. Money-path
``risk/position_manager.py`` is only updated for policies that pass real-data walk-forward validation.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from aifund.domain.enums import CloseReason, Side
from aifund.domain.market import SymbolSpec
from aifund.market.indicators import confirmed_swings
from aifund.research.basket import harness
from aifund.research.basket.candles import Candles, day_of, utc
from aifund.research.diagnostics import DiagnosticsReport, evaluate_diagnostics
from aifund.research.signals import CostModel
from aifund.research.walkforward import walk_forward
from aifund.stats import Summary, summarize


@dataclass(frozen=True)
class ExitPolicy:
    """Declarative deterministic exit overlay on top of a strategy's base SL/TP/time-stop rules."""

    name: str
    partial_tp_r: float | None = None
    partial_tp_fraction: float = 0.5
    move_sl_to_be_after_partial: bool = True
    swing_side: int | None = None
    swing_buffer_r: float = 0.0
    invalidation_r: float | None = None

    def __post_init__(self) -> None:
        if self.partial_tp_r is not None and self.partial_tp_r <= 0.0:
            raise ValueError(f"partial_tp_r must be > 0, got {self.partial_tp_r}")
        if not 0.0 < self.partial_tp_fraction < 1.0:
            raise ValueError(f"partial_tp_fraction must be in (0, 1), got {self.partial_tp_fraction}")
        if self.swing_side is not None and self.swing_side < 1:
            raise ValueError(f"swing_side must be >= 1, got {self.swing_side}")
        if self.swing_buffer_r < 0.0:
            raise ValueError(f"swing_buffer_r must be >= 0, got {self.swing_buffer_r}")
        if self.invalidation_r is not None and self.invalidation_r <= 0.0:
            raise ValueError(f"invalidation_r must be > 0, got {self.invalidation_r}")


BASELINE_EXIT = ExitPolicy(name="baseline")


@dataclass(frozen=True)
class ExitTrade:
    trade: harness.Trade
    policy_name: str
    partial_filled: bool = False
    partial_minute: int | None = None
    partial_price: float | None = None
    partial_r: float | None = None


@dataclass(frozen=True)
class ExitPolicyEvaluation:
    name: str
    summary: Summary
    diagnostics: DiagnosticsReport
    uplift_vs_baseline: float
    pair_wf_mean: float
    positive_fold_share: float
    validated: bool


@dataclass(frozen=True)
class ExitComparison:
    baseline_summary: Summary
    baseline_diagnostics: DiagnosticsReport
    candidates: tuple[ExitPolicyEvaluation, ...]
    promoted: tuple[str, ...]

    def render(self) -> str:
        lines = [f"baseline: {self.baseline_summary.render()} | {self.baseline_diagnostics.render()}"]
        for c in self.candidates:
            tag = "VALIDATED" if c.validated else "REJECTED"
            lines.append(
                f"  [{tag}] {c.name}: {c.summary.render()} | uplift={c.uplift_vs_baseline:+.3f}R "
                f"wf={c.pair_wf_mean:+.3f}R pos_folds={c.positive_fold_share:.0%}"
            )
        return "\n".join(lines)


def _blended_trade(
    sig: harness.Signal,
    t0: int,
    entry: float,
    dist: float,
    t1: int,
    price: float,
    reason: CloseReason,
    worst: float,
    best: float,
    policy: ExitPolicy,
    partial_filled: bool,
    partial_minute: int | None,
    partial_price: float | None,
) -> ExitTrade:
    rem_r = sig.sign * (price - entry) / dist
    partial_r = policy.partial_tp_r if partial_filled and policy.partial_tp_r is not None else None
    r = (
        rem_r
        if partial_r is None
        else policy.partial_tp_fraction * partial_r + (1.0 - policy.partial_tp_fraction) * rem_r
    )
    return ExitTrade(
        trade=harness.Trade(sig, t0, entry, dist, t1, price, reason, r, worst, best),
        policy_name=policy.name,
        partial_filled=partial_filled,
        partial_minute=partial_minute,
        partial_price=partial_price,
        partial_r=partial_r,
    )


def _update_closed_bar_stop(
    sig: harness.Signal,
    sl: float,
    entry: float,
    dist: float,
    bar_open: float,
    bar_spread: float,
    prev_spread: float,
    pending_be: bool,
    swing_high: float | None,
    swing_low: float | None,
    buffer_r: float,
) -> float:
    buy = sig.side is Side.BUY
    if pending_be:
        sl = max(sl, entry) if buy else min(sl, entry)
    if buy and swing_low is not None and np.isfinite(swing_low):
        cand = swing_low - buffer_r * dist
        if cand > sl and cand < bar_open:
            sl = cand
    elif not buy and swing_high is not None and np.isfinite(swing_high):
        cand = swing_high + prev_spread + buffer_r * dist
        if cand < sl and cand > bar_open + bar_spread:
            sl = cand
    return sl


def simulate_with_exit(
    sig: harness.Signal,
    path: Candles,
    policy: ExitPolicy,
    *,
    until: int | None = None,
    _swings: tuple[np.ndarray, np.ndarray] | None = None,
) -> ExitTrade | harness.Skip:
    """Simulate one signal under ``policy`` with strictly closed-bar causal exit updates."""
    start = path.first_open_at_or_after(sig.decided_at)
    filled = harness._fill(sig, path, start, until)
    if isinstance(filled, harness.Skip):
        return filled
    i0, entry = filled
    dist: float | harness.Skip
    if sig.pending and sig.stop_level is not None:
        raw = sig.sign * (entry - sig.stop_level)
        dist = raw if raw > 0 else harness.Skip.BAD_STOP
    else:
        dist = harness._stop_distance(sig, entry)
    if isinstance(dist, harness.Skip):
        return dist
    sl = entry - sig.sign * dist
    if sig.take_profit_level is not None:
        tp: float | None = sig.take_profit_level
        if sig.sign * (sig.take_profit_level - entry) <= 0:
            return harness.Skip.BAD_TARGET
    elif sig.take_profit_r is not None:
        tp = entry + sig.sign * sig.take_profit_r * dist
    else:
        tp = None

    t0 = int(path.t[i0])
    ends = [r.next_after(t0) for r in sig.flats]
    if sig.max_hold is not None:
        ends.append(t0 + sig.max_hold)
    expires = min(ends) if ends else None
    timed = sig.max_hold is not None and expires == t0 + sig.max_hold
    hold_reason = CloseReason.TIME_STOP if timed else CloseReason.FLATTEN

    sh_arr: np.ndarray[tuple[int, ...], np.dtype[np.float64]] | None = None
    sl_arr: np.ndarray[tuple[int, ...], np.dtype[np.float64]] | None = None
    if policy.swing_side is not None:
        sh_arr, sl_arr = (
            _swings if _swings is not None else confirmed_swings(path.h, path.low, side=policy.swing_side)
        )

    partial_level = entry + sig.sign * policy.partial_tp_r * dist if policy.partial_tp_r is not None else None
    partial_filled = False
    partial_minute: int | None = None
    partial_price: float | None = None
    pending_be = False
    buy = sig.side is Side.BUY
    worst = best = 0.0

    for i in range(i0, len(path)):
        o, h, lo, sp = float(path.o[i]), float(path.h[i]), float(path.low[i]), float(path.spread[i])
        if i > i0:
            prev_c = float(path.c[i - 1])
            prev_sp = float(path.spread[i - 1])
            if policy.invalidation_r is not None:
                prev_mark = prev_c if buy else prev_c + prev_sp
                if sig.sign * (prev_mark - entry) <= -policy.invalidation_r * dist:
                    exit_px = o if buy else o + sp
                    return _blended_trade(
                        sig, t0, entry, dist, int(path.t[i]), exit_px, CloseReason.ENGINE,
                        worst, best, policy, partial_filled, partial_minute, partial_price,
                    )  # fmt: skip
            sl = _update_closed_bar_stop(
                sig,
                sl,
                entry,
                dist,
                o,
                sp,
                prev_sp,
                pending_be,
                float(sh_arr[i - 1]) if sh_arr is not None else None,
                float(sl_arr[i - 1]) if sl_arr is not None else None,
                policy.swing_buffer_r,
            )
            pending_be = False

        if expires is not None and path.t[i] >= expires:
            price = o if buy else o + sp
            return _blended_trade(
                sig, t0, entry, dist, int(path.t[i]), price, hold_reason,
                worst, best, policy, partial_filled, partial_minute, partial_price,
            )  # fmt: skip

        can_take_target = not (i == i0 and sig.pending)
        target = tp if can_take_target else None
        hit_sl = harness._bid_ask_exit(sig.side, sl, None, o, h, lo, sp)
        adverse = lo if buy else h + sp
        favour = h if buy else lo + sp
        worst = min(worst, sig.sign * (adverse - entry) / dist)
        best = max(best, sig.sign * (favour - entry) / dist)
        if hit_sl is not None:
            reason, price = hit_sl
            return _blended_trade(
                sig, t0, entry, dist, int(path.t[i]), price, reason,
                max(worst, -1.0), best, policy, partial_filled, partial_minute, partial_price,
            )  # fmt: skip

        if partial_level is not None and not partial_filled and can_take_target:
            reached = h >= partial_level if buy else lo + sp <= partial_level
            if reached:
                partial_filled = True
                partial_minute = int(path.t[i])
                partial_price = partial_level
                pending_be = policy.move_sl_to_be_after_partial

        hit_tp = harness._bid_ask_exit(sig.side, sl, target, o, h, lo, sp)
        if hit_tp is not None:
            reason, price = hit_tp
            return _blended_trade(
                sig, t0, entry, dist, int(path.t[i]), price, reason,
                max(worst, -1.0), best, policy, partial_filled, partial_minute, partial_price,
            )  # fmt: skip

    return harness.Skip.OPEN_AT_END


def run_exit_policy(
    signals: Sequence[harness.Signal],
    path: Candles,
    policy: ExitPolicy,
    *,
    symbol: str,
    start: int,
    end: int,
    max_trades_per_day: int | None = None,
) -> tuple[harness.BasketResult, list[ExitTrade]]:
    """Play signals in ``[start, end)`` under ``policy``, one position at a time."""
    chosen = sorted((s for s in signals if start <= s.decided_at < end), key=lambda s: s.decided_at)
    result = harness.BasketResult(symbol=symbol, resolution=path.tf, signals=len(chosen))
    exit_trades: list[ExitTrade] = []
    swings = confirmed_swings(path.h, path.low, side=policy.swing_side) if policy.swing_side else None
    busy_until = -1
    per_day: Counter[int] = Counter()
    for k, sig in enumerate(chosen):
        if sig.decided_at < busy_until:
            result.skipped[harness.Skip.BUSY] += 1
            continue
        if max_trades_per_day is not None and per_day[day_of(sig.decided_at)] >= max_trades_per_day:
            result.skipped[harness.Skip.DAILY_CAP] += 1
            continue
        nxt = chosen[k + 1].decided_at if k + 1 < len(chosen) else None
        out = simulate_with_exit(sig, path, policy, until=nxt if sig.pending else None, _swings=swings)
        if isinstance(out, harness.Skip):
            result.skipped[out] += 1
            continue
        per_day[day_of(out.trade.entry_minute)] += 1
        result.trades.append(out.trade)
        exit_trades.append(out)
        busy_until = out.trade.exit_minute
    return result, exit_trades


def evaluate_exit_policies(
    signals: Sequence[harness.Signal],
    path: Candles,
    policies: Sequence[ExitPolicy],
    *,
    symbol: str,
    start: int,
    end: int,
    spec: SymbolSpec,
    costs: CostModel,
    offset_minutes: int,
    detector: str,
    folds: int = 4,
    min_train_signals: int = 30,
    seed: int = 0,
    max_trades_per_day: int | None = None,
) -> ExitComparison:
    """Compare candidate exit policies against ``baseline`` via anchored walk-forward."""
    if not policies:
        raise ValueError("need at least one exit policy")
    names = [p.name for p in policies]
    if len(set(names)) != len(names):
        raise ValueError("duplicate exit policy names")
    if BASELINE_EXIT.name not in names:
        raise ValueError("policies must include 'baseline'")

    outcome_map = {}
    summary_map: dict[str, Summary] = {}
    diag_map: dict[str, DiagnosticsReport] = {}
    for pol in policies:
        res, _ = run_exit_policy(
            signals, path, pol, symbol=symbol, start=start, end=end, max_trades_per_day=max_trades_per_day
        )
        outs = harness.outcomes(res, spec=spec, costs=costs, offset_minutes=offset_minutes, detector=detector)
        outcome_map[pol.name] = outs
        r_vals = [o.r_net for o in outs]
        t_vals = [o.entry_time for o in outs]
        summary_map[pol.name] = summarize(r_vals, times=t_vals, seed=seed)
        diag_map[pol.name] = evaluate_diagnostics(r_vals, times=t_vals, seed=seed)

    base_name = BASELINE_EXIT.name
    base_summary = summary_map[base_name]
    base_diag = diag_map[base_name]
    start_utc, end_utc = utc(start, offset_minutes), utc(end, offset_minutes)
    evals: list[ExitPolicyEvaluation] = []
    promoted: list[str] = []
    for pol in policies:
        if pol.name == base_name:
            continue
        pair_wf = walk_forward(
            {base_name: outcome_map[base_name], pol.name: outcome_map[pol.name]},
            start=start_utc,
            end=end_utc,
            folds=folds,
            min_train_signals=min_train_signals,
            seed=seed,
        )
        s = summary_map[pol.name]
        uplift = s.mean - base_summary.mean
        ok = s.n >= min_train_signals and uplift > 0.0 and s.mean > 0.0 and pair_wf.positive_fold_share >= 0.5
        if ok:
            promoted.append(pol.name)
        evals.append(
            ExitPolicyEvaluation(
                name=pol.name,
                summary=s,
                diagnostics=diag_map[pol.name],
                uplift_vs_baseline=uplift,
                pair_wf_mean=pair_wf.summary.mean,
                positive_fold_share=pair_wf.positive_fold_share,
                validated=ok,
            )
        )
    return ExitComparison(base_summary, base_diag, tuple(evals), tuple(promoted))
