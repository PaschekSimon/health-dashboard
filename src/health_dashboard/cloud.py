"""The whole sync in one process, for GitHub Actions (.github/workflows/sync.yml):

    health cloud-sync [--reason R] [--run-id N] [--wait S] [--allow-empty]

Runs the same steps as a backend job (core/jobs.py: daily cache, intraday
samples, then the derived tables), each by calling its command's main() here
instead of in a child process, against the Turso databases (db.py). The lock
is the sync_runs table: the run makes its row the one "running" row, and
touches its heartbeat at every step; another run waits up to --wait seconds
for it, then gives up as "busy".

--run-id is the queued row the app made when it started the workflow (Sync
button, sync on open, a recompute; jobs.start_sync). A scheduled run makes its
own row (reason "scheduled"). A finished run also closes the rows queued
before it started (their runs would only repeat it); a run that finds its row
closed that way stops at once.

With HEALTH_CLOUD_COPIES=1 the steps run on local copies of both databases
(mirror.py): over the network every statement is a ~0.3 s round trip from
the runner to Turso, which makes a run ~9 minutes; with copies it is ~1.5 min.
OFF by default: each download is a full ~370 MB embedded-replica sync, and
Turso's free plan allows 3 GB of syncs a month, so 8 runs a day would get
the databases blocked within a day.

The Actions log is public, so this prints counts only: per step its status,
seconds and rows written. What the steps print (values, tracebacks) is kept,
for a failed step, in its sync_runs record (output_tail), which only the app
shows.

Until the cloud databases hold the data (the switch-over uploads it), runs
are skipped without an error: when TURSO_HEALTH_URL / TURSO_CACHE_URL aren't
set, or health.db there has no heart-rate samples (--allow-empty runs anyway,
for a fresh setup).
"""

import argparse
import contextlib
import importlib
import io
import json
import os
import logging
import sys
import time
import traceback

from . import cli, db, hrana, mirror
from .core import jobs

POLL = 10        # seconds between tries for the lock
TAIL = 1500      # characters of a failed step's output kept in sync_runs
DONE = ("ok", "partial", "failed", "skipped", "busy")


class _Stderr:
    """Whatever sys.stderr is right now: inside a step, the step's buffer."""

    def write(self, text):
        return sys.stderr.write(text)

    def flush(self):
        sys.stderr.flush()


def quiet_logging():
    """Send log records to the current sys.stderr, so a step's logs (google.sync
    logs every request) land in its buffer, not the public log."""
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(logging.StreamHandler(_Stderr()))
    root.setLevel(logging.INFO)


# --------------------------------------------------------------- guards ----

def has_data():
    """True when health.db holds heart-rate samples (the uploaded history)."""
    conn = db.connect("health", readonly=True)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'hr_samples'").fetchone():
            return False
        return conn.execute("SELECT 1 FROM hr_samples LIMIT 1").fetchone() is not None
    finally:
        conn.close()


def not_ready(allow_empty=False, require_remote=True):
    """Why this run shouldn't touch the databases, or None when it may."""
    if require_remote and not (db.is_remote("health") and db.is_remote("cache")):
        return "Turso is not set up here (TURSO_HEALTH_URL and TURSO_CACHE_URL)"
    if not allow_empty and not has_data():
        return "the cloud database holds no health data yet (it is uploaded when switching over)"
    return None


def _close_row(run_id, status, error):
    """Mark the app's queued row, if the database has sync_runs at all."""
    try:
        conn = db.connect("health")
        try:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sync_runs'").fetchone():
                conn.execute("UPDATE sync_runs SET status=?, finished=?, error=? WHERE id=? AND status='queued'",
                             (status, jobs._now(), error, run_id))
                conn.commit()
        finally:
            conn.close()
    except Exception as e:  # the skip itself is the answer; say only what kind of error
        print(f"could not mark run #{run_id} ({type(e).__name__})")


# ----------------------------------------------------------------- lock ----

def _free():
    return ("NOT EXISTS (SELECT 1 FROM sync_runs WHERE status = 'running' AND "
            "coalesce(heartbeat, started) >= ?)", jobs._ago(jobs.CLOUD_STALE))


