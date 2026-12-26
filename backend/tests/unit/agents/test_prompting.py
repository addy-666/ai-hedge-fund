"""Prompt system (roadmap 4.3): golden rendering, stable prefix, released templates immutable."""

from __future__ import annotations

import os
from decimal import Decimal as D
from pathlib import Path

import pytest

from aifund.agents.analyst import Analyst
from aifund.agents.prompting import (
    PROMPTS_DIR,
    PromptLibrary,
    atr_candles,
    fmt,
    released_templates,
    template_sha256,
)
from aifund.config.trading_config import LLMConfig
from tests.unit.agents.inputs import PLAYBOOKS, analyst_input, bars

GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "prompts" / "analyst_v1.golden.txt"
CFG = LLMConfig(analyst_model="m", auditor_model="m")


def render_text() -> str:
    analyst = Analyst(llm=None, cfg=CFG, playbooks=PLAYBOOKS)  # type: ignore[arg-type]
    rendered = PromptLibrary().render("analyst", 1, analyst.context(analyst_input()))
    return "\n".join(f"=== {m.role} ===\n{m.content}" for m in rendered.messages) + "\n"


def test_rendered_prompt_matches_the_golden_file() -> None:
    text = render_text()
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(text)
    assert text == GOLDEN.read_text(), "prompt rendering changed: review the diff, then UPDATE_GOLDEN=1"


def test_stable_prefix_first_and_json_asked_for() -> None:
    analyst = Analyst(llm=None, cfg=CFG, playbooks=PLAYBOOKS)  # type: ignore[arg-type]
    rendered = PromptLibrary().render("analyst", 1, analyst.context(analyst_input()))
    system, user = (m.content for m in rendered.messages)
    assert "JSON" in system  # JSON output mode requires the word
    assert "LESSONS FROM OUR OWN TRADE HISTORY" in system and "(none yet)" in system  # noqa: PT018
    assert "4150" not in system  # nothing that changes per bar sits in the cached prefix
    assert user.startswith("SYMBOL XAUUSD | trigger M15")
    assert rendered.token_estimate > 300


def test_released_templates_are_immutable() -> None:
    released = released_templates()
    templates = sorted(p.name for p in PROMPTS_DIR.glob("*.j2"))
    assert templates == sorted(released), "every template must be registered in prompts/released.json"
    for name, sha in released.items():
        actual = template_sha256(PROMPTS_DIR / name)
        assert actual == sha, f"{name} changed after release (sha {actual}): create a new _v<n+1> template"


def test_candles_are_atr_normalised_relative_to_the_last_close() -> None:
    candles = atr_candles(bars(3), D("2"))
    # closes 4140.0, 4140.5, 4141.0 (the reference); the last candle: open 4140 -> -0.50, high 4143 -> +1.00
    assert [c["c"] for c in candles] == ["-0.50", "-0.25", "+0.00"]
    assert (candles[-1]["o"], candles[-1]["h"], candles[-1]["l"]) == ("-0.50", "+1.00", "-1.50")
    assert candles[-1]["close"] == "4141"
    assert atr_candles(bars(3), D("0")) == []


@pytest.mark.parametrize(
    ("value", "text"),
    [(None, "na"), (True, "true"), (7, "7"), (4150.28, "4150.28"), (D("0.0290"), "0.029"),
     (0.00001234, "0.000012"), ("BULL", "BULL")],
)  # fmt: skip
def test_number_formatting_is_deterministic(value: object, text: str) -> None:
    assert fmt(value) == text  # type: ignore[arg-type]  # never scientific notation


def test_the_release_hash_ignores_line_endings(tmp_path: Path) -> None:
    source = (PROMPTS_DIR / "analyst_v1.j2").read_bytes()
    crlf = tmp_path / "analyst_v1.j2"
    crlf.write_bytes(source.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))  # a Windows checkout
    assert template_sha256(crlf) == template_sha256(PROMPTS_DIR / "analyst_v1.j2")


def test_the_intermarket_block_is_for_v2_only() -> None:
    """Roadmap 10.4: v1 renders exactly as released even with cross-asset features in the snapshot;
    analyst_v2 shows them, one line per other market, a shut one as such."""
    from dataclasses import replace

    from aifund.agents.prompting import feature_table, intermarket_table

    inp = analyst_input()
    xa = {"xa.eurusd.corr100": 0.41, "xa.eurusd.ret24_z": 1.3, "xa.eurusd.ema_stack": "BULL",
          "xa.btcusd.corr100": None, "xa.btcusd.ret24_z": None,
          "m15.dist_ema100_atr": 0.5, "ctx.hour_utc": 10}  # fmt: skip
    snap = inp.snapshot.model_copy(update={"features": {**inp.snapshot.features, **xa}})
    assert feature_table(snap) == feature_table(inp.snapshot)
    assert intermarket_table(snap) == [
        "BTCUSD: closed (no fresh bars)",
        "EURUSD: corr100=0.41 ema_stack=BULL ret24_z=1.3",
    ]
    assert intermarket_table(inp.snapshot) == []
    analyst = Analyst(llm=None, cfg=CFG, playbooks=PLAYBOOKS)  # type: ignore[arg-type]
    with_xa = replace(inp, snapshot=snap)
    v1 = PromptLibrary().render("analyst", 1, analyst.context(with_xa)).messages
    assert "\n".join(f"=== {m.role} ===\n{m.content}" for m in v1) + "\n" == GOLDEN.read_text()
    (system, user) = PromptLibrary().render("analyst", 2, analyst.context(with_xa)).messages
    assert "INTERMARKET shows the other markets we watch" in system.content
    assert "EURUSD: corr100=0.41 ema_stack=BULL ret24_z=1.3" in user.content
    assert "how XAUUSD and it moved together" in user.content
    (_, empty) = PromptLibrary().render("analyst", 2, analyst.context(inp)).messages
    assert "(no other markets)" in empty.content


def test_full_feature_table_and_analyst_open_v1() -> None:
    from dataclasses import replace

    from aifund.agents.prompting import feature_table, full_feature_table

    inp = analyst_input([])
    extra = {
        "m15.dist_ema100_atr": 0.5,
        "ctx.hour_utc": 10,
        "xa.eurusd.corr100": 0.41,
        "xa.eurusd.ret24_z": 1.3,
    }
    snap = inp.snapshot.model_copy(update={"features": {**inp.snapshot.features, **extra}})
    inp_full = replace(inp, snapshot=snap)
    assert "dist_ema100_atr" not in feature_table(snap)
    assert "hour_utc" not in feature_table(snap)
    table = full_feature_table(snap)
    assert "dist_ema100_atr=0.5" in table
    assert "hour_utc=10" in table
    assert "xa." not in table.lower()

    open_analyst = Analyst(
        llm=None,  # type: ignore[arg-type]
        cfg=CFG,
        playbooks=PLAYBOOKS,
        version=1,
        require_setup=False,
        prompt="analyst_open",
        agent="freeform",
    )
    rendered = PromptLibrary().render("analyst_open", 1, open_analyst.context(inp_full))
    system, user = (m.content for m in rendered.messages)
    assert "JSON" in system
    assert "SHADOW" in system
    assert "dist_ema100_atr=0.5" in user
    assert "hour_utc=10" in user
    assert "INTERMARKET" in user
    assert "EURUSD: corr100=0.41 ret24_z=1.3" in user
    assert "(none detected)" in user
