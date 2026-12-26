# 07 — Roadmap (phased, agent-sized tasks)

Each task is intended to be **one agent session / one PR**. "DoD" = definition of done. Every task also
implicitly requires: tests for new behaviour, `ruff` + `mypy` clean, no network in unit tests, `docs/PROGRESS.md`
updated. Size: S ≈ < 300 LOC, M ≈ 300–800, L ≈ 800+ (split L tasks if the agent struggles).

Build order rationale: prove the **plumbing with deterministic logic first** (data → risk → execution →
reconciliation), then **prove an edge** (Phase R, `09_RESEARCH.md`, ADR 0001), then let the LLM trade, then
operations and UI, then learning. An LLM on top of broken plumbing produces losses you cannot diagnose; a
learning loop and a dashboard on top of a strategy with no edge only make its losses easier to watch.

Plan in **signals and trades, not weeks** (`09` §8): every duration below that depends on trades is a
minimum, set by the measured signal rate.

```mermaid
gantt
    dateFormat  X
    axisFormat  P%s
    section Core
    P0 Foundations            :p0, 0, 1
    P1 Market data & features :p1, after p0, 1
    P2 Risk & execution       :p2, after p1, 2
    P3 Reconciliation         :p3, after p2, 1
    section Intelligence
    P4 LLM analyst (4.1–4.6)  :p4, after p3, 1
    section Evidence
    PR Edge research & gates  :pr, after p4, 2
    section Operations
    P5 Engine ops             :p5, after pr, 1
    P6 API & dashboard        :p6, after p5, 2
    P7 Learning loop          :p7, after p6, 2
    P8 Multi-agent & playbooks:p8, after p7, 2
    section Production
    P9 Hardening & go-live    :p9, after p8, 2
```

Milestones: **M1** after P3 — deterministic baseline strategy trades a demo account end-to-end with correct
ledger (the demo part runs with 3.6, after the Phase 5 runner). **ME** after PR — at least one strategy is
research-validated (gate E1) or the research reports say plainly that none is. **M2** after P5 — engine runs
24/7 on demo (paper→demo) with only E1-passed strategies sending orders; the analyst sends orders only once
G-LLM passes, otherwise it runs in shadow. **M3** after P6 — operable from the
dashboard. **M4** after P7 — self-learning loop live in shadow → active. **M5** after P9 — go-live gates.

---

## Phase 0 — Foundations

| # | Task | Size | DoD |
|---|---|---|---|
| 0.1 | **Repo restructure.** `git init`; move prototype files into `legacy/` untouched; create layout from `01_ARCHITECTURE.md` §12; `.gitignore` (.env, data/, logs/, backups/, node_modules, .venv) | S | Tree matches spec; `legacy/` identical to original files; first commit |
| 0.2 | **Backend tooling.** `backend/pyproject.toml` (uv), deps per §11 with `MetaTrader5` in optional extra `[mt5]`; ruff, mypy (strict for domain/risk/execution/reconcile/rules), pytest config, import-linter contracts | S | `uv sync` works on macOS; `pytest` runs (0 tests OK); lint/type/import contracts pass |
| 0.3 | **CI** (GitHub Actions): lint, type, test on ubuntu + windows runners; windows job installs `[mt5]` extra to catch import issues | S | Green pipeline |
| 0.4 | **Config.** `config/settings.py` (env via pydantic-settings) + `trading_config.py` (full YAML schema from `02_DATA_MODEL.md` §4 with validators: percent ranges, k_sl_min ≤ default ≤ max, rr_min ≤ default ≤ max, LIVE requires allow_live); `trading.example.yaml`; `.env.example` | M | Invalid configs produce precise errors; tests for every validator |
| 0.5 | **Domain models.** Enums (Side, Direction, TF, EngineState, Mode, IntentStatus, TradeStatus, RuleStatus, ReasonCode, CloseReason), value objects (Price, Volume with step rounding helpers using Decimal), `Bar`, `Tick`, `SymbolSpec`, `Position`, `Deal`, `AccountInfo`, `OrderResult`, `FeatureSnapshot`, `SetupCandidate`, `TradeProposal`, `FinalDecision`, `OrderIntent`, `Rejection` | M | No I/O imports; exhaustive unit tests for Volume/Price rounding |
| 0.6 | **Ports.** `BrokerPort`, `MarketDataPort`, `LLMPort`, `ClockPort`, `NotifierPort` Protocols; `FakeClock`, `NullNotifier` | S | Typed; used by a trivial test |
| 0.7 | **Persistence.** SQLAlchemy models for all tables in `02_DATA_MODEL.md`; Alembic initial migration; SQLite pragmas (WAL, busy_timeout, foreign_keys); repositories with typed methods; ULID ids; Decimal round-trip | L | Migration up/down on empty DB; repository tests incl. UNIQUE idempotency key violation raising a domain error |
| 0.8 | **Logging.** structlog JSON config, redaction processor, correlation-id contextvars | S | Test proves secrets are redacted |
| 0.9 | **AGENTS.md + PROGRESS.md** kept current (already drafted; agent verifies commands listed actually work) | S | Commands in AGENTS.md executed successfully |

## Phase 1 — Market data & features

