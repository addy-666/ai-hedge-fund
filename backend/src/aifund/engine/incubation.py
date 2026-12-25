"""Autonomous E1 -> SHADOW_E2 incubation pipeline with human capital gate (roadmap 13.3).

Enrolls E1-validated drafts into live virtual-trade shadow tracking (zero real orders), evaluates E2
forward confirmation on realized shadow R, alerts the operator when E2 clears or fails, and refuses live
promotion until an explicit human approval moves ``E2_PASSED -> APPROVED``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from aifund.stats import summarize


class IncubationStatus(StrEnum):
    DRAFT = "DRAFT"
    SHADOW_E2 = "SHADOW_E2"
    E2_PASSED = "E2_PASSED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class IncubationConfig:
    min_forward_signals: int = 50
    min_forward_mean_r: float = 0.0
    min_ci_low_r: float | None = None
    seed: int = 0

    def __post_init__(self) -> None:
        if self.min_forward_signals < 1:
            raise ValueError(f"min_forward_signals must be >= 1, got {self.min_forward_signals}")


DEFAULT_INCUBATION_CONFIG = IncubationConfig()


@dataclass(frozen=True)
class IncubationRecord:
    strategy_id: str
    setup_tag: str
    evidence_file: str
    status: IncubationStatus
    enrolled_at: datetime
    shadow_r: tuple[float, ...] = ()
    approved_by: str | None = None
    approved_at: datetime | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "setup_tag": self.setup_tag,
            "evidence_file": self.evidence_file,
            "status": self.status.value,
            "enrolled_at": self.enrolled_at.isoformat(),
            "shadow_r": list(self.shadow_r),
            "approved_by": self.approved_by,
            "approved_at": None if self.approved_at is None else self.approved_at.isoformat(),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> IncubationRecord:
        return cls(
            strategy_id=str(data["strategy_id"]),
            setup_tag=str(data["setup_tag"]),
            evidence_file=str(data["evidence_file"]),
            status=IncubationStatus(data["status"]),
            enrolled_at=datetime.fromisoformat(str(data["enrolled_at"])),
            shadow_r=tuple(float(x) for x in data.get("shadow_r", ())),
            approved_by=data.get("approved_by"),
            approved_at=None
            if data.get("approved_at") is None
            else datetime.fromisoformat(str(data["approved_at"])),
            note=str(data.get("note", "")),
        )


@dataclass(frozen=True)
class E2Evaluation:
    record: IncubationRecord
    notify_operator: bool
    detail: str


def enroll_e1_survivor(
    strategy_id: str, setup_tag: str, evidence_file: str, enrolled_at: datetime
) -> IncubationRecord:
    """Automatically enroll an E1-passed draft into virtual-trade SHADOW_E2 forward testing."""
    return IncubationRecord(
        strategy_id=strategy_id,
        setup_tag=setup_tag,
        evidence_file=evidence_file,
        status=IncubationStatus.SHADOW_E2,
        enrolled_at=enrolled_at,
        note="enrolled in SHADOW_E2 (virtual trades only)",
    )


def record_shadow_outcome(record: IncubationRecord, r_net: float) -> IncubationRecord:
    if record.status is not IncubationStatus.SHADOW_E2:
        raise ValueError(
            f"cannot record shadow outcome while status is {record.status.value} (need SHADOW_E2)"
        )
    return replace(record, shadow_r=(*record.shadow_r, float(r_net)))


def evaluate_e2(record: IncubationRecord, cfg: IncubationConfig = DEFAULT_INCUBATION_CONFIG) -> E2Evaluation:
    if record.status is not IncubationStatus.SHADOW_E2:
        return E2Evaluation(record=record, notify_operator=False, detail=record.status.value)
    s = summarize(record.shadow_r, seed=cfg.seed)
    if s.n < cfg.min_forward_signals:
        return E2Evaluation(record=record, notify_operator=False, detail=f"{s.n}/{cfg.min_forward_signals}")
    ci_ok = cfg.min_ci_low_r is None or (s.ci_low is not None and s.ci_low > cfg.min_ci_low_r)
    if s.mean > cfg.min_forward_mean_r and ci_ok:
        updated = replace(
            record,
            status=IncubationStatus.E2_PASSED,
            note=f"E2 passed: n={s.n}, mean={s.mean:+.3f}R — awaiting human approval",
        )
        return E2Evaluation(record=updated, notify_operator=True, detail=updated.note)
    if s.mean < 0.0:
        updated = replace(
            record,
            status=IncubationStatus.REJECTED,
            note=f"E2 failed: n={s.n}, mean={s.mean:+.3f}R",
        )
        return E2Evaluation(record=updated, notify_operator=True, detail=updated.note)
    return E2Evaluation(record=record, notify_operator=False, detail=f"collecting: mean={s.mean:+.3f}R")


def approve_for_live(record: IncubationRecord, operator: str, approved_at: datetime) -> IncubationRecord:
    """Human-only gate promoting an E2-validated strategy to APPROVED."""
    if record.status is not IncubationStatus.E2_PASSED:
        raise ValueError(f"cannot approve strategy in status {record.status.value} (must be E2_PASSED)")
    who = operator.strip()
    if not who:
        raise ValueError("operator name is required for approval")
    return replace(
        record,
        status=IncubationStatus.APPROVED,
        approved_by=who,
        approved_at=approved_at,
        note=f"approved by {who}",
    )


def reject_candidate(record: IncubationRecord, operator: str, reason: str) -> IncubationRecord:
    return replace(record, status=IncubationStatus.REJECTED, note=f"rejected by {operator}: {reason}")


class IncubationStore:
    """Atomic JSON persistence for the SHADOW_E2 incubation registry (shared by engine and dashboard)."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> dict[str, IncubationRecord]:
        if not self._path.is_file():
            return {}
        raw: dict[str, dict[str, Any]] = json.loads(self._path.read_text(encoding="utf-8"))
        return {k: IncubationRecord.from_dict(v) for k, v in raw.items()}

    def save(self, records: dict[str, IncubationRecord]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        payload = {k: v.to_dict() for k, v in sorted(records.items())}
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._path)
