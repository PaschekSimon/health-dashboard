"""A sync writes only rows that are new or changed (writes.py). The database
may live on Turso, whose free plan counts every row written, so re-reading the
last two days and recomputing the derived tables must cost almost nothing when
nothing changed: a second sync right after the first writes under 1,000 rows."""

import sqlite3
from datetime import date, datetime, timezone

import pytest
from conftest import fixture_context
from test_score_cache import copy_fixture

from health_dashboard import writes
from health_dashboard.analysis import daily_check, run_report, weekly_summary
from health_dashboard.core import jobs
from health_dashboard.google import cache as google_cache
from health_dashboard.scores import run as scores_run
from health_dashboard.sync import health_sync as hs


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    yield c
    c.close()


def test_upsert_writes_only_new_and_changed_rows(conn):
    conn.execute("CREATE TABLE t (a INTEGER, b TEXT, v REAL, w, PRIMARY KEY (a, b)) WITHOUT ROWID")
    rows = [(1, "x", 1.5, None), (2, "x", 2.0, "n")]
    assert writes.upsert_changed(conn, "t", rows) == 2
    assert writes.upsert_changed(conn, "t", rows) == 0
    # a changed value, NULL -> value and a new row: three writes, nothing else
    assert writes.upsert_changed(conn, "t", [(1, "x", 1.5, 7), (2, "x", 2.5, "n"), (3, "y", 0, None)]) == 3
    assert conn.execute("SELECT * FROM t ORDER BY a").fetchall() == [
        (1, "x", 1.5, 7), (2, "x", 2.5, "n"), (3, "y", 0.0, None)]
    assert writes.upsert_changed(conn, "t", [(1, "x", 1.5, None)]) == 1   # value -> NULL counts too


def test_sync_table_keeps_a_derived_table_equal_to_its_rows(conn):
    rows = [{"k": "a", "v": 1, "f": None}, {"k": "b", "v": 2.5, "f": "x"}]
    assert writes.sync_table(conn, "d", ["k", "v", "f"], "k", rows) == 2
    assert writes.sync_table(conn, "d", ["k", "v", "f"], "k", rows) == 0
    # b changes, a goes, c comes
    assert writes.sync_table(conn, "d", ["k", "v", "f"], "k", [{"k": "b", "v": 3, "f": "x"},
                                                               {"k": "c", "v": 1, "f": None}]) == 3
    assert conn.execute("SELECT * FROM d ORDER BY k").fetchall() == [("b", 3, "x"), ("c", 1, None)]
    # new columns: the table is rebuilt with them
    assert writes.sync_table(conn, "d", ["k", "v", "g"], "k", [("b", 3, 1)]) == 1
    assert [r[1] for r in conn.execute("PRAGMA table_info(d)")] == ["k", "v", "g"]


def test_rows_written_is_read_from_a_steps_output():
    assert jobs.rows_written("cache: ...\nrows written: 12\n") == 12
    assert jobs.rows_written("rows written: 3\nrows written: 40") == 40
    assert jobs.rows_written("no count here") is None


def hr_points(rows):
    for t, off, bpm, src in rows:
        ts = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        yield {"heartRate": {"sampleTime": {"physicalTime": ts, "utcOffset": f"{off}s"}, "beatsPerMinute": bpm},
               "dataSource": {"device": {"displayName": src}}}


def steps_points(rows):
    def iso(t):
        return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for t0, t1, off, n, src in rows:
        yield {"steps": {"interval": {"startTime": iso(t0), "endTime": iso(t1), "startUtcOffset": f"{off}s"},
                         "count": str(n)}, "dataSource": {"device": {"displayName": src}}}


def resync_last_two_days(db, today: date, changed_bpm=0):
    """Store the last two days of heart rate and steps again through the
    sync's own store(), the way the 48 h re-read does. With changed_bpm, that
    many heart-rate samples come back with a new value."""
    t0 = int(datetime(today.year, today.month, today.day, tzinfo=timezone.utc).timestamp()) - 2 * 86400
    with sqlite3.connect(db) as c:
        c.executescript(hs.SCHEMA)
        hr = c.execute("SELECT * FROM hr_samples WHERE t >= ? ORDER BY t", (t0,)).fetchall()
        steps = c.execute("SELECT * FROM steps_minute WHERE t_start >= ? ORDER BY t_start", (t0,)).fetchall()
        assert len(hr) > 10_000 and steps
        hr = [(t, off, bpm + (1 if i < changed_bpm else 0), src) for i, (t, off, bpm, src) in enumerate(hr)]
        start = c.total_changes
        hs.store(c, "heart-rate", [(today, list(hr_points(hr)))])
        hs.store(c, "steps", [(today, list(steps_points(steps)))])
        return c.total_changes - start


def derived(fx):
    """The derived steps of a sync, in job order. Returns rows written."""
    google_cache.get_db(fx.mcp_db).close()   # the full cache schema (run_report reads routes)
    with fixture_context(fx) as ctx:
        start = writes.changes(ctx.health)
        daily_check.run(ctx)
        run_report.run(ctx)
        weekly_summary.run(ctx)
        scores_run.run(ctx)
        return writes.changes(ctx.health) - start


