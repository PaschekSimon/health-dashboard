"""When the monthly Takeout helper (sync/takeout_auto.py) opens the downloads
page and reminds, relative to the day Takeout's own schedule exports."""

from datetime import date, datetime

import pytest

from health_dashboard.sync import takeout_auto as ta

SCHED = {"scheduled_from": "2026-11-04", "last_stamp": "20261104T080330Z"}


@pytest.fixture
def run(tmp_path, monkeypatch):
    f = ta.Files(state=tmp_path / "s.json", log=tmp_path / "t.log", lock=tmp_path / "l",
                 takeout=tmp_path / "t", incoming=tmp_path / "i", zips=tmp_path / "z")
    events = []
    monkeypatch.setattr(ta.webbrowser, "open", lambda url: events.append(("open", url)))
    monkeypatch.setattr(ta, "toast", lambda f, title, text, url=None: events.append(("toast", title)))
    monkeypatch.setattr(ta, "month_start", lambda: "20261201T000000Z")

    def at(state, *days, hour=10):
        out = []
        for d in days:
            events.clear()
            ta.remind(f, state, datetime(2026, 12, d, hour))
            out += [(d, *e) for e in events]
        return out
    return at


def test_schedule_day_uses_start_day_then_overrides_and_ends():
    assert ta.schedule_day(SCHED, date(2027, 1, 20)) == 4
    assert ta.schedule_day({**SCHED, "export_days": {"2027-01": 6}}, date(2027, 1, 2)) == 6
    assert ta.schedule_day({**SCHED, "export_days": {"2027-01": 6}}, date(2027, 2, 2)) == 4
    assert ta.schedule_day(SCHED, date(2027, 10, 1)) == 4      # 12th export
    assert ta.schedule_day(SCHED, date(2027, 11, 1)) is None   # schedule over
    assert ta.schedule_day({"scheduled_from": "2026-11-30"}, date(2027, 2, 10)) == 28


def test_open_nudge_last_call_follow_the_export_day(run):
    state = dict(SCHED)
    got = run(state, *range(1, 13))
    assert [(d, kind) for d, kind, _ in got] == [(5, "open"), (7, "toast"), (10, "toast")]
    assert got[2][2] == "Health export expires tomorrow"


def test_moved_export_moves_the_reminders(run):
    state = {**SCHED, "export_days": {"2026-12": 6}}
    assert [(d, k) for d, k, _ in run(state, *range(1, 14))] == [(7, "open"), (9, "toast"), (12, "toast")]


def test_nothing_once_imported_or_at_night(run):
    assert run({**SCHED, "last_stamp": "20261204T083200Z"}, *range(1, 13)) == []
    assert run(dict(SCHED), 5, 6, hour=23) == []


def test_next_export_flag_records_the_day(tmp_path, monkeypatch):
    paths = type("P", (), {"data": tmp_path, "logs": tmp_path, "sync_lock": tmp_path / "l"})
    monkeypatch.setattr(ta, "get_paths", lambda: paths)
    assert ta.main(["--next-export", "2027-01-05"]) == 0
    assert ta.load_state(ta.Files.of(paths))["export_days"] == {"2027-01": 5}
