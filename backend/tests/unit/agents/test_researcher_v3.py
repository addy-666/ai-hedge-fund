"""Tests for closed-loop researcher_v3 prompt rendering and holdout guard (roadmap 13.2)."""

from __future__ import annotations

import pytest

from aifund.agents.prompting import PromptLibrary
from aifund.agents.researcher import LedgerLine, ResearchBrief, Researcher
from aifund.config.trading_config import LLMConfig
from aifund.domain.enums import Timeframe
from aifund.strategies.base import TfRoles


def test_researcher_v3_renders_closed_loop_notes_and_blocks_holdout() -> None:
    cfg = LLMConfig(analyst_model="m", auditor_model="m")
    r = Researcher(llm=None, cfg=cfg, max_hypotheses=3, version=3)  # type: ignore[arg-type]
    brief = ResearchBrief(
        run_id="r1",
        roles=TfRoles(trigger=Timeframe.M15, setup=Timeframe.H1, context=(Timeframe.H4,)),
        symbols=["XAUUSD", "NAS100.r"],
        playbooks=[],
        ledger=[],
        diagnostics_notes=["fragile grid detected on nr7_breakout", "max corr 0.85 with gold_dip"],
        exit_policy_notes=["partial_be +0.25R uplift on XAUUSD"],
    )
    rendered = PromptLibrary().render("researcher", 3, r.context(brief))
    sys_msg, user_msg = (m.content for m in rendered.messages)
    assert "UNCORRELATED DIVERSITY" in sys_msg
    assert "fragile grid detected on nr7_breakout" in user_msg
    assert "partial_be +0.25R uplift on XAUUSD" in user_msg

    leaked = ResearchBrief(
        run_id="r2",
        roles=brief.roles,
        symbols=brief.symbols,
        playbooks=[],
        ledger=[LedgerLine("h", "holdout", 10, 0.5, 0.1, 0.9, 0.01)],
    )
    with pytest.raises(ValueError, match="holdout"):
        r.context(leaked)