| # | Task | Size | DoD |
|---|---|---|---|
| 1.1 | **MT5 gateway** (`adapters/mt5`): single-thread actor, async request API with timeouts, initialize/login/reconnect with backoff, startup checks (`03` §1), typed mapping, server-time offset detection, retcode/constant tables | L | Unit tests with a fake `mt5` module object (monkeypatched) covering reconnect, timeout, None results, mapping, offset; runs for real on the VPS via `scripts/mt5_smoke.py` (prints account, symbols, last bars) |
| 1.2 | **History export** `scripts/export_history.py`: bars M1..D1 for configured symbols to Parquet (UTC), plus symbol specs JSON | S | Files produced on VPS; loaded on Mac |
| 1.3 | **SimBroker + ReplayFeed** (`adapters/sim`): replay Parquet bars as a clock-driven feed; fills with spread/slippage/commission model; SL/TP intrabar (SL-first); MT5-shaped deals; partial closes; fault injection hooks | L | Deterministic tests: known bar sequences produce exact fills/deals; fault injection works |
| 1.4 | **Indicators** (`market/indicators.py`): EMA, Wilder RSI/ATR/ADX, Bollinger width, MACD histogram, percentile rank, fractal swings (confirmed only), NR7 | M | Reference-value fixtures to 1e-8; no-lookahead property test (appending a future bar never changes past values) |
| 1.5 | **Feature registry + builder** (`feature_registry.py`, `features.py`): v1 features from `02` §3, multi-TF, snapshot validation (bar counts, gaps, closed-bar proof), persistence | M | Snapshot for replay data matches hand-computed sample; registry used as single source of names |
| 1.6 | **Regime classifier** (deterministic): TREND_UP/DOWN (ADX > 20 & EMA stack), RANGE, VOLATILE (ATR rank > 0.9), QUIET (ATR rank < 0.1) | S | Table-driven tests |
| 1.7 | **Bar clock** (`bar_clock.py`): closed-bar detection per symbol/TF, grace delay, stale detection, cursor persistence | M | Tests with FakeClock + ReplayFeed: exactly one event per closed bar; none for forming bar; restart doesn't re-emit |

## Phase 2 — Risk & execution (deterministic baseline strategy)

