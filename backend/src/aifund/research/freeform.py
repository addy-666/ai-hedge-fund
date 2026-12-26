"""Offline cluster distillation for SHADOW_FREEFORM exploratory outcomes (roadmap 13.8).

Summarizes completed virtual trades proposed by ``analyst_open_v1+`` (grouped by ``setup_tag`` and
direction) into ranked ``FreeformCluster`` records and concise notes suitable for
``ResearchBrief.diagnostics_notes``. Read-only and purely descriptive: clusters never auto-promote to live
trading without going through the deterministic research loop.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from aifund.domain.trade import FreeformOutcome

__all__ = [
    "FreeformCluster",
    "FreeformOutcome",
    "cluster_notes",
    "summarize_freeform_clusters",
]


@dataclass(frozen=True)
class FreeformCluster:
    setup_tag: str
    direction: str
    count: int
    wins: int
    win_rate: float
    mean_r: float
    profit_factor: float | None  # None when gross_loss == 0
    top_regime: str | None
    top_session: str | None


def _most_common(values: Sequence[str | None]) -> str | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    return Counter(present).most_common(1)[0][0]


def summarize_freeform_clusters(
    outcomes: Sequence[FreeformOutcome],
    *,
    min_count: int = 5,
) -> list[FreeformCluster]:
    """Group closed SHADOW_FREEFORM outcomes by ``(setup_tag, direction)`` and rank by ``mean_r``."""
    groups: dict[tuple[str, str], list[FreeformOutcome]] = defaultdict(list)
    for outcome in outcomes:
        groups[(outcome.setup_tag, outcome.direction)].append(outcome)

    clusters: list[FreeformCluster] = []
    for (tag, direction), rows in groups.items():
        count = len(rows)
        if count < min_count:
            continue
        r_values = [r.r_multiple for r in rows]
        wins = sum(1 for r in r_values if r > 0)
        gross_win = sum((r for r in r_values if r > 0), Decimal(0))
        gross_loss = -sum((r for r in r_values if r < 0), Decimal(0))
        mean_r = float(sum(r_values, Decimal(0)) / count)
        pf = float(gross_win / gross_loss) if gross_loss > 0 else None
        clusters.append(
            FreeformCluster(
                setup_tag=tag,
                direction=direction,
                count=count,
                wins=wins,
                win_rate=wins / count,
                mean_r=mean_r,
                profit_factor=pf,
                top_regime=_most_common([r.regime for r in rows]),
                top_session=_most_common([r.session for r in rows]),
            )
        )
    clusters.sort(key=lambda c: (-c.mean_r, -c.count, c.setup_tag, c.direction))
    return clusters


def cluster_notes(
    outcomes: Sequence[FreeformOutcome],
    *,
    min_count: int = 5,
    limit: int = 10,
) -> list[str]:
    """Format top ``SHADOW_FREEFORM`` clusters as concise lines for ``ResearchBrief.diagnostics_notes``."""
    notes: list[str] = []
    for c in summarize_freeform_clusters(outcomes, min_count=min_count)[:limit]:
        pf_text = "inf" if c.profit_factor is None else f"{c.profit_factor:.2f}"
        ctx_parts = [
            *([] if c.top_regime is None else [f"regime={c.top_regime}"]),
            *([] if c.top_session is None else [f"session={c.top_session}"]),
        ]
        ctx = f" ({', '.join(ctx_parts)})" if ctx_parts else ""
        notes.append(
            f"freeform {c.setup_tag} {c.direction}: n={c.count} "
            f"mean_r={c.mean_r:+.3f} win={c.win_rate:.0%} pf={pf_text}{ctx}"
        )
    return notes
