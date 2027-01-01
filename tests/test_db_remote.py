"""The app on a libSQL server (what Turso runs), end to end: the synthetic data
is uploaded, then the scores (with the score cache's triggers), the day/run/
week analyses, every GET route of the API, annotations, the job table, push
subscriptions, the login throttle and the daily cache's writers all run against the server through
db.connect. The scores must equal those of the same data in local SQLite (up to
floating-point noise, as the golden test allows between platforms).

Runs when TURSO_TEST_HEALTH_URL and TURSO_TEST_CACHE_URL point at two empty
libSQL databases (CI starts two `sqld` servers, see .github/workflows/tests.yml).
Everything in them is dropped first. Prints upload and score timings (-s).
"""

import dataclasses
import importlib.util
import os
import shutil
import sqlite3
import time
from datetime import datetime
from datetime import time as clock

import check_api_models as cam  # tests/ is on sys.path (pyproject.toml)
import pytest
import test_scores_golden as golden
from conftest import fixture_context, read_scores, run_scores
from fastapi.testclient import TestClient
from fixture_db import make_fixture
from test_db import wipe

from health_dashboard import auth, db, push, writes
from health_dashboard.analysis import daily_check, run_report, weekly_summary
from health_dashboard.scores import healthspan, recovery, strain
from health_dashboard.core import annotations as ann
from health_dashboard.core import jobs
from health_dashboard.google import cache as gcache

HEALTH_URL = os.environ.get("TURSO_TEST_HEALTH_URL")
CACHE_URL = os.environ.get("TURSO_TEST_CACHE_URL")
pytestmark = pytest.mark.skipif(not (HEALTH_URL and CACHE_URL and importlib.util.find_spec("libsql")),
                                reason="no libSQL server (TURSO_TEST_HEALTH_URL / TURSO_TEST_CACHE_URL)")


def upload(local, which):
    """Copy a local SQLite file into the (wiped) server database `which`."""
    src = sqlite3.connect(local)
    dst = db.connect(which)
    wipe(dst)
    objs = src.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL "
                       "AND name NOT LIKE 'sqlite_%'").fetchall()
    rows = 0
    for kind, name, sql in objs:
        if kind == "table":
            dst.execute(sql)
            cur = src.execute(f'SELECT * FROM "{name}"')
            width = len(cur.description)
            data = cur.fetchall()
            if data:
                dst.executemany(f'INSERT INTO "{name}" VALUES ({", ".join("?" * width)})', data)
                rows += len(data)
            dst.commit()
    for kind, _, sql in objs:
        if kind != "table":
            dst.execute(sql)
    dst.commit()
    dst.close()
    src.close()
    return rows


@pytest.fixture(scope="module")
def remote(tmp_path_factory):
    """A 14-day fixture scored locally (the reference), and the same raw data on
    the servers, with the environment pointing every db.connect there."""
    local = make_fixture(tmp_path_factory.mktemp("local"), days=14)
    tmp = tmp_path_factory.mktemp("remote")
    fx = dataclasses.replace(local, dir=tmp, health_db=tmp / "health.db", mcp_db=tmp / "mcp.db")
    shutil.copy2(local.health_db, fx.health_db)
    shutil.copy2(local.mcp_db, fx.mcp_db)
    with sqlite3.connect(fx.mcp_db) as mcp:  # run_report reads GPS tracks from it
        mcp.execute("CREATE TABLE IF NOT EXISTS exercise_routes (log_id TEXT PRIMARY KEY, date TEXT NOT NULL, "
                    "tcx TEXT, provider TEXT)")
    (tmp / "settings.json").write_text(f'{{"watch": "{fx.watch}", "watch_start": "{fx.start}"}}',
                                       encoding="utf-8")
    expected = run_scores(local)["tables"]
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv(db.DRIVER_ENV, raising=False)
        mp.setenv("TURSO_HEALTH_URL", HEALTH_URL)
        mp.setenv("TURSO_CACHE_URL", CACHE_URL)
        mp.setenv("TURSO_AUTH_TOKEN", os.environ.get("TURSO_TEST_AUTH_TOKEN", ""))
        mp.setenv("HEALTH_DATA_DIR", str(tmp))
        mp.setenv("GOOGLE_HEALTH_MCP_DB_PATH", str(tmp / "missing-on-purpose.db"))
        t0 = time.perf_counter()
        n = upload(fx.health_db, "health") + upload(fx.mcp_db, "cache")
        print(f"\nuploaded {n} rows in {time.perf_counter() - t0:.1f} s")
        # from here on nothing may read the local files: move them away
        fx.health_db.rename(tmp / "health.db.local")
        fx.mcp_db.rename(tmp / "mcp.db.local")
        t0 = time.perf_counter()
        run_scores(fx)
        print(f"scores on the server in {time.perf_counter() - t0:.1f} s")
        with fixture_context(fx) as ctx:
            daily_check.run(ctx)
            run_report.run(ctx)
            weekly_summary.run(ctx)
        yield fx, expected


