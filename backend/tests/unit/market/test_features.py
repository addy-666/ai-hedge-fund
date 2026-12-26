"""Feature snapshots: hand-derived values on synthetic series, validation, registry coverage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from aifund.domain.enums import ReasonCode, Timeframe
from aifund.domain.market import Bar, Tick
from aifund.market import feature_registry as reg
from aifund.market.features import PortfolioContext, SnapshotError, build_snapshot, session_of

AS_OF = datetime(2026, 9, 28, 10, 0, 5, tzinfo=UTC)  # a Monday, 5 s after the 09:45 M15 bar closed
TFS = (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
LAST_OPEN = {  # open time of the last CLOSED bar at AS_OF
    Timeframe.M15: datetime(2026, 9, 28, 9, 45, tzinfo=UTC),
    Timeframe.H1: datetime(2026, 9, 28, 9, 0, tzinfo=UTC),
    Timeframe.H4: datetime(2026, 9, 28, 4, 0, tzinfo=UTC),
    Timeframe.D1: datetime(2026, 9, 27, 0, 0, tzinfo=UTC),
}


def linear(tf: Timeframe, n: int = 300, step: float = 0.1, start: float = 100.0) -> list[Bar]:
    """close_i = start + step*i ; open = close - step/2 ; high/low = body +/- 0.1 (range 0.25) ; vol 100."""
    span = timedelta(minutes=tf.minutes)
    out = []
    for i in range(n):
        c = D(str(round(start + step * i, 6)))
        o = c - D(str(step / 2))
        out.append(
            Bar(
                symbol="X",
                timeframe=tf,
                time=LAST_OPEN[tf] - (n - 1 - i) * span,
                open=o,
                high=max(o, c) + D("0.1"),
                low=min(o, c) - D("0.1"),
                close=c,
                tick_volume=100,
            )
        )
    return out


def snapshot(bars: dict[Timeframe, list[Bar]] | None = None, **kw: object):  # type: ignore[no-untyped-def]
    args: dict[str, object] = dict(
        symbol="X",
        trigger_tf=Timeframe.M15,
        setup_tf=Timeframe.H1,
        context_tfs=[Timeframe.H4, Timeframe.D1],
        bars=bars or {tf: linear(tf) for tf in TFS},
        as_of=AS_OF,
    )
    args.update(kw)
    return build_snapshot(**args)  # type: ignore[arg-type]


def test_uptrend_features_match_hand_derived_values() -> None:
    tick = Tick(symbol="X", time=AS_OF, bid=D("129.90"), ask=D("129.92"))
    f = snapshot(tick=tick).features
    # every bar spans 0.25 (body 0.05 + 0.1 wick each side) and TR = max(0.25, |h-prev c| = 0.2, ...) = 0.25
    atr = 0.25
    assert f["m15.atr14"] == pytest.approx(atr)
    assert f["m15.range_to_atr"] == pytest.approx(1.0)
    # linear series: SMA-seeded EMA sits at its steady-state lag step*(n-1)/2 from the start
    assert f["m15.dist_ema20_atr"] == pytest.approx(0.1 * 19 / 2 / atr)
    assert f["m15.dist_ema50_atr"] == pytest.approx(0.1 * 49 / 2 / atr)
    assert f["m15.dist_ema200_atr"] == pytest.approx(0.1 * 199 / 2 / atr)
    assert f["m15.ema50_slope_atr"] == pytest.approx(5 * 0.1 / atr)
    assert f["m15.ema_stack"] == "BULL"
    assert f["m15.close_above_ema200"] is True
    assert f["m15.rsi14"] == 100.0
    assert f["m15.rsi14_slope3"] == 0.0
    assert f["m15.adx14"] == pytest.approx(100.0)  # +DM every bar, -DM never
    assert f["m15.macd_hist_z"] == 0.0  # MACD line constant -> histogram 0 -> z 0
    assert f["m15.atr14_pct_rank100"] == 0.5  # flat ATR history ranks mid, not "extreme"
    assert f["m15.bb_width_pct_rank100"] == pytest.approx(0.005)  # width shrinks as the mean rises
    assert f["m15.nr7"] is False
    assert f["m15.rel_tick_volume20"] == pytest.approx(1.0)
    # candle: open = close - 0.05, high = close + 0.1, low = open - 0.1 -> range 0.25
    assert f["m15.body_to_range"] == pytest.approx(0.05 / 0.25)
    assert f["m15.upper_wick_to_range"] == pytest.approx(0.1 / 0.25)
    assert f["m15.lower_wick_to_range"] == pytest.approx(0.1 / 0.25)
    assert f["m15.candle_dir"] == "BULL"
    # a monotonic series has no confirmed fractal swings
    assert f["m15.dist_swing_high_atr"] is None
    assert f["m15.dist_swing_low_atr"] is None
    assert f["m15.bars_since_swing_break"] is None
    # feature set v2
    close = float(linear(Timeframe.M15)[-1].close)
    assert f["m15.close"] == close
    assert f["m15.ema50_above_ema200"] is True
    ema50 = close - 0.1 * 49 / 2
    assert f["m15.low_dist_ema50_atr"] == pytest.approx((close - 0.15 - ema50) / atr)
    assert f["m15.high_dist_ema50_atr"] == pytest.approx((close + 0.1 - ema50) / atr)
    # stochastics: highest high (last) = close + 0.1 ; lowest low (13 bars back) = close - 1.3 - 0.15
    raw_k = 100 * (close - (close - 1.45)) / (close + 0.1 - (close - 1.45))
    assert f["m15.stoch_k"] == pytest.approx(raw_k)
    assert f["m15.stoch_d"] == pytest.approx(raw_k)
    assert f["m15.stoch_cross_up"] is False
    assert f["m15.stoch_cross_down"] is False
    # context
    assert f["ctx.session"] == "LONDON"
    assert f["ctx.day_of_week"] == 0
    assert f["ctx.regime"] == "TREND_UP"
    assert f["ctx.htf_trend_score"] == 3
    assert f["ctx.spread_to_atr"] == pytest.approx(0.02 / atr)
    d1_last = linear(Timeframe.D1)[-1]
    m15_close = float(linear(Timeframe.M15)[-1].close)
    assert f["ctx.dist_pdh_atr"] == pytest.approx((float(d1_last.high) - m15_close) / atr)
    assert f["ctx.dist_pdl_atr"] == pytest.approx((m15_close - float(d1_last.low)) / atr)
    assert f["ctx.minutes_to_next_high_impact_news"] is None
    assert f["ctx.open_positions_count"] is None


def test_downtrend_mirrors() -> None:
    f = snapshot({tf: linear(tf, step=-0.1, start=200.0) for tf in TFS}).features
    assert f["h1.ema_stack"] == "BEAR"
    assert f["m15.rsi14"] == 0.0
    assert f["ctx.regime"] == "TREND_DOWN"
    assert f["ctx.htf_trend_score"] == -3


def test_snapshot_metadata_and_registry_coverage() -> None:
    snap = snapshot(portfolio=PortfolioContext(2, 0.5, 1.2, 1, 3.4))
    assert snap.bar_time == LAST_OPEN[Timeframe.M15]
    assert snap.bars_ref == LAST_OPEN
    assert snap.feature_set_version == reg.FEATURE_SET_VERSION
    names = reg.registry(TFS)
    expected = {n for n, s in names.items() if s.source is not reg.FeatureSource.PROPOSAL}
    assert set(snap.features) == expected  # the builder emits exactly the registry, nothing else
    assert snap.features["ctx.portfolio_heat_pct"] == 1.2


def test_degenerate_last_bar_yields_none_not_nan() -> None:
    bars = {tf: linear(tf) for tf in TFS}
    last = bars[Timeframe.M15][-1]
    bars[Timeframe.M15][-1] = last.model_copy(
        update={"open": last.close, "high": last.close, "low": last.close, "tick_volume": 0}
    )
    f = snapshot(bars).features
    assert f["m15.body_to_range"] is None
    assert f["m15.candle_dir"] is None
    assert f["m15.rel_tick_volume20"] == 0.0


# ---------------------------------------------------------------- validation


def test_insufficient_bars_and_missing_timeframe() -> None:
    bars = {tf: linear(tf) for tf in TFS}
    bars[Timeframe.H4] = linear(Timeframe.H4, n=299)
    with pytest.raises(SnapshotError) as exc:
        snapshot(bars)
    assert exc.value.reason is ReasonCode.INSUFFICIENT_BARS
    del bars[Timeframe.H4]
    with pytest.raises(SnapshotError, match="no bars supplied"):
        snapshot(bars)


def test_a_forming_bar_is_rejected() -> None:
    bars = {tf: linear(tf) for tf in TFS}
    with pytest.raises(SnapshotError) as exc:
        snapshot(bars, as_of=AS_OF - timedelta(seconds=10))  # the 09:45 M15 bar has not closed yet
    assert exc.value.reason is ReasonCode.FORMING_BAR


@pytest.mark.parametrize("problem", ["duplicate", "gap", "stale"])
def test_stale_or_broken_data_is_rejected(problem: str) -> None:
    bars = {tf: linear(tf) for tf in TFS}
    kwargs: dict[str, object] = {}
    if problem == "duplicate":
        bars[Timeframe.H1][100] = bars[Timeframe.H1][100].model_copy(
            update={"time": bars[Timeframe.H1][99].time}
        )
    elif problem == "gap":
        bars[Timeframe.M15] = [
            b.model_copy(update={"time": b.time - timedelta(days=6)}) if i < 10 else b
            for i, b in enumerate(bars[Timeframe.M15])
        ]
    else:
        kwargs["as_of"] = AS_OF + timedelta(minutes=45)  # trigger bar closed 45 min ago on M15
    with pytest.raises(SnapshotError) as exc:
        snapshot(bars, **kwargs)
    assert exc.value.reason is ReasonCode.STALE_DATA


@pytest.mark.parametrize(
    ("hour", "session"),
    [(0, "ASIA"), (6, "ASIA"), (7, "LONDON"), (12, "OVERLAP"), (16, "NY"), (21, "OFF"), (23, "ASIA")],
)
def test_sessions(hour: int, session: str) -> None:
    assert session_of(datetime(2026, 9, 28, hour, tzinfo=UTC)) == session


# ---------------------------------------------------------------- registry


def test_registry_names_and_lookup() -> None:
    assert reg.get("m15.rsi14").dtype is reg.FeatureType.FLOAT
    assert reg.get("d1.ema_stack").categories == ("BULL", "BEAR", "MIXED")
    assert reg.get("prop.htf_alignment").source is reg.FeatureSource.PROPOSAL
    assert reg.is_rule_usable("h4.adx14")
    assert not reg.is_rule_usable("m15.mae_r")  # outcomes are never rule inputs
    with pytest.raises(KeyError):
        reg.get("m15.not_a_feature")
    assert len(reg.registry()) == len(reg.TF_FEATURES) * len(Timeframe) + len(reg.CTX_FEATURES) + len(
        reg.PROP_FEATURES
    )


def test_the_timeframe_cache_changes_nothing_and_is_reused() -> None:
    cache: dict[tuple[Timeframe, datetime, int], dict[str, object]] = {}
    fresh = snapshot()
    first = snapshot(tf_cache=cache)
    assert first.features == fresh.features
    assert len(cache) == len(TFS)
    marker = {**cache[(Timeframe.H1, LAST_OPEN[Timeframe.H1], 300)], "rsi14": -1.0}
    cache[(Timeframe.H1, LAST_OPEN[Timeframe.H1], 300)] = marker  # a hit is used as-is
    assert snapshot(tf_cache=cache).features["h1.rsi14"] == -1.0
    other = {tf: linear(tf, n=301) for tf in TFS}  # a different window is a miss
    assert snapshot(other, tf_cache=cache).features["h1.rsi14"] != -1.0


# ---------------------------------------------------------------- feature set v4 (roadmap 12.3)


def test_v4_registry_version_and_feature_version_lookup() -> None:
    assert reg.FEATURE_SET_VERSION == 4
    assert reg.feature_version("m15.rsi14") == 1
    assert reg.feature_version("m15.stoch_k") == 2
    assert reg.feature_version("xa.eurusd.ret4_z") == 3
    assert reg.feature_version("m15.dist_ema100_atr") == 4
    assert reg.feature_version("ctx.est_cost_in_r") == 4
    assert reg.feature_version("m15.ema50") is None


def test_v4_tf_and_context_features_on_linear_trend() -> None:
    tick = Tick(symbol="X", time=AS_OF, bid=D("129.90"), ask=D("129.92"))
    f = snapshot(tick=tick).features
    m15 = linear(Timeframe.M15)
    atr = float(f["m15.atr14"])  # type: ignore[arg-type]
    close = float(m15[-1].close)
    # linear step=0.1 -> EMA100 lags by 0.1 * 99 / 2 = 4.95
    assert f["m15.dist_ema100_atr"] == pytest.approx(4.95 / atr)
    # every bar in linear() is strictly bullish
    assert f["m15.candle_streak"] == 300
    # constant step -> zero acceleration
    assert f["m15.momentum_accel_atr"] == pytest.approx(0.0)
    # no confirmed swing break or sweep on straight line
    assert f["m15.sweep_high"] is None
    assert f["m15.sweep_low"] is None
    assert f["m15.bos_dir"] is None
    assert f["m15.fvg_bull_atr"] == pytest.approx(0.0)
    assert f["m15.fvg_bear_atr"] == pytest.approx(0.0)
    # context v4: trigger bar 09:45 closes at 10:00 UTC (LONDON opened 07:00 UTC)
    assert f["ctx.hour_utc"] == 10
    assert f["ctx.minutes_since_session_open"] == 180
    assert f["ctx.est_cost_in_r"] == pytest.approx(0.02 / (1.5 * atr))
    assert snapshot().features["ctx.est_cost_in_r"] is None
    # UTC-day VWAP across same-date bars (equal tick_volume)
    same_day = [b for b in m15 if b.time.date() == m15[-1].time.date()]
    vwap = sum(float(b.high + b.low + b.close) / 3 for b in same_day) / len(same_day)
    assert f["ctx.dist_session_vwap_atr"] == pytest.approx((close - vwap) / atr)
    # previous session before LONDON (07:00..10:00 close) is ASIA (23:00..07:00 close)
    asia = [
        b
        for b in m15
        if session_of(b.time + timedelta(minutes=15)) == "ASIA"
        and b.time >= m15[-1].time - timedelta(hours=12)
    ]
    asia_hi = max(float(b.high) for b in asia)
    asia_lo = min(float(b.low) for b in asia)
    assert f["ctx.dist_prev_session_high_atr"] == pytest.approx((asia_hi - close) / atr)
    assert f["ctx.dist_prev_session_low_atr"] == pytest.approx((close - asia_lo) / atr)


def test_minutes_since_session_open_wraps_across_midnight() -> None:
    from aifund.market.features import minutes_since_session_open

    assert minutes_since_session_open(datetime(2026, 9, 28, 23, 30, tzinfo=UTC)) == 30
    assert minutes_since_session_open(datetime(2026, 9, 28, 2, 15, tzinfo=UTC)) == 195
    assert minutes_since_session_open(datetime(2026, 9, 28, 7, 0, tzinfo=UTC)) == 0
    assert minutes_since_session_open(datetime(2026, 9, 28, 12, 45, tzinfo=UTC)) == 45
    assert minutes_since_session_open(datetime(2026, 9, 28, 16, 15, tzinfo=UTC)) == 15
    assert minutes_since_session_open(datetime(2026, 9, 28, 21, 30, tzinfo=UTC)) == 30


def test_v4_structure_streak_fvg_and_vwap_edge_cases() -> None:
    import numpy as np

    from aifund.market.features import (
        _bos_dir,
        _candle_streak,
        _prev_session_range,
        _session_vwap,
        _sweep,
        tf_features,
    )

    assert _candle_streak(np.array([10.0, 10.0]), np.array([10.0, 10.0])) == 0
    assert _candle_streak(np.array([10.0, 10.0, 9.0]), np.array([11.0, 9.0, 8.0])) == -2
    assert _sweep(12.0, 10.0, float("nan"), high=True) is None
    assert _sweep(12.0, 10.0, 11.0, high=True) is True
    assert _sweep(12.0, 11.5, 11.0, high=True) is False
    assert _sweep(8.0, 10.0, 9.0, high=False) is True
    assert _sweep(8.0, 8.5, 9.0, high=False) is False
    assert _bos_dir(10.0, float("nan"), float("nan")) is None
    assert _bos_dir(12.0, 11.0, 9.0) == "BULL"
    assert _bos_dir(8.0, 11.0, 9.0) == "BEAR"
    assert _bos_dir(10.0, 11.0, 9.0) == "NONE"

    # Zero-volume day -> VWAP None; short single-session series -> prev_session None
    bars = linear(Timeframe.M15, n=3)
    zero_vol = [b.model_copy(update={"tick_volume": 0}) for b in bars]
    assert _session_vwap(zero_vol) is None
    assert _prev_session_range(bars, Timeframe.M15) is None
    # Short tf_features (len=2) -> fvg None and momentum_accel None
    short_f = tf_features(bars[:2])
    assert short_f["momentum_accel_atr"] is None
    assert short_f["fvg_bull_atr"] is None
    assert short_f["fvg_bear_atr"] is None
    # Bullish & bearish FVG computed from 3-bar gap
    b0 = bars[0].model_copy(update={"open": D("10"), "high": D("11"), "low": D("9"), "close": D("10.5")})
    b1 = bars[1].model_copy(update={"open": D("11"), "high": D("14"), "low": D("10.8"), "close": D("13.5")})
    b2 = bars[2].model_copy(update={"open": D("13.5"), "high": D("15"), "low": D("13"), "close": D("14.5")})
    pad = linear(Timeframe.M15, n=20)
    fvg_up = tf_features([*pad, b0, b1, b2])
    assert isinstance(fvg_up["fvg_bull_atr"], float) and fvg_up["fvg_bull_atr"] > 0.0  # noqa: PT018
    assert fvg_up["fvg_bear_atr"] == 0.0
    d0 = bars[0].model_copy(update={"open": D("15"), "high": D("16"), "low": D("14"), "close": D("14.5")})
    d1 = bars[1].model_copy(update={"open": D("14"), "high": D("14.2"), "low": D("11"), "close": D("11.5")})
    d2 = bars[2].model_copy(update={"open": D("11.5"), "high": D("12"), "low": D("10"), "close": D("10.5")})
    fvg_dn = tf_features([*pad, d0, d1, d2])
    assert fvg_dn["fvg_bull_atr"] == 0.0
    assert isinstance(fvg_dn["fvg_bear_atr"], float) and fvg_dn["fvg_bear_atr"] > 0.0  # noqa: PT018
    # build_snapshot: ATR warm-up skips VWAP/prev-session/cost; zero-vol & single session -> None
    tiny = {tf: linear(tf, n=5) for tf in TFS}
    f_tiny = snapshot(tiny, min_bars=5, tick=Tick(symbol="X", time=AS_OF, bid=D("1"), ask=D("1.1"))).features
    assert f_tiny["ctx.dist_session_vwap_atr"] is None
    assert f_tiny["ctx.dist_prev_session_high_atr"] is None
    assert f_tiny["ctx.est_cost_in_r"] is None
    shift = timedelta(hours=1)
    one_sess = {
        tf: [
            b.model_copy(update={"time": b.time + shift, "tick_volume": 0 if tf is Timeframe.M15 else 100})
            for b in linear(tf, n=15)
        ]
        for tf in TFS
    }
    f_one = snapshot(one_sess, min_bars=15, as_of=AS_OF + shift).features
    assert isinstance(f_one["m15.atr14"], float)
    assert f_one["ctx.dist_session_vwap_atr"] is None
    assert f_one["ctx.dist_prev_session_high_atr"] is None
    assert f_one["ctx.dist_prev_session_low_atr"] is None
