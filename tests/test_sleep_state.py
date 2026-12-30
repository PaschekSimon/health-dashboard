"""Mid-sleep syncs (core/sleep_state.py): half a night must not look like a
short one. A night is cut at a moment as a sync then would have left it."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from test_api import api_data  # noqa: F401  (module fixture: fixture data with scores)

from health_dashboard.core import sleep_state

WATCH = "Pixel Watch 3"
CET = timezone(timedelta(hours=1))


def at(clock, day=30):
    h, m = map(int, clock.split(":"))
    return datetime(2026, 12, day, h, m, tzinfo=CET)


class World:
    """Heart rate and steps minute by minute, and Google's sleep sessions."""

    def __init__(self):
        self.h, self.m = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
        self.h.execute("CREATE TABLE hr_samples (t INTEGER, utc_offset INTEGER, bpm INTEGER, source TEXT)")
        self.h.execute("CREATE TABLE steps_minute (t_start INTEGER, steps INTEGER, source TEXT)")
        self.m.execute("CREATE TABLE sleep_sessions (date TEXT, start_time TEXT, end_time TEXT, record TEXT)")
        self.watch = WATCH

    def hr(self, a, b, bpm):
        t0, t1 = int(a.timestamp()), int(b.timestamp())
        self.h.executemany("INSERT INTO hr_samples VALUES (?, 3600, ?, ?)",
                           [(t, bpm, WATCH) for t in range(t0, t1, 60)])
        return self

    def steps(self, a, n, source=WATCH):
        self.h.execute("INSERT INTO steps_minute VALUES (?, ?, ?)", (int(a.timestamp()), n, source))
        return self

    def sleep(self, a, b):
        z = [x.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") for x in (a, b)]
        self.m.execute("INSERT INTO sleep_sessions VALUES (?, ?, ?, ?)", (b.date().isoformat(), *z, json.dumps({})))
        return self

    def state(self, now):
        return sleep_state.current(self, now)


@pytest.fixture
def night():
    """In bed at 23:00, asleep at 60 bpm."""
    return World().hr(at("20:00", 29), at("23:00", 29), 80)


def test_sync_at_five_is_not_a_short_night(night):
    night.hr(at("23:00", 29), at("05:00"), 60).sleep(at("23:00", 29), at("04:55"))
    s = night.state(at("05:02"))
    assert (s["state"], s["night"], s["night_complete"]) == ("asleep", "2026-12-30", False)
    assert s["incomplete_nights"] == ["2026-12-30"] and s["asleep_since"] == "2026-12-29T23:00+01:00"
    assert "not finished" in s["note"] and "minutes old" not in s["note"]


def test_old_mid_sleep_data_says_so(night):
    night.hr(at("23:00", 29), at("05:00"), 60).sleep(at("23:00", 29), at("04:55"))
    s = night.state(at("08:00"))
    assert s["state"] == "asleep" and not s["night_complete"] and s["data_age_min"] == 181
    assert "awake by now" in s["note"]


@pytest.mark.parametrize("bpm, steps", [(75, 0), (62, 40)])  # heart rate alone, steps alone
def test_awake_after_getting_up(night, bpm, steps):
    night.hr(at("23:00", 29), at("07:00"), 60).sleep(at("23:00", 29), at("07:00")).hr(at("07:00"), at("07:20"), bpm)
    if steps:
        night.steps(at("07:10"), steps)
    s = night.state(at("07:21"))
    assert (s["state"], s["night_complete"], s["note"]) == ("awake", True, None)


def test_phone_steps_do_not_wake(night):
    night.hr(at("23:00", 29), at("05:20"), 60).sleep(at("23:00", 29), at("05:00")).steps(at("05:10"), 90, "phone")
    assert night.state(at("05:21"))["state"] == "asleep"


def test_google_behind_the_heart_rate(night):
    """The session ends at 04:00, the heart rate sleeps on until 06:00."""
    night.hr(at("23:00", 29), at("06:00"), 60).sleep(at("23:00", 29), at("04:00"))
    s = night.state(at("06:01"))
    assert s["state"] == "asleep" and not s["night_complete"]


def test_up_but_google_behind(night):
    """Slept on after the recorded end, then got up: awake, night not final."""
    night.hr(at("23:00", 29), at("07:00"), 60).sleep(at("23:00", 29), at("05:30"))
    night.hr(at("07:00"), at("07:30"), 90).steps(at("07:05"), 200)
    s = night.state(at("07:31"))
    assert s["state"] == "awake" and s["incomplete_nights"] == ["2026-12-30"]


def test_break_in_the_night(night):
    """Up at 03:00: awake, but the night isn't over. Back asleep: asleep."""
    night.hr(at("23:00", 29), at("03:00"), 60).sleep(at("23:00", 29), at("03:00"))
    night.hr(at("03:00"), at("03:20"), 85).steps(at("03:05"), 60)
    s = night.state(at("03:21"))
    assert s["state"] == "awake" and not s["night_complete"]
    night.hr(at("03:20"), at("05:00"), 60)
    s = night.state(at("05:00"))
    assert (s["state"], s["confidence"], s["night_complete"]) == ("asleep", "low", False)


def test_asleep_before_midnight(night):
    """Synced at 23:40: Google files the first piece under the 29th, whose
    numbers it spoils too, but the night is the 30th's."""
    night.sleep(at("22:00", 28), at("06:00", 29)).hr(at("23:00", 29), at("23:40", 29), 60)
    night.sleep(at("23:00", 29), at("23:38", 29))
    s = night.state(at("23:41", 29))
    assert s["night"] == "2026-12-30" and s["incomplete_nights"] == ["2026-12-30", "2026-12-29"]


def test_asleep_without_a_session_yet(night):
    night.hr(at("04:00", 29), at("07:00", 29), 60).sleep(at("23:00", 28), at("07:00", 29))
    assert night.state(at("23:00", 29))["state"] == "awake"
    night.hr(at("23:00", 29), at("23:59", 29), 61)
    s = night.state(at("23:59", 29))
    assert (s["state"], s["confidence"], s["night"]) == ("asleep", "low", "2026-12-30")


def test_nap_leaves_the_night_complete(night):
    w = World().hr(at("23:00", 29), at("07:00"), 60).sleep(at("23:00", 29), at("07:00"))
    w.hr(at("07:00"), at("14:00"), 85).hr(at("14:00"), at("14:40"), 62).sleep(at("14:00"), at("14:38"))
    s = w.state(at("14:41"))
    assert (s["state"], s["night_complete"], s["incomplete_nights"]) == ("asleep", True, [])


def test_watch_off_since_the_night(night):
    """Data resumes in the afternoon: the night is final."""
    night.hr(at("23:00", 29), at("05:00"), 60).sleep(at("23:00", 29), at("05:00")).hr(at("15:00"), at("15:30"), 80)
    s = night.state(at("15:31"))
    assert s["state"] == "awake" and s["night_complete"]


def test_no_data():
    w = World()
    assert w.state(at("05:00"))["state"] == "unknown"
    assert w.hr(at("04:00"), at("05:00"), 60).state(at("05:00"))["state"] == "unknown"


def test_every_answer_marks_the_unfinished_night(api_data, monkeypatch):  # noqa: F811
    """On the fixture, cut mid-sleep: day, trend, explain, sleep, push."""
    from health_dashboard import mcp_server, push
    from health_dashboard.core import queries
    with queries.Db() as db:
        night = db.m.execute("SELECT max(date) FROM sleep").fetchone()[0]
        end = db.m.execute("SELECT end_time FROM sleep WHERE date = ?", (night,)).fetchone()[0]
    cut = datetime.fromisoformat(end.replace("Z", "+00:00")) - timedelta(minutes=2)
    real = sleep_state.current
    monkeypatch.setattr(sleep_state, "current", lambda db, now=None: real(db, cut))
    monkeypatch.setattr("health_dashboard.config.local_now", lambda: datetime.fromisoformat(night + "T06:00"))
    monkeypatch.setattr(mcp_server, "_sync_if_stale", lambda: None)
    day = mcp_server.get_day(night)
    assert day["sleep_state"]["state"] == "asleep" and day["sleep"]["complete"] is False
    assert day["checkin"] is None and (day["daily_check"] or {}).get("warning") is None
    assert mcp_server.get_sleep_state()["night_complete"] is False
    before = (datetime.fromisoformat(night) - timedelta(days=5)).date().isoformat()
    assert mcp_server.get_trend("sleep_min", before, night)["incomplete_nights"] == [night]
    assert mcp_server.get_trend("steps", before, night)["incomplete_nights"] == []
    assert mcp_server.explain_score(night, "sleep")["sleep_state"]["night"] == night
    assert mcp_server.explain_score(before, "sleep")["sleep_state"] is None
    with queries.Db() as db:
        nights = {n["night"]: n["complete"] for n in queries.sleep(db, before, night)["nights"]}
        assert nights.pop(night) is False and all(nights.values())
    assert push._night_synced(datetime.fromisoformat(night).date()) is False
