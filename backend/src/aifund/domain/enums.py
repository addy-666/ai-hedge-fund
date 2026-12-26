"""Enumerations shared across the system. Values are stable strings: they are persisted and logged."""

from __future__ import annotations

from enum import StrEnum


class Timeframe(StrEnum):
    M1 = "M1"
    M5 = "M5"
    M15 = "M15"
    M30 = "M30"
    H1 = "H1"
    H4 = "H4"
    D1 = "D1"

    @property
    def minutes(self) -> int:
        return _TF_MINUTES[self]


_TF_MINUTES: dict[Timeframe, int] = {
    Timeframe.M1: 1,
    Timeframe.M5: 5,
    Timeframe.M15: 15,
    Timeframe.M30: 30,
    Timeframe.H1: 60,
    Timeframe.H4: 240,
    Timeframe.D1: 1440,
}


class Mode(StrEnum):
    """Trading mode (docs/01 §9). Orthogonal to EngineState."""

    SIM = "SIM"  # SimBroker + replay
    PAPER = "PAPER"  # live MT5 data, SimBroker fills
    DEMO = "DEMO"  # real orders, account must be a demo account
    LIVE = "LIVE"  # real money; requires allow_live + operator confirmation


class EngineState(StrEnum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    HALTED = "HALTED"
    FLATTENING = "FLATTENING"


class Side(StrEnum):
    """Order side as sent to the broker."""

    BUY = "BUY"
    SELL = "SELL"

    @property
    def opposite(self) -> Side:
        return Side.SELL if self is Side.BUY else Side.BUY


class Direction(StrEnum):
    """Directional view of a proposal or decision."""

    LONG = "LONG"
    SHORT = "SHORT"
    NONE = "NONE"

    def to_side(self) -> Side:
        if self is Direction.LONG:
            return Side.BUY
        if self is Direction.SHORT:
            return Side.SELL
        raise ValueError("Direction.NONE has no order side")


class AssetClass(StrEnum):
    FX = "fx"
    METAL = "metal"
    INDEX = "index"
    CRYPTO = "crypto"
    ENERGY = "energy"


class Regime(StrEnum):
    """Market regime of one symbol on its setup timeframe (docs/03 §6, roadmap 1.6)."""

    TREND_UP = "TREND_UP"
    TREND_DOWN = "TREND_DOWN"
    RANGE = "RANGE"
    VOLATILE = "VOLATILE"
    QUIET = "QUIET"
    UNKNOWN = "UNKNOWN"


class EmaStack(StrEnum):
    BULL = "BULL"  # ema20 > ema50 > ema200
    BEAR = "BEAR"  # ema20 < ema50 < ema200
    MIXED = "MIXED"


class AccountTradeMode(StrEnum):
    DEMO = "DEMO"
    CONTEST = "CONTEST"
    REAL = "REAL"


class MarginMode(StrEnum):
    NETTING = "NETTING"
    EXCHANGE = "EXCHANGE"
    HEDGING = "HEDGING"


class SwapMode(StrEnum):
    """How the broker states a symbol's swap (ENUM_SYMBOL_SWAP_MODE); research prices only the first four."""

    DISABLED = "DISABLED"
    POINTS = "POINTS"
    CURRENCY_DEPOSIT = "CURRENCY_DEPOSIT"  # account money per lot
    INTEREST_CURRENT = "INTEREST_CURRENT"  # annual percent of the current price
    UNSUPPORTED = "UNSUPPORTED"  # any other mode (base/margin currency, interest on open price, reopen)


class DealEntry(StrEnum):
    """MT5 DEAL_ENTRY_*: whether a deal opens, closes, reverses or closes-by a position."""

    IN = "IN"
    OUT = "OUT"
    INOUT = "INOUT"
    OUT_BY = "OUT_BY"

    @property
    def reduces_position(self) -> bool:
        return self in (DealEntry.OUT, DealEntry.OUT_BY, DealEntry.INOUT)


class DealReason(StrEnum):
    """MT5 DEAL_REASON_*: who or what caused a deal."""

    CLIENT = "CLIENT"
    MOBILE = "MOBILE"
    WEB = "WEB"
    EXPERT = "EXPERT"
    SL = "SL"
    TP = "TP"
    SO = "SO"
    ROLLOVER = "ROLLOVER"
    VMARGIN = "VMARGIN"
    SPLIT = "SPLIT"
    OTHER = "OTHER"


class CommandType(StrEnum):
    """Operator commands submitted by the API and executed by the engine (docs/02 `commands`)."""

    START = "START"
    PAUSE = "PAUSE"
    RESUME = "RESUME"
    STOP = "STOP"
    REARM = "REARM"
    FLATTEN_ALL = "FLATTEN_ALL"
    CLOSE_POSITION = "CLOSE_POSITION"
    RUN_AUDIT = "RUN_AUDIT"
    APPROVE_RULE = "APPROVE_RULE"
    REJECT_RULE = "REJECT_RULE"
    RETIRE_RULE = "RETIRE_RULE"
    FIT_CALIBRATION = "FIT_CALIBRATION"
    APPROVE_CALIBRATION = "APPROVE_CALIBRATION"
    REJECT_CALIBRATION = "REJECT_CALIBRATION"
    RELOAD_CONFIG = "RELOAD_CONFIG"
    SET_MODE = "SET_MODE"


class CalibrationStatus(StrEnum):
    """A calibration model's lifecycle (roadmap 8.5): CANDIDATE → ACTIVE (auto or operator) or REJECTED;
    an ACTIVE model is RETIRED when the next one of its source activates."""

    CANDIDATE = "CANDIDATE"
    ACTIVE = "ACTIVE"
    REJECTED = "REJECTED"
    RETIRED = "RETIRED"


class CommandStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"


class ReversalMode(StrEnum):
    IGNORE = "ignore"
    CLOSE_ONLY = "close_only"
    CLOSE_AND_REVERSE = "close_and_reverse"


class IntentKind(StrEnum):
    OPEN = "OPEN"
    CLOSE = "CLOSE"
    REVERSE_CLOSE = "REVERSE_CLOSE"
    MODIFY_SLTP = "MODIFY_SLTP"
    FLATTEN = "FLATTEN"


class IntentStatus(StrEnum):
    """docs/02 §2.1."""

    PENDING = "PENDING"
    CHECK_FAILED = "CHECK_FAILED"
    SENT = "SENT"
    RETRYING = "RETRYING"
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"

    @property
    def is_terminal(self) -> bool:
        return self in (IntentStatus.FILLED, IntentStatus.REJECTED, IntentStatus.CHECK_FAILED)

    @property
    def locks_symbol(self) -> bool:
        """Non-terminal intents lock their symbol for new OPEN intents."""
        return not self.is_terminal


class TradeStatus(StrEnum):
    """docs/02 §2.2."""

    OPEN = "OPEN"
    CLOSED = "CLOSED"
    ORPHAN_OPEN = "ORPHAN_OPEN"
    ORPHAN_CLOSED = "ORPHAN_CLOSED"


class TradeOutcome(StrEnum):
    WIN = "WIN"
    LOSS = "LOSS"
    BREAKEVEN = "BREAKEVEN"


class VirtualStatus(StrEnum):
    """Counterfactual trade for a blocked signal (docs/03 §14.4)."""

    PENDING = "PENDING"  # waiting for the next trigger bar's open (its entry)
    OPEN = "OPEN"
    CLOSED = "CLOSED"  # stop or target hit
    EXPIRED = "EXPIRED"  # time stop or pre-close flatten, exited at the market
    NO_ENTRY = "NO_ENTRY"  # the entry bar never arrived (market closed, no data)


class VirtualArm(StrEnum):
    """Why a virtual trade exists (docs/03 §14.4, docs/09 §7 G-LLM)."""

    BLOCKED = "BLOCKED"  # a directional signal the rules, threshold, guards or limits blocked
    SHADOW_BASELINE = "SHADOW_BASELINE"  # what the deterministic baseline would have traded on this bar
    SHADOW_ANALYST = "SHADOW_ANALYST"  # what the analyst would have traded on this bar
    SHADOW_COMMITTEE = "SHADOW_COMMITTEE"  # what the Phase 8 committee would have traded (roadmap 8.4)
    SHADOW_CHALLENGER = "SHADOW_CHALLENGER"  # what the challenger analyst prompt would have traded (10.4)
    SHADOW_FREEFORM = "SHADOW_FREEFORM"  # open-ended exploratory analyst shadow arm (roadmap 13.8)


class CloseReason(StrEnum):
    SL = "SL"
    TP = "TP"
    STOP_OUT = "STOP_OUT"
    ENGINE = "ENGINE"
    OPERATOR = "OPERATOR"
    MANUAL_EXTERNAL = "MANUAL_EXTERNAL"
    REVERSAL = "REVERSAL"
    TIME_STOP = "TIME_STOP"
    FLATTEN = "FLATTEN"


class RuleStatus(StrEnum):
    """docs/02 §2.3."""

    CANDIDATE = "CANDIDATE"
    REJECTED = "REJECTED"
    SHADOW = "SHADOW"
    ACTIVE = "ACTIVE"
    RETIRED = "RETIRED"


class MistakeTag(StrEnum):
    """The trade reviewer's fixed taxonomy (docs/04 §2). Extend only through a spec change."""

    COUNTER_HTF_TREND = "COUNTER_HTF_TREND"
    CHASED_EXTENSION = "CHASED_EXTENSION"
    LOW_VOLATILITY_CHOP = "LOW_VOLATILITY_CHOP"
    VOLATILITY_SPIKE = "VOLATILITY_SPIKE"
    NEWS_EVENT = "NEWS_EVENT"
    STOP_TOO_TIGHT = "STOP_TOO_TIGHT"
    STOP_TOO_WIDE = "STOP_TOO_WIDE"
    TARGET_TOO_AMBITIOUS = "TARGET_TOO_AMBITIOUS"
    LATE_SESSION_ENTRY = "LATE_SESSION_ENTRY"
    RANGE_MIDDLE_ENTRY = "RANGE_MIDDLE_ENTRY"
    FAILED_BREAKOUT = "FAILED_BREAKOUT"
    THESIS_INVALIDATED_EARLY = "THESIS_INVALIDATED_EARLY"
    SPREAD_OR_COST_DRAG = "SPREAD_OR_COST_DRAG"
    GOOD_TRADE_BAD_OUTCOME = "GOOD_TRADE_BAD_OUTCOME"  # stops the auditor learning from variance
    GOOD_TRADE_GOOD_OUTCOME = "GOOD_TRADE_GOOD_OUTCOME"
    LUCKY_WIN = "LUCKY_WIN"


class ObjectionSeverity(StrEnum):
    """How much a risk-critic objection costs the committee's confidence (docs/03 §8)."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class ThesisVerdict(StrEnum):
    CORRECT = "CORRECT"
    WRONG = "WRONG"
    UNCLEAR = "UNCLEAR"


class DecisionOutcome(StrEnum):
    """Terminal outcome of one decision-pipeline run (docs/03 §3).

    INVALID is distinct from HOLD: HOLD is a decision the analyst made; INVALID means no readable
    decision was produced (LLM error, schema failure). Keeping them apart stops failures from
    polluting HOLD statistics and confidence calibration.
    """

    SKIPPED = "SKIPPED"
    NO_SETUP = "NO_SETUP"
    HOLD = "HOLD"
    INVALID = "INVALID"
    RULE_BLOCKED = "RULE_BLOCKED"
    BELOW_THRESHOLD = "BELOW_THRESHOLD"
    RISK_REJECTED = "RISK_REJECTED"
    ORDERED = "ORDERED"
    DRY_RUN = "DRY_RUN"  # the Risk Manager approved an order; dry-run mode recorded it and sent nothing
    SHADOW = "SHADOW"  # the analyst decided in shadow (no G-LLM sign-off) and no baseline trades instead
    ERROR = "ERROR"


class ReasonCode(StrEnum):
    """Why a decision stopped where it did. Never scatter string literals for these."""

    # pre-flight (docs/03 §4)
    ENGINE_NOT_RUNNING = "ENGINE_NOT_RUNNING"
    INTENT_IN_FLIGHT = "INTENT_IN_FLIGHT"
    MARKET_CLOSED = "MARKET_CLOSED"
    STALE_TICK = "STALE_TICK"
    SPREAD_TOO_WIDE = "SPREAD_TOO_WIDE"
    NEWS_BLACKOUT = "NEWS_BLACKOUT"
    LOSS_LIMIT = "LOSS_LIMIT"
    COOLDOWN = "COOLDOWN"
    FLIP_FLOP = "FLIP_FLOP"
    DAILY_SYMBOL_CAP = "DAILY_SYMBOL_CAP"
    POSITION_EXISTS = "POSITION_EXISTS"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    LLM_BUDGET_EXHAUSTED = "LLM_BUDGET_EXHAUSTED"
    # data
    STALE_DATA = "STALE_DATA"
    INSUFFICIENT_BARS = "INSUFFICIENT_BARS"
    FORMING_BAR = "FORMING_BAR"  # a bar that had not closed at decision time reached the feature builder
    # analyst
    LLM_INVALID_OUTPUT = "LLM_INVALID_OUTPUT"
    LLM_ERROR = "LLM_ERROR"
    SETUP_MISMATCH = "SETUP_MISMATCH"
    ANALYST_HOLD = "ANALYST_HOLD"
    # committee (docs/03 §8, roadmap 8.4)
    COMMITTEE_HOLD = "COMMITTEE_HOLD"  # no specialist proposed a trade
    COMMITTEE_SPLIT = "COMMITTEE_SPLIT"  # specialists proposed opposite directions
    CRITIC_UNAVAILABLE = "CRITIC_UNAVAILABLE"  # no critique (provider trouble or invalid output): fail closed
    # rules / portfolio
    RULE_BLOCK = "RULE_BLOCK"
    BELOW_THRESHOLD = "BELOW_THRESHOLD"
    # guards (docs/03 §9)
    DUPLICATE_IDEMPOTENCY = "DUPLICATE_IDEMPOTENCY"
    DUPLICATE_SAME_DIRECTION = "DUPLICATE_SAME_DIRECTION"
    FOREIGN_POSITION = "FOREIGN_POSITION"
    MAX_PER_SYMBOL = "MAX_PER_SYMBOL"
    REVERSAL_WEAK = "REVERSAL_WEAK"
    REVERSAL_TOO_EARLY = "REVERSAL_TOO_EARLY"
    REVERSAL_CAP = "REVERSAL_CAP"
    HEDGE_OFF = "HEDGE_OFF"  # an opposite position of another family is open and hedging is off (10.8)
    DAILY_STRATEGY_CAP = "DAILY_STRATEGY_CAP"  # this strategy's trades today on this symbol (10.9)
    # sizing / limits (docs/03 §11)
    RISK_BELOW_MIN_LOT = "RISK_BELOW_MIN_LOT"
    MARGIN = "MARGIN"
    LEVERAGE_CAP = "LEVERAGE_CAP"
    PORTFOLIO_HEAT = "PORTFOLIO_HEAT"
    BUCKET_HEAT = "BUCKET_HEAT"
    SYMBOL_HEAT = "SYMBOL_HEAT"  # open initial risk on one symbol (limits.max_symbol_heat_pct, 10.8)
    MAX_POSITIONS = "MAX_POSITIONS"
    PRICE_MOVED = "PRICE_MOVED"
    # execution
    BROKER_REJECTED = "BROKER_REJECTED"
    UNKNOWN_NOT_EXECUTED = "UNKNOWN_NOT_EXECUTED"
    TIMEOUT = "TIMEOUT"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class EventType(StrEnum):
    """``events.type`` values (the dashboard's live feed, docs/05)."""

    TRADE_OPENED = "trade.opened"
    TRADE_ORPHAN = "trade.orphan"
    TRADE_PARTIAL_CLOSE = "trade.partial_close"
    TRADE_CLOSED = "trade.closed"
    TRADE_VANISHED = "trade.vanished"
    RISK_LIMIT_BREACH = "risk.limit_breach"
