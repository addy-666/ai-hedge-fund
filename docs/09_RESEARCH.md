# 09 — Edge Research & Evidence Gates

The rest of the spec makes the system **safe**; this document is about whether it deserves to trade at all.
Nothing here promises an edge. It builds the machinery that finds out, cheaply and honestly, whether a
strategy — deterministic or LLM-proposed — has one, and it stops the system from trading a strategy that
has not shown one. See ADR `adr/0001-edge-evidence-before-intelligence.md`.

```text
hypothesis (playbook detector, parameter variant, or LLM-proposed entry rule in the DSL)
      ▼
Signal study (research/signals.py)   every candidate on every closed trigger bar → counterfactual trade,
      │                               the LIVE stop planner and the LIVE fill rule, net of spread/costs
      ▼
Statistics + walk-forward            expectancy in R, bootstrap CI, p-value, per-fold stability;
(research/stats.py, walkforward.py)  parameters chosen in-sample, judged only out-of-sample
      ▼
Trial ledger (research/ledger.py)    every hypothesis ever evaluated → Benjamini–Hochberg across ALL of them
      ▼
Locked holdout (single use)          the most recent slice of history, evaluated once per hypothesis
      ▼
RESEARCH-VALIDATED record            → may be enabled in PAPER (evidence gate E1)
      ▼
Forward confirmation (PAPER/DEMO)    shadow virtual trades on live data after the model's training cutoff (E2)
      ▼
Orders (DEMO → LIVE ladder, 06 §10)
```

---

## 1. Principles

1. **Evidence before intelligence.** An LLM layer, a learning loop or a UI cannot rescue a strategy with no
   edge. Each strategy must clear the gates below before it may send orders outside SIM.
2. **Research uses the production maths.** Stops come from `risk/stops.plan_stops` (the ATR clamps and RR
   band), exits from `reconcile/virtual.simulate` → `market/fills.exit_on_bar` (SL first, gaps at the open,
   bid/ask sides), expiry from the configured time stop and the session calendar's pre-close flatten. A
   research number and a live number differ only by what research cannot model (below), never by formula.
3. **Every signal counts.** The study measures each detector candidate as an independent counterfactual trade,
   whatever the portfolio would have done (guards, limits, one-position-per-symbol). That is the *signal's*
   expectancy; the portfolio replay (`scripts/replay.py`) remains the plumbing test. This multiplies the
   sample the statistics see — the baseline fires far too rarely for its trades alone to be evidence.
4. **Parameters are chosen in-sample and judged out-of-sample.** Only concatenated out-of-sample folds are
   reported as the result of a walk-forward. In-sample numbers are diagnostics.
5. **Every trial is counted.** The ledger records every hypothesis evaluated, including failures, so the
   false-discovery control reflects the true search effort (grid points, LLM proposals, manual ideas).
6. **The holdout is spent once.** The most recent `holdout_fraction` of history is locked — a fixed window
   recorded in `data/research/holdout.json` on the first run. A hypothesis may be evaluated on it at most once
   (the ledger enforces it); results on it are never shown to the LLM. The window rolls forward (8.7) only onto
   `research.holdout_roll_days` of NEW data: the next holdout is exactly the bars after the old window, and the
   old holdout joins the walk-forward history; each window allows one look per hypothesis.
7. **LLM-proposed hypotheses are data-snooped at the idea level** (the model has read about what worked in
   the past). In-sample/holdout success is therefore necessary, not sufficient: forward confirmation on data
   after the model's training cutoff (E2) is mandatory before orders.

What research cannot model — and live must confirm: the real spread at the exact fill time (bars carry one
spread per bar), slippage beyond the configured allowance, requotes, swap on positions held past rollover
(the default profile flattens before long closes), liquidity, and the portfolio interactions the study ignores.

## 2. Signal study — `research/signals.py`

Inputs: history root (Parquet, `adapters/history_store.py`), symbols, [start, end), a profile (trigger /
setup / context TFs, `bars_per_tf`), detectors, `StopsConfig`, position-management expiry settings, session
calendars, cost model.

For every closed trigger bar in the window:

- Build the snapshot with `market/features.build_snapshot` from the bars CLOSED at that bar's close time
  (identical inputs to the pipeline; higher-timeframe features are cached by their last closed bar, which
  changes nothing numerically).
- Skip bars the live pipeline would skip on data alone: session closed, inside the no-entries window before a
  long close, spread over the symbol's `max_spread_points` or `max_spread_to_atr` (the bar's own spread
  stands in for the tick).
- For each candidate: `plan_stops` with entry = next trigger bar's open (ask for BUY), the candidate's
  invalidation and target, the stops-timeframe ATR, the symbol spec. Then `simulate` over the finest bars that
  cover the trade (M1 when the export covers the window, else M5 — recorded per signal as `resolution`).
- Costs: spread is inside the fills; `commission_per_lot` and `slippage_points` (applied adversely at entry
  and at stop exits) are converted to R with the signal's own stop distance.

