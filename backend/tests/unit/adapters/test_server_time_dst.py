"""Tests for DST-aware broker server time <-> UTC conversion (roadmap 13.1 / 11.10)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from aifund.adapters.mt5.server_time import (
    server_epoch_to_utc_dst,
    utc_to_server_epoch_dst,
)


def test_winter_offset_is_utc_plus_2() -> None:
    # 2026-01-15 12:00 UTC -> New York 07:00 EST -> Vantage server (NY+7) = 14:00
    utc_dt = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    s_epoch = utc_to_server_epoch_dst(utc_dt)
    assert datetime.fromtimestamp(s_epoch, UTC) == datetime(2026, 1, 15, 14, 0, tzinfo=UTC)
    assert server_epoch_to_utc_dst(s_epoch) == utc_dt


def test_summer_offset_is_utc_plus_3() -> None:
    # 2026-07-15 12:00 UTC -> New York 08:00 EDT -> Vantage server (NY+7) = 15:00
    utc_dt = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
    s_epoch = utc_to_server_epoch_dst(utc_dt)
    assert datetime.fromtimestamp(s_epoch, UTC) == datetime(2026, 7, 15, 15, 0, tzinfo=UTC)
    assert server_epoch_to_utc_dst(s_epoch) == utc_dt


@pytest.mark.parametrize(
    ("utc_dt", "fold"),
    [
        # US spring forward: 2026-03-08 07:00 UTC (02:00 EST -> 03:00 EDT)
        (datetime(2026, 3, 8, 6, 30, tzinfo=UTC), 0),
        (datetime(2026, 3, 8, 7, 30, tzinfo=UTC), 0),
        # US fall back: 2026-11-01 (04:30 UTC=00:30 EDT, 07:30 UTC=02:30 EST; 05:30/06:30 share 01:30 wall)
        (datetime(2026, 11, 1, 4, 30, tzinfo=UTC), 0),
        (datetime(2026, 11, 1, 5, 30, tzinfo=UTC), 0),
        (datetime(2026, 11, 1, 6, 30, tzinfo=UTC), 1),
        (datetime(2026, 11, 1, 7, 30, tzinfo=UTC), 0),
    ],
)
def test_round_trip_across_both_us_dst_transitions(utc_dt: datetime, fold: int) -> None:
    s_epoch = utc_to_server_epoch_dst(utc_dt)
    assert server_epoch_to_utc_dst(s_epoch, fold=fold) == utc_dt


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        utc_to_server_epoch_dst(datetime(2026, 1, 15, 12, 0))
