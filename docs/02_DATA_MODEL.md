# 02 — Data Model, State Machines, Feature Registry, Config

Conventions for all tables (implemented in `backend/src/aifund/persistence/tables.py`; the migration is the
source of truth for the physical schema):

- Links that would form foreign-key cycles are stored on one side only: a decision's intent is found via
  `order_intents.decision_id`; an audit run's LLM call via `llm_calls.audit_run_id`.

- Primary keys: `id` = ULID string (sortable, generated in app) unless noted.
- Timestamps: stored as UTC ISO-8601 strings with `Z` (SQLite) / `timestamptz` (Postgres). Broker server time is
  converted to UTC in the MT5 gateway; raw server epoch is kept only in `deals.time_server`.
- Money: stored as `NUMERIC` via SQLAlchemy `Numeric(18, 6)` → Python `Decimal`. Prices: `Numeric(18, 8)`.
- JSON columns: SQLAlchemy `JSON`. Every JSON blob has a `*_version` sibling column when its shape can evolve.
- Every table has `created_at`; mutable tables have `updated_at`.
- `account_id` is present on trading tables so a second account can be added later without migration pain.

---

## 1. Tables

### 1.1 System & control

**`engine_state`** (single row per account)
| column | type | notes |
|---|---|---|
| account_id | str PK | |
| state | enum | STOPPED / STARTING / RUNNING / PAUSED / HALTED / FLATTENING |
| mode | enum | SIM / PAPER / DEMO / LIVE |
| halt_reason | str null | |
| day_start_equity, day_start_at | Numeric, ts | equity at the start of the trading day (17:00 New York, DST-aware) and which day it belongs to |
| week_start_equity, week_start_at | Numeric, ts | the same for the trading week (Sunday 17:00 New York) |
| peak_equity | Numeric | for drawdown; never resets. All three survive restarts (task 3.5) |
| config_version_id | FK config_versions | active config |
| rulebook_version | int | active rulebook |
| updated_at | ts | |

**`heartbeats`**: `component` PK (engine, gateway, each loop), `last_beat_at`, `status`, `detail JSON`.

**`commands`**: `id`, `type` (START, PAUSE, RESUME, STOP, REARM, FLATTEN_ALL, CLOSE_POSITION, RUN_AUDIT,
APPROVE_RULE, REJECT_RULE, RETIRE_RULE, RELOAD_CONFIG, SET_MODE), `payload JSON`, `status`
(PENDING/RUNNING/DONE/FAILED), `result JSON`, `requested_by`, `created_at`, `started_at`, `finished_at`.

**`events`**: `seq` INTEGER PK AUTOINCREMENT (monotonic, used by API tailing), `ts`, `type`, `severity`,
`payload JSON`. Retained 30 days.

**`config_versions`**: `id`, `yaml_text`, `sha256`, `created_by`, `created_at`, `comment`.

**`audit_log`**: every operator action and config change: `id`, `actor`, `action`, `before JSON`, `after JSON`,
`ip`, `ts`.

**`llm_calls`**: `id`, `agent` (analyst/specialist_<family>/critic/reviewer/auditor…), `decision_id` null, `trade_id` null,
`audit_run_id` null, `model` (requested), `model_reported` (what the provider says it used), `prompt_template`, `prompt_version`, `prompt_sha256`, `messages JSON` (full),
`response_text`, `parsed JSON`, `valid bool`, `error`, `prompt_tokens`, `completion_tokens`,
`cached_tokens`, `cost_usd`, `latency_ms`, `created_at`.

### 1.2 Market & decisions

**`symbols`**: broker symbol spec cache refreshed daily: `symbol` PK, `canonical`, `asset_class`, `digits`,
`point`, `tick_size`, `tick_value`, `contract_size`, `volume_min`, `volume_max`, `volume_step`,
`stops_level`, `freeze_level`, `filling_mode`, `trade_mode`, `currency_profit`, `currency_margin`, `raw JSON`,
`refreshed_at`.

**`feature_snapshots`**: `id`, `symbol`, `trigger_tf`, `bar_time` (open time of the closed trigger bar, UTC),
`feature_set_version`, `features JSON` (flat dict keyed by registry names, see §3), `bars_ref JSON`
(last bar times per TF — proves no forming bar was used), `created_at`.
Unique: (`symbol`, `trigger_tf`, `bar_time`, `feature_set_version`).

