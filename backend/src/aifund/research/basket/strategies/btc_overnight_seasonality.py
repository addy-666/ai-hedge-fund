"""BTCUSD overnight seasonality (docs/09 §10.1), inspired by Padyšák & Vojtko via Quantpedia.

Pre-registered 2026-12-25 (before any run). Every UTC calendar day, enter LONG at ``22:00 UTC`` and exit
after 120 minutes (``00:00 UTC``) when major equity exchanges (NYSE, Europe, Tokyo, HK, Sydney) are closed.

True UTC is mapped onto Vantage's server clock using ``ServerClock("America/New_York", 7)`` so ``22:00 UTC``
resolves to ``01:00`` server time during US summer (EDT, UTC+3) and ``00:00`` server time during US winter
(EST, UTC+2). Catastrophe stop / R unit = ``1.0 * ATR20(D1)`` (last closed D1 bar; MetaTrader ``iATR``).
``entry_hour_utc`` is configurable solely so the study script can evaluate all 11 other non-overlapping
2-hour UTC windows as placebos.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, ClassVar

from aifund.domain.enums import Side, Timeframe
from aifund.research.basket.candles import Candles, atr_sma, last_closed_index
from aifund.research.basket.harness import Signal
from aifund.research.basket.strategies.base import Params
from aifund.research.basket.strategies.intraday_momentum import ServerClock


@dataclass(frozen=True)
class OvernightParams(Params):
    entry_hour_utc: int = 22
    hold_minutes: int = 120
    atr_period: int = 20
    stop_atr: float = 1.0
    max_entry_delay_min: int = 15


class BtcOvernightSeasonality:
    name: ClassVar[str] = "btc_overnight_seasonality"
    version: ClassVar[str] = "1.0"
    setup_tag: ClassVar[str] = "btc_overnight_seasonality"
    symbols: ClassVar[tuple[str, ...]] = ("BTCUSD",)
    needs: ClassVar[tuple[Timeframe, ...]] = (Timeframe.D1,)
    max_trades_per_day: ClassVar[int | None] = None

    def __init__(self, p: OvernightParams | None = None, clock: ServerClock | None = None) -> None:
        self.p = p or OvernightParams()
        if not 0 <= self.p.entry_hour_utc <= 23:
            raise ValueError(f"entry_hour_utc must be in 0..23, got {self.p.entry_hour_utc}")
        self.clock = clock or ServerClock()

    def params(self) -> dict[str, Any]:
        return self.p.asdict()

    def signals(self, data: Mapping[Timeframe, Candles], tick: float, symbol: str = "") -> list[Signal]:
        d1 = data.get(Timeframe.D1)
        if d1 is None or len(d1) == 0:
            return []
        p, clock = self.p, self.clock
        atr = atr_sma(d1, p.atr_period)
        first = clock.day_of(int(d1.t[0]), "UTC")
        last = clock.day_of(int(d1.t[-1]) + d1.span, "UTC")
        hhmm_utc = f"{p.entry_hour_utc:02d}:00"
        out: list[Signal] = []
        day = first
        while day <= last:
            decided = clock.minute(day, hhmm_utc, "UTC")
            k = last_closed_index(d1, decided)
            if k >= 0:
                a = float(atr[k])
                if not math.isnan(a) and a > 0:
                    out.append(
                        Signal(
                            decided_at=decided,
                            side=Side.BUY,
                            setup_tag=self.setup_tag,
                            stop_distance=p.stop_atr * a,
                            max_hold=p.hold_minutes,
                            max_entry_delay=p.max_entry_delay_min,
                        )
                    )
            day += timedelta(days=1)
        return out