Output: one `SignalOutcome` per candidate — symbol, bar time, direction, setup tag, detector version and
params hash, entry, SL/TP distances, exit reason, R net of costs, MAE/MFE in R, resolution, and the
entry-time feature values (for the pattern miner and the LLM researcher's in-sample summaries).

Determinism: same inputs → identical outcomes (tested). Parity: for a bar the portfolio replay traded, the
study's gross R equals the replay trade's R within one spread (tested on the committed synthetic fixture).

## 3. Statistics & walk-forward — `research/stats.py`, `research/walkforward.py`

Per sample of R values: n, mean (expectancy), median, win rate, profit factor, sum, max drawdown in R
(cumulative in time order), mean R per calendar month, **seeded bootstrap 90% CI of the mean** (2,000
resamples) and a **one-sided p-value** for mean > 0 (bootstrap of the centred sample). Deterministic given
the seed. Pure numpy.

Walk-forward (anchored): the pre-holdout history is cut into `folds` consecutive test windows; for each, the
parameter set with the best in-sample objective (mean R with a minimum-n floor; ties → fewer trades
dropped, then the grid's first) is chosen on all data before the window and evaluated on the window. The
concatenated out-of-sample R series is the result; the report also shows per-fold means and the share of
positive folds. A grid of one point is a plain out-of-sample split.

### 3.1 Robustness diagnostics (roadmap 12.2) — `stats.py`, `research/diagnostics.py`

Diagnostic only (never alters gate E1, ledger trials, or holdout rules), emitted by `research.py` `baseline`,
`basket`, and `momentum`:

- **Sortino ratio** (per trade, `target = 0`): `(mean(r) - target) / sqrt(mean(min(r - target, 0)^2))` over
  all `n` outcomes (`None` if empty or zero downside deviation).
- **Recovery factor**: `sum(r) / max_drawdown` on the time-ordered R curve (`None` if empty or zero drawdown).
- **Monte Carlo drawdown & ruin envelope**: shuffles the time-ordered R sample *without replacement* (preserving
  total R while measuring sequence risk; default 2,000 seeded shuffles) and reports `dd_p50`, `dd_p95`,
  `dd_p99`, `dd_max`, and `ruin_prob = P(max_dd >= ruin_threshold_r)` (default `10.0R`).
- **Parameter sensitivity**: across all populated variants (`n > 0`) in the declared grid, reports
  `positive_share`, `mean_spread` (`max - min`), `mean_std`, `median_mean`, `best_variant`, `worst_variant`,
  and `fragile` (`True` when `n_variants >= 2`, `positive_share < 0.5`, and `median_mean <= 0`).

### 3.2 Meta-labeling & candidate ranking (roadmap 12.4) — `research/meta_label.py`

Pure-NumPy Model B baseline (zero new dependencies per `AGENTS.md` invariant 13; an ADR is required before
introducing `scikit-learn` or `XGBoost`):

- **Features:** automatically selects registered scale-free numeric/boolean features with
  `available_at_entry=True` (via `strategies/dsl_detector.entry_feature`; raw prices, strings, proposal fields,
  and unregistered keys are excluded). Missing/non-finite values impute to the training-fold median and are
  standardized using the training-fold mean and std (zero-variance columns map to `0.0`).
- **Heads:** unpenalized-intercept L2-regularized Logistic Regression (IRLS / Newton-Raphson) predicting
  `P(net R > 0)` (with exact constant `0.0`/`1.0` handling for single-class folds), plus closed-form Ridge
  Regression heads predicting `E[net R]`, `E[MAE in R]` (clamped `<= 0`), `E[MFE in R]` (clamped `>= 0`), and
  `E[hold minutes]` (clamped `>= 0`).
- **Purged & embargoed walk-forward (`purged_meta_walk_forward`):** for each anchored test window
  `[test_start, test_end)`, only outcomes that entered at/after `start` and exited strictly before
  `test_start - embargo` enter training; overlapping and embargoed trades are purged so neither labels nor
  scaling leak across fold boundaries.
- **Candidate ranker (`rank_candidates`) & promotion gate (`MetaGate`):** filters candidates by
  `min_expected_net_r` and `min_win_prob`, ranks by `expected_net_r` then `p_win` (deterministic tie-break),
  optionally deduplicates by symbol, and reports Brier score vs. base rate, retention, and whether the
  meta-filtered OOS series beats the unranked baseline (`filtered_n >= min_oos_signals`,
  `filtered_mean > baseline_mean`, `filtered_mean > 0`, `positive_fold_share >= min_positive_fold_share`).

### 3.3 Deterministic exit upgrades (roadmap 12.5) — `research/basket/exits.py`

Research-first exit overlays on top of `research/basket/harness.py` (all strictly closed-bar causal; no
money-path edits to `risk/position_manager.py` until a policy passes real-data walk-forward validation):

- **Partial TP** (`partial_tp_r`, `partial_tp_fraction`, `move_sl_to_be_after_partial`): checks SL first on
  every bar; books the slice at `+partial_tp_r` once touched; break-even tightening activates on the *next*
  bar so intrabar pullback ordering is never guessed.
- **Swing-structure trail** (`swing_side`, `swing_buffer_r`): reuses `market/indicators.confirmed_swings`
  strictly from bars `<= i - 1`; tighten-only; skips levels already crossed past bar `i`'s open (SELL adds
  the previous bar's spread).
- **Setup-invalidation close** (`invalidation_r`): closes at bar `i`'s open (`CloseReason.ENGINE`) when
  closed bar `i - 1` finishes adversely beyond `invalidation_r × initial_stop_distance`.
- **Walk-forward comparison (`evaluate_exit_policies`):** compares each candidate against `BASELINE_EXIT`
  using anchored `walk_forward` (`research/walkforward.py`) and marks a policy `validated` only when
  `n >= min_train_signals`, `mean > baseline_mean`, `mean > 0`, and `positive_fold_share >= 0.5`.

## 4. Trial ledger — `research/ledger.py`

Append-only JSON lines under `<repo>/data/research/ledger.jsonl` (research artefact, not engine state; it is
copied into the evidence record a strategy is enabled with). One line per evaluation:
`trial_id` (hash of hypothesis + window + data manifest), hypothesis (detector id/version, params, or DSL),
symbols, profile, window, split (`in_sample` | `walk_forward` | `holdout`), n, mean R, CI, p-value, origin
(`grid` | `llm` | `operator`), and created_at. Re-evaluating an identical trial does not add a count.

- **FDR:** Benjamini–Hochberg at `research.fdr_q` over the p-values of *every* distinct hypothesis in the
  ledger (walk-forward split). A hypothesis "survives" only if it survives against the whole ledger.
- **Holdout:** at most one `holdout` line per hypothesis per holdout window (an overlapping window counts as
  the same); a second request is refused.

Scheduled research (8.7, `scripts/research.py scheduled`, Windows task `aifund-research` after
`export_history.py --update`): due when `research.schedule_days` (7) have passed since the last run AND the
export changed (its fingerprint); rolls the holdout when due, runs the `baseline` study of every built-in
detector in `strategy.detectors` and `research.scheduled_llm_rounds` researcher rounds (with a DeepSeek key),
all with the holdout spend enabled; BH always runs over the whole ledger. A replaced or cut export that no
longer covers the recorded holdout stops research (`HoldoutError`) instead of guessing.

## 5. Entry-rule DSL detector — `strategies/dsl_detector.py`

The format hypotheses are written in (by the LLM researcher, the operator, or a playbook). Shares the
condition grammar with the learned-rule DSL (`04` §5: `all`/`any`, the same ops, registry features with
`available_at_entry=True` only, numeric thresholds within the feature's range):

```json
{
  "id": "H-0007", "version": 1, "setup_tag": "h1_trend_m15_rsi_reclaim",
  "long":  {"all": [{"feature": "h4.ema50_above_ema200", "op": "==", "value": true},
                     {"feature": "m15.rsi14", "op": "between", "value": [35, 50]}]},
  "short": "mirror",
  "invalidation": {"type": "atr", "tf": "trigger", "k": 1.5},
  "target": {"type": "rr", "rr": 2.0},
  "mechanism": "Pullbacks in an H4 uptrend that reclaim RSI mid-range resume the trend."
}
```

`"mirror"` builds the SHORT side by the registry's declared mirror of each feature (e.g. `rsi14` → 100 −
value, `ema50_above_ema200` → negation, `dist_*_atr` → sign flip); a feature without a declared mirror makes
`"mirror"` invalid (write the short side explicitly). A missing feature value → no signal.

Implementation notes (R.5):

- The grammar lives in `market/conditions.py` (validation, pure evaluation, canonical form + SHA-256,
  mirroring): `rules` and `strategies` are independent layers and may not import each other, so both use it
  from `market`. Mirrors are declared per feature in `market/feature_registry.py` (`Mirror`: SAME, NEGATE,
  COMPLEMENT (100 − v), NOT, CATEGORY (BULL↔BEAR, TREND_UP↔TREND_DOWN), optionally with a partner feature:
  `low_dist_ema50_atr` ↔ −`high_dist_ema50_atr`, `stoch_cross_up` ↔ `stoch_cross_down`, the wicks, the swing
  distances, PDH/PDL). A test checks every declared mirror against snapshots built on the price-reflected
  market; the only approximate one is `bb_width_pct_rank100` (width / SMA depends on the price level).
- Entry hypotheses may use bar and context features only (not portfolio or proposal fields) and no raw price
  levels (`close`, `atr14`): hypotheses must transfer between symbols and years. At most 6 predicates a side;
  every timeframe referenced must be in the profile.
- Levels are prices: invalidation = trigger close ∓ k·ATR, target = close ± rr·k·ATR; the live stop planner
  measures them from the real entry, adds its buffer and the spread, and clamps them — so the realised stop is
  slightly wider than k·ATR and the realised RR slightly below `rr`, as it would be live.
- `params_sha256` hashes the behaviour (setup tag, both resolved sides, levels), not the prose: a `"mirror"`
  and the same short side written out hash the same.

## 6. LLM researcher — `agents/researcher.py`, loop in `research/loop.py`

The LLM's job in research is **hypothesis generation**, not judgement:

- Input: the feature registry (names, units, descriptions, mirrors), the playbook cards, and a summary of the
  ledger restricted to **in-sample / walk-forward** results (never holdout), including failures, plus
  descriptive in-sample tables (expectancy by session, regime, HTF alignment) from signal studies.
- Output (strict schema, DeepSeek JSON mode): ≤ `research.max_hypotheses_per_run` DSL hypotheses, each with
  a mechanism; invalid ones are dropped with the validation error recorded (one repair attempt, as `03` §7.3).
- The loop evaluates each valid hypothesis by walk-forward over the pre-holdout history, writes the ledger,
  applies BH across the whole ledger, and spends the holdout only on survivors. A hypothesis that also passes
  the holdout gate becomes a **research-validated** record with a DRAFT playbook card for operator approval.
- Budget: the LLM calls go through the same adapter, budget and `llm_calls` accounting as trading calls.

Implementation notes (R.6):

- `agents/researcher.py` + prompt `researcher_v1.j2` (released, hash-pinned). Model `llm.auditor_model`
  with `auditor_timeout_s` (offline work; may be the slower reasoning model). Each proposed item is
  validated on its own (strict `EntryHypothesis`, registry, ranges, profile timeframes); if the reply is
  malformed or any item is invalid, ONE repair call lists the problems and asks for corrected versions of the
  rejected ones only; what is still invalid is dropped with its reason. Ids are assigned by the engine from
  the behaviour hash (`H-<sha[:10]>`), so an idea proposed twice is one hypothesis.
- The holdout never reaches the model, enforced twice: `research/loop.py` builds the ledger summary without
  holdout trials and the descriptive tables only from signals that entered before the holdout start (it
  raises otherwise), and the agent refuses a brief containing a holdout line.
- Descriptive tables come from a PROBE detector (alternating LONG/SHORT on every trigger bar, default stops):
  mean R by direction, session, setup-TF regime and higher-timeframe alignment.
- Features that are always null today (the news-distance features, until 5.7b) and D1-only context features
  in a profile without D1 are neither shown to the model nor accepted in a hypothesis.
- A research-validated hypothesis gets an evidence record (`config/evidence/`, §7) and a DRAFT card
  (`data/research/drafts/<id>.yaml`); the operator approves it into `config/playbooks/`.
- `scripts/research.py dsl --file ideas.json` runs operator hypotheses through the same loop (origin
  `operator`); `scripts/research.py llm --rounds N` runs the researcher (each round sees the updated ledger).

Cross-asset research (roadmap 10.3):

- Hypotheses may use the `xa.<instrument>.*` features (`02` §3). The study reads every instrument's bars
  that had closed at each trigger close, exactly as the engine does (`signals.CrossAssetSpec`); research
  history loads the references on `cross_asset.timeframe` only, and one never exported is absent (null
  features, the hypothesis does not fire). `HistoryEvaluator.instruments` lists the instruments that HAVE
  history; the brief carries them.
- `researcher_v2.j2` (`research.researcher_prompt_version: 2`) adds intermarket mechanisms to the guidance,
  the mirror rule for other markets ("the mirror turns every market upside down") and a CROSS-ASSET
  FEATURES table naming the instruments. A proposal on an instrument without data is rejected before it is
  tested: it could never fire and would only enlarge the FDR family. v1 renders exactly as before.
- Curated intermarket hypotheses: `config/research/intermarket_<symbol>.json`, one file per traded symbol,
  each about OTHER markets only (a symbol never sees itself). The DSL has no symbol condition, so run each
  file on its own symbol — the evidence record then names only that symbol and the engine deploys it only
  there: `research.py dsl --file ../config/research/intermarket_xauusd.json --symbols XAUUSD`.

## 7. Evidence gates

| Gate | Where | Pass condition (defaults in `research:` config) |
|---|---|---|
| **E1 research-validated** | before a detector/playbook may run outside SIM | walk-forward OOS: n ≥ `min_oos_signals` (200), mean R > 0, CI lower bound > 0 net of costs, ≥ 60% positive folds; survives BH at q = `fdr_q` (0.10) against the whole ledger; holdout (single use): n ≥ `min_holdout_signals` (60), mean R > 0 |
| **E2 forward confirmation** | before PAPER → DEMO orders for that strategy | ≥ `min_forward_signals` (100) shadow virtual trades on live data dated after the analyst model's training cutoff; forward mean R > 0 and its CI overlaps the research estimate |
| **G-LLM analyst uplift** | before the analyst replaces the baseline for orders | paired comparison over ≥ `min_paired_signals` (150) bars where both decided: analyst mean R − baseline mean R (virtual, same stops) minus LLM cost per signal in R has a CI lower bound > 0; otherwise the analyst stays in shadow |

The engine enforces E1 at startup: outside SIM, every enabled detector must reference an evidence record
(`config/evidence/*.json`, produced by the research loop, hash-checked against the detector's version and
params) with `gate = E1_PASSED` or later. Implementation (R.7): `config/evidence.py` (the record lives in `config` because
the research loop writes it and the engine reads it, and those layers may not import each other). A record
matches a detector on id, version, `params_sha256` (every detector exposes it), a symbol it lists and the
profile (trigger/setup/context) it was researched with; changed parameters make it STALE. The decision
pipeline checks every (symbol, detector) it would run when it is constructed and refuses to start, listing
every problem. SIM is exempt, and so is any configuration that cannot send an order: a **dry run**
(`strategy.dry_run`), or the analyst in shadow with the baseline off (`analyst_orders: false`,
`baseline_enabled: false`) — a shadow run is how a strategy collects forward (E2) evidence. **DEMO-only override**
(roadmap 10.11, operator decision 2026-10-06): `engine.demo_orders_without_evidence` waives E1 and G-LLM in DEMO
— on a DEMO account, which the MT5 startup check enforces — so the L2 order-plumbing soak can run before any
strategy has an edge. The config schema refuses it in every other mode, the gate functions ignore it outside
DEMO, every boot records an `evidence.override` event and a WARN notification, and the System page and the
L2 gates say it is on. LIVE always needs E1 (and E2 for L3). E2 and G-LLM are tracked on the dashboard and signed off in
`audit_log` (operator), like the L2/L3 rollout gates.

Implementation (R.9, G-LLM): while the analyst is enabled, every bar with a candidate records two SHADOW
virtual trades with the same stop planner — `SHADOW_BASELINE` (the strongest candidate at the baseline's
fixed confidence) and, when the analyst proposed a trade that its rules and the threshold let through,
`SHADOW_ANALYST` (virtual_trades.arm; a decision may carry one per arm). Its decisions reach the Risk Manager
only with `strategy.analyst_orders`; outside SIM that needs a sign-off for the exact prompt version and model
(`config/evidence/g_llm_<prompt>_<model>.json`, written by `scripts/uplift_report.py --sign-off NAME` only when
the gate passed; the pipeline refuses to start otherwise). Off, the baseline trades if enabled, else the
decision ends `SHADOW`. The paired report counts a bar once both shadows have finished; an arm that did not
trade earned 0R; the LLM cost is the decision's spend over the money one trade risks.

## 8. Throughput planning

Plan the calendar in **signals and trades, not weeks**. Every research report prints the measured signal
rate per symbol and the implied calendar time to: E1's `min_oos_signals`, E2's `min_forward_signals`, the
L2 gate's 100 closed trades (`06` §10), and the learning loop's first possible rule (`04` §6:
`min_matches_total` matches in one scope at ≤ 30% coverage). A strategy whose implied time to E2 exceeds
`research.max_months_to_evidence` (6) is reported as **too slow to validate**: add symbols, a faster trigger
timeframe, or a different hypothesis — do not lower the gates.

## 9. Short-horizon momentum, pooled (roadmap 11.11–11.15)

Specified 2026-10-16, **before any run**; revised the same day (still before any run) for the operator's two
constraints: the research history is the 15-month export (2025-07 → 2026-09; pre-holdout ≈ 11 months), and
each family must produce **100–200 trades a month** so its tests complete on that history. Everything in this
section is the pre-registration: changing a hypothesis, a grid or the universe after a result is seen makes it
a new trial (§4), never an edit.

Why these hypotheses. Every idea tested so far was a pattern searched on the same short history. Momentum is
the opposite kind: documented out-of-sample across decades and asset classes — time-series momentum
(Moskowitz, Ooi & Pedersen 2012) and intraday momentum, where the first part of the session predicts the rest
(Gao, Han, Li & Zhou 2018; Baltussen, Da, Lammers & Martens 2021) — with mechanisms (slow diffusion of
information, hedging flows), and consistent with the operator's own gold verdict (FOLLOW wins, fades lose).
The edge per instrument is small and comes from breadth, so each family is one hypothesis **pooled over every
symbol**, judged as a whole. The ideas come from the literature, so they are data-snooped at the idea level
(§1.7): E2 still applies.

How the frequency is reached. Not by shorter holds: the spread is a fixed cost while the move grows with the
square root of the holding time, so below about an hour the spread eats the edge (EURUSD on M15: spread ≈ 26%
of ATR). Frequency comes from **one decision per symbol per day, times many symbols**. The 12-month weekly
form of TSMOM needs years of history and is not part of this study; declare it again once a long export exists.

### 9.1 Hypotheses

Two families, each its own hypothesis with its own walk-forward. Each grid point gets an in-sample ledger row
(diagnostic) and the family one walk-forward row, which BH counts: the walk-forward pays for the choice among
the three out-of-sample, as `research.py baseline` does.

| Family | Decision (on a CLOSED bar) | Signal | Grid | Hold | Stop = R unit |
|---|---|---|---|---|---|
| `tsmom_daily` | every D1 close (server rollover) | sign of ln(close_t / close_{t−L}), close_{t−L} = the last D1 close at or before t − L | L = 14, **28**, 56 calendar days | the next D1 bar: from its first bar's open to the next D1 close | 1.5 × ATR20(D1) from the segment's entry |
| `intraday_momentum` | the end of the signal window after the exchange cash open | sign of the return over the signal window | window = open → +30 min, **prior cash close → open + 30 min**, open → +60 min | from the window's end to 15 min before the cash close | 1.0 × ATR20(D1) from the entry |

Bold = the declared default (used when a fold has too few training signals). Both sides trade (long when the
return is > 0, short when < 0; zero or missing history = no position). No target: a position ends at its time
exit or its stop. Stops are catastrophe stops (≈ 2 standard deviations of the hold's move); as the R unit they
give every symbol the same risk — the inverse-volatility weighting the literature uses.

- `tsmom_daily` calendar-day lookbacks make BTCUSD's 7-day weeks comparable with the rest.
- `intraday_momentum` anchors are exchange cash sessions in exchange local time: NAS100 / US30 09:30–16:00 New
  York, XAUUSD 08:20–13:30 New York (COMEX), GER40 09:00–17:30 Frankfurt, UK100 08:00–16:30 London, JPN225
  09:00–15:00 Tokyo; a half-day session uses its own close, a closed exchange day gives no signal. BTCUSD has no
  session and is not in this family. Exchange times are converted from server time (stored UTC + the
  manifest's offset, `research/basket/candles.py`) with the server's DST rule (New York + 7 h) and the
  exchange's zone — exact for every season without 11.10. Paths on M5 (the export's M1 is capped).

### 9.2 Segments, weekends, costs, swap

- **Weekday symbols are flat over weekends** in both families — the engine's flatten before long closes
  (`flatten_before_close_minutes`, `long_close_hours`), so the study is the form the engine can run. The
  Friday segment of `tsmom_daily` ends at that flatten; Monday's position (decided on Friday's D1 close) enters
  at Monday's first bar (`max_entry_delay` 3 days). No new position inside the no-entries window before a
  long close.
- A `tsmom_daily` **segment** is one D1 period of one symbol; each is one `SignalOutcome` (R = its P&L over its
  own R unit). Consecutive segments with the same sign are ONE live position: no spread at a continuing
  boundary; the stop is re-anchored and the size re-set (live: a partial close or add). Spread is paid at a
  real entry (sign change, after a stop, after a weekend flat) and a real exit. **The trade count is segments**
  — the live order count is lower when the sign persists.
- **Stress row** (diagnostic, not gated): the same segments with spread and slippage charged at every boundary
  — the cost if every day were closed and reopened.
- **Swap**: positions held through a rollover pay it (every continuing `tsmom_daily` night; triple on the
  symbol's `swap_rollover3days`), from `swap_long` / `swap_short` / `swap_mode` recorded by the exporter.
  Today's rates for all history; a positive swap counts as 0 (never a credit). An export without swap fields or
  a swap mode the harness does not implement stops the study. `intraday_momentum` never holds a rollover.

### 9.3 Universe and frequency

The universe is declared before the run and recorded on every ledger row: the symbols the operator is willing to
trade with the family, each exported over the same 15-month window (D1, H4, H1, M15, M5). **All or none**: the
result is the pooled universe's; per-symbol rows are diagnostics, and no symbol is dropped after seeing them
(selection on the outcome). A symbol in the evidence must be in `symbols:` before deployment.

Frequency target (operator, 2026-10-16): **100–200 trades a month per family**. Measured on the export, a
weekday symbol has ≈ 21.7 D1 bars a month and BTCUSD ≈ 30.

| Family | Symbols today | Today | Universe to export (same window) | Projected |
|---|---|---|---|---|
| `tsmom_daily` | XAUUSD, NAS100.r, BTCUSD | ≈ 74 / month | + EURUSD (15 months; today only 6), GER40, JPN225, XAGUSD, USDJPY, US30 | ≈ 200 / month |
| `intraday_momentum` | XAUUSD, NAS100.r | ≈ 43 / month | + GER40, JPN225, UK100, US30 | ≈ 130 / month |

The report prints the measured rate; a run below 100 a month is reported as **below the frequency target**
(add symbols — never a shorter hold or a second decision a day, which would be a new hypothesis). The
broker's symbol names (e.g. `GER40`, `JP225`) go in the run's `--symbols`.

### 9.4 Statistics and gate

- **Clustered bootstrap.** Positions decided on the same day are correlated (risk-on days move the indices
  together), so the CI and the p-value of this study resample **decision dates** with replacement, each
  carrying all its outcomes (`stats.cluster_bootstrap_mean_ci`, seeded, 2,000 resamples). The report gives n
  (outcomes) and the effective n (dates). This is what 150 trades a month are worth: ≈ 230 pre-holdout trading
  days, each counting once in the precision however many symbols traded on it.
- **E1 unchanged**: anchored walk-forward over the pre-holdout history (`research.folds`, the grid point chosen
  in-sample, `min_train_signals`), OOS n ≥ `min_oos_signals`, mean R > 0 and clustered CI lower bound > 0 net of
  costs and swap, ≥ `min_positive_fold_share` positive folds, BH over the whole ledger; then the holdout ONCE
  (2026-06-08 → 2026-09-28: ≈ 3.7 months, ≥ 300 outcomes per family at the target rate). The 56-day lookback
  leaves ≈ 9 months of pre-holdout signals for `tsmom_daily`; at the target rate both families clear
  `min_oos_signals` several times over.
- **Power line**: the report prints the smallest mean R the run could have detected (1.645 × the clustered
  standard error) and its annual-Sharpe equivalent. Expected honestly: 15 months detects only a strong edge
  (an annual Sharpe of roughly 2 or more for the pooled daily result: ≈ 190 OOS days at t ≥ 1.645); a weaker real one reads as FAIL with a power line
  saying "too little data", which is a reason to keep collecting (E2 shadow runs, weekly `--update`), not to
  lower a gate.
- **Controls** (diagnostic, not trials, not in BH): always-long outcomes in the same R frame (the drift of a
  rising market), and the chosen variant's long-only and short-only halves. Momentum that only matches
  always-long is drift; the verdict says so.
- **Throughput** (§8): at 100–200 a month, E2's 100 forward signals take 2–4 weeks of shadow trading.

### 9.5 Deployment consequence (only if E1 passes; roadmap Part B)

Both families respect the engine's weekend and pre-close flattens, so no exemption is needed there. Each needs
its own time exit instead of `position_management.time_stop_bars` (per-strategy exits, 11.6), a daily
decision clock (`tsmom_daily`) or an exchange-session clock (`intraday_momentum`), and, for `tsmom_daily`, the
continuing position re-sized each day by its new stop.

---

## 10. Fast-run candidates: Aftershock Reload & BTCUSD Overnight Seasonality

Pre-registered 2026-12-25, **before any run**. Every rule, parameter, universe, stress check and placebo is
fixed here; nothing is tuned after results are seen. A failing hypothesis is reported and skipped, not
re-specified. None of these candidates was searched on the 2025-07-05 → 2026-09-28 Vantage export, so the
export uses the standard locked holdout (`holdout.py`, `holdout_fraction = 0.25`; pre-holdout
2025-07-05 → 2026-06-08, holdout 2026-06-08 → 2026-09-28). The holdout is spent **only** if the walk-forward
part of E1 passes.

### 10.1 Hypotheses (3 ledger hypotheses, BH-FDR across the whole ledger)

| Hypothesis | Market & TF | Rules (closed bars only) | Stop / Exit / Risk |
|---|---|---|---|
| `aftershock_reload_h1` v1.0 | `XAUUSD`, `BTCUSD` pooled on `H1` | **Shock (3 bars `[i-2..i]`):** `|close[i] − open[i-2]| ≥ 2.0 × avg_range20` (`i-22..i-3`, strictly before the shock) **and** at least 1 of the 3 bars has `tick_volume ≥ 1.3 × avg_vol20` (`i-22..i-3`). Direction = sign(`close[i] − open[i-2]`). Origin = 3-bar low (bull) / high (bear); extreme = 3-bar high (bull) / low (bear); one watch at a time per symbol. **Reload (next ≤ 18 closed bars `j`):** cancel if `close[j]` breaks shock origin. Eligible once running pullback extreme reaches **20%–80%** of shock range (`extreme − origin`) with **≥ 2 counter-closes** (`close < open` bull, `>` bear). **Entry trigger:** `close[j] > high[j-1]` (bull) / `< low[j-1]` (bear) **and** `close[j]` on trend side of `EMA(200)[j]`. | Market entry at next path bar open (`max_entry_delay = 3d` so post-break/weekend opens fill cleanly). Initial SL at running pullback extreme (ask side for SELL: `+ spread[j]`), floored at `0.3 × ATR14` and capped (clamped) at `3.0 × ATR14` (MetaTrader `iATR` on signal TF). No TP; **causal tighten-only trailing stop** at `3.5 × ATR14` (entry ATR), updated after each closed path bar. `XAUUSD` flattens Friday `23:50` server time; `BTCUSD` trades weekends. One position per symbol. |
| `aftershock_reload_h4` v1.0 | `XAUUSD`, `BTCUSD` pooled on `H4` | Exact same rules and parameters on `H4` (zero extra degrees of freedom). | Identical to `aftershock_reload_h1`. |
| `btc_overnight_seasonality` v1.0 | `BTCUSD` only | Inspired by Padyšák & Vojtko (via Quantpedia): every UTC calendar day, go **LONG** at `22:00 UTC` (mapped to Vantage server time via `ServerClock("America/New_York", 7)` so `22:00 UTC` is `01:00` server in US summer and `00:00` server in US winter). | Market entry at next path bar open (`max_entry_delay = 15 min`). Catastrophe stop / R unit = `1.0 × ATR20(D1)` (last closed D1 bar; MetaTrader `iATR`). No TP; `max_hold = 120 min` (`00:00 UTC` exit). |

Note on `XAUUSD_MonthEdge`: **deferred** until Roadmap 11.1 exports multi-year M30 history (`2020–2023` vs
`2024–2026` strict OOS split). Its nominal `4:1` SL:TP (`0.25R` target) also requires per-strategy stop bands
(Phase 11.6), because the live `risk/stops.py` planner clamps RR to `[1.2, 4.0]`.

### 10.2 Data, costs, stress checks and placebos

- **Data:** `<repo>/data/history` (`VantageMarkets-Demo`, 2025-07-05 → 2026-09-28; server offset +180 min
  stored; `BTCUSD M5` is capped starting 2025-10-08 and `M1` starting 2026-07-21, so `stitch()` uses
  `M15 → M5 → M1` for `BTCUSD` and `M5 → M1` for `XAUUSD`). `tick_volume > 0` on 100% of bars.
- **Costs:** real bar spread in every fill/exit (BTCUSD ≈ 1,694 pts = \$16.94; XAUUSD ≈ 20–21 pts) plus
  `research.commission_per_lot` (0) and `research.slippage_points` (0). Swap is **not** charged here (the
  existing `specs.json` carries no swap fields; `btc_overnight_seasonality` holds 2 hours, `aftershock_reload`
  may hold overnight so any survivor must be re-checked with swap after 11.1).
- **Stress checks (diagnostics, not trials):** rerun every hypothesis at **2×** and **3×** bar spread.
- **Placebos (diagnostics, not trials):**
  - `aftershock_reload`: (a) **random-entry placebo** (same number of entries per symbol at seeded random
    signal bars with the same ATR floor/cap and `3.5 × ATR` trail — verifies no trail/fill bias earns fake
    positive R); (b) **reversed-side** check; (c) per-symbol and long/short splits.
  - `btc_overnight_seasonality`: **all 11 other non-overlapping 2-hour UTC windows** (`00:00`, `02:00`, …,
    `20:00` UTC), plus mean return in **bps** and **USD/BTC**, weekday (Mon–Fri) vs weekend (Sat–Sun), and
    US summer (EDT) vs winter (EST).
- **Pass mark:** E1 walk-forward checks (`oos_signals ≥ 200`, `oos_mean > 0`, `90% CI low > 0`, `≥ 60%` of 5
  equal time segments positive, BH-FDR `q = 0.10` over the whole ledger). Passing still does **not** permit
  live orders until E2 forward confirmation on live data and a Part B engine detector port.

### 10.3 Results (run 2026-12-25 via `scripts/study_fast_candidates.py`)

Walk-forward window `2025-07-05 → 2026-06-08`; locked holdout `2026-06-08 → 2026-09-28` **NOT spent**
(all 3 hypotheses failed E1 walk-forward; BH-FDR survivors across the ledger: none).

| Hypothesis | Trades | Mean R (net) | 90% CI | p | Win / PF / MaxDD | Segs + | 0× / 2× / 3× spread | Verdict |
|---|---|---|---|---|---|---|---|---|
| `aftershock_reload_h1` (`XAUUSD` + `BTCUSD`) | 166 | +0.186R | [−0.173, +0.609] | 0.220 | 32% / 1.31 / 25.96R | 40% | +0.214 / +0.160 / +0.135 | **FAIL** (n, CI, folds, FDR) |
| `aftershock_reload_h4` (`XAUUSD` + `BTCUSD`) | 45 | +0.261R | [−0.095, +0.647] | 0.145 | 44% / 1.54 / 5.35R | 80% | +0.269 / +0.252 / +0.244 | **FAIL** (n, CI, FDR) |
| `btc_overnight_seasonality` (`22:00–00:00 UTC`) | 308 | −0.009R (−4.11 bps) | [−0.027, +0.008] | 0.814 | 45% / 0.86 / 5.36R | 40% | −0.003 / −0.015 / −0.021 | **FAIL** (mean, CI, folds, FDR) |

Key diagnostic findings:

- **`aftershock_reload` right-skew warning:** On seed 42, the random-entry placebo hit `+0.632R` (H1) and
  `+0.996R` (H4) from single fat-tail outliers (`+34.75R` BTC crash, `+10.31R` XAU rally). A 50-seed placebo
  check on H1 confirmed **no harness bug** — mean `+0.065R`, std `0.208R`, p10 `−0.129R`, p50 `+0.020R`, p90
  `+0.361R`, average median `−0.983R` — placing real H1 (`+0.186R`) at only the **74th percentile** of random
  coin-flip entries sharing the same `3.5 × ATR` trail. Long/short also flip sign between H1 (long −0.061R,
  short +0.415R) and H4 (long +0.476R, short +0.072R), and H1 `seg 4` alone produced `+1.063R` while
  `seg 0..3` averaged negative. Reversed-side placebo: −0.163R (H1), −0.107R (H4). Throughput is too slow to
  validate on two symbols (15.0/mo H1, 4.1/mo H4).
- **`btc_overnight_seasonality` is dead even gross of spread:** 0× spread averaged `−0.003R` (`−2.15 bps`,
  `−\$12.89/BTC`); 1× real spread (`≈ \$16.94`) was `−4.11 bps` (`−\$29.98/BTC`). Weekday `−5.78 bps` vs
  weekend `−0.18 bps`; summer EDT `−4.03 bps` vs winter EST `−4.24 bps` (DST mapping exact). Across all 12
  non-overlapping 2-hour UTC windows, 11 of 12 were negative net of spread; `20:00 UTC` was `+2.30 bps`
  (`+0.005R`, CI90 `[−0.010, +0.020]`, p=0.263, noise — **not** chased).


