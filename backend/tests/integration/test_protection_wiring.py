"""Wiring tests for Phase 12/13 runtime modules (live_adapter, decay, crisis, allocator, macro,
incubation, copilot) and freeform NO_SETUP gating."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from aifund.adapters.clock import FakeClock
from aifund.adapters.llm.fake_llm import FakeLLM
from aifund.agents.macro_officer import MacroRiskOfficer
from aifund.config.trading_config import (
    EngineConfig,
    LLMConfig,
    ProfileConfig,
    ProtectionConfig,
    SymbolConfig,
    TradingConfig,
)
from aifund.domain.enums import Mode, Timeframe
from aifund.domain.market import Bar
from aifund.engine.app import Engine, Options
from aifund.engine.incubation import IncubationStatus, IncubationStore, enroll_e1_survivor
from aifund.engine.pipeline import DecisionPipeline
from aifund.ports.system import NotifierPort, Severity
from aifund.research.basket.live_adapter import ClosedBarStrategyDetector
from aifund.research.basket.strategies.aftershock_reload import AftershockReloadH1
from aifund.research.basket.strategies.intraday_momentum import ServerClock
from aifund.strategies.base import TfRoles

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _RecordingNotifier(NotifierPort):
    def __init__(self) -> None:
        self.messages: list[tuple[Severity, str, str]] = []

    async def notify(self, severity: Severity, title: str, body: str) -> None:
        self.messages.append((severity, title, body))


class _DummyBroker:
    async def positions(self) -> list[Any]:
        return []

    async def deals_between(self, _start: datetime, _end: datetime) -> list[Any]:
        return []


def _cfg(**protection: bool) -> TradingConfig:
    from aifund.config.trading_config import StrategyConfig

    return TradingConfig(
        engine=EngineConfig(account_label="test", mode=Mode.SIM, magic=12345),
        strategy=StrategyConfig(analyst_enabled=False, baseline_enabled=True),
        symbols=[
            SymbolConfig(
                canonical="XAUUSD",
                broker="XAUUSD",
                profile="p",
                asset_class="metal",
                correlation_bucket="metals",
                max_spread_to_atr=D("0.10"),
                trade_weekends=True,
            )
        ],
        profiles={
            "p": ProfileConfig(trigger_tf=Timeframe.M15, setup_tf=Timeframe.H1, context_tfs=[Timeframe.H4])
        },
        llm=LLMConfig(analyst_model="m", auditor_model="m"),
        protection=ProtectionConfig(**protection),
    )


def _bars(n: int = 30) -> list[Bar]:
    return [
        Bar(
            symbol="XAUUSD",
            timeframe=Timeframe.H1,
            time=T0 + timedelta(hours=i),
            open=D("100") + D(i) * D("0.1"),
            high=D("101") + D(i) * D("0.1"),
            low=D("99") + D(i) * D("0.1"),
            close=D("100.5") + D(i) * D("0.1"),
            tick_volume=1000 + i,
            spread_points=10,
        )
        for i in range(n)
    ]


def test_closed_bar_strategy_detector_wires_aftershock_with_volume() -> None:
    roles = TfRoles(trigger=Timeframe.H1, setup=Timeframe.H4, context=())
    det = ClosedBarStrategyDetector(
        AftershockReloadH1(),
        roles,
        point=0.01,
        server_offset_minutes=180,
        clock=ServerClock("America/New_York", 7),
    )
    bars = _bars(25)
    as_of = bars[-1].time + timedelta(hours=1)
    assert det.id.startswith("aftershock_reload_h1@")
    assert det.detect(None) == []  # type: ignore[arg-type]
    # Runs full AftershockReloadH1 pipeline with tick_volume forwarded (no silent None-volume skip)
    out = det.detect_bars({Timeframe.H1: bars}, as_of=as_of, symbol="XAUUSD")
    assert isinstance(out, list)


async def test_engine_incubation_and_copilot_telemetry(
    factory: sessionmaker[Session], clock: FakeClock, tmp_path: Path
) -> None:
    cfg = _cfg(incubation_enabled=True, copilot_enabled=True)
    inc_path = tmp_path / "incubation.json"
    store = IncubationStore(inc_path)
    store.save({"s1": enroll_e1_survivor("s1", "tag_a", "ev.json", clock.now())})

    notifier = _RecordingNotifier()
    broker = _DummyBroker()
    engine = Engine(
        cfg,
        Options(
            config_path=tmp_path / "trading.yaml",
            detectors=lambda _sym, _roles: [],
            account_login=1001,
            incubation_path=inc_path,
        ),
        broker=broker,  # type: ignore[arg-type]
        market=broker,  # type: ignore[arg-type]
        factory=factory,
        clock=clock,
        notifier=notifier,
    )
    engine.tracker.update(D("10000"), clock.now())
    engine.tracker.update(D("9800"), clock.now() + timedelta(minutes=5))

    assert [r.strategy_id for r in engine.incubation_records()] == ["s1"]
    rec = await engine.record_incubation_outcome("s1", 0.5)
    assert rec is not None
    assert rec.status is IncubationStatus.SHADOW_E2
    assert len(rec.shadow_r) == 1
    assert await engine.record_incubation_outcome("missing", 0.5) is None

    briefing = engine.daily_briefing(llm_spent_usd=D("0.42"))
    assert "9800" in briefing.markdown
    assert "s1" in briefing.markdown
    assert "0.42" in engine.answer_ops("LLM spend today?", llm_spent_usd=D("0.42"))
    assert "s1" in engine.answer_ops("E2 incubation status?")


@pytest.mark.asyncio
async def test_pipeline_protection_scale_composes_layers_and_macro_blackout(
    factory: sessionmaker[Session], clock: FakeClock
) -> None:
    cfg = _cfg(
        decay_enabled=True,
        crisis_brake_enabled=True,
        allocator_enabled=True,
        macro_officer_enabled=True,
    )
    llm = FakeLLM(
        ['{"risk_scale": "0.5", "blackout_currencies": [], "reason": "elevated event risk"}'],
        factory=factory,
        clock=clock,
    )
    officer = MacroRiskOfficer(llm, model="m")
    broker = _DummyBroker()
    pipe = DecisionPipeline(
        cfg,
        broker=broker,  # type: ignore[arg-type]
        market=broker,  # type: ignore[arg-type]
        factory=factory,
        clock=clock,
        executor=None,  # type: ignore[arg-type]
        risk=None,  # type: ignore[arg-type]
        detectors=lambda _sym, _roles: [],
        equity=None,  # type: ignore[arg-type]
        account_id="test",
        macro_officer=officer,
    )
    closed = [(i, T0 + timedelta(hours=i), D("-10")) for i in range(12)]
    scale = await pipe._protection_scale(
        sym_cfg=cfg.symbols[0],
        setup_tag="s1",
        trigger_bars=_bars(25),
        closed_trades=closed,
        now=T0 + timedelta(days=1),
    )
    assert D("0") < scale <= D("0.5")
    assert pipe.last_crisis is not None
    assert "s1" in pipe.decay_states
    assert pipe.last_macro is not None

    # Currency blackout forces scale == 0 (fail-closed)
    llm_blk = FakeLLM(
        ['{"risk_scale": "1.0", "blackout_currencies": ["USD"], "reason": "FOMC"}'],
        factory=factory,
        clock=clock,
    )
    pipe._macro = MacroRiskOfficer(llm_blk, model="m")
    blk_scale = await pipe._protection_scale(
        sym_cfg=cfg.symbols[0].model_copy(update={"news_currencies": ["USD"]}),
        setup_tag="s1",
        trigger_bars=_bars(25),
        closed_trades=closed,
        now=T0 + timedelta(days=1),
    )
    assert blk_scale == D("0")