def claim(conn, reason, origin, run_id=None):
    """Take the lock: make our row the running one, in one statement so two
    runs can't both get it. Returns the row's id, or None if another run holds
    the lock. With run_id, takes over that queued (or timed-out) row."""
    now = jobs._now()
    free, cutoff = _free()
    if run_id is not None and conn.execute("SELECT 1 FROM sync_runs WHERE id = ?", (run_id,)).fetchone():
        cur = conn.execute(f"UPDATE sync_runs SET status='running', started=?, heartbeat=?, finished=NULL, "
                           f"error=NULL WHERE id=? AND status IN ('queued', 'interrupted') AND {free}",
                           (now, now, run_id, cutoff))
        conn.commit()
        return run_id if cur.rowcount == 1 else None
    cur = conn.execute(f"INSERT INTO sync_runs (reason, started, status, origin, steps, heartbeat) "
                       f"SELECT ?, ?, 'running', ?, '[]', ? WHERE {free}", (reason, now, origin, now, cutoff))
    conn.commit()
    return cur.lastrowid if cur.rowcount == 1 else None


def _save(conn, run_id, steps):
    conn.execute("UPDATE sync_runs SET steps=?, heartbeat=? WHERE id=?", (json.dumps(steps), jobs._now(), run_id))
    conn.commit()  # nothing stays unsaved while a step runs (Turso drops idle connections)


# ---------------------------------------------------------------- steps ----

def step_main(name):
    """(module, argv) of a job step, from the same table the backend jobs use."""
    command, *argv = jobs.STEP_ARGS[name]
    return f"health_dashboard.{cli.COMMANDS[command]}", argv


def call_step(name):
    """Run one step here. Returns (exit code, its output, exception name or None)."""
    module, argv = step_main(name)
    buf, error = io.StringIO(), None
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            result = importlib.import_module(module).main(list(argv))
            code = result if isinstance(result, int) else 0
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except Exception as e:
            code, error = 1, type(e).__name__
            traceback.print_exc(file=buf)
    return code, buf.getvalue(), error


def run_steps(conn, run_id, steps, out=print, flush=None):
    """Run `steps` in order. With `flush` (the local copies' mirror.flush_mirrors),
    each step's writes are sent to Turso after it; if that fails the step
    counts as failed and the rest don't run, as the copy is then ahead of Turso."""
    results, failed = [], []
    for name in steps:
        t0, read0 = time.time(), hrana.usage["rows_read"]
        step = {"name": name, "started": jobs._now(), "status": "running"}
        results.append(step)
        _save(conn, run_id, results)
        code, output, error = call_step(name)
        stop = False
        if flush is not None:
            try:
                flush()
            except Exception as e:  # noqa: BLE001 - the kind only, as everywhere in this log
                code, error, stop = code or 1, f"saving to Turso failed: {type(e).__name__}", True
                output += f"\n{error}\n"
        step.update(finished=jobs._now(), seconds=round(time.time() - t0, 1), exit=code,
                    status="ok" if code == 0 else "failed")
        written = jobs.rows_written(output)
        if written is not None:
            step["rows_written"] = written
        read = hrana.usage["rows_read"] - read0   # Turso's count (0 on local files)
        if hrana.TRACE:
            for k, (n, c) in sorted(hrana.TRACE.items(), key=lambda kv: -kv[1][0])[:12]:
                out(f"      {n:>9,} {c:>5}x  {k}")
            hrana.TRACE.clear()
        if code != 0:
            step["output_tail"] = output[-TAIL:]
            failed.append(name)
        _save(conn, run_id, results)
        out(f"  {name:<15} {step['status']:<7} {step['seconds']:6.1f} s"
            + (f"   rows written {written}" if written is not None else "")
            + (f"   rows read {read:,}" if read else "")
            + (f"   ({error or f'exit {code}'})" if code else ""))
        if stop:
            failed.extend(steps[len(results):])
            break
    return failed


# ------------------------------------------------------------------ run ----

def open_copies(out=print):
    """Download the databases for the steps (mirror.py). False, and the steps
    run straight on Turso (slow but working), if that fails."""
    if not (db.is_remote("health") and db.is_remote("cache")):
        return False
    t0 = time.time()
    try:
        took = mirror.open_mirrors()
    except Exception as e:  # only the kind: the message could show a URL
        out(f"  local copies failed ({type(e).__name__}): the steps run on Turso directly")
        return False
    out(f"  local copies    ok     {time.time() - t0:6.1f} s   "
        + ", ".join(f"{w} {s:.1f} s" for w, s in took.items()))
    return True


