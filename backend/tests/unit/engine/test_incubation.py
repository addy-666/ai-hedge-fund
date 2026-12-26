"""Tests for autonomous E1 -> SHADOW_E2 incubation pipeline and human approval gate (roadmap 13.3)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from aifund.engine.incubation import (
    IncubationConfig,
    IncubationStatus,
    IncubationStore,
    approve_for_live,
    enroll_e1_survivor,
    evaluate_e2,
    record_shadow_outcome,
    reject_candidate,
)

T0 = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def test_incubation_lifecycle_enforces_e2_and_human_gate(tmp_path: Path) -> None:
    cfg = IncubationConfig(min_forward_signals=5, min_forward_mean_r=0.05, min_ci_low_r=0.0)
    rec = enroll_e1_survivor("H-001", "gold_break", "e1_H-001.json", T0)
    assert rec.status is IncubationStatus.SHADOW_E2

    # Cannot approve before E2 passes
    with pytest.raises(ValueError, match="E2_PASSED"):
        approve_for_live(rec, "ops", T0)

    # Not enough shadow outcomes yet -> stays SHADOW_E2
    rec = record_shadow_outcome(rec, 0.5)
    rec = record_shadow_outcome(rec, 0.4)
    ev_wait = evaluate_e2(rec, cfg)
    assert ev_wait.record.status is IncubationStatus.SHADOW_E2
    assert ev_wait.notify_operator is False

    # Complete 5 positive shadow trades -> E2_PASSED + alert flag
    for val in (0.6, 0.3, 0.5):
        rec = record_shadow_outcome(rec, val)
    ev_pass = evaluate_e2(rec, cfg)
    assert ev_pass.record.status is IncubationStatus.E2_PASSED
    assert ev_pass.notify_operator is True

    # Cannot append shadow outcomes once out of SHADOW_E2
    with pytest.raises(ValueError, match="SHADOW_E2"):
        record_shadow_outcome(ev_pass.record, 0.2)

    # Operator approval requires non-empty name
    with pytest.raises(ValueError, match="operator"):
        approve_for_live(ev_pass.record, "  ", T0)

    approved = approve_for_live(ev_pass.record, "alice", T0)
    assert approved.status is IncubationStatus.APPROVED
    assert approved.approved_by == "alice"

    # Non-SHADOW_E2 record passes through evaluate_e2 unchanged
    assert evaluate_e2(approved, cfg).notify_operator is False

    # Atomic JSON persistence round-trip
    store_path = tmp_path / "incubation.json"
    store = IncubationStore(store_path)
    assert store.load() == {}
    store.save({"H-001": approved})
    loaded = store.load()
    assert loaded["H-001"] == approved


def test_incubation_rejection_paths() -> None:
    cfg = IncubationConfig(min_forward_signals=4, min_forward_mean_r=0.0)
    rec = enroll_e1_survivor("H-002", "fade_bad", "e1_H-002.json", T0)
    for val in (-0.5, -0.2, -0.4, -0.3):
        rec = record_shadow_outcome(rec, val)
    ev = evaluate_e2(rec, cfg)
    assert ev.record.status is IncubationStatus.REJECTED
    assert ev.notify_operator is True

    # Positive but below min_forward_mean_r -> stays SHADOW_E2 collecting more evidence
    rec2 = enroll_e1_survivor("H-003", "marginal", "e1_H-003.json", T0)
    for val in (0.01, 0.02, 0.01, 0.02):
        rec2 = record_shadow_outcome(rec2, val)
    assert evaluate_e2(
        rec2, IncubationConfig(min_forward_signals=4, min_forward_mean_r=0.2)
    ).record.status is (IncubationStatus.SHADOW_E2)

    # Manual rejection
    rej = reject_candidate(rec2, "alice", "spread too wide")
    assert rej.status is IncubationStatus.REJECTED
    assert "alice" in rej.note

    with pytest.raises(ValueError, match="min_forward_signals"):
        IncubationConfig(min_forward_signals=0)
