"""Autonomous Ops Co-Pilot: daily briefings and deterministic telemetry Q&A (roadmap 13.7, Layer 5 Role 3).

Read-only, zero broker/execution access, and secret-redacted (Invariant 11). Synthesizes engine state,
equity/drawdown, crisis brake (``13.4``), decay/hibernation ladder (``12.6``), ``SHADOW_E2`` incubation
progress (``13.3``), evidence bypass status (``ADR 0002``), and LLM spend into deterministic Markdown
briefings and topic-routed answers suitable for Dashboard or Telegram delivery.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from aifund.engine.decay import StrategyDecayState
from aifund.engine.incubation import IncubationRecord

_SECRET_RE = re.compile(
    r"(?:"
    r"\b(?:sk-|ghp_|github_pat_|xoxb-|xoxp_|AIza|AKIA)[A-Za-z0-9_-]{6,}"
    r"|\bAuthorization\s*:\s*\S+(?:\s+\S+)?"
    r"|\bBearer\s+[A-Za-z0-9._\-+/=]+"
    r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"
    r"|\b(?:api_?key|token|password|secret)\s*[=:]\s*\S+"
    r")",
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    """Mask API keys, bearer/auth headers, URL credentials, token prefixes, and key=value secrets."""
    return _SECRET_RE.sub("[REDACTED]", text)


@dataclass(frozen=True)
class OpsTelemetry:
    as_of: datetime
    engine_state: str
    mode: str
    equity: Decimal
    day_pnl: Decimal
    drawdown_pct: Decimal
    crisis_scale: Decimal
    crisis_reasons: tuple[str, ...]
    decay_states: tuple[StrategyDecayState, ...]
    incubations: tuple[IncubationRecord, ...]
    llm_spent_usd: Decimal
    llm_budget_usd: Decimal
    evidence_bypass_on: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class DailyBriefing:
    headline: str
    markdown: str
    metrics: dict[str, str]


def build_daily_briefing(t: OpsTelemetry) -> DailyBriefing:
    """Build a secret-redacted Markdown operations briefing from read-only telemetry."""
    bypass = "BYPASS ON (ADR 0002)" if t.evidence_bypass_on else "enforced"
    crisis_note = (
        f"{t.crisis_scale}x ({', '.join(t.crisis_reasons)})" if t.crisis_reasons else f"{t.crisis_scale}x"
    )
    decay_lines = [
        f"- `{d.strategy_id}`: {d.status.value} (hib={d.hibernate_count}, {redact_secrets(d.reason)})"
        for d in t.decay_states
    ] or ["- none"]
    inc_lines = [
        f"- `{r.strategy_id}` (`{r.setup_tag}`): {r.status.value}, shadow_n={len(r.shadow_r)}"
        for r in t.incubations
    ] or ["- none"]
    warn_lines = [f"- {redact_secrets(w)}" for w in t.warnings] or ["- none"]

    headline = f"{t.mode} {t.engine_state} | eq {t.equity} | day {t.day_pnl} | DD {t.drawdown_pct}%"
    sections = [
        f"# AI Fund Daily Briefing ({t.as_of:%Y-%m-%d %H:%M} UTC)",
        f"- **State:** {t.engine_state} ({t.mode}) | **Evidence gates:** {bypass}",
        f"- **Equity:** {t.equity} | **Day P&L:** {t.day_pnl} | **Drawdown:** {t.drawdown_pct}%",
        f"- **Crisis brake / heat scale:** {crisis_note}",
        f"- **LLM spend:** ${t.llm_spent_usd} / ${t.llm_budget_usd}",
        "",
        "## Strategy health (12.6)",
        *decay_lines,
        "",
        "## Incubation / E2 progress (13.3)",
        *inc_lines,
        "",
        "## Warnings",
        *warn_lines,
    ]
    md = "\n".join(sections)
    metrics = {
        "state": t.engine_state,
        "mode": t.mode,
        "equity": str(t.equity),
        "day_pnl": str(t.day_pnl),
        "drawdown_pct": str(t.drawdown_pct),
        "crisis_scale": str(t.crisis_scale),
        "llm_spent_usd": str(t.llm_spent_usd),
    }
    return DailyBriefing(headline=headline, markdown=md, metrics=metrics)


def answer_ops_question(question: str, t: OpsTelemetry) -> str:
    """Answer read-only operator telemetry questions deterministically with secret redaction."""
    q = question.lower()
    if any(k in q for k in ("exposure", "heat", "drop", "crisis", "brake")):
        why = ", ".join(t.crisis_reasons) if t.crisis_reasons else "no active brake"
        return f"Crisis heat scale is {t.crisis_scale}x ({why})."
    if any(k in q for k in ("e2", "incubat", "shadow", "closest")):
        if not t.incubations:
            return "Incubation pool: none."
        parts = [f"{r.strategy_id} ({r.status.value}, n={len(r.shadow_r)})" for r in t.incubations]
        return "Incubation pool: " + "; ".join(parts) + "."
    if any(k in q for k in ("decay", "hibernat", "health", "underperform")):
        if not t.decay_states:
            return "Strategy health: none."
        parts = [f"{d.strategy_id}={d.status.value} ({redact_secrets(d.reason)})" for d in t.decay_states]
        return "Strategy health: " + "; ".join(parts) + "."
    if any(k in q for k in ("llm", "spend", "budget", "credit", "cost")):
        return f"LLM spend today: ${t.llm_spent_usd} of ${t.llm_budget_usd} budget."
    if any(k in q for k in ("bypass", "evidence", "gate")):
        return f"Evidence gate bypass is {'ON' if t.evidence_bypass_on else 'OFF'} (mode={t.mode})."
    return (
        "Supported topics: exposure/crisis brake, E2/incubation progress, "
        "strategy decay, LLM spend, evidence gates."
    )