**`decisions`**: one per pipeline run.
| column | notes |
|---|---|
| id | ULID |
| symbol, trigger_tf, bar_time | |
| snapshot_id | FK |
| stage_reached | PREFLIGHT / SETUP / ANALYST / RULES / PORTFOLIO / RISK / EXECUTION |
| outcome | SKIPPED / NO_SETUP / HOLD / INVALID / RULE_BLOCKED / BELOW_THRESHOLD / RISK_REJECTED / ORDERED / ERROR — `INVALID` = no readable analyst decision (LLM error or schema failure); kept distinct from `HOLD` so failures never pollute HOLD statistics or calibration |
| reason_code, reason_detail | e.g. `SPREAD_TOO_WIDE`, `DUPLICATE_SAME_DIRECTION` |
| setups JSON | detector output |
| proposal JSON | validated `TradeProposal` (or null) |
| llm_confidence, calibrated_confidence, penalty_points, final_confidence | ints / floats |
| risk_factor | product of rule/regime risk scalers |
| rules_matched JSON | [{rule_id, version, mode(active/shadow), action}] |
| lessons_shown JSON | rule ids rendered into prompt |
| rulebook_version, prompt_version, model, config_version_id | provenance |
| risk_calc JSON | full sizing worksheet (see 03 §7) |
| latency_ms, cost_usd | |

### 1.3 Orders, trades, deals

**`order_intents`**
| column | notes |
|---|---|
| id | ULID; also encoded in order comment |
| idempotency_key | **UNIQUE** — sha256(account, symbol, trigger_tf, bar_time, direction, strategy_version)[:24] |
| decision_id | FK |
| kind | OPEN / CLOSE / REVERSE_CLOSE / MODIFY_SLTP / FLATTEN |
| symbol, side, volume, price_ref, sl, tp | requested values |
| risk_money, risk_pct | |
| comment | `AF:<8-char intent code>` (MT5 comments are ≤ 31 chars; brokers may truncate/replace, so never rely on it alone) |
| magic | |
| close_reason | closing kinds only: why the engine closes (TIME_STOP / FLATTEN / REVERSAL / OPERATOR / ENGINE); the reconciler's close reason for DEAL_REASON_EXPERT exits |
| status | see state machine §2.1 |
| retcode, retcode_name, broker_comment | last result |
| order_ticket, deal_ticket, position_id | resolved identifiers |
| fill_price, fill_volume, slippage_points | |
| attempts | |
| created_at, sent_at, resolved_at | |

