"""Open-ended SHADOW_FREEFORM analyst arm (roadmap 13.8): runs analyst_open_v1 with require_setup=False
on BOTH candidate and NO_SETUP bars, exposes v4 + cross-asset features, records SHADOW_FREEFORM virtual
trades, never sends live orders, and isolates failures from the real decision."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from aifund.adapters.clock import FakeClock
from aifund.adapters.llm.fake_llm import FakeLLM
from aifund.agents.analyst import Analyst
from aifund.config.trading_config import LLMConfig, StrategyConfig
from aifund.domain.enums import DecisionOutcome, VirtualArm
from aifund.persistence.repositories.virtual import VirtualTradeRepository
from aifund.persistence.tables import DecisionRow, LLMCallRow, OrderIntentRow
from aifund.ports.llm import LLMRequest
from aifund.research.freeform import summarize_freeform_clusters
from tests.integration.test_baseline_replay import (  # noqa: F401
    PLAYBOOKS,
    echo_candidate,
    market,
    replay,
    shadow_rows,
)

pytestmark = pytest.mark.scenario
CFG = LLMConfig(analyst_model="m", auditor_model="m")
WITH_FREEFORM = StrategyConfig(freeform_shadow_enabled=True, freeform_include_no_setup=True)


def open_answers(freeform_confidence: int = 82, direction: str = "LONG") -> Any:
    def answer(request: LLMRequest) -> Any:
        if request.agent == "freeform":
            return {
                "direction": direction,
                "confidence": freeform_confidence,
                "setup_tag": "vwap_reclaim_explore",
                "invalidation_price": None,
                "target_price": None,
                "thesis": "Exploratory open-ended read using v4 and intermarket context.",
                "key_risks": ["exploratory shadow only"],
                "lessons_considered": [],
                "time_horizon_bars": 8,
            }
        return echo_candidate(request)

    return answer


def freeform_analyst(llm: FakeLLM) -> Analyst:
    return Analyst(
        llm,
        CFG,
        playbooks=PLAYBOOKS,
        version=1,
        require_setup=False,
        prompt="analyst_open",
        agent="freeform",
    )


async def test_freeform_runs_on_no_setup_and_candidate_bars_without_ordering(
    market: dict,  # type: ignore[type-arg]  # noqa: F811
    factory: sessionmaker[Session],
    clock: FakeClock,
) -> None:
    llm = FakeLLM([open_answers(82)], factory=factory, clock=clock)
    report = await replay(
        market, factory, strategy=WITH_FREEFORM, llm=llm, days=1, freeform=freeform_analyst(llm)
    )
    assert report.violations == []
    assert DecisionOutcome.ORDERED.value not in report.outcomes
    with factory() as s:
        assert s.scalars(select(OrderIntentRow)).all() == []
        agents = {row.agent for row in s.scalars(select(LLMCallRow)).all()}
        decisions = s.scalars(select(DecisionRow)).all()
    assert agents == {"analyst", "freeform"}

    no_setup_with_freeform = [
        d for d in decisions if d.outcome is DecisionOutcome.NO_SETUP and (d.proposal or {}).get("freeform")
    ]
    setup_with_freeform = [
        d for d in decisions if d.setups is not None and (d.proposal or {}).get("freeform")
    ]
    assert no_setup_with_freeform, "freeform must explore NO_SETUP bars too"
    assert setup_with_freeform, "freeform must also run beside candidate bars"

    _, arms = shadow_rows(factory)
    for d in no_setup_with_freeform:
        f = (d.proposal or {})["freeform"]
        assert (f["prompt_version"], f["verdict"], f["tradable"]) == ("analyst_open_v1", "PROPOSAL", True)
        assert f["final_confidence"] == 82
        assert "SHADOW_FREEFORM" in arms[d.id]
        assert "SHADOW_ANALYST" not in arms[d.id]
    for d in setup_with_freeform:
        assert set(arms[d.id]) == {"SHADOW_BASELINE", "SHADOW_ANALYST", "SHADOW_FREEFORM"}, d.id

    # Prompt exposes v4 + cross-asset features and marks playbook restriction removed
    req_freeform = next(r for r in llm.requests if r.agent == "freeform")
    prompt_user = req_freeform.messages[1].content
    assert "INTERMARKET" in prompt_user
    assert "dist_ema100_atr=" in prompt_user
    assert "hour_utc=" in prompt_user
    assert "EURUSD: closed (no fresh bars)" in prompt_user

    start = min(d.bar_time for d in decisions)
    end = max(d.bar_time for d in decisions) + timedelta(days=1)
    with factory() as s:
        outcomes = VirtualTradeRepository(s, clock).freeform_outcomes("acc", start, end)
    assert outcomes
    assert all(o.setup_tag == "vwap_reclaim_explore" for o in outcomes)
    clusters = summarize_freeform_clusters(outcomes, min_count=1)
    assert clusters
    assert clusters[0].setup_tag == "vwap_reclaim_explore"


async def test_freeform_below_threshold_or_hold_skips_virtual_trade(
    market: dict,  # type: ignore[type-arg]  # noqa: F811
    factory: sessionmaker[Session],
    clock: FakeClock,
) -> None:
    llm = FakeLLM([open_answers(50)], factory=factory, clock=clock)
    report = await replay(
        market, factory, strategy=WITH_FREEFORM, llm=llm, days=1, freeform=freeform_analyst(llm)
    )
    assert report.violations == []
    assert VirtualArm.SHADOW_FREEFORM.value not in (report.virtual_arms or {})
    with factory() as s:
        decisions = s.scalars(select(DecisionRow)).all()
    recorded = [d for d in decisions if (d.proposal or {}).get("freeform")]
    assert recorded
    assert all((d.proposal or {})["freeform"]["tradable"] is False for d in recorded)


async def test_freeform_runs_with_baseline_when_primary_analyst_is_off(
    market: dict,  # type: ignore[type-arg]  # noqa: F811
    factory: sessionmaker[Session],
    clock: FakeClock,
) -> None:
    llm = FakeLLM([open_answers(80)], factory=factory, clock=clock)
    strategy = StrategyConfig(analyst_enabled=False, baseline_enabled=True, freeform_shadow_enabled=True)
    report = await replay(
        market, factory, strategy=strategy, llm=None, days=1, freeform=freeform_analyst(llm)
    )
    assert report.violations == []
    assert VirtualArm.SHADOW_FREEFORM.value in (report.virtual_arms or {})


async def test_broken_freeform_never_touches_the_real_decision(
    market: dict,  # type: ignore[type-arg]  # noqa: F811
    factory: sessionmaker[Session],
    clock: FakeClock,
) -> None:
    llm = FakeLLM([echo_candidate], factory=factory, clock=clock)

    class Broken(Analyst):
        async def analyse(self, inp: Any) -> Any:
            raise RuntimeError("boom in freeform")

    strategy = StrategyConfig(analyst_orders=True, freeform_shadow_enabled=True)
    broken = Broken(
        llm, CFG, playbooks=PLAYBOOKS, version=1, require_setup=False, prompt="analyst_open", agent="freeform"
    )
    report = await replay(market, factory, strategy=strategy, llm=llm, days=1, freeform=broken)
    assert report.violations == []
    assert report.outcomes[DecisionOutcome.ORDERED.value] >= 1
    assert VirtualArm.SHADOW_FREEFORM.value not in (report.virtual_arms or {})


async def test_configured_freeform_must_be_supplied(
    market: dict,  # type: ignore[type-arg]  # noqa: F811
    factory: sessionmaker[Session],
    clock: FakeClock,
) -> None:
    llm = FakeLLM([echo_candidate], factory=factory, clock=clock)
    with pytest.raises(ValueError, match="needs the freeform analyst"):
        await replay(market, factory, strategy=WITH_FREEFORM, llm=llm, days=1)
