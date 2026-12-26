"""Read-only Ops Co-Pilot API route (roadmap 13.7): secret-redacted briefing and telemetry Q&A.

Never writes to the database, never calls an LLM or broker, and respects ``protection.copilot_enabled``.
"""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Query, Request

from aifund.api import context as ctx
from aifund.api.auth import Authenticated
from aifund.api.schemas import CopilotOut
from aifund.config.settings import PROJECT_ROOT
from aifund.engine.copilot import OpsTelemetry, answer_ops_question, build_daily_briefing
from aifund.engine.incubation import IncubationStore
from aifund.persistence.repositories.dashboard import DashboardQueries

router = APIRouter(prefix="/api", tags=["copilot"])


@router.get("/copilot")
def copilot(
    request: Request,
    _s: Authenticated,
    q: str | None = Query(default=None, max_length=300),
) -> CopilotOut:
    cfg = ctx.state(request).config.current().config
    if not cfg.protection.copilot_enabled:
        return CopilotOut(
            enabled=False,
            headline="Ops Co-Pilot disabled (protection.copilot_enabled: false)",
            markdown="",
            metrics={},
            answer=None,
        )
    now = ctx.clock(request).now()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    account = cfg.engine.account_label
    with ctx.read(request) as s:
        dq = DashboardQueries(s)
        engine = next((e for e in dq.engine_states() if e.account_id == account), None)
        snap = dq.latest_equity(account)
        spent = dq.llm_spend(day)
    equity = snap.equity if snap is not None else Decimal(0)
    day_pnl = (
        (equity - engine.day_start_equity)
        if engine is not None and engine.day_start_equity is not None and snap is not None
        else Decimal(0)
    )
    dd_pct = snap.drawdown_pct if snap is not None else Decimal(0)
    inc_path = PROJECT_ROOT / "data" / "incubation.json"
    incubations = (
        tuple(IncubationStore(inc_path).load().values())
        if cfg.protection.incubation_enabled and inc_path.is_file()
        else ()
    )
    warnings: list[str] = []
    if engine is not None and engine.halt_reason:
        warnings.append(f"halt: {engine.halt_reason}")
    telemetry = OpsTelemetry(
        as_of=now,
        engine_state=engine.state.value if engine is not None else "UNKNOWN",
        mode=cfg.engine.mode.value,
        equity=equity,
        day_pnl=day_pnl,
        drawdown_pct=dd_pct,
        crisis_scale=Decimal("1"),
        crisis_reasons=(),
        decay_states=(),
        incubations=incubations,
        llm_spent_usd=spent,
        llm_budget_usd=cfg.llm.daily_budget_usd,
        evidence_bypass_on=cfg.engine.bypass_evidence_gates,
        warnings=tuple(warnings),
    )
    briefing = build_daily_briefing(telemetry)
    answer = answer_ops_question(q, telemetry) if q and q.strip() else None
    return CopilotOut(
        enabled=True,
        headline=briefing.headline,
        markdown=briefing.markdown,
        metrics=briefing.metrics,
        answer=answer,
    )