| # | Task | Size | DoD |
|---|---|---|---|
| 2.1 | **Setup detector `mtf_trend_pullback`** + playbook card YAML (cites vault note) | M | Detector tests on synthetic series (fires / doesn't fire cases) |
| 2.2 | **Stops** (`risk/stops.py`) per `03` §10 | S | Property tests: SL correct side; distance within [k_min, k_max]·ATR ∨ broker minimum; rounding direction |
| 2.3 | **Sizing** (`risk/sizing.py`) per `03` §11 using `BrokerPort.calc_profit/calc_margin` | M | Property tests listed in `03` §11; min-lot rejection; margin rejection; worksheet populated |
| 2.4 | **Limits & exposure** (`risk/limits.py`, `exposure.py`): heat, bucket heat, max positions, daily/weekly loss, drawdown | M | Table-driven tests; limits read from equity snapshots |
| 2.5 | **Guards** (`risk/guards.py`): duplicate layers 1–8 and reversal guard (`03` §9) incl. flip-flop | M | Scenario tests for each reason code; reversal never opens before verified close |
| 2.6 | **Risk Manager** façade producing `OrderIntent` or `Rejection` (only constructor of `OrderIntent`) | S | Import-linter + test that Executor rejects foreign-constructed intents |
| 2.7 | **Executor** (`execution/`): filling mode selection, order_check, order_send, retcode classification, retry policy, position_id resolution, UNKNOWN resolver, post-fill SL repair/adjust | L | SimBroker fault-injection tests: None result, requote, invalid fill, dropped SL; kill-at-every-step restart test → zero duplicates |
| 2.8 | **Baseline pipeline**: pre-flight gates + snapshot + detector → *deterministic* decision (direction from detector, fixed confidence 70) → risk → execution; decisions persisted with full provenance | M | Replay 3 months on SimBroker: trades occur, all invariants hold, decision rows complete |
| 2.9 | **Position manager**: missing-SL repair, time stop, Friday flatten, optional BE/trailing, freeze-level respect | M | Scenario tests per feature |

## Phase 3 — Reconciliation & ledger (Milestone M1)

| # | Task | Size | DoD |
|---|---|---|---|
| 3.1 | **Reconciler** per `03` §14.1 incl. orphan detection and vanished-position alert | M | Scenarios: SL hit, TP hit, manual close, partial close, stop-out, orphan, engine down during close |
| 3.2 | **P&L aggregation** (`pnl.py`) per `03` §14.2 with close-reason mapping | S | Fixtures of recorded real MT5 deals (captured from demo via script) produce exact net P&L matching MT5 history |
| 3.3 | **Enrichment**: MAE/MFE/R/bars held/slippage | S | Tests on synthetic paths |
| 3.4 | **Virtual trade tracker** | M | Same maths as real trades; SL-first rule; expiry |
| 3.5 | **Equity snapshotter + day/week boundaries + peak tracking** | S | Tests across boundary and DST changes |
| 3.6 | **Demo shakedown (VPS)** — DEFERRED until the Phase 5 engine runner exists (operator decision 2026-09-29: finish the system first): run baseline strategy on demo for ≥ 5 trading days with `scripts/verify_ledger.py` comparing DB trades vs MT5 history daily | S (ops) | Zero discrepancies; findings logged in PROGRESS.md |

## Phase 4 — LLM analyst

| # | Task | Size | DoD |
|---|---|---|---|
| 4.1 | **DeepSeek adapter** (`adapters/llm/deepseek.py`): openai SDK with base_url, JSON output mode, per-call timeout, retries (tenacity, only on 429/5xx/timeouts), circuit breaker, token/cost accounting incl. cache-hit tokens, daily budget, model ids from config (validated at startup against `/models`); every call persisted to `llm_calls` | M | Tests with httpx mock: success, 429 retry, timeout → error, malformed JSON, budget exhaustion, breaker open/half-open |
| 4.2 | **FakeLLM** with scripted responses and fixture files | S | Used by pipeline tests |
| 4.3 | **Prompt system**: Jinja templates with version headers, stable-prefix ordering, compact feature tables, ATR-normalised candles; snapshot tests of rendered prompts | M | Rendered prompt golden files; token count estimate logged |
| 4.4 | **Analyst agent**: schema (`03` §7.2), validation & repair retry, fallbacks (`03` §7.3) | M | Tests for every fallback path |
| 4.5 | **Portfolio manager & confidence pipeline** (`03` §8) (rules/calibration hooks as no-ops until P7/P8) | S | Unit tests |
| 4.6 | **Pipeline integration**: replace baseline decision with analyst (baseline remains selectable by config); dry-run mode (decisions logged, no orders) | M | Replay with FakeLLM end-to-end; dry-run produces decisions and zero intents |
| 4.7 | **PAPER run on VPS** with real DeepSeek for ≥ 3 days: measure latency, cost/day, HOLD ratio, invalid-output rate — AFTER R.9 (the shadow comparator runs from the first paper day) | S (ops) | Numbers recorded in PROGRESS.md; budget adjusted |

## Phase R — Edge research & evidence gates (Milestone ME) — `09_RESEARCH.md`, ADR 0001

Runs on the Mac against exported history (no broker, no network), except R.8 and the forward parts of R.9.

| # | Task | Size | DoD |
|---|---|---|---|
| R.0 | **Coverage gate**: `pytest-cov` branch coverage in CI with a per-package floor (`scripts/coverage_gate.py`), money path (`risk`, `execution`, `reconcile`) at 100% (tests for every uncovered branch; a `# pragma: no cover` only with a one-line justification); `aifund.engine` under strict mypy | M | CI fails when any gated package drops below its floor; money path at 100% |
| R.1 | **Signal study** (`research/signals.py`, `09` §2): every detector candidate on every closed trigger bar → counterfactual trade with the live `plan_stops` and `simulate`, live data-only pre-flight gates, costs, session-calendar expiry; `scripts/research.py signals` | M | Determinism test; hand-derived synthetic series gives exact R per signal; costs lower R by exactly spread/commission/slippage over the stop distance |
| R.2 | **Statistics & walk-forward** (`research/stats.py`, `walkforward.py`, `09` §3): expectancy, seeded bootstrap CI, one-sided p, PF, drawdown in R, monthly; anchored walk-forward with in-sample parameter choice | M | Planted edge found with CI > 0; pure noise over 200 seeded runs: CI lower bound > 0 in ≤ 8% (nominal 5%, one-sided) and the 90% CI covers 0 in ≥ 85%; walk-forward never uses a test window's data to choose its parameters (property test) |
| R.3 | **Trial ledger** (`research/ledger.py`, `09` §4): append-only, idempotent trial ids, BH-FDR over the whole ledger, single-use holdout | S | Duplicate trial not double-counted; BH matches a hand-computed example; second holdout request refused |
| R.4 | **First edge report**: R.1–R.3 on the 15-month export for `mtf_trend_pullback` (default + a small declared grid) incl. signal rate and throughput projection (`09` §8) | S | Report and numbers in PROGRESS.md, whatever they say |
| R.5 | **Entry-rule DSL detector** (`strategies/dsl_detector.py`, `09` §5) + feature mirrors in the registry; condition grammar shared with `rules/dsl.py` (7.1 reuses it) | M | Exhaustive op tests; unknown / not-entry-time feature rejected; mirror correctness per feature |
| R.6 | **LLM researcher** (`agents/researcher.py`, `research/loop.py`, `09` §6): hypotheses in the DSL from registry + in-sample ledger summary; walk-forward, ledger, BH, holdout only for survivors; DRAFT playbook card for validated ones | M | FakeLLM tests: invalid DSL dropped with reason; holdout results never appear in a prompt (test inspects every rendered prompt); planted-edge dataset → validated; noise dataset → none |
| R.7 | **Evidence gate E1** (`config/evidence/*.json`, `09` §7): engine/pipeline refuse to run a detector outside SIM without a matching E1-passed record (hash of detector id, version, params) | S | Config/startup tests: missing, stale-hash and failed records rejected; SIM exempt |
| R.8 | **Research data depth** (Windows): chunked M1/M5 export by date range (`copy_rates_range`) so M1 is not capped at the terminal's max-bars; export ≥ 24 months where the broker has it; data-quality report (gaps, spread outliers) | S | Manifest shows no 99,999-bar cap; quality report committed to PROGRESS.md |
| R.9 | **Shadow comparator & G-LLM** (`09` §7): every bar with a candidate gets SHADOW virtual trades for both the baseline decision and the analyst decision (same stop planner), whatever was ordered; paired uplift report net of LLM cost; the analyst may send orders only after G-LLM passes (config-enforced) | M | Replay with FakeLLM: both shadows recorded per candidate bar; paired report matches a hand-computed fixture; analyst orders refused before sign-off |

## Phase 5 — Engine orchestration & ops (Milestone M2)

| # | Task | Size | DoD |
|---|---|---|---|
| 5.1 | **State machine** (`01` §9) with persistence and mode rules (DEMO/LIVE account checks) | M | Transition table tests incl. illegal transitions |
| 5.2 | **Supervised loops** (TaskGroup, per-loop error budgets, backoff) + heartbeats | M | Fault injection: a crashing loop restarts; money-path loop failures → PAUSED |
| 5.3 | **Commands** (poller + handlers for all command types) | M | Each command tested against SimBroker |
| 5.4 | **Kill switch** FLATTEN_ALL: closes all engine positions with verification, retries, → HALTED | S | Scenario with 5 open positions, one close failing once |
| 5.5 | **Notifier** (Telegram) + healthchecks ping + daily summary | S | Mocked HTTP tests; message formats snapshot-tested |
| 5.6 | **Startup sequence**: config → DB migrate check → gateway → startup checks → resolve UNKNOWN intents → reconcile → state restore (RUNNING→PAUSED) | S | Restart scenarios |
| 5.7 | **Windows deployment**: `deploy/windows/*.ps1`, Task Scheduler XMLs, backup script, install guide in `docs/runbooks/install.md` | M | Fresh VPS install following the guide works; reboot → everything comes back |
| 5.7a | **Guardian EA** (moved from 9.1 — the only safety net that works when Python is dead must exist before unattended runs): `mql5/GuardianEA.mq5` per `06` §4 + engine halt-flag/heartbeat integration | M | Strategy Tester + demo test: forced equity drop closes positions and engine goes HALTED |
| 5.7b | **News gate** (moved from 8.6 — pre-flight gate 5 in `03` §4 must be live before evidence is collected on demo): Guardian EA calendar export reader + blackout gate + news features | S | Tests with fixture CSV |
| 5.7c | **`scripts/verify_ledger.py`** (needed by 3.6 and 9.3): DB trades vs MT5 deal history diff, including positions opened AND closed while the engine was down | S | Fixture-based tests incl. the engine-down orphan case |
| 5.8 | **Demo 24/7 run** ≥ 2 weeks: E1-passed strategies trade; the analyst trades only if G-LLM passed, else runs in shadow; 3.6 shakedown folded in | S (ops) | Uptime ≥ 99.5%; zero invariant violations; zero ledger diffs; weekly notes in PROGRESS.md |

## Phase 6 — API & dashboard (Milestone M3)

| # | Task | Size | DoD |
|---|---|---|---|
| 6.1 | **API skeleton**: lifespan, settings, DB session deps, error handlers, auth (argon2, sessions, CSRF, re-auth, rate limit), audit log middleware | M | Auth tests incl. CSRF and re-auth gates |
| 6.2 | **Read endpoints** (system, account, equity, positions, trades, decisions, virtual trades, bars, llm usage, logs) | M | Contract tests against seeded DB |
| 6.3 | **Command endpoints** + config GET/PUT with validation/versioning | S | Tests; PUT with invalid YAML rejected with field errors |
| 6.4 | **WebSocket** events with `since=seq` resume | S | Test: disconnect/reconnect receives missed events once |
| 6.5 | **Frontend scaffold**: Vite/TS/Tailwind (own primitives, no shadcn — PROGRESS decisions log), generated OpenAPI types, API client with CSRF, WS client, auth flow, layout with sticky header (state, mode, kill switch) | M | Login → overview works against seeded API |
| 6.6 | **Overview + Positions pages** | M | Playwright smoke |
| 6.7 | **Decisions + Trade Journal pages** (pipeline trace, dossier, price chart with markers) | L | Playwright smoke; visual check |
| 6.8 | **Settings + System + Agents pages** | M | Config edit round-trip incl. re-auth prompt |
| 6.9 | **Analytics page** (breakdowns, costs; calibration placeholder) | M | Numbers match API fixtures |

## Phase 7 — Self-learning loop (Milestone M4)

| # | Task | Size | DoD |
|---|---|---|---|
| 7.1 | **Rule DSL** (`rules/dsl.py`): schema, registry validation, canonicalisation/hash, pure evaluator | M | Exhaustive op tests; invalid-feature and lookahead-feature rejection |
| 7.2 | **Rule engine** (`rules/engine.py`) + pipeline integration (blocks, penalties, risk factors, shadow logging, lessons selection & rendering) | M | Pipeline tests with seeded rulebook; lessons text golden files |
| 7.3 | **Trade reviewer agent** + queue on trade close | M | FakeLLM tests; taxonomy enforced |
| 7.4 | **Pattern miner** (`rules/miner.py`) with bootstrap, permutation, BH-FDR | L | Synthetic datasets: planted losing pattern is found; pure-noise dataset yields no survivors at q=0.1 (seeded, repeated) |
| 7.5 | **Auditor agent** (inputs/outputs per `04` §4), candidates must cite clusters | M | FakeLLM tests incl. uncited/invalid rule rejection |
| 7.6 | **Validator** (`04` §6) incl. severity assignment and dedup | M | Tests per check; planted pattern passes, noise fails, overly broad rule escalated as strategy finding |
| 7.7 | **Lifecycle manager** + rulebook versioning + revalidation + expiry + max-active enforcement | M | Time-travel tests (time-machine) through full lifecycle |
| 7.8 | **Learning scheduler** (nightly/threshold/manual triggers, cooldown) + audit run persistence + report markdown | S | Trigger tests |
| 7.9 | **Learning Lab UI** (rules board, rule detail, audit runs, rule editor, rulebook diff) + approve/reject/retire flows | L | Playwright flow: approve a shadow rule → becomes active → visible in next decision |
| 7.10 | **Vault exporter** + Mac pull script | S | Output note passes vault conventions (frontmatter, wikilinks) |
| 7.11 | **End-to-end learning simulation**: replay with a FakeLLM whose trades lose in a planted condition → loop discovers, validates, shadows, activates a rule; later the condition stops losing → rule retired via virtual trades | M | Scenario test passes deterministically |

## Phase 8 — Multi-agent committee, playbooks, calibration

| # | Task | Size | DoD |
|---|---|---|---|
| 8.1 | **Playbook compiler**: `scripts/compile_playbooks.py` reads vault notes with `type: strategy` and `automation_potential: high`, plus any note named with `--note NAME[=CARD_ID]` (the notes the detectors cite carry no `automation_potential`), and emits DRAFT cards for human curation into `data/playbooks/drafts/`; the operator approves them into `config/playbooks/*.yaml` (id, setup_tag, summary, entry conditions, invalidation, typical R, source wikilink; schema `config/playbooks.py`) | M | Cards validated by schema; human-reviewed |
| 8.2 | **Additional detectors**: `nr7_breakout`, `failure_test_2b`, `sr_fade_range` | M each | Detector tests |
| 8.3 | **Specialist analysts + risk critic** (`agents/specialists.py`, `critic.py`) | M | FakeLLM tests; cost per decision logged |
| 8.4 | **Committee aggregation** in portfolio manager; runs in **shadow** alongside single-analyst for ≥ 2 weeks; compare via decisions table (`SHADOW_COMMITTEE` virtual trades; `/api/analytics/committee`) | M | Comparison report in Analytics |
| 8.5 | **Calibrator** (isotonic, activation criteria; per source analyst/committee; `learning.calibration.activation: approve\|auto`) + reliability UI | M | Synthetic miscalibrated data corrected; Brier improves |
| 8.6 | *(moved to 5.7b)* | — | — |
| 8.7 | **Researcher at scale**: scheduled research runs (weekly) over new history, ledger-wide FDR, holdout rolled forward only with new data (the old holdout joins the walk-forward history) (`research/holdout.py`, `research.py scheduled`, `export_history.py --update`, task `aifund-research`) | S | Trigger tests; holdout never reused for the same hypothesis |

## Phase 9 — Hardening & go-live (Milestone M5)

| # | Task | Size | DoD |
|---|---|---|---|
| 9.1 | **Guardian EA hardening** (built in 5.7a): re-run the forced-drawdown test on the final build; heartbeat-loss behaviour under chaos (9.2) | S | Test re-run recorded |
| 9.2 | **Chaos suite** on SimBroker: kill engine at random points (100 seeded runs), DB locked, LLM outage, gateway timeout storms (`tests/scenario/test_chaos.py`; nightly CI `chaos.yml`) | M | Zero duplicates, zero lost trades, zero orders on stale data across all runs |
| 9.3 | **Ledger verification job**: schedule 5.7c's `verify_ledger.py` nightly + alert | S | Runs nightly; diff alert tested |
| 9.4 | **Security review** (checklist `06` §6), `pip-audit`/`npm audit`, pen-test the API auth flows | S | Checklist all ticked |
| 9.5 | **Backup/restore drill** | S (ops) | Restore on Mac verified |
| 9.6 | **Soak**: L2 DEMO gate (`06` §10); gate tracker + sign-off on the System page (`engine/rollout.py`, `/api/rollout`) | ops | All L2 gates met, signed off in `audit_log` |
| 9.7 | **Go-live L3** micro risk — only strategies that passed E1 **and** E2 (`09` §7) | ops | L3 gates tracked on dashboard |

## Phase 10 — Continuous improvement

Scheduled 2026-10-06 by the operator: profitability first. Part A (10.1–10.6) gives every decision the state of
the other markets and lets the LLM research and judge with it; the evidence gates are unchanged, so nothing
reaches orders without E1. Part B (10.7–10.10, money path, tests first) loosens the per-symbol limits in a
controlled way. One PR per part.

### Part A — Cross-asset intelligence

| # | Task | Size | DoD |
|---|---|---|---|
| 10.1 | **Reference instruments**: `cross_asset:` config — data-only `references` (never traded; e.g. EURUSD as the USD proxy, XAGUSD, an index or a volatility CFD if the broker lists them) plus every traded symbol; the engine reads their closed bars on `cross_asset.timeframe` (H1); startup warns on a reference the terminal cannot select; `export_history.py` exports them; the replay feed and SIM load them | M | Config tests; SIM replays with a reference |
| 10.2 | **Cross-asset features** `xa.<instrument>.<feature>` (`market/cross_asset.py`, registry, `FEATURE_SET_VERSION` 3): the other instrument's 4- and 24-bar return z-scores, EMA stack and EMA50 distance; the pair's return correlation, relative strength and log-ratio z-score on timestamp-matched bars; the other instrument's move while this one was closed (weekend gap). Only bars CLOSED at decision time; an instrument whose last bar is older than `max_age_minutes` (closed market, missing data) gives nulls, never a guess. Mirrors reflect every instrument at once. Engine and research build identical values | L | No-lookahead tests across mismatched sessions; engine = research values on the same bars |
| 10.3 | **Research on cross-asset features**: research history loads the references; DSL hypotheses may use `xa.*`; `researcher_v2` shows the LLM the cross-asset features and the instruments available (a proposal on an instrument without data is rejected); curated intermarket hypotheses, one file per symbol (`config/research/intermarket_<symbol>.json`) for `research.py dsl --symbols`; the weekly scheduled run's LLM rounds use v2 (`research.researcher_prompt_version`) | M | FakeLLM tests; v1 output unchanged; ideas validate |
| 10.4 | **Challenger analyst**: `strategy.challenger_prompt_version` runs a second analyst (`analyst_v2`: v1 plus an INTERMARKET block) on every candidate bar in shadow (`SHADOW_CHALLENGER` virtual trades, never orders); `/api/analytics/challenger` compares it with the analyst and the baseline on the same bars, net of LLM cost — the prompt A/B framework | M | Pipeline tests; comparison numbers match fixtures |
| 10.5 | **Learning with cross-asset features**: the pattern miner, validator, auditor and rule engine accept `xa.*`; v1 prompts (analyst, specialists, reviewer) keep their inputs unchanged | S | Planted cross-asset losing pattern is mined and enforced |
| 10.6 | **Dashboard**: Cross-asset card (each instrument's last bar and freshness, the correlation matrix from the latest snapshots) and the challenger comparison on Analytics | M | Vitest + Playwright smoke |

### Part B — Position and daily-cap controls

| # | Task | Size | DoD |
|---|---|---|---|
| 10.7 | **Strategy identity on positions**: the setup tag on the OPEN intent (`order_intents.setup_tag`); a position's family is its tag's committee family (`committee.families`; an unmapped tag is its own family; a position with no tag — opened before this — conflicts with every family). The MT5 order comment is unchanged: the UNKNOWN resolver matches it exactly, and the database survives restarts | S | Tests: identity of open positions read back from the intents |
| 10.8 | **One slot per (symbol, family)** (`guards.family_slots`): a second position on a symbol only from a different family; same-direction duplicates, reversals, cooldowns and the flip-flop lock are judged within the family; an opposite-direction signal from a different family opens a hedge when `guards.hedge_across_families` (operator decision 2026-10-06), else it is refused; `limits.max_symbol_heat_pct` caps the open initial risk on one symbol; `max_positions_per_symbol` stays the hard count | M | Guard tests (100% branch) |
| 10.9 | **Adaptive daily cap per strategy per symbol** (`limits.strategy_daily_cap`): `base` (3) unless the family's entry in `by_family_regime` names the current setup-TF regime (`ctx.regime`), up to `max` (5); counted from today's filled OPEN intents of that setup tag; `max_trades_per_symbol_per_day` stays the hard per-symbol ceiling; raising either needs re-auth | M | Guard tests per regime |
| 10.10 | **Replay, scenario and chaos suites** for several positions per symbol | S | Suites green |
| 10.11 | **DEMO-only evidence override** (`engine.demo_orders_without_evidence`, operator decision 2026-10-06): in DEMO, on a DEMO account (the startup check already refuses a REAL one), the engine may send orders for detectors without E1 evidence and for an analyst without a G-LLM sign-off — so the L2 order plumbing can soak before any strategy has proven an edge. Refused in every other mode by the config schema; loud at boot (warning event), shown on the System page and as a rollout gate note; LIVE still needs E1 (+E2 for L3) | S | Config + gate tests; boot event |

### Backlog (not scheduled)

- Postgres/TimescaleDB migration if data volume or multi-process writes demand it.
- Multi-account support (account_id already in schema).
- *(Walk-forward research harness: promoted to Phase R.)*
- Headline/sentiment inputs (with prompt-injection hardening).
- Portfolio-level optimisation of risk across correlated buckets.
- *(A/B testing of prompt versions on shadow decisions: scheduled as 10.4.)*
- Longer research history from an external source (research only), exit research (MFE/MAE), meta-labelling.

## Phase 11 — Strategy basket

Scheduled 2026-10-16 by the operator after the DEMO diagnosis: the engine's detectors have no edge
(`failure_test_2b` −0.25R per blocked signal; fades lose on gold), while the operator's workshop research
(`claude dev workshop/`, outside the repo) found forward-test candidates: CandleStreak XAUUSD H4, Fibonacci
61.8% pullback XAUUSD H1, SessionSweepPinBar FOLLOW XAUUSD H1, SessionSweepRejection FOLLOW BTCUSD M15,
SpikeFade XAUUSD M1, IndexOpeningPlaybook S1+BOS (JPN225/GER40), ICT DisplacementMSS NAS100 M30. Every one of
them was searched on the same year (Oct 2025 – Sep 2026), so none is evidence yet. **Validate first** (Part A,
research only), then build engine support only for what survives (Part B). Goal: a basket of uncorrelated
strategies, each with its own proven edge; deterministic allocation; the LLM informs and vetoes, never sizes.

### Part A — Validate (research only; nothing here can place an order)

| # | Task | Size | DoD |
|---|---|---|---|
| 11.1 | **Long history** (operator): MT5 "Max bars in chart" = Unlimited, export 2016 → 2025-07 on M15/H1/H4/D1 (+M1 where the server has it, + M30 for NAS100) and `--merge`. The export applies ONE server offset to every bar and records only the newest in the manifest (11.10), so every merge must use the existing export's offset: always pass `--server-offset-hours 3` (from 1 Nov 2026 the detected offset is +2, and the weekly `--update` would then mix offsets) | S | Manifest shows the long range, nothing capped |
| 11.2 | **Basket harness** (`research/basket/`): candles in broker **server** time (stored UTC + the manifest's offset: exact whatever the DST state, and the clock the EAs are written in); market entries at the next bar open within a maximum delay, limit entries with expiry, cancel-beyond and supersession; structure or distance stops with floor and cap (clamp or skip); R or level targets; time and session flats; one position per strategy and symbol; daily entry caps. Paths on the finest exported timeframe (M1 → M5 → M15 → M30 → H1), SL first when a bar touches both, gaps at the open, sells on the ask. Outcomes are `SignalOutcome`s, so walk-forward, gate E1 and the trial ledger apply unchanged | M | Unit tests per rule; float fill rule = `market/fills.exit_on_bar` |
| 11.3 | **Ports at the workshop's frozen parameters** (`research/basket/strategies/`), each EA rule for rule: `candle_streak` v1.1 A, `fib_pullback` (textbook), `sweep_pin_follow`, `sweep_rejection_follow`, `spike_fade`, `ict_dmss` (C1 / C1b declared grid) | L | Tests on hand-built bars per strategy; parity run against the workshop's numbers on Oct 2025 – Sep 2026 (PROGRESS) |
| 11.4 | **Pre-registered test** `research.py basket --strategy X`: the frozen hypothesis on **[history start, 2025-10-01)** — data no workshop search saw — is the out-of-sample result (a declared grid of >1 variant goes through the anchored walk-forward instead); E1's walk-forward checks (≥ 200 signals, mean and 90% CI > 0, ≥ 60% positive segments, BH over the whole ledger); the workshop year is reported as in-sample. No evidence record yet: these are not engine detectors | M | Verdict per strategy in PROGRESS; ledger rows |
| 11.5 | **Batch 2**, declared before any run: IndexOpening S1+BOS (needs GER40/JPN225 M1, exchange-DST opens, stop entries), `srea` (SR H1 + M5, NAS100), and cross-asset-conditioned variants of the 11.4 survivors (EURUSD / USDJPY / XAGUSD agreement filters, one hypothesis each) | L | As 11.4 |

### Part C — Short-horizon momentum, pooled (research only; `09` §9, pre-registered 2026-10-16)

Runs on the 15-month export; target 100–200 trades a month per family, reached by breadth (one decision per
symbol per day), not by shorter holds.

| # | Task | Size | DoD |
|---|---|---|---|
| 11.11 | **Universe export + swap** (operator export, code in the exporter): export EURUSD, GER40, JPN225, XAGUSD, USDJPY, US30, UK100 (broker names) — and the three traded symbols again, so their specs gain swap — over the existing window with `--merge --server-offset-hours 3`; `export_history.py` records `swap_long`, `swap_short`, `swap_mode`, `swap_rollover3days` per symbol in `specs.json` (optional fields; the engine is untouched); `research/basket/swap.py` prices it and the segment player (11.12) charges it per server rollover crossed, triple on the rollover-3-days weekday, positive swap counted as 0; a missing field or an unimplemented mode refuses. The 11.3 workshop ports do not charge swap yet (their 11.4 numbers stay comparable) | S | Tests per mode, the triple day, the refusal; manifest lists the universe |
| 11.12 | **Daily segments in the harness**: a position held across D1 closes is one position (no spread at a continuing boundary; stop re-anchored and size reset per segment), one `SignalOutcome` per segment; flat before long closes for weekday symbols, entry delayed over the weekend; a stress mode charging spread + slippage at every boundary | M | Hand-built bars: continuing vs flipping segments, stop inside a segment then flat to the next decision, the Friday flatten, stress = primary minus the boundary costs exactly |
| 11.13 | **Strategies** (`research/basket/strategies/`): `tsmom_daily` (calendar-day lookbacks 14/28/56) and `intraday_momentum` (exchange-session anchors converted from server time with the New York + 7 h rule and the exchange's zone; signal windows declared in `09` §9.1; half days and closed days) | M | Sign, warm-up and no-lookahead tests; the price-reflected market gives the opposite side; session anchors across US and EU DST changes and Tokyo |
| 11.14 | **Clustered statistics**: `stats.cluster_bootstrap_mean_ci` and its p-value (resample dates, each with all its outcomes); the walk-forward / E1 checks take an optional cluster key; power line (minimum detectable mean R and its annual Sharpe) | M | On i.i.d. data ≈ the plain bootstrap; wider under planted cross-symbol correlation; correlated-noise false positives ≤ 8% over 200 seeds |
| 11.15 | **`research.py momentum --family tsmom_daily\|intraday_momentum`**: the declared universe, walk-forward → ledger → BH → holdout once; report with the measured trades a month (flagged below 100), per-symbol rows, always-long and long/short-only controls, the stress row, power line and throughput | S | Verdict per family in PROGRESS, whatever it says; ledger rows |

### Part B — Build (engine; only for strategies that pass 11.4)

| # | Task | Size | DoD |
|---|---|---|---|
| 11.6 | **Per-strategy deployment** (money path, tests first): each strategy its own symbols, trigger timeframe, entry type, stop rule (structure stops inside `risk.stops` bands per strategy) and time exit / session flat in the position loop; detectors per symbol | L | Guard/stop/position-loop tests, 100% branch |
| 11.7 | **Engine detectors** for the survivors, reading only closed bars; parity tests: the detector fires on exactly the harness's bars; E1 evidence records keyed to them | L | Parity suite |
| 11.8 | **Basket allocation**: daily-R correlation matrix of the survivors; a risk budget per family from measured volatility and correlation (risk factor ≤ 1, never above the configured risk); the regime map per family (`strategy_daily_cap.by_family_regime`) from each strategy's research results by `ctx.regime` | M | Pure functions + config tests |
| 11.9 | **The LLM's role per family**: the analyst confirms or vetoes a family's signal with regime and cross-asset context (G-LLM per family, shadow first); the researcher proposes variants of survivors only through the ledger | M | FakeLLM tests |
| 11.10 | **Export DST fix**: convert each bar with the broker's DST rule (`engine.server_timezone`, e.g. New York + 7 h) instead of one offset; the research session calendars are then right for every season | S | Tests across both DST changes |

## Phase 12 — Adaptive upgrades

Cherry-picked upgrades (pure NumPy, preserving ADR 0001 and all safety invariants): executed one task at a
time. Phase 11's long/swap export (`11.1`, `11.10`, `11.11`) and E1/E2 evidence gates remain mandatory before
live orders.

| # | Task | Size | DoD |
|---|---|---|---|
| 12.1 | **Consecutive-loss cooldown guard + live streak wiring** (`guards.max_consecutive_losses`, `guards.cooldown_bars_after_loss_streak`, `GuardContext.consecutive_losses`, `TradeRepository.recent_closed`, `consecutive_losses_from_history`, `ctx.consecutive_losses_symbol`, API `riskier()` check) | S | Money path tests first; 100% branch on `aifund.risk`; re-auth tested; breakeven resets; partial exits aggregated |
| 12.2 | **Research robustness diagnostics**: Sortino ratio, recovery factor, Monte Carlo trade-order drawdown/ruin envelope, and parameter-sensitivity report in `stats.py` / `research/` / `scripts/research.py` | S | Pure NumPy, deterministic given seed; unit tests |
| 12.3 | **`FEATURE_SET_VERSION = 4`**: session VWAP & distance, previous session H/L (Asia/London/NY), candle streak & momentum accel, entry-time sweep/FVG/BOS flags, cost-in-R, time-since-session-open / hour / dow | M | No lookahead; full mirror rules + reflected-market tests |
| 12.4 | **Meta-labeling (Model B) + expected-net-R candidate ranker**: pure-NumPy L2-regularized Logistic Regression predicting `P(win)`, `E[net R]`, `E[MAE]`, `E[MFE]`, `E[hold]` on candidate trades inside purged chronological walk-forward (ADR before any sklearn/XGBoost) | L | Zero new deps; purged splits; beats unranked baseline OOS before promotion |
| 12.5 | **Deterministic exit upgrades** (partial TP, swing-structure trail, setup-invalidation close): tested in `research/basket/` first; promoted to `risk/position_manager.py` only for validated upgrades | M | Walk-forward verified; 100% branch on `aifund.risk` |
| 12.6 | **Per-strategy decay monitor + reversible hibernation ladder**: CUSUM / Page-Hinkley + live-vs-sim slippage drift moving strategies `ACTIVE` → `THROTTLED` → `SHADOW_HIBERNATION` (virtual trades continue) → `RETIRED` | M | Planted decay caught; virtual trades keep scoring hibernated strategy |

## Phase 13 — Trading Jarvis & Autonomous Edge Factory

Captures the full 5-layer autonomous Trading Jarvis plan (unified with `ADR 0001`: *"never let Jarvis modify its
own referee"*). Executed after Phase 12; parallel operator prerequisites (`11.1`/`11.11` Windows MT5 long +
multi-symbol + swap export, DeepSeek billing/credits + critic timeout tuning) remain outside this VM.

| # | Task | Size | DoD |
|---|---|---|---|
| 13.1 | **Unified live runner (`11.6`–`11.7`) + export DST fix (`11.10`) + venue cost-model comparison** (raw-spread/futures/exchange spread/commission/slippage economics in research) | L | Closed-bar parity suite; DST transition tests; cost comparison report |
| 13.2 | **Portfolio-marginal E1 gate + exit-policy search + closed-loop `researcher_v3.j2`**: reject high daily-R correlation clones vs. existing survivors; search stop/exit policies; feed `12.2` diagnostics, reviewer/auditor tags, regime gaps, and feature-idea proposals (holdout strictly hidden) | L | Correlation-clone rejection test; holdout isolation test; `released.json` updated |
| 13.3 | **Autonomous `E1 → SHADOW_E2` incubation + dashboard approval**: auto-enroll E1-validated drafts into a live virtual-trade E2 shadow pool, score continuously, page on E2 pass; human click gates `config/playbooks/` promotion and live capital | M | E1→SHADOW_E2 integration test; dashboard approval + re-auth test |
| 13.4 | **Continuous multi-factor regime state + crisis/execution-cost brake**: trend persistence, realized vol & vol-of-vol, cross-asset corr spike → 1.0, spread p99 & swap spike brakes (optional OOS HMM/Gaussian clustering) | M | Out-of-sample regime tests; crisis brake cuts gross heat deterministically |
| 13.5 | **Correlation-aware risk parity (`11.8`) + bounded Bayesian/Thompson regime allocator**: inverse-vol × correlation shrinkage, slow posterior tilted by regime with strong priors and hard caps (`risk_factor <= 1`) | M | Pure NumPy; never exceeds configured caps; streak-chasing bounded |
| 13.6 | **Macro / Event Risk Officer**: slow-cadence, prompt-injection-hardened LLM over economic calendars, CB/geopolitical events, and margin/holiday notices (`market/news.py`) emitting risk caps & event vetoes (never directional trades) | M | FakeLLM + injection-hardening tests; fail-closed caps |
| 13.7 | **Autonomous Ops Co-Pilot**: Dashboard/Telegram daily briefings + interactive telemetry Q&A over `diagnose.py`, decay monitors, ledger diffs, shadow E2 progress, and LLM spend/credits | M | Deterministic briefing fixtures; redacted telemetry; no execution access |
| 13.8 | *(Optional)* **Parameterized multi-bar strategy templates** (sweep→BOS/CHoCH, session breakout, displacement/FVG pullback) and/or shadow-only `analyst_v3.j2` (v4 features in `challenger` mode; not a replacement for deterministic/ML scoring) | L | Template parity tests; shadow G-LLM comparison net of LLM cost |

---

## Global quality gates (every phase)

- Unit tests for pure logic; scenario tests (SimBroker + FakeLLM + FakeClock) for flows; no network in CI.
- Money-path modules (`risk`, `execution`, `reconcile`, `rules/engine.py`): 100% branch coverage enforced in
  CI (R.0); every other package has a floor that may only go up.
- No strategy sends orders outside SIM without an E1 evidence record; no gate is lowered to let a strategy
  through (`09` §7, ADR 0001).
- Durations that depend on trades are planned from the measured signal rate (`09` §8).
- Every bug found in demo → regression test first, then fix.
- Prompt changes → new prompt version file (never edit a released version in place); golden-file tests.
- Schema changes → Alembic migration + backup-before-migrate.
