"""Counterfactual exit-replay harness (inspired by MQL5 ExitReplay). Research only.

Takes a set of FIXED recorded entries (``EntryRecord``) and replays them on a ``Candles`` path under
alternative exit rules — break-even, tighten-only trailing stop, partial close, Donchian exit channel, or
time stop — all measured in R (where ``1R = original stop_distance`` so symbols and sizes compare directly).

Guardrails (always enforced):
- **Control run** (``verify_control``): replays entries with their original stop/target/exit time and reports
  the share reproducing the recorded R within ``control_tol_r`` (default 0.05R) and mean ``|ΔR|``.
- **Open positions at end of path** are marked to the last bar's close (never dropped), so wide stops cannot
  look artificially good by hiding unfinished losses.
- **Held-out tail split** (``holdout_fraction``, default 0.25): paired deltas (``new_r - original_r``) are
  summarized separately on the prefix and the newest held-out tail.
- **Strictly causal:** break-even, trailing stop, and Donchian exit checks are computed from a bar's close
  and take effect starting on the NEXT bar; SL always beats TP/partial when one bar touches both.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from aifund.domain.enums import CloseReason, Side
from aifund.research.basket.candles import Candles
from aifund.research.basket.harness import _bid_ask_exit
from aifund.stats import Summary, summarize


@dataclass(frozen=True)
class EntryRecord:
    """One recorded entry to replay under alternative exits."""

    entry_minute: int
    side: Side
    entry_price: float
    stop_distance: float  # > 0; defines 1R
    original_r: float
    original_exit_minute: int | None = None
    original_tp_distance: float | None = None
    original_exit_reason: CloseReason | None = None
    symbol: str = ""


@dataclass(frozen=True)
class ExitRule:
    """Alternative exit rules evaluated strictly in R (``1R = EntryRecord.stop_distance``)."""

    name: str
    stop_r: float = 1.0
    tp_r: float | None = None
    break_even_at_r: float | None = None
    trail_r: float | None = None
    partial_at_r: float | None = None
    partial_fraction: float = 0.5
    donchian_exit_bars: int | None = None
    max_hold_minutes: int | None = None

    def __post_init__(self) -> None:
        if self.stop_r <= 0:
            raise ValueError(f"stop_r must be > 0, got {self.stop_r}")
        if self.partial_at_r is not None and not 0.0 < self.partial_fraction < 1.0:
            raise ValueError(f"partial_fraction must be in (0, 1), got {self.partial_fraction}")
        if self.donchian_exit_bars is not None and self.donchian_exit_bars < 1:
            raise ValueError(f"donchian_exit_bars must be >= 1, got {self.donchian_exit_bars}")


@dataclass(frozen=True)
class ReplayedExit:
    entry: EntryRecord
    exit_minute: int
    exit_reason: CloseReason
    r: float
    open_at_end: bool
    partial_taken: bool


@dataclass(frozen=True)
class ControlResult:
    n: int
    matched: int
    match_rate: float
    mean_abs_diff_r: float
    ok: bool


@dataclass(frozen=True)
class ExitComparison:
    rule: ExitRule
    exits: list[ReplayedExit]
    open_at_end: int
    original_summary: Summary
    new_summary: Summary
    delta_in_sample: Summary
    delta_holdout: Summary
    control: ControlResult


def replay_entry(entry: EntryRecord, path: Candles, rule: ExitRule) -> ReplayedExit | None:
    """Replay one fixed entry on ``path`` under ``rule`` (None when no bar covers the entry)."""
    if entry.stop_distance <= 0 or len(path) == 0:
        return None
    i0 = path.first_open_at_or_after(entry.entry_minute)
    if i0 >= len(path):
        return None
    sign = 1 if entry.side is Side.BUY else -1
    dist = entry.stop_distance
    sl = entry.entry_price - sign * rule.stop_r * dist
    tp = None if rule.tp_r is None else entry.entry_price + sign * rule.tp_r * dist
    partial_price = None if rule.partial_at_r is None else entry.entry_price + sign * rule.partial_at_r * dist
    trail_dist = None if rule.trail_r is None else rule.trail_r * dist
    be_trigger = None if rule.break_even_at_r is None else rule.break_even_at_r * dist
    expires = None if rule.max_hold_minutes is None else entry.entry_minute + rule.max_hold_minutes

    remaining = 1.0
    realized_r = 0.0
    partial_taken = False
    donchian_pending = False

    for i in range(i0, len(path)):
        o = float(path.o[i])
        h = float(path.h[i])
        lo = float(path.low[i])
        c = float(path.c[i])
        sp = float(path.spread[i])
        bar_t = int(path.t[i])

        if expires is not None and bar_t >= expires:
            px = o if entry.side is Side.BUY else o + sp
            realized_r += remaining * sign * (px - entry.entry_price) / dist
            return ReplayedExit(entry, bar_t, CloseReason.TIME_STOP, realized_r, False, partial_taken)
        if donchian_pending:
            px = o if entry.side is Side.BUY else o + sp
            realized_r += remaining * sign * (px - entry.entry_price) / dist
            return ReplayedExit(entry, bar_t, CloseReason.ENGINE, realized_r, False, partial_taken)

        hit = _bid_ask_exit(entry.side, sl, tp, o, h, lo, sp)
        if hit is not None and hit[0] is CloseReason.SL:
            realized_r += remaining * sign * (hit[1] - entry.entry_price) / dist
            return ReplayedExit(entry, bar_t, CloseReason.SL, realized_r, False, partial_taken)

        if partial_price is not None and not partial_taken:
            touched = h >= partial_price if entry.side is Side.BUY else lo + sp <= partial_price
            if touched:
                realized_r += rule.partial_fraction * sign * (partial_price - entry.entry_price) / dist
                remaining -= rule.partial_fraction
                partial_taken = True

        if hit is not None:  # TP (SL was checked above so SL always wins ties)
            realized_r += remaining * sign * (hit[1] - entry.entry_price) / dist
            return ReplayedExit(entry, bar_t, CloseReason.TP, realized_r, False, partial_taken)

        # Causal updates from bar i's close (effective from bar i+1 onward)
        if be_trigger is not None:
            fav = h if entry.side is Side.BUY else lo + sp
            if sign * (fav - entry.entry_price) >= be_trigger:
                sl = max(sl, entry.entry_price) if entry.side is Side.BUY else min(sl, entry.entry_price)
        if trail_dist is not None:
            cand = c - trail_dist if entry.side is Side.BUY else c + sp + trail_dist
            sl = max(sl, cand) if entry.side is Side.BUY else min(sl, cand)
        if rule.donchian_exit_bars is not None and i >= rule.donchian_exit_bars:
            n = rule.donchian_exit_bars
            if entry.side is Side.BUY:
                donchian_pending = c < float(path.low[i - n : i].min())
            else:
                donchian_pending = c > float(path.h[i - n : i].max())

    # Still open at end of path: mark to last bar close (never drop)
    last_sp = float(path.spread[-1])
    last_px = float(path.c[-1]) if entry.side is Side.BUY else float(path.c[-1]) + last_sp
    realized_r += remaining * sign * (last_px - entry.entry_price) / dist
    return ReplayedExit(entry, int(path.t[-1]), CloseReason.TIME_STOP, realized_r, True, partial_taken)


def verify_control(
    entries: Sequence[EntryRecord],
    path: Candles,
    *,
    tol_r: float = 0.05,
    min_match_rate: float = 0.95,
) -> ControlResult:
    """Replay entries with their original stop/TP/exit time to check path fidelity before comparing exits."""
    diffs: list[float] = []
    matched = 0
    for e in entries:
        tp_r = None if e.original_tp_distance is None else e.original_tp_distance / e.stop_distance
        is_timed = e.original_exit_reason in (CloseReason.TIME_STOP, CloseReason.FLATTEN)
        max_hold = (
            max(0, e.original_exit_minute - e.entry_minute)
            if is_timed and e.original_exit_minute is not None
            else None
        )
        rule = ExitRule(name="control", stop_r=1.0, tp_r=tp_r, max_hold_minutes=max_hold)
        out = replay_entry(e, path, rule)
        if out is None:
            continue
        diff = abs(out.r - e.original_r)
        diffs.append(diff)
        if diff <= tol_r:
            matched += 1
    n = len(diffs)
    if n == 0:
        return ControlResult(0, 0, 0.0, 0.0, False)
    rate = matched / n
    mean_diff = sum(diffs) / n
    return ControlResult(n, matched, rate, mean_diff, rate >= min_match_rate)


def compare_exit(
    entries: Sequence[EntryRecord],
    path: Candles,
    rule: ExitRule,
    *,
    holdout_fraction: float = 0.25,
    tol_r: float = 0.05,
    min_match_rate: float = 0.95,
) -> ExitComparison:
    """Compare ``rule`` against the recorded original exits with control run and held-out tail split."""
    ordered = sorted(entries, key=lambda e: e.entry_minute)
    control = verify_control(ordered, path, tol_r=tol_r, min_match_rate=min_match_rate)
    exits = [out for e in ordered if (out := replay_entry(e, path, rule)) is not None]
    orig_rs = [x.entry.original_r for x in exits]
    new_rs = [x.r for x in exits]
    deltas = [n - o for o, n in zip(orig_rs, new_rs, strict=True)]
    split = int(len(deltas) * (1.0 - holdout_fraction))
    return ExitComparison(
        rule=rule,
        exits=exits,
        open_at_end=sum(1 for x in exits if x.open_at_end),
        original_summary=summarize(orig_rs),
        new_summary=summarize(new_rs),
        delta_in_sample=summarize(deltas[:split]),
        delta_holdout=summarize(deltas[split:]),
        control=control,
    )
