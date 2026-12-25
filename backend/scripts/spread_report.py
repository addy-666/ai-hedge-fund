"""Spread & commission vs volatility per symbol from exported history — evidence for cost gates.

    cd backend
    uv run python scripts/spread_report.py                         # all symbols, trigger TF M15
    uv run python scripts/spread_report.py --commission-per-lot 7  # raw-spread account with $7/lot round-turn
    uv run python scripts/spread_report.py --hours                 # full 24-hour server-clock table
    uv run python scripts/spread_report.py --weekday 4 --hours     # Fridays only (0=Mon .. 6=Sun)

For each symbol: spread (points) percentiles, spread/ATR(14) and (spread + commission)/ATR(14) percentiles on
the trigger timeframe, share of bars each candidate ``max_spread_to_atr`` would block, and the server-hour
spread profile (Normal / Elevated p75 / Extreme p95, top 3 costliest hours or full 24-hour table).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from aifund.config.settings import PROJECT_ROOT
from aifund.domain.enums import Timeframe
from aifund.market import indicators as ind
from aifund.research.spread_profile import build_hour_profile, commission_price, costliest_hours, rate_spread

GATES = (0.10, 0.15, 0.20, 0.25, 0.30, 0.40)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--history", default=str(PROJECT_ROOT / "data" / "history"))
    p.add_argument("--timeframe", default="M15")
    p.add_argument(
        "--commission-per-lot", type=float, default=0.0, help="round-turn commission in account currency"
    )
    p.add_argument("--hours", action="store_true", help="print the full 24-hour server-clock spread table")
    p.add_argument(
        "--weekday", type=int, default=None, help="restrict hour profile to one server weekday (0=Mon..6=Sun)"
    )
    p.add_argument("--min-samples", type=int, default=10, help="minimum readings required per hour bucket")
    p.add_argument("--elevated-pct", type=float, default=75.0)
    p.add_argument("--extreme-pct", type=float, default=95.0)
    args = p.parse_args(argv)

    root, tf = Path(args.history), Timeframe(args.timeframe)
    specs = json.loads((root / "specs.json").read_text())
    manifest = json.loads((root / "manifest.json").read_text())
    offset_min = int(manifest.get("server_offset_minutes", 0))

    for sym, spec in sorted(specs.items()):
        point = float(spec["point"])
        tick_size = float(spec["tick_size"])
        tick_value = float(spec["tick_value"])
        comm_px = commission_price(args.commission_per_lot, tick_size, tick_value)
        bars = pq.read_table(root / sym / f"{tf.value}.parquet").to_pydict()
        m1 = pq.read_table(root / sym / "M1.parquet").to_pydict()
        spread_at = dict(zip([t.timestamp() for t in m1["time"]], m1["spread"], strict=True))
        atr = ind.atr(np.array(bars["high"]), np.array(bars["low"]), np.array(bars["close"]), 14)
        last_m1 = (tf.minutes - 1) * 60
        ratios, cost_ratios, points, hours, weekdays = [], [], [], [], []
        for i, t in enumerate(bars["time"]):
            s = spread_at.get(t.timestamp() + last_m1)
            if s is None or np.isnan(atr[i]) or atr[i] <= 0:
                continue
            sp_px = s * point
            ratios.append(sp_px / atr[i])
            cost_ratios.append((sp_px + comm_px) / atr[i])
            points.append(float(s))
            srv_min = int(t.timestamp()) // 60 + offset_min
            hours.append((srv_min % 1440) // 60)
            weekdays.append((srv_min // 1440 + 3) % 7)
        if not ratios:
            print(f"{sym}: no overlapping M1/{tf.value} data")
            continue
        r, cr, pts = np.array(ratios), np.array(cost_ratios), np.array(points)
        comm_pts = comm_px / point if point > 0 else 0.0
        print(
            f"{sym}  bars={len(r)}  spread pts p50={np.percentile(pts, 50):.0f} "
            f"p99={np.percentile(pts, 99):.0f} max={pts.max():.0f}  comm={comm_pts:.1f} pts"
        )
        print(
            f"      spread/ATR p50={np.percentile(r, 50):.3f} p90={np.percentile(r, 90):.3f} "
            f"p99={np.percentile(r, 99):.3f} max={r.max():.3f}"
        )
        if comm_px > 0:
            print(
                f"      (spr+comm)/ATR p50={np.percentile(cr, 50):.3f} p90={np.percentile(cr, 90):.3f} "
                f"p99={np.percentile(cr, 99):.3f} max={cr.max():.3f}"
            )
            print(
                "      [cost] "
                + "  ".join(f"gate {g:.2f} blocks {100 * (cr > g).mean():.1f}%" for g in GATES)
            )
        else:
            print("      " + "  ".join(f"gate {g:.2f} blocks {100 * (r > g).mean():.1f}%" for g in GATES))

        profile = build_hour_profile(
            hours, points, weekdays=weekdays, weekday_filter=args.weekday, min_samples=args.min_samples
        )
        latest_rating = rate_spread(
            profile, hours[-1], points[-1], elevated_pct=args.elevated_pct, extreme_pct=args.extreme_pct
        )
        pct_str = "n/a" if latest_rating.percentile is None else f"{latest_rating.percentile:.1f}th"
        print(
            f"      latest hour {latest_rating.hour:02d}:00 server: {latest_rating.spread_points:.0f} pts "
            f"({pct_str}, {latest_rating.status.value}, n={latest_rating.n})"
        )
        rows = [profile[h] for h in sorted(profile)] if args.hours else costliest_hours(profile, 3)
        label = "server-hour profile" if args.hours else "top-3 costliest server hours"
        print(f"      {label}:")
        for row in rows:
            print(
                f"        {row.hour:02d}:00  n={row.n:4d}  mean={row.mean:6.1f}  "
                f"p50={row.p50:5.0f}  p75={row.p75:5.0f}  p95={row.p95:5.0f}  max={row.max:5.0f}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
