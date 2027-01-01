"""The cloud sync (cloud.py, jobs.py in the cloud, github.py): the lock in
sync_runs, the queued rows the app dispatches, counts-only output, the guards
that keep runs off an empty database, the morning window and the keepalive
cron. jobs.cloud() is switched on over a local health.db; test_db_remote.py
runs the steps on a real libSQL server."""

import json
import sqlite3
import sys
import types
from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient

from health_dashboard import app as appmod
from health_dashboard import cloud, config, github, push
from health_dashboard.core import jobs

ALL_STEPS = jobs.SYNC_STEPS + jobs.DERIVED_STEPS


@pytest.fixture
def cloudenv(tmp_path, monkeypatch):
    """A health.db with one heart-rate sample, jobs in cloud mode, steps that
    print a value and a row count, and a recorded dispatch."""
    monkeypatch.setenv("HEALTH_DATA_DIR", str(tmp_path))
    for k in ("TURSO_HEALTH_URL", "TURSO_CACHE_URL", "GH_DISPATCH_TOKEN", "HEALTH_TZ"):
        monkeypatch.delenv(k, raising=False)
    conn = sqlite3.connect(tmp_path / "health.db")
    conn.execute("CREATE TABLE hr_samples (t INTEGER PRIMARY KEY, bpm INTEGER)")
    conn.execute("INSERT INTO hr_samples VALUES (1, 61)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(jobs, "cloud", lambda: True)
    monkeypatch.setattr(cloud, "POLL", 0)
    calls = {"steps": [], "dispatch": []}

    def fake_step(name):
        calls["steps"].append(name)
        return 0, f"resting HR 61 bpm on {name}\nrows written: 3\n", None
    monkeypatch.setattr(cloud, "call_step", fake_step)
    monkeypatch.setattr(github, "dispatch", lambda wf, inputs: calls["dispatch"].append((wf, inputs)))
    return calls


def run(**kw):
    lines = []
    kw.setdefault("require_remote", False)
    kw.setdefault("wait", 0)
    return cloud.run(out=lines.append, **kw), lines


def rows():
    conn = jobs.connect()
    try:
        return {r["id"]: r for r in jobs.recent_runs(conn, 50)}
    finally:
        conn.close()


def add_row(status, reason="button", started=None, heartbeat=None):
    conn = jobs.connect()
    try:
        cur = conn.execute("INSERT INTO sync_runs (reason, started, status, origin, steps, heartbeat) "
                           "VALUES (?, ?, ?, 'api', '[]', ?)", (reason, started or jobs._now(), status, heartbeat))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


# ------------------------------------------------------------- the run ----

def test_scheduled_run_does_every_step_and_prints_counts_only(cloudenv):
    result, lines = run()
    assert result["status"] == "ok" and result["reason"] == "scheduled" and result["origin"] == "actions"
    assert cloudenv["steps"] == ALL_STEPS
    assert [s["rows_written"] for s in result["steps"]] == [3] * len(ALL_STEPS)
    out = "\n".join(lines)
    assert "rows written 3" in out and "61" not in out and "bpm" not in out


def test_a_failed_step_keeps_its_output_in_the_row_not_the_log(cloudenv, monkeypatch):
    def step(name):
        if name == "health_sync":
            return 1, "Traceback ... hr 61 bpm\nValueError: 61", "ValueError"
        return 0, "rows written: 0\n", None
    monkeypatch.setattr(cloud, "call_step", step)
    result, lines = run()
    assert result["status"] == "partial" and result["error"] == "failed: health_sync"
    failed = next(s for s in result["steps"] if s["name"] == "health_sync")
    assert "61" in failed["output_tail"]
    out = "\n".join(lines)
    assert "(ValueError)" in out and "61" not in out


def test_call_step_runs_main_here_and_captures_everything(monkeypatch, capsys):
    mod = types.ModuleType("health_dashboard._fake_step")

    def main(argv):
        print("HRV 57 ms")
        print("rows written: 9")
        raise RuntimeError("value 57")
    mod.main = main
    monkeypatch.setitem(sys.modules, "health_dashboard._fake_step", mod)
    monkeypatch.setattr(cloud, "step_main", lambda name: ("health_dashboard._fake_step", []))
    code, output, error = cloud.call_step("health_sync")
    assert (code, error) == (1, "RuntimeError")
    assert "HRV 57 ms" in output and "RuntimeError: value 57" in output and jobs.rows_written(output) == 9
    assert capsys.readouterr().out == ""


def test_step_mains_are_the_cli_modules():
    assert cloud.step_main("health_sync") == ("health_dashboard.sync.health_sync", [])
    assert cloud.step_main("mcp_cache") == ("health_dashboard.google.sync", [])
    assert cloud.step_main("run_scores") == ("health_dashboard.scores.run", [])


def test_recompute_runs_only_the_derived_steps(cloudenv):
    result, _ = run(reason="recompute")
    assert result["status"] == "ok" and cloudenv["steps"] == jobs.DERIVED_STEPS


# ----------------------------------------------------------------- lock ----

def test_a_live_run_holds_the_lock(cloudenv):
    other = add_row("running", heartbeat=jobs._now())
    result, lines = run()
    assert result["status"] == "busy" and cloudenv["steps"] == [] and "busy" in lines[-1]
    assert rows()[other]["status"] == "running"


def test_a_run_whose_heartbeat_stopped_is_taken_over(cloudenv):
    old = (jobs.now() - timedelta(hours=1)).isoformat(timespec="seconds")
    dead = add_row("running", started=old, heartbeat=old)
    result, _ = run()
    assert result["status"] == "ok"
    assert rows()[dead]["status"] == "interrupted"


def test_only_one_claim_wins(cloudenv):
    conn = jobs.connect()
    try:
        first = cloud.claim(conn, "scheduled", "actions")
        assert first is not None
        assert cloud.claim(conn, "scheduled", "actions") is None
    finally:
        conn.close()


# ------------------------------------------------------- queued rows ----

def test_dispatched_run_takes_over_its_queued_row(cloudenv):
    rid = add_row("queued")
    result, _ = run(reason="button", run_id=rid)
    assert result["id"] == rid and result["status"] == "ok" and result["origin"] == "api"


def test_a_run_closes_the_rows_queued_before_it(cloudenv):
    older = add_row("queued", reason="button")
    recompute = add_row("queued", reason="recompute")
    result, _ = run()
    have = rows()
    assert have[older]["status"] == "ok" and have[older]["error"] == f"done by run #{result['id']}"
    assert have[recompute]["status"] == "ok"
    # the pending workflow run for `older` then has nothing to do
    cloudenv["steps"].clear()
    again, lines = run(reason="button", run_id=older)
    assert again["id"] == older and cloudenv["steps"] == [] and "nothing to do" in lines[-1]


def test_a_recompute_does_not_close_queued_syncs(cloudenv):
    sync = add_row("queued", reason="button")
    run(reason="recompute")
    assert rows()[sync]["status"] == "queued"


# ------------------------------------------------------------- guards ----

def test_skips_without_turso(cloudenv):
    result, lines = run(require_remote=True)
    assert result["status"] == "skipped" and "Turso is not set up" in lines[0]
    assert cloudenv["steps"] == []


def test_skips_an_empty_database_and_marks_the_apps_row(cloudenv, tmp_path):
    conn = sqlite3.connect(tmp_path / "health.db")
    conn.execute("DELETE FROM hr_samples")
    conn.commit()
    conn.close()
    rid = add_row("queued")
    result, lines = run(run_id=rid)
    assert result["status"] == "skipped" and "no health data yet" in lines[0] and cloudenv["steps"] == []
    assert rows()[rid]["status"] == "skipped"
    assert run(allow_empty=True)[0]["status"] == "ok"


def test_main_exit_codes(cloudenv, monkeypatch):
    monkeypatch.setattr(cloud, "not_ready", lambda allow_empty=False, require_remote=True: None)
    assert cloud.main(["--wait", "0"]) == 0
    monkeypatch.setattr(cloud, "call_step", lambda name: (1, "", None))
    assert cloud.main(["--wait", "0"]) == 1


# ------------------------------------------------- jobs in the cloud ----

def test_start_sync_queues_a_row_and_dispatches_it(cloudenv):
    run_ = jobs.start_sync("button", origin="api")
    assert run_["status"] == "queued"
    assert cloudenv["dispatch"] == [("sync.yml", {"reason": "button", "run_id": str(run_["id"])})]
    again = jobs.start_sync("button", origin="api")
    assert again["id"] == run_["id"] and "already" in again["note"] and len(cloudenv["dispatch"]) == 1


def test_open_skips_within_three_hours_in_the_cloud(cloudenv):
    run()
    assert jobs.start_sync("open")["status"] == "skipped"
    assert jobs.open_min_interval() == timedelta(hours=3)


def test_a_refused_dispatch_fails_the_row(cloudenv, monkeypatch):
    def refuse(wf, inputs):
        raise github.GitHubError("GitHub answered 403: Resource not accessible")
    monkeypatch.setattr(github, "dispatch", refuse)
    run_ = jobs.start_sync("button")
    assert run_["status"] == "failed" and "403" in run_["error"]


def test_recompute_dispatches_once(cloudenv):
    a = jobs.start_recompute()
    b = jobs.start_recompute()
    assert a["id"] == b["id"] and a["status"] == "queued"
    assert cloudenv["dispatch"] == [("sync.yml", {"reason": "recompute", "run_id": str(a["id"])})]


def test_a_dispatch_github_never_started_expires(cloudenv):
    old = (jobs.now() - timedelta(minutes=20)).isoformat(timespec="seconds")
    rid = add_row("queued", started=old)
    assert rows()[rid]["status"] == "interrupted"
    assert not jobs.lock_held()


def test_lock_held_sees_queued_and_running_rows(cloudenv):
    assert not jobs.lock_held()
    add_row("queued")
    assert jobs.lock_held()


def test_without_a_token_the_dispatch_says_so(monkeypatch):
    monkeypatch.delenv("GH_DISPATCH_TOKEN", raising=False)
    with pytest.raises(github.GitHubError, match="GH_DISPATCH_TOKEN is not set"):
        github.dispatch("sync.yml", {})


def test_repo_name(monkeypatch):
    for k in ("HEALTH_GITHUB_REPO", "VERCEL_GIT_REPO_OWNER", "VERCEL_GIT_REPO_SLUG"):
        monkeypatch.delenv(k, raising=False)
    assert github.repo() == github.DEFAULT_REPO
    monkeypatch.setenv("VERCEL_GIT_REPO_OWNER", "me")
    monkeypatch.setenv("VERCEL_GIT_REPO_SLUG", "health")
    assert github.repo() == "me/health"
    monkeypatch.setenv("HEALTH_GITHUB_REPO", "x/y")
    assert github.repo() == "x/y"


# ------------------------------------------------- clock and morning ----

def test_local_now_follows_health_tz(monkeypatch):
    monkeypatch.setenv("HEALTH_TZ", "Pacific/Kiritimati")  # UTC+14
    kiri = config.local_now()
    monkeypatch.setenv("HEALTH_TZ", "Etc/GMT+12")          # UTC-12
    assert abs((kiri - config.local_now()) - timedelta(hours=26)) < timedelta(minutes=1)
    monkeypatch.delenv("HEALTH_TZ")
    assert abs(config.local_now() - datetime.now()) < timedelta(minutes=1)


def test_morning_window(monkeypatch, capsys):
    monkeypatch.setattr(push, "local_now", lambda: datetime(2027, 1, 5, 6, 30))
    called = []
    monkeypatch.setattr(push, "morning", lambda **kw: called.append(kw) or "ran")
    assert push.main(["--window", "7-12"]) == 0 and called == []
    assert "outside" in capsys.readouterr().out
    monkeypatch.setattr(push, "local_now", lambda: datetime(2027, 1, 5, 7, 5))
    monkeypatch.setattr(jobs, "cloud", lambda: False)
    push.main(["--window", "7-12"])
    assert len(called) == 1


def test_morning_skips_in_an_unready_cloud(monkeypatch, capsys):
    monkeypatch.setattr(jobs, "cloud", lambda: True)
    monkeypatch.setattr(cloud, "not_ready", lambda: "no data")
    monkeypatch.setattr(push, "morning", lambda **kw: pytest.fail("must not run"))
    assert push.main([]) == 0 and "skipped: no data" in capsys.readouterr().out


def test_morning_syncs_in_process_in_the_cloud(cloudenv, monkeypatch):
    monkeypatch.setattr(cloud, "not_ready", lambda allow_empty=False, require_remote=True: None)
    result = push._sync_and_wait(None)
    assert result["reason"] == "morning" and result["status"] == "ok" and cloudenv["steps"] == ALL_STEPS


# ----------------------------------------------------------- keepalive ----

CRON = "k" * 40


def test_keepalive_enables_both_workflows(tmp_path, monkeypatch):
    for k in ("APP_PASSWORD", "SESSION_SECRET", "VERCEL", "VERCEL_ENV", "HEALTH_REQUIRE_LOGIN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HEALTH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CRON_SECRET", CRON)
    enabled = []
    monkeypatch.setattr(github, "enable", enabled.append)
    c = TestClient(appmod.app, base_url="https://testserver")
    assert c.get("/api/cron/keepalive").status_code == 401
    r = c.get("/cron/keepalive", headers={"Authorization": f"Bearer {CRON}"})
    assert r.status_code == 200 and r.json() == {"workflows": {"sync.yml": "enabled", "morning.yml": "enabled"}}
    assert enabled == ["sync.yml", "morning.yml"]

    def refuse(wf):
        raise github.GitHubError("GitHub answered 401: Bad credentials")
    monkeypatch.setattr(github, "enable", refuse)
    r = c.get("/cron/keepalive", headers={"Authorization": f"Bearer {CRON}"})
    assert r.status_code == 502 and "401" in json.dumps(r.json())


def test_real_derived_steps_run_in_process(tmp_path, monkeypatch, capsys):
    """No fakes: the derived steps' main() on a small fixture, as a recompute
    in the workflow runs them; nothing they print reaches stdout."""
    from fixture_db import make_fixture
    fx = make_fixture(tmp_path, days=14)
    # the steps score every day up to today: the fixture's, or this gets slower every day
    monkeypatch.setattr("health_dashboard.context.local_now", lambda: datetime.combine(fx.today, time(12)))
    with sqlite3.connect(fx.mcp_db) as mcp:  # run_report reads GPS tracks from it
        mcp.execute("CREATE TABLE IF NOT EXISTS exercise_routes (log_id TEXT PRIMARY KEY, date TEXT NOT NULL, "
                    "tcx TEXT, provider TEXT)")
    (tmp_path / "settings.json").write_text(f'{{"watch": "{fx.watch}", "watch_start": "{fx.start}"}}',
                                            encoding="utf-8")
    monkeypatch.setenv("HEALTH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GOOGLE_HEALTH_MCP_DB_PATH", str(fx.mcp_db))
    monkeypatch.setattr(jobs, "cloud", lambda: True)
    lines = []
    result = cloud.run(reason="recompute", wait=0, require_remote=False, out=lines.append)
    assert result["status"] == "ok", [s.get("output_tail") for s in result["steps"]]
    assert all("rows_written" in s for s in result["steps"])
    again = cloud.run(reason="recompute", wait=0, require_remote=False, out=lines.append)
    assert sum(s["rows_written"] for s in again["steps"]) < 1000
    assert capsys.readouterr().out == ""


def test_a_failed_save_to_turso_stops_the_run(cloudenv, monkeypatch):
    """With local copies (mirror.py) a step's writes go to Turso after it; if
    that fails the copy is ahead of Turso, so no later step runs on it."""
    monkeypatch.setenv("HEALTH_CLOUD_COPIES", "1")
    monkeypatch.setattr(cloud, "open_copies", lambda out=print: True)
    monkeypatch.setattr(cloud.mirror, "close_mirrors", lambda flush=False: {})
    calls = []

    def flush():
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("refused")
    monkeypatch.setattr(cloud.mirror, "flush_mirrors", flush)
    result, lines = run()
    assert cloudenv["steps"] == ALL_STEPS[:2]
    assert result["status"] == "partial"
    assert [s["status"] for s in result["steps"]] == ["ok", "failed"]
    assert "saving to Turso failed: OperationalError" in "\n".join(lines)
