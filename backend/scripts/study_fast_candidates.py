"""Run the pre-registered fast-run candidate studies (docs/09 §10): Aftershock Reload (H1/H4) and BTCUSD
Overnight Seasonality (22:00-00:00 UTC). Research only: never places an order.

    cd backend
    uv run python scripts/study_fast_candidates.py
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import numpy as np

from aifund.adapters import history_store as hs
from aifund.config.loader import load_trading_config
from aifund.config.settings import PROJECT_ROOT, Settings
from aifund.domain.enums import Direction, Side, Timeframe
from aifund.research.basket.candles import atr_sma, minute_of_day, scale_spread, server_minute
from aifund.research.basket.harness import FlatRule, Signal, outcomes, run
from aifund.research.basket.strategies.aftershock_reload import AftershockReloadH1, AftershockReloadH4
from aifund.research.basket.strategies.btc_overnight_seasonality import (
    BtcOvernightSeasonality,
    OvernightParams,
)
from aifund.research.basket.strategies.intraday_momentum import ServerClock
from aifund.research.basket.study import SymbolData, frozen_result, load_symbol
from aifund.research.gates import e1_walk_forward_checks, passed, throughput
from aifund.research.holdout import HoldoutState, plan
from aifund.research.ledger import Ledger, Origin, Split, digest
from aifund.research.signals import CostModel, SignalOutcome
from aifund.stats import summarize


def _run_aftershock(
    strat: AftershockReloadH1 | AftershockReloadH4,
    loaded: dict[str, SymbolData],
    *,
    offset: int,
    costs: CostModel,
    start: datetime,
    end: datetime,
    spread_mult: float = 1.0,
) -> tuple[list[SignalOutcome], dict[str, Any]]:
    all_outs: list[SignalOutcome] = []
    meta: dict[str, Any] = {}
    s_min, e_min = server_minute(start, offset), server_minute(end, offset)
    detector = f"{strat.name}@{strat.version}"
    for sym, sd in loaded.items():
        if sd.path is None:
            continue
        data = {tf: scale_spread(c, spread_mult) for tf, c in sd.data.items()}
        path = scale_spread(sd.path, spread_mult)
        sigs = strat.signals(data, float(sd.spec.tick_size), sym)
        res = run(sigs, path, symbol=sym, start=s_min, end=e_min)
        outs = outcomes(res, spec=sd.spec, costs=costs, offset_minutes=offset, detector=detector)
        all_outs += outs
        meta[sym] = {
            "signals": res.signals,
            "trades": len(res.trades),
            "path": sd.path_tfs,
            "skipped": dict(res.skipped.most_common()),
            "summary": summarize([o.r_net for o in outs], times=[o.entry_time for o in outs]).render(),
        }
    all_outs.sort(key=lambda o: o.entry_time)
    return all_outs, meta


def _aftershock_placebos(
    strat: AftershockReloadH1 | AftershockReloadH4,
    loaded: dict[str, SymbolData],
    *,
    offset: int,
    costs: CostModel,
    start: datetime,
    end: datetime,
) -> dict[str, str]:
    rng = np.random.default_rng(42)
    s_min, e_min = server_minute(start, offset), server_minute(end, offset)
    rev_outs: list[SignalOutcome] = []
    rnd_outs: list[SignalOutcome] = []
    detector = f"{strat.name}@placebo"
    for sym, sd in loaded.items():
        if sd.path is None:
            continue
        bars = sd.data[strat.timeframe]
        atr = atr_sma(bars, strat.p.atr_period)
        sigs = [
            s for s in strat.signals(sd.data, float(sd.spec.tick_size), sym) if s_min <= s.decided_at < e_min
        ]
        # 1. Reversed-side placebo on the exact same timestamps and ATR-relative stop/trail distances
        rev_sigs: list[Signal] = []
        flats = () if sym.upper().startswith("BTC") else (FlatRule(23 * 60 + 50, weekday=4),)
        real_res = run(sigs, sd.path, symbol=sym, start=s_min, end=e_min)
        for tr in real_res.trades:
            opp = Side.SELL if tr.signal.side is Side.BUY else Side.BUY
            rev_sigs.append(
                Signal(
                    decided_at=tr.signal.decided_at,
                    side=opp,
                    setup_tag="placebo_reversed",
                    stop_distance=tr.stop_distance,
                    trail_distance=tr.signal.trail_distance,
                    flats=flats,
                    max_entry_delay=strat.p.max_entry_delay_min,
                )
            )
        rev_outs += outcomes(
            run(rev_sigs, sd.path, symbol=sym, start=s_min, end=e_min),
            spec=sd.spec, costs=costs, offset_minutes=offset, detector=detector,
        )  # fmt: skip
        # 2. Random-entry placebo: same count, random post-EMA200 closed bars, sampled real stop/trail/side
        eligible = [
            i
            for i in range(strat.p.ema_period - 1, len(bars))
            if s_min <= int(bars.t[i]) + bars.span < e_min and not math.isnan(atr[i]) and atr[i] > 0
        ]
        if real_res.trades and eligible:
            picks = sorted(int(x) for x in rng.choice(eligible, size=len(real_res.trades), replace=True))
            rnd_sigs: list[Signal] = []
            for idx, tr in zip(picks, real_res.trades, strict=True):
                a = float(atr[idx])
                side = Side.BUY if bool(rng.integers(0, 2)) else Side.SELL
                rnd_sigs.append(
                    Signal(
                        decided_at=int(bars.t[idx]) + bars.span,
                        side=side,
                        setup_tag="placebo_random",
                        stop_distance=max(
                            strat.p.stop_floor_atr * a, min(strat.p.stop_cap_atr * a, tr.stop_distance)
                        ),
                        trail_distance=strat.p.trail_atr * a,
                        flats=flats,
                        max_entry_delay=strat.p.max_entry_delay_min,
                    )
                )
            rnd_outs += outcomes(
                run(rnd_sigs, sd.path, symbol=sym, start=s_min, end=e_min),
                spec=sd.spec, costs=costs, offset_minutes=offset, detector=detector,
            )  # fmt: skip
    return {
        "reversed_side": summarize(
            [o.r_net for o in rev_outs], times=[o.entry_time for o in rev_outs]
        ).render(),
        "random_entries": summarize(
            [o.r_net for o in rnd_outs], times=[o.entry_time for o in rnd_outs]
        ).render(),
    }


def _btc_metrics(outs: list[SignalOutcome]) -> dict[str, Any]:
    s = summarize([o.r_net for o in outs], times=[o.entry_time for o in outs])
    if not outs:
        return {"summary": s.render(), "mean_bps": 0.0, "mean_usd": 0.0}
    bps: list[float] = []
    usd: list[float] = []
    for o in outs:
        entry = float(o.entry_price)
        pnl_price = float(o.r_net * o.sl_distance)
        usd.append(pnl_price)
        bps.append(pnl_price / entry * 10_000.0 if entry > 0 else 0.0)
    return {
        "summary": s.render(),
        "n": len(outs),
        "mean_bps": round(float(np.mean(bps)), 3),
        "mean_usd": round(float(np.mean(usd)), 2),
    }


def _run_btc_seasonality(
    sd: SymbolData,
    *,
    hour_utc: int,
    offset: int,
    costs: CostModel,
    start: datetime,
    end: datetime,
    spread_mult: float = 1.0,
) -> tuple[list[SignalOutcome], dict[str, Any]]:
    assert sd.path is not None
    strat = BtcOvernightSeasonality(OvernightParams(entry_hour_utc=hour_utc))
    path = scale_spread(sd.path, spread_mult)
    sigs = strat.signals(sd.data, float(sd.spec.tick_size), sd.symbol)
    res = run(
        sigs, path, symbol=sd.symbol, start=server_minute(start, offset), end=server_minute(end, offset)
    )
    outs = outcomes(
        res, spec=sd.spec, costs=costs, offset_minutes=offset, detector=f"{strat.name}@{strat.version}"
    )
    return outs, {
        "signals": res.signals,
        "trades": len(res.trades),
        "skipped": dict(res.skipped.most_common()),
    }


def main() -> int:
    settings = Settings()
    cfg_path = (
        settings.CONFIG_PATH
        if settings.CONFIG_PATH.is_file()
        else PROJECT_ROOT / "config" / "trading.example.yaml"
    )
    cfg = load_trading_config(cfg_path).config
    rc = cfg.research
    root = PROJECT_ROOT / "data" / "history"
    out_dir = PROJECT_ROOT / "data" / "research"
    manifest = hs.read_manifest(root)
    specs = hs.read_specs(root)
    offset = manifest.server_offset_minutes
    start = manifest.start.replace(second=0, microsecond=0)
    end = manifest.end.replace(second=0, microsecond=0)
    hp = out_dir / "holdout.json"
    state = HoldoutState.load(hp)
    window, changed = plan(
        state,
        data_start=start,
        data_end=end,
        fraction=rc.holdout_fraction,
        roll_days=rc.holdout_roll_days,
        now=datetime.now(UTC),
    )
    if changed:
        state.save(hp)
    wf_end = window.start
    costs = CostModel(commission_per_lot=rc.commission_per_lot, slippage_points=rc.slippage_points)
    fingerprint = digest(
        {"server": manifest.server, "start": manifest.start, "end": manifest.end, "rows": manifest.rows}
    )
    ledger = Ledger(out_dir / "ledger.jsonl")
    now = datetime.now(UTC)

    print(
        f"Pre-registered §10 studies | WF: {start:%Y-%m-%d} -> {wf_end:%Y-%m-%d} | Locked holdout: {wf_end:%Y-%m-%d} -> {end:%Y-%m-%d} (server UTC{offset / 60:+.0f}h)"
    )
    report: dict[str, Any] = {
        "window": [start.isoformat(), wf_end.isoformat(), end.isoformat()],
        "studies": {},
    }

    # 1. Aftershock Reload H1 and H4 (XAUUSD + BTCUSD pooled)
    for strat in (AftershockReloadH1(), AftershockReloadH4()):
        loaded = {s: load_symbol(root, s, specs[s], offset, strat.needs) for s in strat.symbols}
        outs, meta = _run_aftershock(strat, loaded, offset=offset, costs=costs, start=start, end=wf_end)
        outs_2x, _ = _run_aftershock(
            strat, loaded, offset=offset, costs=costs, start=start, end=wf_end, spread_mult=2.0
        )
        outs_3x, _ = _run_aftershock(
            strat, loaded, offset=offset, costs=costs, start=start, end=wf_end, spread_mult=3.0
        )
        outs_0x, _ = _run_aftershock(
            strat, loaded, offset=offset, costs=costs, start=start, end=wf_end, spread_mult=0.0
        )
        placebos = _aftershock_placebos(strat, loaded, offset=offset, costs=costs, start=start, end=wf_end)
        wf = frozen_result(outs, start, wf_end, rc.folds)
        hyp = {
            "basket": strat.name,
            "version": strat.version,
            "params": strat.params(),
            "symbols": list(strat.symbols),
        }
        ledger.record(
            hypothesis=hyp,
            symbols=list(strat.symbols),
            start=start,
            end=wf_end,
            split=Split.WALK_FORWARD,
            origin=Origin.OPERATOR,
            data_fingerprint=fingerprint,
            summary=wf.summary,
            now=now,
        )
        survives = digest(hyp) in ledger.survivors(float(rc.fdr_q))
        checks = e1_walk_forward_checks(wf, survives_fdr=survives, cfg=rc)
        tp = throughput(len(outs), start, wf_end, rc, cfg.learning)
        longs = [o for o in outs if o.direction is Direction.LONG]
        shorts = [o for o in outs if o.direction is Direction.SHORT]

        print(f"\n=== {strat.name} v{strat.version} (pooled {list(strat.symbols)}) ===")
        print(f"  RESULT: {wf.summary.render()}; positive segments {wf.positive_fold_share:.0%}")
        for f in wf.folds:
            m = "none" if f.oos_mean is None else f"{f.oos_mean:+.3f}R"
            print(
                f"    seg {f.index}: {f.test_start:%Y-%m-%d} -> {f.test_end:%Y-%m-%d}  {len(f.out_of_sample):3d} trades  {m}"
            )
        for sym, m in meta.items():
            print(
                f"  per-symbol {sym}: {m['trades']}/{m['signals']} trades path={m['path']} skip={m['skipped']} | {m['summary']}"
            )
        print(
            f"  long_only:  {summarize([o.r_net for o in longs], times=[o.entry_time for o in longs]).render()}"
        )
        print(
            f"  short_only: {summarize([o.r_net for o in shorts], times=[o.entry_time for o in shorts]).render()}"
        )
        print(
            f"  stress 0x (gross): {summarize([o.r_net for o in outs_0x], times=[o.entry_time for o in outs_0x]).render()}"
        )
        print(
            f"  stress 2x spread:  {summarize([o.r_net for o in outs_2x], times=[o.entry_time for o in outs_2x]).render()}"
        )
        print(
            f"  stress 3x spread:  {summarize([o.r_net for o in outs_3x], times=[o.entry_time for o in outs_3x]).render()}"
        )
        print(f"  placebo reversed:  {placebos['reversed_side']}")
        print(f"  placebo random:    {placebos['random_entries']}")
        print(f"  throughput: {tp.render()}")
        for c in checks:
            print(f"  [{'x' if c.passed else ' '}] {c.name}: {c.detail}")
        verdict = "PASSED" if passed(checks) else "FAILED"
        print(f"  verdict: {verdict} (holdout NOT spent unless passed)")
        report["studies"][strat.name] = {
            "summary": wf.summary.render(),
            "positive_fold_share": wf.positive_fold_share,
            "per_symbol": meta,
            "long_only": summarize([o.r_net for o in longs], times=[o.entry_time for o in longs]).render(),
            "short_only": summarize([o.r_net for o in shorts], times=[o.entry_time for o in shorts]).render(),
            "stress_0x": summarize(
                [o.r_net for o in outs_0x], times=[o.entry_time for o in outs_0x]
            ).render(),
            "stress_2x": summarize(
                [o.r_net for o in outs_2x], times=[o.entry_time for o in outs_2x]
            ).render(),
            "stress_3x": summarize(
                [o.r_net for o in outs_3x], times=[o.entry_time for o in outs_3x]
            ).render(),
            "placebos": placebos,
            "throughput": tp.render(),
            "checks": [asdict(c) for c in checks],
            "passed": passed(checks),
        }

    # 2. BTCUSD Overnight Seasonality (22:00-00:00 UTC)
    btc_sd = load_symbol(root, "BTCUSD", specs["BTCUSD"], offset, (Timeframe.D1,))
    btc_outs, btc_meta = _run_btc_seasonality(
        btc_sd, hour_utc=22, offset=offset, costs=costs, start=start, end=wf_end
    )
    btc_0x, _ = _run_btc_seasonality(
        btc_sd, hour_utc=22, offset=offset, costs=costs, start=start, end=wf_end, spread_mult=0.0
    )
    btc_2x, _ = _run_btc_seasonality(
        btc_sd, hour_utc=22, offset=offset, costs=costs, start=start, end=wf_end, spread_mult=2.0
    )
    btc_3x, _ = _run_btc_seasonality(
        btc_sd, hour_utc=22, offset=offset, costs=costs, start=start, end=wf_end, spread_mult=3.0
    )
    wf_btc = frozen_result(btc_outs, start, wf_end, rc.folds)
    hyp_btc = {
        "basket": "btc_overnight_seasonality",
        "version": "1.0",
        "params": OvernightParams().asdict(),
        "symbols": ["BTCUSD"],
    }
    ledger.record(
        hypothesis=hyp_btc,
        symbols=["BTCUSD"],
        start=start,
        end=wf_end,
        split=Split.WALK_FORWARD,
        origin=Origin.OPERATOR,
        data_fingerprint=fingerprint,
        summary=wf_btc.summary,
        now=now,
    )
    survives_btc = digest(hyp_btc) in ledger.survivors(float(rc.fdr_q))
    checks_btc = e1_walk_forward_checks(wf_btc, survives_fdr=survives_btc, cfg=rc)
    tp_btc = throughput(len(btc_outs), start, wf_end, rc, cfg.learning)

    # All 11 other 2-hour UTC windows (placebos)
    hour_table: dict[str, dict[str, Any]] = {}
    for h in range(0, 24, 2):
        ho, _ = _run_btc_seasonality(btc_sd, hour_utc=h, offset=offset, costs=costs, start=start, end=wf_end)
        hour_table[f"{h:02d}:00"] = _btc_metrics(ho)

    clock = ServerClock("America/New_York", 7)
    wkday = [o for o in btc_outs if clock.day_of(server_minute(o.bar_time, offset), "UTC").weekday() < 5]
    wkend = [o for o in btc_outs if clock.day_of(server_minute(o.bar_time, offset), "UTC").weekday() >= 5]
    summer = [o for o in btc_outs if minute_of_day(server_minute(o.bar_time, offset)) == 60]
    winter = [o for o in btc_outs if minute_of_day(server_minute(o.bar_time, offset)) == 0]

    print(f"\n=== btc_overnight_seasonality v1.0 (BTCUSD 22:00-00:00 UTC, path={btc_sd.path_tfs}) ===")
    m1x, m0x, m2x, m3x = (
        _btc_metrics(btc_outs),
        _btc_metrics(btc_0x),
        _btc_metrics(btc_2x),
        _btc_metrics(btc_3x),
    )
    print(f"  meta: {btc_meta}")
    print(
        f"  RESULT: {m1x['summary']} | {m1x['mean_bps']:+.2f} bps (${m1x['mean_usd']:+.2f}/BTC) | positive segs {wf_btc.positive_fold_share:.0%}"
    )
    for f in wf_btc.folds:
        m = "none" if f.oos_mean is None else f"{f.oos_mean:+.3f}R"
        print(
            f"    seg {f.index}: {f.test_start:%Y-%m-%d} -> {f.test_end:%Y-%m-%d}  {len(f.out_of_sample):3d} trades  {m}"
        )
    print(f"  stress 0x (gross): {m0x['summary']} | {m0x['mean_bps']:+.2f} bps (${m0x['mean_usd']:+.2f}/BTC)")
    print(f"  stress 2x spread:  {m2x['summary']} | {m2x['mean_bps']:+.2f} bps (${m2x['mean_usd']:+.2f}/BTC)")
    print(f"  stress 3x spread:  {m3x['summary']} | {m3x['mean_bps']:+.2f} bps (${m3x['mean_usd']:+.2f}/BTC)")
    print(
        f"  weekday (Mon-Fri): {_btc_metrics(wkday)['summary']} | {_btc_metrics(wkday)['mean_bps']:+.2f} bps"
    )
    print(
        f"  weekend (Sat-Sun): {_btc_metrics(wkend)['summary']} | {_btc_metrics(wkend)['mean_bps']:+.2f} bps"
    )
    print(
        f"  summer (EDT, 01h): {_btc_metrics(summer)['summary']} | {_btc_metrics(summer)['mean_bps']:+.2f} bps"
    )
    print(
        f"  winter (EST, 00h): {_btc_metrics(winter)['summary']} | {_btc_metrics(winter)['mean_bps']:+.2f} bps"
    )
    print("  all 12 non-overlapping 2h UTC windows (net of spread):")
    for label, row in hour_table.items():
        mark = " <-- HYPOTHESIS" if label == "22:00" else ""
        print(
            f"    {label} UTC: {row['mean_bps']:+6.2f} bps (${row['mean_usd']:+6.2f}) | {row['summary']}{mark}"
        )
    print(f"  throughput: {tp_btc.render()}")
    for c in checks_btc:
        print(f"  [{'x' if c.passed else ' '}] {c.name}: {c.detail}")
    print(f"  verdict: {'PASSED' if passed(checks_btc) else 'FAILED'} (holdout NOT spent unless passed)")

    # Re-check FDR across ALL 3 newly recorded hypotheses (the earlier two were evaluated as each landed)
    print("\nfinal BH-FDR survivors across the whole ledger:")
    print(f"  survivors ({ledger.survivors(float(rc.fdr_q))})")

    report["studies"]["btc_overnight_seasonality"] = {
        "meta": btc_meta,
        "path": btc_sd.path_tfs,
        "net_1x": m1x,
        "gross_0x": m0x,
        "stress_2x": m2x,
        "stress_3x": m3x,
        "weekday": _btc_metrics(wkday),
        "weekend": _btc_metrics(wkend),
        "summer_edt": _btc_metrics(summer),
        "winter_est": _btc_metrics(winter),
        "all_2h_windows_utc": hour_table,
        "positive_fold_share": wf_btc.positive_fold_share,
        "throughput": tp_btc.render(),
        "checks": [asdict(c) for c in checks_btc],
        "passed": passed(checks_btc),
    }

    out = out_dir / f"report_fast_candidates_{now:%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(report, indent=2, default=str))
    print(f"\nreport: {out}\nledger: {ledger.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
