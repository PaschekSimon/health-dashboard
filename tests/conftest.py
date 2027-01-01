"""Shared fixtures: the synthetic database (tests/fixture_db.py) and the scores
computed on it.

The score code reads everything through a Context (paths, watch settings,
exclusions, connections, today). `fixture_context` builds one for the
fixture, with the calibration file (scores_config.json) in the fixture's
folder, so the tests never read or write your real data.
"""

import dataclasses
import shutil
import sqlite3
from pathlib import Path

import pytest
from fixture_db import make_fixture  # tests/ is on sys.path (pyproject.toml)

from health_dashboard import appconfig, db
from health_dashboard.analysis import daily_check, run_report, weekly_summary
from health_dashboard.analysis.annotation_effects import load_exclusions
from health_dashboard.config import Paths
from health_dashboard.context import Context
from health_dashboard.scores import healthspan, recovery, strain


SCORE_TABLES = {   # table -> ORDER BY
    "score_strain_daily": "date",
    "score_strain_workout": "log_id",
    "score_sleep_daily": "date",
    "score_recovery_daily": "date",
    "score_healthspan": "variant, metric",
}


def fixture_context(fx, data_dir=None):
    """A Context on the fixture's databases, frozen at fx.today. The
    calibration (scores_config.json) lives in data_dir (default fx.dir)."""
    paths = Paths(data=Path(data_dir or fx.dir), mcp_db=fx.mcp_db)
    return Context(paths=paths, watch=fx.watch, watch_start=fx.start,
                   exclusions=load_exclusions(fx.health_db),
                   health=db.connect("health", path=fx.health_db), mcp=db.connect("cache", path=fx.mcp_db),
                   today=fx.today)


def run_scores(fx, data_dir=None):
    """Run Strain, Recovery + Sleep and Healthspan on the fixture, like
    `health scores` does. Returns {"tables": {table: [row dicts]}, "config": {...}}."""
    with fixture_context(fx, data_dir) as ctx:
        strain.compute(ctx, verbose=False)
        recovery.compute(ctx, verbose=False)
        healthspan.compute(ctx, verbose=False)
        config = appconfig.load(ctx.paths, "scores_config")
    return {"tables": read_scores(fx.health_db), "config": config}


def read_scores(db_path):
    conn = db.connect("health", path=db_path)  # the server instead when TURSO_HEALTH_URL is set
    conn.row_factory = sqlite3.Row
    try:
        return {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY {order}")]
                for t, order in SCORE_TABLES.items()}
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _no_cloud_env(monkeypatch):
    """The suite tests the PC setup (files in the data folder) unless a test
    sets these itself, so a machine or CI job that has them set for real
    (GitHub Actions, Vercel) runs the same tests. Never load the PC's
    personal/cloud.env (Turso settings) either."""
    monkeypatch.setenv("HEALTH_CLOUD_ENV", "")
    for name in ("HEALTH_SETTINGS_JSON", "HEALTH_SCORES_CONFIG_JSON", "VAPID_PRIVATE_KEY", "HEALTH_LOG_STDOUT",
                 "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session")
def fixture_data(tmp_path_factory):
    """The synthetic database, built once per test run (a few seconds)."""
    return make_fixture(tmp_path_factory.mktemp("fixture"))


@pytest.fixture(scope="session")
def scored(fixture_data):
    """All scores computed once on the fixture: {"tables": ..., "config": ...}."""
    return run_scores(fixture_data)


@pytest.fixture(scope="module")
def api_data(fixture_data, scored, tmp_path_factory):
    """A data folder with a copy of the scored fixture, the run/day/week
    analyses computed, and the backend pointed at it (HEALTH_DATA_DIR)."""
    tmp = tmp_path_factory.mktemp("api")
    fx = dataclasses.replace(fixture_data, dir=tmp, health_db=tmp / "health.db", mcp_db=tmp / "mcp.db")
    shutil.copy2(fixture_data.health_db, fx.health_db)
    shutil.copy2(fixture_data.mcp_db, fx.mcp_db)
    (tmp / "settings.json").write_text(f'{{"watch": "{fx.watch}", "watch_start": "{fx.start}"}}',
                                       encoding="utf-8")
    with sqlite3.connect(fx.mcp_db) as mcp:  # the MCP cache always has it; run_report reads GPS tracks from it
        mcp.execute("CREATE TABLE IF NOT EXISTS exercise_routes (log_id TEXT PRIMARY KEY, date TEXT NOT NULL, "
                    "tcx TEXT, provider TEXT)")
    with fixture_context(fx) as ctx:
        daily_check.run(ctx)
        run_report.run(ctx)
        weekly_summary.run(ctx)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HEALTH_DATA_DIR", str(tmp))
        mp.setenv("GOOGLE_HEALTH_MCP_DB_PATH", str(fx.mcp_db))
        yield fx