def test_a_second_sync_writes_almost_nothing(tmp_path, fixture_data):
    fx = copy_fixture(fixture_data, tmp_path / "fx")
    assert derived(fx) > 0           # the first sync fills the derived tables

    # Nothing changed at Google: the re-read and the recompute write ~0 rows
    # (only sync_state moves on, one row per type).
    sync_writes = resync_last_two_days(fx.health_db, fx.today)
    assert sync_writes <= 2
    second = derived(fx)
    assert sync_writes + second < 1000, (sync_writes, second)   # measured: 2 + 0

    # A few samples changed: only those rows and what depends on them are written.
    sync_writes = resync_last_two_days(fx.health_db, fx.today, changed_bpm=50)
    assert sync_writes == 50 + 1 + 2     # the samples, their day's dirty mark, sync_state
    third = derived(fx)
    assert third < 1000, third


def test_scores_after_an_incremental_rewrite_equal_a_fresh_run(tmp_path, fixture_data, scored):
    """Writing only differences must leave the same score tables as writing
    everything (the session-wide `scored` run on a fresh copy)."""
    from conftest import read_scores, run_scores
    fx = copy_fixture(fixture_data, tmp_path / "fx")
    run_scores(fx)
    resync_last_two_days(fx.health_db, fx.today)
    assert run_scores(fx)["tables"] == scored["tables"]
    assert read_scores(fx.health_db) == scored["tables"]


def test_takeout_import_twice_writes_nothing_the_second_time(tmp_path):
    from health_dashboard.sync import takeout_import as ti
    c = sqlite3.connect(tmp_path / "h.db")
    c.executescript(ti.SCHEMA)
    rows = [(f"2026-10-{d:02d}", 70 + d, "HIGH", "a", "b", "c", "Pixel Watch 3") for d in range(1, 29)]
    ti.load(c, "takeout_daily_readiness", 7, iter(rows))
    start = c.total_changes
    ti.load(c, "takeout_daily_readiness", 7, iter(rows + [("2026-10-29", 80, "HIGH", "a", "b", "c", "x")]))
    assert c.total_changes - start == 1
    c.close()


def test_sync_main_reports_rows_written(monkeypatch, tmp_path, capsys):
    """`health sync` ends with the line the job runner stores."""
    from health_dashboard.config import Paths
    paths = Paths(data=tmp_path, mcp_db=tmp_path / "missing.db")
    monkeypatch.setattr(hs, "get_paths", lambda: paths)
    monkeypatch.setattr(hs.transport, "install", lambda: None)
    monkeypatch.setattr(hs, "load_settings", lambda p: type("S", (), {"watch_start": date.today()})())
    day = date.today()
    monkeypatch.setattr(hs, "fetch", lambda t, a, b: list(hr_points([(int(datetime(day.year, day.month, day.day,
                                                                       tzinfo=timezone.utc).timestamp()) + i,
                                                                       3600, 60, "Pixel Watch 3")
                                                                      for i in range(5)])) if t == "heart-rate" else [])
    assert hs.main(["--types", "heart-rate"]) == 0
    assert jobs.rows_written(capsys.readouterr().out) == 5 + 1
    assert hs.main(["--types", "heart-rate"]) == 0
    assert jobs.rows_written(capsys.readouterr().out) == 1    # only sync_state


def test_old_score_triggers_are_upgraded_before_the_sync_writes(conn):
    """Version-1 triggers used INSERT OR IGNORE, which SQLite overrides with the
    upsert's own conflict policy: a second changed row of a day already marked
    would abort the sync. The sync swaps them first."""
    from health_dashboard.scores import cache as score_cache
    conn.executescript(hs.SCHEMA)
    for stmt in score_cache.SCHEMA:
        conn.execute(stmt)
    for name in ("ins", "del", "upd"):
        event = name.replace("ins", "INSERT").replace("del", "DELETE").replace("upd", "UPDATE")
        row = "OLD" if name == "del" else "NEW"
        conn.execute(f"CREATE TRIGGER score_dirty_hr_{name} AFTER {event} ON hr_samples BEGIN "
                     f"INSERT OR IGNORE INTO score_dirty_days VALUES ('hr', {row}.t / 86400); END")
    day = date(2026, 10, 1)
    t0 = int(datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp())
    rows = [(t0 + i, 3600, 60, "Pixel Watch 3") for i in range(3)]
    hs.store(conn, "heart-rate", [(day, list(hr_points(rows)))])
    with pytest.raises(sqlite3.IntegrityError):
        hs.store(conn, "heart-rate", [(day, list(hr_points([(t, o, 61, s) for t, o, _, s in rows])))])
    conn.rollback()
    assert score_cache.upgrade_triggers(conn)
    hs.store(conn, "heart-rate", [(day, list(hr_points([(t, o, 61, s) for t, o, _, s in rows])))])
    assert conn.execute("SELECT DISTINCT bpm FROM hr_samples").fetchall() == [(61,)]
    assert conn.execute("SELECT * FROM score_dirty_days").fetchall() == [("hr", t0 // 86400)]
    assert not score_cache.upgrade_triggers(conn)
