"""scripts/research.py end to end on a tiny export: ledger lines, report file, an honest failing gate."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from aifund.adapters import history_store as hs
from aifund.adapters.llm.fake_llm import FakeLLM
from aifund.domain.enums import Side, Timeframe
from aifund.research.basket.harness import Signal
from aifund.research.ledger import Ledger, Split
from tests.unit.research.test_signals import flat
from tests.unit.risk.test_stops import XAU

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "research.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("research_script", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def export(tmp_path: Path) -> Path:
    root = tmp_path / "history"
    hs.write_specs(root, {"XAUUSD": XAU})
    for tf in (Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4):
        hs.write_bars(root, "XAUUSD", tf, flat(tf, days=10))
    start = datetime(2026, 3, 2, tzinfo=UTC)
    hs.write_manifest(
        root,
        hs.Manifest(
            exported_at=start + timedelta(days=10),
            server="Test",
            account_trade_mode="DEMO",
            server_offset_minutes=0,
            start=start,
            end=start + timedelta(days=10),
            rows={"XAUUSD": {"M15": 960}},
        ),
    )
    return root


def test_baseline_study_records_every_trial_and_fails_honestly(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = load()
    out = tmp_path / "research"
    code = script.main(
        ["baseline", "--symbols", "XAUUSD", "--history", str(export), "--out", str(out), "--spend-holdout"]
    )
    assert code == 0
    trials = Ledger(out / "ledger.jsonl").trials()
    assert [t.split for t in trials] == [Split.IN_SAMPLE] * len(script.GRID) + [Split.WALK_FORWARD]
    printed = capsys.readouterr().out
    assert "[ ] oos_signals: 0 out-of-sample signals" in printed
    assert "holdout NOT spent" in printed  # the gate failed, so the holdout stays clean
    (report,) = out.glob("report_baseline_*.json")
    data = json.loads(report.read_text())
    assert data["survives_fdr"] is False
    assert data["holdout"] is None
    assert data["throughput"]["too_slow"] is True
    assert "diagnostics" in data
    assert "sensitivity" in data
    assert "robustness:" in printed
    assert "sensitivity:" in printed


@pytest.mark.parametrize("detector", ["nr7_breakout", "failure_test_2b", "sr_fade_range"])
def test_baseline_studies_the_other_built_in_detectors(export: Path, tmp_path: Path, detector: str) -> None:
    script = load()
    out = tmp_path / "research"
    argv = [
        "baseline",
        "--detector",
        detector,
        "--symbols",
        "XAUUSD",
        "--history",
        str(export),
        "--out",
        str(out),
    ]
    assert script.main(argv) == 0
    trials = Ledger(out / "ledger.jsonl").trials()
    _, grid = script.GRIDS[detector]
    assert [t.split for t in trials] == [Split.IN_SAMPLE] * len(grid) + [Split.WALK_FORWARD]
    assert trials[-1].hypothesis["family"] == detector
    assert len(list(out.glob(f"report_baseline_{detector}_*.json"))) == 1


DOJI = {
    "id": "OP-1", "version": 1, "setup_tag": "doji_probe",
    "long": {"all": [{"feature": "m15.candle_dir", "op": "==", "value": "DOJI"}]}, "short": None,
    "invalidation": {"type": "atr", "tf": "trigger", "k": 1.0}, "target": {"type": "rr", "rr": 2.0},
    "mechanism": "A doji on a flat market: a probe that must fail the gate.",
}  # fmt: skip


def args(export: Path, tmp_path: Path, *extra: str) -> list[str]:
    return [*extra, "--symbols", "XAUUSD", "--history", str(export), "--out", str(tmp_path / "research"),
            "--evidence", str(tmp_path / "evidence")]  # fmt: skip


def test_dsl_hypotheses_from_a_file_go_through_the_loop(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ideas = tmp_path / "ideas.json"
    ideas.write_text(json.dumps([DOJI]))
    script = load()
    assert script.main(args(export, tmp_path, "dsl", "--file", str(ideas), "--spend-holdout")) == 0
    (trial,) = Ledger(tmp_path / "research" / "ledger.jsonl").trials()
    assert (trial.split, trial.origin.value) == (Split.WALK_FORWARD, "operator")
    printed = capsys.readouterr().out
    assert "OP-1 doji_probe" in printed and "failed the walk-forward part of E1" in printed  # noqa: PT018
    assert not (tmp_path / "evidence").exists()
    assert script.main(args(export, tmp_path, "dsl")) == 2  # --file is required


def test_llm_needs_an_api_key(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script = load()
    monkeypatch.setattr(
        script, "Settings", lambda: SimpleNamespace(DEEPSEEK_API_KEY=None, CONFIG_PATH=tmp_path / "none.yaml")
    )
    assert script.main(args(export, tmp_path, "llm")) == 2
    assert "DEEPSEEK_API_KEY" in capsys.readouterr().err


def test_llm_rounds_propose_and_judge(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script = load()
    idea = {k: v for k, v in DOJI.items() if k not in ("id", "version")}
    broken = {**idea, "setup_tag": "broken", "long": {"all": [{"feature": "nope", "op": "==", "value": 1}]}}
    fake = FakeLLM([{"hypotheses": [idea, broken]}])
    monkeypatch.setattr(
        script, "Settings",
        lambda: SimpleNamespace(
            DEEPSEEK_API_KEY=SecretStr("k"), DATABASE_URL=f"sqlite:///{tmp_path / 'x.db'}",
            CONFIG_PATH=tmp_path / "none.yaml",
        ),
    )  # fmt: skip
    monkeypatch.setattr(script, "DeepSeekClient", lambda *a, **kw: fake)
    assert script.main(args(export, tmp_path, "llm", "--rounds", "2")) == 0
    printed = capsys.readouterr().out
    assert "round 1: 1 valid, 2 rejected" in printed and "round 2:" in printed  # noqa: PT018
    assert "unknown feature 'nope'" in printed
    prompt = fake.requests[-1].messages[1].content
    assert "doji_probe | LONG m15.candle_dir == DOJI" in prompt  # round 2 sees round 1 in the ledger
    assert "DESCRIPTIVE TABLES" in prompt  # (empty here: 10 days of bars never warm the indicators up)
    trials = Ledger(tmp_path / "research" / "ledger.jsonl").trials()
    assert [t.split for t in trials] == [Split.WALK_FORWARD]  # the same idea twice is one trial


def test_the_scheduled_run_is_due_once_per_new_export(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Roadmap 8.7: the weekly run studies the configured detectors (holdout included when the walk-forward
    passes), skips the LLM without a key, and does not run again until new history arrives."""
    script = load()
    monkeypatch.setattr(
        script, "Settings", lambda: SimpleNamespace(DEEPSEEK_API_KEY=None, CONFIG_PATH=tmp_path / "none.yaml")
    )
    out = tmp_path / "research"
    assert script.main(args(export, tmp_path, "scheduled")) == 0
    printed = capsys.readouterr().out
    assert "scheduled research: first scheduled run" in printed
    assert "holdout set: generation 1" in printed
    assert "=== baseline --detector mtf_trend_pullback" in printed
    assert "no DEEPSEEK_API_KEY: the LLM researcher is skipped" in printed
    assert (out / "holdout.json").is_file()
    assert (out / "schedule.json").is_file()
    families = {t.hypothesis.get("family") for t in Ledger(out / "ledger.jsonl").trials()}
    assert families == {"mtf_trend_pullback", None}  # the family trial and its grid variants
    assert script.main(args(export, tmp_path, "scheduled")) == 0
    assert "not due: last run" in capsys.readouterr().out
    assert script.main(args(export, tmp_path, "scheduled", "--force")) == 0
    assert "scheduled research: forced" in capsys.readouterr().out