**`trades`** (one per broker position)
| column | notes |
|---|---|
| id | ULID |
| position_id | **UNIQUE** — MT5 position identifier (from the entry deal's `position_id`) |
| intent_id, decision_id, snapshot_id | provenance (null for ORPHAN) |
| symbol, side, setup_tag, trigger_tf | |
| status | OPEN / CLOSED / ORPHAN_OPEN / ORPHAN_CLOSED |
| open_time, open_price, volume_opened, volume_open_now | |
| initial_sl, initial_tp, current_sl, current_tp | |
| initial_risk_money | money lost if initial SL hit (incl. est. commission) — denominator of R |
| close_time, close_price_vwap, close_reason | SL / TP / STOP_OUT / ENGINE / OPERATOR / MANUAL_EXTERNAL / REVERSAL / TIME_STOP / FLATTEN |
| gross_profit, commission, swap, fee, net_pnl | Σ over all deals of the position |
| r_multiple | net_pnl / initial_risk_money (null for orphans) |
| mae_r, mfe_r | max adverse / favourable excursion in R of the initial stop distance: mae_r ≤ 0 ≤ mfe_r (from M1 bars, see `03` §14.3) |
| mae_price, mfe_price | the same in price (≥ 0; orphans have these but no R) |
| entry_slippage_points, exit_slippage_points | positive = worse than requested; exit vs the SL/TP level or the engine's close request; null for manual exits |
| bars_held, holding_minutes | whole trigger-TF bars (as the time stop counts) and minutes |
| enriched_at | set once when enrichment ran (`03` §14.3) |
| outcome | WIN (R ≥ +0.1) / LOSS (R ≤ −0.1) / BREAKEVEN |
| review_status | PENDING / DONE / FAILED |
| is_virtual | false here (virtual trades live in their own table) |

**`deals`**: raw mirror of MT5 deals for engine positions (and orphans): `ticket` PK, `order`, `position_id`,
`time_utc`, `time_server`, `type`, `entry` (IN/OUT/INOUT/OUT_BY), `reason`, `magic`, `symbol`, `volume`,
`price`, `profit`, `commission`, `swap`, `fee`, `comment`, `raw JSON`. Idempotent upsert by ticket.

**`virtual_trades`**: counterfactual trades for signals that were blocked or rejected (not for HOLDs), at
most one per decision: `id`, `decision_id` (UNIQUE), `symbol`, `side`, `setup_tag`, `entry_time` (the next
trigger bar's open), `entry_price`, `sl`, `tp` (null while PENDING), `sl_distance`, `tp_distance` (as stage 10
would have planned), `expires_at` + `expire_reason` (TIME_STOP or FLATTEN), `status`
PENDING/OPEN/CLOSED/EXPIRED/NO_ENTRY, `exit_time`, `exit_price`, `exit_reason`, `r_multiple`, `mae_r`, `mfe_r`,
`blocked_by` (rule id / guard reason), `snapshot_id`. The blocking reason is the decision's `reason_code`.

**`equity_snapshots`** (every 60 s): `ts`, `balance`, `equity`, `margin`, `free_margin`, `open_risk_money` (Σ planned
risk of open engine positions; orphans count 0), `open_notional` (Σ broker margin × leverage), `open_positions`,
`day_pnl` (equity − day-start equity), `drawdown_pct` (from the peak).

### 1.4 Learning

**`trade_reviews`**: `trade_id` PK/FK, `tags JSON` (from fixed taxonomy), `thesis_verdict`
(CORRECT / WRONG / UNCLEAR), `execution_quality` (1–5), `lesson`, `llm_call_id`, `created_at`.

**`rules`** (versioned; a new version is a new row)
| column | notes |
|---|---|
| rule_id | e.g. `R-0042` |
| version | int; (rule_id, version) PK |
| status | CANDIDATE / REJECTED / SHADOW / ACTIVE / RETIRED — see §2.3 |
| dsl JSON | scope + conditions + action (see `04_LEARNING_LOOP.md` §5) |
| dsl_sha256 | dedup |
| hypothesis | causal explanation (from auditor) |
| evidence JSON | discovery / holdout / shadow stats |
| origin | AUDITOR / OPERATOR / MIGRATED |
| audit_run_id | FK |
| approved_by, approved_at | |
| shadow_started_at, activated_at, review_at, expires_at, retired_at, retire_reason | |

**`rulebook_versions`**: `version` PK, `active_rules JSON` [(rule_id, version)], `shadow_rules JSON`,
`created_at`, `reason`.

**`rule_evaluations`**: `decision_id`, `rule_id`, `rule_version`, `mode` (ACTIVE/SHADOW), `matched bool`,
`action_applied JSON`. (Only matched rows stored to keep the table small.)

**`audit_runs`**: `id`, `trigger` (SCHEDULE/THRESHOLD/MANUAL), `window_from`, `window_to`, `n_trades`,
`n_virtual`, `miner_output JSON`, `candidates JSON`, `validation JSON`, `lessons_md`,
`status`, `created_at`, `finished_at`.

**`calibration_models`**: `version`, `source` (analyst/committee), `method` (IDENTITY/ISOTONIC), `status`
(CANDIDATE/ACTIVE/REJECTED/RETIRED), `params JSON` (fitted points), `n_samples`, `brier_before`, `brier_after`
(held-out), `details JSON`, `created_at`, `decided_by`, `decided_at`.

---

## 2. State machines

### 2.1 `OrderIntent.status`

```mermaid
stateDiagram-v2
    [*] --> PENDING: row inserted (idempotency key reserved)
    PENDING --> CHECK_FAILED: order_check rejects
    PENDING --> SENT: persisted BEFORE order_send is called
    PENDING --> REJECTED: crash before sending (recovery)
    SENT --> FILLED: retcode DONE / DONE_PARTIAL, position_id resolved
    SENT --> REJECTED: definitive reject retcode
    SENT --> RETRYING: retryable retcode (REQUOTE, PRICE_CHANGED, PRICE_OFF)
    RETRYING --> SENT: re-priced, attempt < max
    RETRYING --> REJECTED: attempts exhausted or signal expired
    SENT --> UNKNOWN: None result / timeout / connection error
    UNKNOWN --> FILLED: resolver finds matching position/deal
    UNKNOWN --> REJECTED: resolver proves nothing executed (after grace period)
    FILLED --> [*]
    REJECTED --> [*]
    CHECK_FAILED --> [*]
```

Rules: an intent in `PENDING`, `SENT`, `RETRYING` or `UNKNOWN` **locks its symbol** for new OPEN intents.
On startup, every non-terminal intent goes through the UNKNOWN resolver before anything else runs.

### 2.2 `Trade.status`

```mermaid
stateDiagram-v2
    [*] --> OPEN: fill confirmed
    [*] --> ORPHAN_OPEN: reconciler finds our-magic position not in DB
    OPEN --> OPEN: partial close (volume_open_now decreases)
    OPEN --> CLOSED: position gone + exit deals summed
    ORPHAN_OPEN --> ORPHAN_CLOSED
    CLOSED --> [*]
    ORPHAN_CLOSED --> [*]
```

Orphan trades are excluded from learning (no entry snapshot) but included in P&L and limits.

### 2.3 `Rule.status`

```mermaid
stateDiagram-v2
    [*] --> CANDIDATE: auditor/operator proposes
    CANDIDATE --> REJECTED: validation fails (reason stored)
    CANDIDATE --> SHADOW: validation passes
    SHADOW --> ACTIVE: shadow criteria met (+ approval if required)
    SHADOW --> REJECTED: shadow contradicts evidence / timeout
    ACTIVE --> ACTIVE: re-validated (new review_at)
    ACTIVE --> RETIRED: re-validation fails twice / expiry / operator
    RETIRED --> [*]
    REJECTED --> [*]
```

Any status change creates a new `rulebook_versions` row if the active or shadow set changed.

---

## 3. Feature registry

The registry (`market/feature_registry.py`) is the **contract** between the market data agent, the rule DSL, the
miner and the LLM auditor. Rules may only reference registered features. Each entry:

```python
FeatureSpec(
    name="h1.rsi14",               # "<tf>.<feature>" or "ctx.<feature>"
    dtype="float",                 # float | int | bool | category
    unit="index 0-100",
    description="Wilder RSI(14) on last closed H1 bar",
    categories=None,               # for category dtype
    available_at_entry=True,       # MUST be True for anything a rule can use
    since_version=1,
)
```

TF roles are configured per symbol profile: `context` (D1/H4), `setup` (H1), `trigger` (M15). Features are
computed for each TF in the profile. Initial set (`feature_set_version = 1`):

The authoritative list is `backend/src/aifund/market/feature_registry.py`; this table summarises it.

| Group | Features (per TF, named `<tf>.<name>`, unless `ctx.` / `prop.`) |
|---|---|
| Trend | `dist_ema20_atr`, `dist_ema50_atr`, `dist_ema200_atr` (close − EMA, in ATR), `ema50_slope_atr` (5-bar slope / ATR), `ema_stack` (BULL/BEAR/MIXED), `adx14`, `close_above_ema200` |
| Momentum | `rsi14`, `rsi14_slope3`, `macd_hist_z` (z-score over 100 bars; variation below 1e-9 × price counts as flat) |
| Volatility | `atr14`, `atr14_pct_rank100`, `bb_width_pct_rank100` (mid-rank percentiles: ties count half, so a flat history ranks 0.5), `range_to_atr`, `nr7` |
| Volume | `rel_tick_volume20` (tick volume / mean of the previous 20 bars) |
| Structure | `dist_swing_high_atr`, `dist_swing_low_atr` (last *confirmed* 5-bar fractal), `bars_since_swing_break` |
| Candle | `body_to_range`, `upper_wick_to_range`, `lower_wick_to_range`, `candle_dir` (BULL/BEAR/DOJI) |
| v2 (2026-09-28) | `close` (price level — not scale-free, avoid in rules), `ema50_above_ema200`, `low_dist_ema50_atr`, `high_dist_ema50_atr`, `stoch_k`, `stoch_d` (Slow Stochastics 14,3,3), `stoch_cross_up`, `stoch_cross_down` |
| Context (`ctx.`) | `session` (UTC: ASIA 23–07, LONDON 07–12, OVERLAP 12–16, NY 16–21, OFF 21–23), `day_of_week`, `minutes_to_next_high_impact_news`, `minutes_since_last_high_impact_news` (null until Phase 8), `spread_to_atr`, `regime`, `htf_trend_score` (Σ ±1 EMA stacks over setup + context TFs), `dist_pdh_atr`, `dist_pdl_atr` (previous closed D1 bar), `open_positions_count`, `symbol_open_risk_pct`, `portfolio_heat_pct`, `consecutive_losses_symbol`, `drawdown_pct` (portfolio fields filled by the pipeline) |
| Proposal (`prop.`) | `direction`, `setup_tag`, `llm_confidence`, `sl_atr_multiple`, `rr_target`, `htf_alignment` (`ctx.htf_trend_score` × ±1 for LONG/SHORT) — filled at rule evaluation |
| v3 cross-asset (`xa.<instrument>.`, 2026-10-06) | Another instrument X relative to this symbol S, on `cross_asset.timeframe` (H1) bars (`market/cross_asset.py`): `ret4_z`, `ret24_z` (X's log return over 4 / 24 bars ÷ (std of its 1-bar returns over 100 bars × √n)), `ema_stack`, `dist_ema50_atr` (X's own trend), `corr100` (correlation of the pair's 1-bar returns over the last 100 bars with the same open time), `rel_ret24_z` (S's `ret24_z` − X's), `ratio_z100` (z-score of log(S/X) over the last 100 matched bars), `gap_ret_z` (X's move while S was shut: S's last gap ≥ 6 h within its last 24 bars; null otherwise) |
| v4 (2026-12-24, roadmap 12.3) | Per-TF: `dist_ema100_atr`, `candle_streak` (signed consecutive bull/bear bars; 0 doji), `momentum_accel_atr` (2nd difference of 3-bar close return / ATR14), `sweep_high`, `sweep_low` (wick beyond prior confirmed swing closing back inside), `bos_dir` (`BULL`/`BEAR`/`NONE` close beyond prior confirmed swing), `fvg_bull_atr`, `fvg_bear_atr` (3-bar fair value gap / ATR14). Context (`ctx.`): `hour_utc` (0–23), `minutes_since_session_open`, `dist_session_vwap_atr` (UTC-day tick-volume VWAP distance / trigger ATR14), `dist_prev_session_high_atr`, `dist_prev_session_low_atr` (previous contiguous UTC session block), `est_cost_in_r` (`spread / (1.5 × trigger ATR14)`) |

**Cross-asset features** (roadmap 10.2). The universe is `cross_asset.references` (data-only instruments,
never traded) plus every traded symbol; a decision on S gets the `xa.*` features of every other instrument,
named by its lower-case canonical name (`xa.eurusd.ret24_z`). The registry resolves any `xa.<slug>.<base>`, so
references are configuration, not code. Only bars CLOSED at decision time are read; an instrument whose last
bar closed more than `max_age_minutes` earlier (a market that is shut, a reference the terminal cannot
serve, history that was never exported) gives **nulls** for that decision — a rule or hypothesis that needs
them does not match, nothing is guessed and the decision is not blocked. The engine
(`DecisionPipeline._cross_input`) and the research study (`research/signals.CrossAssetSpec`) call the same
function on the same closed bars. Mirrors reflect **every** instrument at once ("long S when X rises" ↔
"short S when X falls"): X's returns and trend negate, the pair's correlation is unchanged, relative strength
and the log-ratio negate (the latter approximately). The released v1/v2 prompts do not see `xa.*` or v4+
features (`agents/prompting.feature_table` omits both); `analyst_v2` and `researcher_v2` render `xa.*` via
`intermarket_table`.

Snapshots are refused (decision outcome with reason code, no LLM call) on `INSUFFICIENT_BARS`, `FORMING_BAR`
(a bar not closed at decision time — an upstream lookahead bug) or `STALE_DATA` (unordered/duplicate bars,
gaps > 5 days, or a trigger bar that closed more than two trigger periods ago). Warm-up NaNs become `null`.

Post-trade fields (`mae_r`, reviewer tags, outcome) are **not** in the registry with
`available_at_entry=True` and therefore can never appear in a rule condition — this prevents lookahead leakage.

Adding a feature = bump `feature_set_version`, backfill is not required (rules referencing a feature ignore
snapshots that lack it; the miner only uses snapshots that have it).

---

## 4. Configuration

Two sources, both validated at startup by Pydantic; the engine refuses to start on any validation error.

- **`.env`** — secrets and host-specific paths only (with `BROKER=mt5`, `MT5_LOGIN`/`MT5_PASSWORD`/`MT5_SERVER` are all
  mandatory — the engine never trades whatever account the terminal happens to be logged into): `DEEPSEEK_API_KEY`, `MT5_LOGIN`, `MT5_PASSWORD`,
  `MT5_SERVER`, `MT5_PATH`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `HEALTHCHECKS_URL`,
  `API_SECRET_KEY`, `ADMIN_PASSWORD_HASH`, `DATABASE_URL`, `BROKER` (mt5|sim), `CONFIG_PATH`.
- **`config/trading.yaml`** — everything else. Stored into `config_versions` on load; changes from the
  dashboard produce a new version and an `audit_log` row. Keys marked *(re-auth)* need password re-entry.

```yaml
engine:
  account_label: exness-demo-1
  mode: DEMO                    # SIM | PAPER | DEMO | LIVE (re-auth)
  allow_live: false             # (re-auth) must be true for LIVE
  magic: 26092801
  trading_day_boundary: "17:00"        # local time of the broker rollover (server midnight)
  trading_day_timezone: America/New_York   # so the boundary follows DST: 21:00 UTC summer, 22:00 winter
  timezone_display: "Asia/Kolkata"
  auto_resume_after_crash: false
  bar_close_grace_s: 3
  max_deviation_points: 20

strategy:
  analyst_enabled: true         # false = deterministic baseline only (LLM outage fallback)
  dry_run: false                # decide + risk-check everything, record DRY_RUN, send nothing (4.6)
  analyst_prompt_version: 1     # agents/prompts/analyst_v<n>.j2
  baseline_enabled: false       # deterministic mtf_trend_pullback trading without LLM (Phase 2)

committee:                      # Phase 8: a specialist per setup family + a risk critic (docs/03 §8)
  mode: "off"                   # "shadow" = SHADOW_COMMITTEE virtual trades beside the analyst; never orders
  specialist_prompt_version: 1
  critic_prompt_version: 1
  families: {trend: [mtf_trend_pullback], breakout: [nr7_breakout], reversal: [failure_test_2b, sr_fade_range]}
  weights: {}                   # family -> weight (default 1)
  critic_penalty: {HIGH: 15, MEDIUM: 7, LOW: 0}

symbols:                        # canonical -> broker symbol + profile
  - canonical: XAUUSD
    broker: XAUUSDm
    asset_class: metal
    profile: intraday_m15
    correlation_bucket: USD_INVERSE
    max_spread_points: 250
    max_spread_to_atr: 0.15
    trade_weekends: false
  - canonical: BTCUSD
    broker: BTCUSDm
    asset_class: crypto
    profile: intraday_m15
    correlation_bucket: CRYPTO
    max_spread_to_atr: 0.10
    trade_weekends: true

profiles:
  intraday_m15:
    trigger_tf: M15
    setup_tf: H1
    context_tfs: [H4, D1]
    bars_per_tf: 300            # enough for EMA200 warm-up + percentile windows
    require_setup: true         # skip LLM when no detector fires

risk:
  risk_per_trade_pct: 0.5       # (re-auth to raise)
  max_risk_per_trade_pct: 1.0   # hard ceiling after all multipliers
  confidence_threshold: 65      # final confidence needed to trade
  confidence_risk_scaling: {at_threshold: 0.5, at_90: 1.0}
  vol_regime_scaling: {atr_pct_rank_above: 0.9, factor: 0.5}
  drawdown_scaling: {dd_pct_above: 5.0, factor: 0.5}
  stops:
    atr_tf: trigger
    k_sl_default: 1.5
    k_sl_min: 1.0
    k_sl_max: 3.0
    invalidation_buffer_atr: 0.1
    rr_default: 2.0
    rr_min: 1.2
    rr_max: 4.0
  min_lot_overshoot_pct: 0      # 0 = never upsize to volume_min
  max_lots_per_symbol: 5.0
  commission_per_lot_roundtrip: auto   # auto = learned from deals history, or a number
  max_margin_utilisation: 0.30
  limits:
    max_open_positions: 5
    max_positions_per_symbol: 1
    max_portfolio_heat_pct: 3.0         # Σ open initial risk
    max_bucket_heat_pct: 1.5            # per correlation bucket
    max_trades_per_symbol_per_day: 4
    daily_loss_limit_pct: 3.0           # → HALTED until next trading day
    weekly_loss_limit_pct: 6.0          # → HALTED until operator re-arm
    max_drawdown_pct: 10.0              # from peak → HALTED + re-arm (re-auth)
    max_notional_leverage: 10           # Σ open notional ≤ equity × this, independent of broker margin
  guards:
    cooldown_bars_after_close: 2
    cooldown_bars_after_loss: 4
    block_if_foreign_position_on_symbol: true
    reversal_mode: close_only           # ignore | close_only | close_and_reverse
    reversal_extra_confidence: 15
    reversal_min_hold_bars: 3
    max_reversals_per_symbol_per_day: 1
    flip_flop_window: 3
    flip_flop_lock_bars: 8
  news:
    enabled: true
    blackout_minutes_before: 15
    blackout_minutes_after: 15
    impact: [HIGH]

position_management:
  break_even_at_r: null         # e.g. 1.0 to move SL to entry+costs at +1R
  trailing: {mode: off}         # off | atr (k)
  time_stop_bars: 48            # close if still open after N trigger bars
  flatten_before_close_minutes: 30     # non-weekend symbols: flatten before any close that keeps the
  no_entries_before_close_minutes: 60  #   market shut >= long_close_hours (weekends, early-close Fridays,
  long_close_hours: 24                 #   holidays); no new entries in the last hour before it

sessions:                       # broker session calendars (the MT5 Python API cannot read sessions)
  us_cfd:                       # symbols reference one with `session: us_cfd`
    timezone: America/New_York  # local time: DST handled
    daily_close: "17:00"        # trading day D: daily_open on D-1 -> daily_close on D; Sun -> Fri
    daily_open: "18:00"
    early_closes: {2026-06-19: "13:00"}   # from the broker's holiday notices; keep current
    closed_days: [2026-12-25]

llm:
  provider: deepseek
  base_url: https://api.deepseek.com
  analyst_model: "<set from DeepSeek /models>"
  auditor_model: "<set from DeepSeek /models>"   # may be a reasoning model
  temperature: 0.1
  timeout_s: 30
  auditor_timeout_s: 180
  max_retries: 2
  daily_budget_usd: 5.0
  circuit_breaker: {failures: 5, open_minutes: 10}
  pricing:                      # USD per million tokens per model id; required outside SIM (daily budget)
    <model id>: {input_cache_hit_per_mtok: <usd>, input_cache_miss_per_mtok: <usd>, output_per_mtok: <usd>}

learning:
  audit_schedule_utc: "00:30"
  audit_min_new_trades: 10
  audit_cooldown_hours: 12
  window_days: 120
  min_matches_total: 20
  min_matches_holdout: 6
  min_effect_r: 0.30
  fdr_q: 0.10
  holdout_fraction: 0.30
  max_rule_conditions: 3
  max_rule_coverage: 0.30
  max_active_rules: 25
  max_total_penalty: 40
  shadow_min_matches: 10
  shadow_max_days: 30
  auto_promote_max_penalty: 15   # larger penalties, risk scales and blocks need approval
  review_after_days: 30
  expire_after_days: 90

alerts:
  telegram: true
  daily_summary_utc: "21:05"

cross_asset:                    # roadmap 10.1 (§3): off unless configured
  enabled: true
  timeframe: H1                 # M15 | H1 | H4
  bars: 300                     # per instrument (>= 210: EMA200)
  max_age_minutes: 120          # older last bar = market shut: nulls
  include_traded: true          # the traded symbols are each other's references
  references:                   # data only, never traded; startup warns (not refuses) on a missing one
    - {canonical: EURUSD, broker: EURUSD}
```
