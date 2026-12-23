"""Sync and recompute jobs, recorded in the `sync_runs` table of health.db.

A sync job runs, in order:
  mcp_cache       health_dashboard daily-sync  (daily values, sleep, workouts into the daily cache)
  health_sync     health_dashboard sync   (intraday samples into health.db)
  daily_check, run_report, weekly_summary, run_scores   (derived tables)
each as its own process of this environment's Python. Each step ends its
output with `rows written: N`, stored in its step record as rows_written. (The step keeps the
name mcp_cache from when google-health-mcp filled that cache; it is stored in
sync_runs and shown by the API.) A recompute job
runs only the derived steps (after a confirmed alcohol or illness annotation
changed).

Single flight: every job holds data/.sync.lock, the same lock sync-on-access
(SessionStart hook, MCP auto-sync) uses, so at most one sync runs at a time
across the hook, the MCP and this backend. The job runs in a detached child
process (`python -m health_dashboard.core.jobs <run id>`), so it survives the
API or MCP server stopping; the child keeps the lock fresh while it works and
removes it at the end.

Paths come from the `paths` argument, or from the environment when it's left
out (config.get_paths); child processes get the same paths passed on.

Rules: reason "open" is skipped if the last successful sync finished under 15
minutes ago; "button" (and "mcp") always run. A sync started while another one
holds the lock is not run (status "busy", or the id of our own running job).
A recompute waits for the lock instead (status "queued").

In the cloud (health.db on Turso, see db.py) there is no lock file and no
child process: start_sync and start_recompute add a "queued" row and start
the GitHub Actions workflow sync.yml with its id (github.dispatch), and
`health cloud-sync` (cloud.py) runs the job there in one process. The lock is
then the sync_runs table itself: one row may be "running" with a heartbeat
newer than CLOUD_STALE. "open" skips there if the last sync is under 3 h old,
since a scheduled run comes every 3 h anyway. Times in sync_runs come from
config.local_now (HEALTH_TZ), so Vercel, Actions and the PC share one clock.
"""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

from .. import db, github, locks, procs
from ..config import append_log, child_env, get_paths, local_now
from ..writes import ROWS_WRITTEN