class EveryHour:
    """A stub basket strategy: a BUY on every H1 close, 30-minute hold (exercises the whole command)."""

    name = "every_hour"
    version = "0"
    setup_tag = "every_hour"
    symbols = ("XAUUSD",)
    needs = (Timeframe.H1,)
    max_trades_per_day = None

    def params(self) -> dict[str, int]:
        return {"hold": 30}

    def signals(self, data: dict[Timeframe, Any], tick: float, symbol: str = "") -> list[Signal]:
        h1 = data[Timeframe.H1]
        return [Signal(decided_at=int(t) + 60, side=Side.BUY, setup_tag="every_hour", stop_distance=1.0,
                       max_hold=30) for t in h1.t]  # fmt: skip


def test_basket_without_older_data_reports_the_searched_period_only(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    script = load()
    monkeypatch.setitem(script.STRATEGIES, "every_hour", {"frozen": EveryHour()})
    out = tmp_path / "research"
    code = script.main(["basket", "--strategy", "every_hour", "--history", str(export), "--out", str(out)])
    assert code == 0
    printed = capsys.readouterr().out
    assert "no data before --until" in printed  # the whole export is after 2025-10-01
    assert "searched year (in-sample, parity only): n=" in printed
    assert [t.split for t in Ledger(out / "ledger.jsonl").trials()] == [Split.IN_SAMPLE]


def test_basket_judges_the_pre_registered_window(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    script = load()
    monkeypatch.setitem(script.STRATEGIES, "every_hour", {"frozen": EveryHour()})
    out = tmp_path / "research"
    argv = [
        "basket",
        "--strategy",
        "every_hour",
        "--until",
        "2026-03-07",
        "--history",
        str(export),
        "--out",
        str(out),
    ]
    assert script.main(argv) == 0
    printed = capsys.readouterr().out
    assert "pre-registered test (data the workshop never searched):" in printed
    assert "verdict: FAILED" in printed  # flat bars: every trade times out at 0R
    assert [t.split for t in Ledger(out / "ledger.jsonl").trials()] == [Split.IN_SAMPLE, Split.WALK_FORWARD]
    (report,) = out.glob("report_basket_every_hour_*.json")
    data = json.loads(report.read_text())
    assert data["passed"] is False
    assert len(data["pre_registered"]["segments"]) == 5  # folds + 1
    assert "diagnostics" in data
    assert "sensitivity" in data
    assert "robustness:" in printed
    assert "sensitivity:" in printed


def test_basket_walks_forward_over_declared_variants(export: Path, tmp_path: Path) -> None:
    script = load()
    argv = ["basket", "--strategy", "ict_dmss", "--symbols", "XAUUSD", "--until", "2026-03-07",
            "--history", str(export), "--out", str(tmp_path / "r")]  # fmt: skip
    assert script.main(argv) == 0  # M30 is built from M15; flat bars give no signal


def test_basket_refuses_without_a_strategy_or_data(export: Path, tmp_path: Path) -> None:
    script = load()
    assert script.main(["basket", "--history", str(export), "--out", str(tmp_path)]) == 2
    argv = [
        "basket",
        "--strategy",
        "candle_streak",
        "--symbols",
        "NOPE",
        "--history",
        str(export),
        "--out",
        str(tmp_path),
    ]
    assert script.main(argv) == 2
