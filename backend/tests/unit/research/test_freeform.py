"""Tests for freeform shadow cluster distillation (roadmap 13.8)."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from aifund.research.freeform import (
    FreeformCluster,
    FreeformOutcome,
    cluster_notes,
    summarize_freeform_clusters,
)


def _outcome(
    tag: str,
    direction: str,
    r: str,
    *,
    symbol: str = "XAUUSD",
    regime: str | None = "TREND",
    session: str | None = "LONDON",
) -> FreeformOutcome:
    return FreeformOutcome(
        setup_tag=tag,
        direction=direction,
        symbol=symbol,
        r_multiple=D(r),
        regime=regime,
        session=session,
    )


def test_summarize_groups_and_ranks_clusters() -> None:
    outcomes = [
        _outcome("vwap_reclaim", "LONG", "2.0"),
        _outcome("vwap_reclaim", "LONG", "1.5"),
        _outcome("vwap_reclaim", "LONG", "-1.0"),
        _outcome("range_fade", "SHORT", "-1.0", regime="RANGE", session="ASIA"),
        _outcome("range_fade", "SHORT", "-1.0", regime="RANGE", session="ASIA"),
        _outcome("range_fade", "SHORT", "0.5", regime="RANGE", session="ASIA"),
        _outcome("tiny_tag", "LONG", "5.0"),
    ]
    clusters = summarize_freeform_clusters(outcomes, min_count=3)
    assert [c.setup_tag for c in clusters] == ["vwap_reclaim", "range_fade"]
    top = clusters[0]
    assert isinstance(top, FreeformCluster)
    assert (top.direction, top.count, top.wins) == ("LONG", 3, 2)
    assert top.mean_r == pytest.approx(2.5 / 3)
    assert top.win_rate == pytest.approx(2 / 3)
    assert top.profit_factor == pytest.approx(3.5)
    assert top.top_regime == "TREND"
    assert top.top_session == "LONDON"

    loser = clusters[1]
    assert (loser.direction, loser.count, loser.wins) == ("SHORT", 3, 1)
    assert loser.profit_factor == pytest.approx(0.25)


def test_profit_factor_is_none_when_no_losses_and_empty_inputs() -> None:
    assert summarize_freeform_clusters([], min_count=1) == []
    winners = [
        _outcome("only_wins", "LONG", "1.0", regime=None, session=None),
        _outcome("only_wins", "LONG", "2.0", regime=None, session=None),
    ]
    (cluster,) = summarize_freeform_clusters(winners, min_count=2)
    assert cluster.profit_factor is None
    assert cluster.top_regime is None
    assert cluster.top_session is None

    flat = [_outcome("scratch", "SHORT", "0.0")]
    (scratch,) = summarize_freeform_clusters(flat, min_count=1)
    assert scratch.profit_factor is None
    assert scratch.win_rate == 0.0


def test_cluster_notes_formats_concise_researcher_lines() -> None:
    notes = cluster_notes(
        [
            _outcome("vwap_reclaim", "LONG", "2.0"),
            _outcome("vwap_reclaim", "LONG", "-1.0"),
            _outcome("all_wins", "SHORT", "1.5", regime=None, session=None),
        ],
        min_count=1,
        limit=2,
    )
    assert len(notes) == 2
    assert "all_wins SHORT" in notes[0]
    assert "pf=inf" in notes[0]
    assert "vwap_reclaim LONG" in notes[1]
    assert "pf=2.00" in notes[1]
    assert "regime=TREND" in notes[1]
    assert "session=LONDON" in notes[1]
    assert cluster_notes([_outcome("rare", "LONG", "1.0")], min_count=3) == []
