"""Tests for Autonomous Ops Co-Pilot daily briefings and redacted Q&A (roadmap 13.7)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal as D

from aifund.engine.copilot import (
    OpsTelemetry,
    answer_ops_question,
    build_daily_briefing,
    redact_secrets,
)
from aifund.engine.decay import StrategyDecayState, StrategyHealth
from aifund.engine.incubation import IncubationRecord, IncubationStatus

T0 = datetime(2026, 12, 25, 18, 0, tzinfo=UTC)


def _sample_telemetry(*, bypass: bool = True, warnings: tuple[str, ...] = ()) -> OpsTelemetry:
    return OpsTelemetry(
        as_of=T0,
        engine_state="RUNNING",
        mode="DEMO",
        equity=D("10250.50"),
        day_pnl=D("-45.25"),
        drawdown_pct=D("1.80"),
        crisis_scale=D("0.50"),
        crisis_reasons=("corr_spike",),
        decay_states=(
            StrategyDecayState("s1", StrategyHealth.ACTIVE, 0, "healthy"),
            StrategyDecayState("s2", StrategyHealth.SHADOW_HIBERNATION, 1, "decay: cusum"),
        ),
        incubations=(
            IncubationRecord(
                "H-101", "gold_break", "e1.json", IncubationStatus.SHADOW_E2, T0, shadow_r=(0.4, 0.2, 0.1)
            ),
            IncubationRecord("H-102", "fx_pull", "e2.json", IncubationStatus.E2_PASSED, T0, shadow_r=(0.5,)),
        ),
        llm_spent_usd=D("1.25"),
        llm_budget_usd=D("5.00"),
        evidence_bypass_on=bypass,
        warnings=warnings,
    )


def test_redact_secrets_masks_api_keys_and_tokens() -> None:
    text = (
        "HTTP 401 sk-abc123XYZ_999 api_key=mysecret123 token=tok_99 "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9 https://alice:s3cr3t@example.com/hook "
        "ghp_1234567890abcdef xoxb-999999999 AIzaSyD123456789 AKIAIOSFODNN7EXAMPLE"
    )
    cleaned = redact_secrets(text)
    for leaked in (
        "sk-abc123XYZ_999",
        "mysecret123",
        "tok_99",
        "eyJhbGciOiJIUzI1NiJ9",
        "alice:s3cr3t",
        "ghp_1234567890abcdef",
        "xoxb-999999999",
        "AIzaSyD123456789",
        "AKIAIOSFODNN7EXAMPLE",
    ):
        assert leaked not in cleaned
    assert "[REDACTED]" in cleaned


def test_daily_briefing_and_questions_summarize_redacted_telemetry() -> None:
    tel = _sample_telemetry(warnings=("DeepSeek error sk-secretkey999",))
    briefing = build_daily_briefing(tel)
    assert "10250.50" in briefing.markdown
    assert "s2" in briefing.markdown
    assert "SHADOW_HIBERNATION" in briefing.markdown
    assert "H-101" in briefing.markdown
    assert "H-102" in briefing.markdown
    assert "BYPASS ON" in briefing.markdown
    assert "sk-secretkey999" not in briefing.markdown
    assert "[REDACTED]" in briefing.markdown

    # Empty collections / bypass off render cleanly too
    quiet = OpsTelemetry(
        as_of=T0,
        engine_state="PAUSED",
        mode="SIM",
        equity=D("10000"),
        day_pnl=D("0"),
        drawdown_pct=D("0"),
        crisis_scale=D("1.0"),
        crisis_reasons=(),
        decay_states=(),
        incubations=(),
        llm_spent_usd=D("0"),
        llm_budget_usd=D("5"),
        evidence_bypass_on=False,
        warnings=(),
    )
    qb = build_daily_briefing(quiet)
    assert "none" in qb.markdown.lower()
    assert "BYPASS ON" not in qb.markdown

    # Deterministic Q&A across every topic + fallback
    assert "0.50" in answer_ops_question("Why did exposure drop today?", tel)
    assert "1.0" in answer_ops_question("What is the crisis heat brake?", quiet)
    assert "H-102" in answer_ops_question("Which strategy is closest to E2?", tel)
    assert "none" in answer_ops_question("Show E2 progress", quiet).lower()
    assert "s2" in answer_ops_question("Any decay or hibernation?", tel)
    assert "none" in answer_ops_question("Any decay?", quiet).lower()
    assert "1.25" in answer_ops_question("How much LLM spend / budget?", tel)
    assert "ON" in answer_ops_question("Are evidence bypass gates enabled?", tel)
    assert "OFF" in answer_ops_question("Are evidence bypass gates enabled?", quiet)
    assert "Supported topics" in answer_ops_question("Tell me a joke", tel)
