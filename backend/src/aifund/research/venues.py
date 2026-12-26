"""Broker/venue execution economics comparison (roadmap 13.1, docs/09).

Re-prices a fixed set of ``SignalOutcome``s across retail, raw-spread ECN, futures, or exchange fee
schedules so thin intraday strategies are judged against honest execution economics.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from aifund.domain.market import SymbolSpec
from aifund.research.signals import CostModel, SignalOutcome
from aifund.stats import Summary, summarize


@dataclass(frozen=True)
class VenueProfile:
    name: str
    spread_points: int
    commission_per_lot: Decimal = Decimal(0)
    slippage_points: int = 0

    def __post_init__(self) -> None:
        if self.spread_points < 0 or self.commission_per_lot < 0 or self.slippage_points < 0:
            raise ValueError("venue costs must be non-negative")


@dataclass(frozen=True)
class VenueResult:
    name: str
    summary: Summary
    cost_drag_r: float  # mean (base r_gross - adjusted r_net) in R
    viable: bool  # n > 0, mean > 0, and ci_low > 0


@dataclass(frozen=True)
class VenueComparison:
    results: tuple[VenueResult, ...]
    best_venue: str | None

    def render(self) -> str:
        return "\n".join(
            f"{r.name}: {r.summary.render()} | drag={r.cost_drag_r:+.3f}R "
            f"viable={'yes' if r.viable else 'no'}"
            for r in self.results
        )


def compare_venues(
    outcomes: Sequence[SignalOutcome],
    spec: SymbolSpec,
    venues: Sequence[VenueProfile],
    *,
    base_spread_points: int = 0,
    seed: int = 0,
) -> VenueComparison:
    """Re-price ``outcomes`` under each venue's spread, commission, and slippage schedule.

    Applies spread deltas linearly post-hoc against ``sl_distance`` (does not re-simulate intrabar
    stop/target touches under a wider spread).
    """
    if not venues:
        raise ValueError("need at least one venue")
    for o in outcomes:
        if o.sl_distance <= 0:
            raise ValueError(f"outcome sl_distance must be > 0, got {o.sl_distance}")
    results: list[VenueResult] = []
    for venue in venues:
        costs = CostModel(commission_per_lot=venue.commission_per_lot, slippage_points=venue.slippage_points)
        spread_delta = spec.point * (venue.spread_points - base_spread_points)
        adjusted: list[float] = []
        drags: list[float] = []
        for o in outcomes:
            total_extra = float(spread_delta + costs.cost_price(spec, o.exit_reason))
            drag = total_extra / float(o.sl_distance)
            gross = float(o.r_gross)
            adjusted.append(gross - drag)
            drags.append(drag)
        s = summarize(adjusted, times=[o.entry_time for o in outcomes], seed=seed)
        drag_mean = sum(drags) / len(drags) if drags else 0.0
        viable = s.n > 0 and s.mean > 0.0 and s.ci_low is not None and s.ci_low > 0.0
        results.append(VenueResult(name=venue.name, summary=s, cost_drag_r=drag_mean, viable=viable))
    best = max(results, key=lambda r: r.summary.mean).name if outcomes else None
    return VenueComparison(results=tuple(results), best_venue=best)
