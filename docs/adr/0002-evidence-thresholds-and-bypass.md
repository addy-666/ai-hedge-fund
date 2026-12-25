# ADR 0002 — Lightened evidence thresholds and explicit bypass toggle

- **Date:** 2026-12-25
- **Status:** Accepted (operator decision; modifies threshold defaults and adds opt-in bypass to `ADR 0001`)

## Context

`ADR 0001` required strict E1/E2/G-LLM evidence thresholds (`min_oos_signals=200`, `min_holdout_signals=60`,
`min_forward_signals=100`, `min_paired_signals=150`, `min_positive_fold_share=0.6`, `fdr_q=0.10`) and
permitted bypassing evidence only in `DEMO` (`engine.demo_orders_without_evidence`, roadmap `10.11`).

At the operator's request (2026-12-25), the system should:
1. Keep E1/E2/G-LLM **enabled on `LIVE` by default** (`SIM` and `DEMO` override behavior preserved).
2. **Lighten the default thresholds** so smaller-sample strategies can validate without waiting years, while
   still rejecting clear negative-expectancy losers and high-correlation clones.
3. Provide an **explicit opt-in toggle** (`engine.bypass_evidence_gates`, default `false`) to bypass E1/E2/G-LLM
   even in `LIVE` when the operator explicitly chooses to do so.

## Decision

1. **Updated `ResearchConfig` / `IncubationConfig` defaults:**
   - `fdr_q`: `0.10` → `0.15`
   - `min_oos_signals`: `200` → `80`
   - `min_positive_fold_share`: `0.60` → `0.50`
   - `min_holdout_signals`: `60` → `30`
   - `min_forward_signals`: `100` → `30`
   - `min_paired_signals`: `150` → `60`
2. **Explicit bypass toggle (`engine.bypass_evidence_gates: bool = False`):**
   - Turning `false → true` via the API requires 5-minute re-authentication (`RISKIER_WHEN_TRUE`).
   - Every boot with `bypass_evidence_gates: true` emits a `CRITICAL` `evidence.override` event, warning log,
     and operator notification, and flags `evidence_override: true` in `/api/system`.
   - `require_evidence` and `require_g_llm` honor `bypass_all=True` in any mode, including `LIVE`.
3. **Unchanged hard risk invariants:** `risk/` sizing, ATR stop clamps, daily/weekly loss limits, drawdown
   halts, consecutive-loss cooldown, kill switch, Guardian EA, and idempotent execution remain mandatory and
   cannot be bypassed by this toggle.

## Consequences

- Smaller sample thresholds increase statistical false-positive risk vs. `ADR 0001`; the Phase 12 decay
  monitor/hibernation ladder (`12.6`) and hard `risk/` caps serve as the live backstop.
- Operators can still raise thresholds back to `ADR 0001` levels in `config/trading.yaml` at any time.