def run(reason="scheduled", origin="actions", run_id=None, wait=300, allow_empty=False, require_remote=True,
        out=print, use_mirrors=None):
    """One cloud job. Returns its sync_runs row (or a stand-in when skipped
    before touching the database)."""
    problem = not_ready(allow_empty, require_remote)
    if problem:
        out(f"skipped: {problem}")
        if run_id is not None:
            _close_row(run_id, "skipped", problem)
        return {"id": run_id, "reason": reason, "status": "skipped", "error": problem, "steps": []}
    conn = jobs.connect()
    try:
        jobs._expire(conn)
        if run_id is not None:
            row = jobs.get_run(conn, run_id)
            if row and row["status"] in DONE:
                out(f"run #{run_id} is already {row['status']}: nothing to do")
                return row
        deadline = time.time() + wait
        while (rid := claim(conn, reason, origin, run_id)) is None:
            if time.time() >= deadline:
                error = "another sync held the lock"
                if run_id is not None and jobs.get_run(conn, run_id):
                    conn.execute("UPDATE sync_runs SET status='busy', finished=?, error=? WHERE id=?",
                                 (jobs._now(), error, run_id))
                    conn.commit()
                    rid = run_id
                else:
                    rid = jobs._insert(conn, reason, "busy", origin, error=error, finished=jobs._now())
                out(f"busy: {error} for {wait} s")
                return jobs.get_run(conn, rid)
            if run_id is not None:
                conn.execute("UPDATE sync_runs SET heartbeat=? WHERE id=? AND status='queued'", (jobs._now(), run_id))
                conn.commit()
            time.sleep(POLL)
        started = jobs.get_run(conn, rid)["started"]
        steps = jobs.DERIVED_STEPS if reason == "recompute" else jobs.SYNC_STEPS + jobs.DERIVED_STEPS
        out(f"run #{rid} ({reason}): {len(steps)} steps")
        try:
            if use_mirrors is None:
                use_mirrors = os.environ.get("HEALTH_CLOUD_COPIES") == "1"
            local = open_copies(out) if use_mirrors else False
            try:
                failed = run_steps(conn, rid, steps, out, flush=mirror.flush_mirrors if local else None)
            finally:
                if local:
                    sent = mirror.close_mirrors()
                    out("  sent to Turso: " + ", ".join(f"{w} {n} statements in {r} requests"
                                                        for w, (n, r) in sent.items()))
        except BaseException as e:
            conn.execute("UPDATE sync_runs SET status='failed', error=?, finished=? WHERE id=?",
                         (f"{type(e).__name__}: {e}", jobs._now(), rid))
            conn.commit()
            raise
        if not failed:
            status, error = "ok", None
        elif len(failed) == len(steps):
            status, error = "failed", "all steps failed"
        else:
            status, error = "partial", "failed: " + ", ".join(failed)
        conn.execute("UPDATE sync_runs SET status=?, error=?, finished=?, heartbeat=? WHERE id=?",
                     (status, error, jobs._now(), jobs._now(), rid))
        # Jobs asked for before this one started are done by it: a sync covers
        # syncs and recomputes, a recompute only recomputes.
        covers = ("recompute",) if reason == "recompute" else (*jobs.SYNC_REASONS, "recompute")
        conn.execute(f"UPDATE sync_runs SET status=?, finished=?, error=? WHERE status = 'queued' AND id != ? "
                     f"AND started <= ? AND reason IN ({', '.join('?' * len(covers))})",
                     (status, jobs._now(), f"done by run #{rid}" + (f" ({error})" if error else ""), rid, started,
                      *covers))
        conn.commit()
        out(f"run #{rid} {status}" + (f": {error}" if error else ""))
        return jobs.get_run(conn, rid)
    finally:
        conn.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--reason", default="scheduled", choices=[*jobs.SYNC_REASONS, "recompute"])
    ap.add_argument("--run-id", default="", help="the queued sync_runs row to run (from the app's dispatch)")
    ap.add_argument("--wait", type=int, default=300, help="seconds to wait for a running sync (default 300)")
    ap.add_argument("--allow-empty", action="store_true", help="run even if the database holds no data yet")
    args = ap.parse_args(argv)
    run_id = int(args.run_id) if args.run_id.strip() else None
    quiet_logging()
    try:
        result = run(args.reason, origin="actions", run_id=run_id, wait=args.wait, allow_empty=args.allow_empty)
    except Exception as e:
        # Neither message nor traceback: either could show values or secrets.
        print(f"cloud sync failed ({type(e).__name__})")
        return 1
    return 1 if result["status"] in ("failed", "partial") else 0


if __name__ == "__main__":
    sys.exit(main())
