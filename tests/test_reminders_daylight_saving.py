"""A daily or weekly reminder keeps its clock time across a daylight-saving change.

The reminder is stored as a UTC instant plus a repeat interval. Rolling it
forward by a fixed 24 hours moved a 09:00 reminder to 10:00 (or 08:00) local
time after the first clock change and left it there. Intervals of whole days
now move by calendar days; shorter intervals stay fixed elapsed time.
"""

from __future__ import annotations

import time as time_mod
from datetime import datetime

import pytest

from backend.reminders import parse_iso
from backend.store import CompanionStore

pytestmark = pytest.mark.skipif(
    not hasattr(time_mod, "tzset"), reason="needs time.tzset to pick the local zone"
)


class Clock:
    def __init__(self, start: str) -> None:
        self.now = parse_iso(start)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(autouse=True)
def new_york(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time_mod.tzset()
    yield
    monkeypatch.undo()
    time_mod.tzset()


def _store(tmp_path, start: str):
    clock = Clock(start)
    store = CompanionStore(tmp_path, rand=lambda: 0.0, now=clock)
    store.load()
    return store, clock


def _next_fire(store: CompanionStore) -> str:
    (row,) = store.snapshot()["reminders"]
    return row["fireAt"]


def test_daily_reminder_keeps_nine_am_after_spring_forward(tmp_path):
    # 09:00 in New York on 7 Mar 2026 is 14:00Z (EST); on 8 Mar the clocks go forward.
    store, clock = _store(tmp_path, "2026-03-07T14:00:30Z")
    store.add("take the tablet", "2026-03-07T14:00:00.000Z", 1440)
    store.tick()
    assert _next_fire(store) == "2026-03-08T13:00:00.000Z"  # 09:00 EDT


def test_daily_reminder_keeps_nine_am_after_fall_back(tmp_path):
    store, clock = _store(tmp_path, "2026-10-31T13:00:30Z")
    store.add("take the tablet", "2026-10-31T13:00:00.000Z", 1440)  # 09:00 EDT
    store.tick()
    assert _next_fire(store) == "2026-11-01T14:00:00.000Z"  # 09:00 EST


def test_weekly_reminder_keeps_its_clock_time(tmp_path):
    store, clock = _store(tmp_path, "2026-03-05T14:00:30Z")
    store.add("team sync", "2026-03-05T14:00:00.000Z", 10080)
    store.tick()
    assert _next_fire(store) == "2026-03-12T13:00:00.000Z"


def test_a_daily_reminder_missed_across_the_change_lands_on_nine_am(tmp_path):
    store, clock = _store(tmp_path, "2026-03-10T20:00:00Z")
    store.add("take the tablet", "2026-03-05T14:00:00.000Z", 1440)
    store.tick()
    assert _next_fire(store) == "2026-03-11T13:00:00.000Z"


def test_skipping_a_daily_reminder_keeps_its_clock_time(tmp_path):
    store, clock = _store(tmp_path, "2026-03-07T10:00:00Z")
    ident = store.add("take the tablet", "2026-03-07T14:00:00.000Z", 1440)["id"]
    assert store.skip(ident)["fireAt"] == "2026-03-08T13:00:00.000Z"


def test_a_daily_reminder_seen_in_the_extra_fall_back_hour_fires_that_day(tmp_path):
    # Elapsed time says two days have passed; on the clock it is 08:30, so 09:00 today.
    store, clock = _store(tmp_path, "2026-11-01T13:30:00Z")
    store.add("take the tablet", "2026-10-31T13:00:00.000Z", 1440)
    store.tick()
    assert _next_fire(store) == "2026-11-01T14:00:00.000Z"


def test_a_daily_reminder_seen_after_nine_am_on_spring_forward_day_moves_on(tmp_path):
    # Elapsed time says 09:00 is still ahead; on the clock it is 09:30, so tomorrow.
    store, clock = _store(tmp_path, "2026-03-08T13:30:00Z")
    store.add("take the tablet", "2026-03-07T14:00:00.000Z", 1440)
    store.tick()
    assert _next_fire(store) == "2026-03-09T13:00:00.000Z"


def test_a_time_in_the_spring_forward_gap_fires_an_hour_later_and_stays_there(tmp_path):
    # Known limit: 02:30 does not exist on 8 Mar, so it fires at 03:30 EDT. The
    # store then holds only that instant, the same one a 03:30 reminder holds,
    # so the day after stays at 03:30.
    store, clock = _store(tmp_path, "2026-03-07T07:30:30Z")
    store.add("water the plants", "2026-03-07T07:30:00.000Z", 1440)  # 02:30 EST
    store.tick()
    assert _next_fire(store) == "2026-03-08T07:30:00.000Z"  # 03:30 EDT
    clock.now = parse_iso("2026-03-08T07:30:30Z")
    store.tick()
    assert _next_fire(store) == "2026-03-09T07:30:00.000Z"  # 03:30 EDT


def test_a_gap_time_missed_past_the_change_keeps_the_asked_for_time(tmp_path):
    store, clock = _store(tmp_path, "2026-03-10T20:00:00Z")
    store.add("water the plants", "2026-03-07T07:30:00.000Z", 1440)  # 02:30 EST
    store.tick()
    assert _next_fire(store) == "2026-03-11T06:30:00.000Z"  # 02:30 EDT


def test_an_hourly_reminder_stays_a_fixed_interval_across_the_change(tmp_path):
    # Guarded sibling: shorter than a day is elapsed time, not wall-clock time.
    # 01:30 EDT plus one hour is 01:30 EST; by the clock it would be 02:30 EST.
    store, clock = _store(tmp_path, "2026-11-01T05:30:30Z")
    store.add("stand up", "2026-11-01T05:30:00.000Z", 60)
    store.tick()
    assert _next_fire(store) == "2026-11-01T06:30:00.000Z"


def test_a_daily_reminder_the_zone_cannot_convert_still_rolls_forward(tmp_path):
    # Year 1 is out of range in local time; it falls back to whole elapsed days.
    store, clock = _store(tmp_path, "2026-03-07T14:00:30Z")
    store.add("take the tablet", "0001-01-01T00:00:00.000Z", 1440)
    store.tick()
    assert _next_fire(store) == "2026-03-08T00:00:00.000Z"


def test_a_daily_reminder_outside_a_change_is_unchanged(tmp_path):
    store, clock = _store(tmp_path, "2026-07-31T13:00:30Z")
    store.add("take the tablet", "2026-07-31T13:00:00.000Z", 1440)
    store.tick()
    assert _next_fire(store) == "2026-08-01T13:00:00.000Z"