def test_scores_match_local_sqlite(remote):
    fx, expected = remote
    got = read_scores(fx.health_db)
    # the golden test's tolerance: floating-point noise only (the server's SQLite
    # sums in another order, so the last digit can differ, as between platforms)
    assert golden.differences({"tables": expected, "config": {}}, {"tables": got, "config": {}}) == []
    assert not fx.health_db.exists() and not fx.mcp_db.exists()  # nothing recreated a local file


def test_score_cache_triggers_live_on_the_server(remote):
    conn = db.connect("health")
    names = {n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    conn.close()
    assert any(n.startswith("score_dirty_") for n in names)


def test_every_get_route_matches_its_model(remote):
    fx, _ = remote
    todo = cam.routes(fx.today, (fx.today - fx.start).days)
    failures = {}
    with TestClient(cam.appmod.app) as client:
        for url, model, fn in todo:
            status, problems = cam.check(client, url, model, fn)
            if problems:
                failures[url] = (status, problems[:5])
    assert not failures


def test_annotations_and_job_table(remote):
    conn = ann.connect()
    ann.ensure_schema(conn)
    a = ann.add(conn, "travel", remote[0].today.isoformat(), note="remote test")
    assert ann.get(conn, a["id"])["note"] == "remote test"
    conn.close()
    j = jobs.connect()
    assert "heartbeat" in {r[1] for r in j.execute("PRAGMA table_info(sync_runs)")}
    j.close()
    p = push.connect()
    p.close()


def test_login_throttle(remote):
    conn = auth.connect()
    assert auth.wait_seconds(conn, "1.2.3.4") == 0
    for _ in range(10):
        auth.record_failure(conn, "1.2.3.4")
    assert auth.wait_seconds(conn, "1.2.3.4") > 0
    auth.clear_failures(conn, "1.2.3.4")
    assert auth.wait_seconds(conn, "1.2.3.4") == 0
    conn.close()


def test_daily_cache_writers(remote):
    conn = gcache.get_db()
    gcache.save_heart_rate_row(conn, {"date": "2030-01-01", "resting_hr": 50, "provider": "google"})
    gcache.save_heart_rate_row(conn, {"date": "2030-01-01", "resting_hr": 51, "provider": "google"})
    conn.commit()
    assert conn.execute("SELECT resting_hr FROM heart_rate WHERE date = '2030-01-01'").fetchone()["resting_hr"] == 51
    conn.close()


def test_recompute_writes_almost_nothing(remote):
    """Re-scoring unchanged data writes (nearly) no rows on the server either,
    and the write count works there: the early warning for Turso's limit."""
    fx, _ = remote
    with fixture_context(fx) as ctx:
        start = writes.changes(ctx.health)
        strain.compute(ctx, verbose=False)
        recovery.compute(ctx, verbose=False)
        healthspan.compute(ctx, verbose=False)
        ctx.health.commit()
        written = writes.changes(ctx.health) - start
    assert 0 <= written < 1000


def test_cloud_recompute_runs_the_steps_on_the_server(remote, monkeypatch):
    """`health cloud-sync --reason recompute` as the workflow runs it: the
    derived steps' main() in this process against the server, the lock taken
    in sync_runs there, counts only in the output (the Google steps need the
    network, so they aren't part of this). Straight on the server: a local
    libSQL server can't serve the download of mirror.py (Turso's export), and
    test_mirror.py covers the copies."""
    from health_dashboard import cloud
    monkeypatch.setattr("health_dashboard.context.local_now", lambda: datetime.combine(remote[0].today, clock(12)))
    lines = []
    result = cloud.run(reason="recompute", wait=0, out=lines.append, use_mirrors=False)
    assert result["status"] == "ok", result
    assert [s["name"] for s in result["steps"]] == jobs.DERIVED_STEPS
    # a second run on unchanged data writes (nearly) nothing
    again = cloud.run(reason="recompute", wait=0, out=lines.append, use_mirrors=False)
    assert again["status"] == "ok" and sum(s["rows_written"] for s in again["steps"]) < 1000, again["steps"]
    conn = jobs.connect()
    try:
        assert cloud.claim(conn, "scheduled", "test") is not None   # a free lock is taken
        assert cloud.claim(conn, "scheduled", "test") is None       # and then held
        jobs._expire(conn)
    finally:
        conn.execute("UPDATE sync_runs SET status = 'ok' WHERE status = 'running'")
        conn.commit()
        conn.close()
    assert len(lines) == 2 * (len(jobs.DERIVED_STEPS) + 2)