OPEN_MIN_INTERVAL = timedelta(minutes=15)
CLOUD_OPEN_MIN_INTERVAL = timedelta(hours=3)
CLOUD_STALE = 30 * 60         # a cloud run whose heartbeat is older has died (the workflow stops it at 25 min)
DISPATCH_TIMEOUT = 15 * 60    # a dispatched run GitHub hasn't started by then won't come
SYNC_WORKFLOW = "sync.yml"
STALE_LOCK = 30 * 60          # same as sync_on_access.py
HEARTBEAT = 60                # seconds between lock touches
RECOMPUTE_WAIT = 45 * 60      # how long a recompute waits for a running sync
QUEUED_ALIVE = 2 * 60         # a queued recompute not heard from for this long has died
STEP_TIMEOUT = 60 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY,
    reason TEXT NOT NULL,
    started TEXT NOT NULL,
    finished TEXT,
    status TEXT NOT NULL,
    error TEXT,
    origin TEXT,
    steps TEXT,
    heartbeat TEXT
);
"""

# step name -> arguments of `python -m health_dashboard`
STEP_ARGS = {
    "mcp_cache": ["daily-sync"],
    "health_sync": ["sync"],
    "daily_check": ["daily-check"],
    "run_report": ["run-report"],
    "weekly_summary": ["weekly-summary"],
    "run_scores": ["scores"],
}
SYNC_STEPS = ["mcp_cache", "health_sync"]
DERIVED_STEPS = ["daily_check", "run_report", "weekly_summary", "run_scores"]
# morning: `health morning` (push.py); scheduled: the every-3-h run of sync.yml
SYNC_REASONS = ("open", "button", "mcp", "morning", "scheduled")


def step_command(name):
    return procs.module_cmd("health_dashboard", *STEP_ARGS[name])


def now():
    """The clock sync_runs uses (config.local_now)."""
    return local_now()


def _now():
    return now().isoformat(timespec="seconds")


def _ago(seconds):
    return (now() - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def cloud():
    """True when health.db is on Turso: jobs run in GitHub Actions."""
    return db.is_remote("health")


def open_min_interval():
    return CLOUD_OPEN_MIN_INTERVAL if cloud() else OPEN_MIN_INTERVAL


def connect(paths=None):
    paths = paths or get_paths()
    conn = db.connect("health", path=paths.health_db)
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.executescript(SCHEMA)
    if "heartbeat" not in {r[1] for r in conn.execute("PRAGMA table_info(sync_runs)")}:
        conn.execute("ALTER TABLE sync_runs ADD COLUMN heartbeat TEXT")  # a queued job's last sign of life
    return conn


# ---------------------------------------------------------------- lock ----

def lock_held(paths=None, conn=None):
    """Whether a sync or recompute is running. In the cloud: a running row with
    a fresh heartbeat, or a queued one GitHub is about to start."""
    if not cloud():
        return locks.age((paths or get_paths()).sync_lock) < STALE_LOCK
    own = conn is None
    conn = conn or connect(paths)
    try:
        return _cloud_active(conn) is not None
    finally:
        if own:
            conn.close()


def _cloud_active(conn, reasons=None):
    """Id of the newest queued or live running cloud job (of `reasons`), or None."""
    sql = ("SELECT id FROM sync_runs WHERE (status = 'queued' OR (status = 'running' AND "
           "coalesce(heartbeat, started) >= ?))")
    args = [_ago(CLOUD_STALE)]
    if reasons:
        sql += f" AND reason IN ({', '.join('?' * len(reasons))})"
        args += list(reasons)
    row = conn.execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()
    return row[0] if row else None


def try_lock(paths):
    """Take .sync.lock (locks.take, shared with sync-on-access). True if we got it."""
    return locks.take(paths.sync_lock, STALE_LOCK)


def _heartbeat(paths, stop):
    while not stop.wait(HEARTBEAT):
        try:
            os.utime(paths.sync_lock)
        except FileNotFoundError:
            pass


# ------------------------------------------------------------- records ----

def _row(r):
    if r is None:
        return None
    keys = ("id", "reason", "started", "finished", "status", "error", "origin", "steps")
    d = dict(zip(keys, r))
    d["steps"] = json.loads(d["steps"] or "[]")
    return d


def get_run(conn, run_id, paths=None):
    _expire(conn, paths)
    return _row(conn.execute("SELECT id, reason, started, finished, status, error, origin, steps "
                             "FROM sync_runs WHERE id = ?", (run_id,)).fetchone())


def recent_runs(conn, limit=10, paths=None):
    _expire(conn, paths)
    return [_row(r) for r in conn.execute("SELECT id, reason, started, finished, status, error, origin, "
                                          "steps FROM sync_runs ORDER BY id DESC LIMIT ?", (limit,))]


def _expire(conn, paths=None):
    """A run still marked running while no lock is held, or queued while its
    waiting process has stopped beating, died with its process."""
    if cloud():
        conn.execute("UPDATE sync_runs SET status='interrupted', finished=?, error='the run stopped without "
                     "finishing' WHERE status = 'running' AND coalesce(heartbeat, started) < ?",
                     (_now(), _ago(CLOUD_STALE)))
        conn.execute("UPDATE sync_runs SET status='interrupted', finished=?, error='GitHub Actions did not start "
                     "the run' WHERE status = 'queued' AND coalesce(heartbeat, started) < ?",
                     (_now(), _ago(DISPATCH_TIMEOUT)))
        conn.commit()
        return
    conn.execute("UPDATE sync_runs SET status='interrupted', finished=?, error='never got the lock' "
                 "WHERE status = 'queued' AND coalesce(heartbeat, started) < ?",
                 (_now(), _ago(QUEUED_ALIVE)))
    if not lock_held(paths):
        conn.execute("UPDATE sync_runs SET status='interrupted', finished=?, error='process ended without "
                     "finishing' WHERE status = 'running'", (_now(),))
    conn.commit()


def last_successful_sync(conn):
    """Latest finish of a successful full sync (our sync_runs). The
    SessionStart hook's .last_sync stamp doesn't count: that run only does
    health_sync.py, so the daily cache and the scores would stay stale."""
    row = conn.execute(f"SELECT max(finished) FROM sync_runs WHERE status IN ('ok', 'partial') AND reason IN "
                       f"({', '.join('?' * len(SYNC_REASONS))})", SYNC_REASONS).fetchone()
    return datetime.fromisoformat(row[0]) if row and row[0] else None


def last_intraday_sync(paths=None):
    """mtime of .last_sync: the last health_sync.py run, from the hook or a full
    sync. None in the cloud, where only full syncs run."""
    if cloud():
        return None
    stamp = (paths or get_paths()).last_sync
    return datetime.fromtimestamp(stamp.stat().st_mtime) if stamp.exists() else None


def _insert(conn, reason, status, origin, error=None, finished=None):
    cur = conn.execute("INSERT INTO sync_runs (reason, started, finished, status, error, origin, steps) "
                       "VALUES (?, ?, ?, ?, ?, ?, '[]')", (reason, _now(), finished, status, error, origin))
    conn.commit()
    return cur.lastrowid


def _spawn(paths, run_id):
    # Background child with no console (pythonw on Windows, see procs.py); the
    # steps below get hidden windows too.
    procs.spawn(procs.module_cmd("health_dashboard.core.jobs", run_id, background=True), env=child_env(paths))


# --------------------------------------------------------------- start ----

def start_sync(reason, origin="api", paths=None):
    """Start a sync job. Returns the sync_runs row (status running, skipped
    or busy)."""
    if reason not in SYNC_REASONS:
        raise ValueError(f"reason must be one of {', '.join(SYNC_REASONS)}")
    paths = paths or get_paths()
    conn = connect(paths)
    try:
        _expire(conn, paths)
        if reason == "open":
            last, interval = last_successful_sync(conn), open_min_interval()
            if last and now() - last < interval:
                mins = (now() - last).total_seconds() / 60
                rid = _insert(conn, reason, "skipped", origin, finished=_now(),
                              error=f"last successful sync {mins:.0f} min ago "
                                    f"(< {interval.total_seconds() / 60:.0f} min)")
                return get_run(conn, rid, paths)
        if cloud():
            active = _cloud_active(conn, SYNC_REASONS)
            if active:
                run = get_run(conn, active, paths)
                run["note"] = "a sync is already running or about to start; this is its id"
                return run
            return _dispatch(conn, _insert(conn, reason, "queued", origin), reason)
        if not try_lock(paths):
            running = conn.execute("SELECT id FROM sync_runs WHERE status = 'running' AND reason IN "
                                   f"({', '.join('?' * len(SYNC_REASONS))}) ORDER BY id DESC LIMIT 1",
                                   SYNC_REASONS).fetchone()
            if running:
                run = get_run(conn, running[0], paths)
                run["note"] = "a sync is already running; this is its id"
                return run
            rid = _insert(conn, reason, "busy", origin, finished=_now(),
                          error="another sync (SessionStart hook / recompute / Takeout import) holds .sync.lock")
            return get_run(conn, rid, paths)
        try:
            rid = _insert(conn, reason, "running", origin)
            _spawn(paths, rid)
        except Exception:
            paths.sync_lock.unlink(missing_ok=True)
            raise
        return get_run(conn, rid, paths)
    finally:
        conn.close()


def start_recompute(origin="api", paths=None):
    """Queue a rerun of the derived scripts. Coalesces with one already queued."""
    paths = paths or get_paths()
    conn = connect(paths)
    try:
        _expire(conn, paths)
        queued = conn.execute("SELECT id FROM sync_runs WHERE reason='recompute' AND status='queued' "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        if queued:
            return get_run(conn, queued[0], paths)
        rid = _insert(conn, "recompute", "queued", origin)
        if cloud():
            return _dispatch(conn, rid, "recompute")
        _spawn(paths, rid)
        return get_run(conn, rid, paths)
    finally:
        conn.close()


def _dispatch(conn, run_id, reason):
    """Start sync.yml for queued row run_id; the row fails if GitHub refuses."""
    try:
        github.dispatch(SYNC_WORKFLOW, {"reason": reason, "run_id": str(run_id)})
    except github.GitHubError as e:
        conn.execute("UPDATE sync_runs SET status='failed', finished=?, error=? WHERE id=?",
                     (_now(), f"could not start the GitHub Actions run: {e}", run_id))
        conn.commit()
    return get_run(conn, run_id)


# ----------------------------------------------------------------- run ----

def _log(paths, text):
    append_log(paths.sync_log, text)


def rows_written(output):
    """The `rows written: N` a step prints at its end (writes.report), or None."""
    found = None
    for line in output.splitlines():
        if line.startswith(ROWS_WRITTEN) and line[len(ROWS_WRITTEN):].strip().isdigit():
            found = int(line[len(ROWS_WRITTEN):])
    return found


def _run_steps(paths, conn, run_id, steps):
    results, failed = [], []
    env = child_env(paths)
    for name in steps:
        t0 = time.time()
        step = {"name": name, "started": _now(), "status": "running"}
        results.append(step)
        conn.execute("UPDATE sync_runs SET steps = ? WHERE id = ?", (json.dumps(results), run_id))
        conn.commit()
        try:
            p = subprocess.run(step_command(name), env=env, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=STEP_TIMEOUT, **procs.hidden())
            code, out = p.returncode, (p.stdout or "") + (p.stderr or "")
        except Exception as e:  # timeout, missing exe
            code, out = -1, f"{type(e).__name__}: {e}"
        _log(paths, f"--- {name} (exit {code}) ---\n{out if name in ('mcp_cache', 'health_sync') or code else ''}")
        step.update(finished=_now(), seconds=round(time.time() - t0, 1), exit=code,
                    status="ok" if code == 0 else "failed")
        if (written := rows_written(out)) is not None:
            step["rows_written"] = written
        if code != 0:
            step["output_tail"] = out[-1500:]
            failed.append(name)
        elif name == "health_sync":
            paths.last_sync.touch()  # sync-on-access's 3 h skip sees this run too
        conn.execute("UPDATE sync_runs SET steps = ? WHERE id = ?", (json.dumps(results), run_id))
        conn.commit()
    return failed


def run_job(run_id, paths=None):
    """Body of the detached child process."""
    paths = paths or get_paths()
    conn = connect(paths)
    run = get_run(conn, run_id, paths)
    if run is None:
        return
    if run["reason"] == "recompute":
        deadline = time.time() + RECOMPUTE_WAIT
        while not try_lock(paths):
            conn.execute("UPDATE sync_runs SET heartbeat=? WHERE id=?", (_now(), run_id))
            conn.commit()
            if time.time() > deadline:
                conn.execute("UPDATE sync_runs SET status='failed', finished=?, error=? WHERE id=?",
                             (_now(), "timed out waiting for .sync.lock", run_id))
                conn.commit()
                return
            time.sleep(5)
        conn.execute("UPDATE sync_runs SET status='running', started=? WHERE id=?", (_now(), run_id))
        conn.commit()
        steps = DERIVED_STEPS
    else:
        steps = SYNC_STEPS + DERIVED_STEPS
    stop = threading.Event()
    threading.Thread(target=_heartbeat, args=(paths, stop), daemon=True).start()
    try:
        _log(paths, f"\n=== {datetime.now():%Y-%m-%d %H:%M:%S} backend job #{run_id} ({run['reason']}, "
                    f"{run['origin']}) ===\n")
        failed = _run_steps(paths, conn, run_id, steps)
        if not failed:
            status, error = "ok", None
        elif len(failed) == len(steps):
            status, error = "failed", "all steps failed"
        else:
            status, error = "partial", "failed: " + ", ".join(failed)
        conn.execute("UPDATE sync_runs SET status=?, error=?, finished=? WHERE id=?",
                     (status, error, _now(), run_id))
        conn.commit()
        _log(paths, f"=== job #{run_id} {status}{': ' + error if error else ''} ===\n")
    except Exception as e:
        conn.execute("UPDATE sync_runs SET status='failed', error=?, finished=? WHERE id=?",
                     (f"{type(e).__name__}: {e}", _now(), run_id))
        conn.commit()
        raise
    finally:
        stop.set()
        paths.sync_lock.unlink(missing_ok=True)
        conn.close()


if __name__ == "__main__":
    run_job(int(sys.argv[1]))
