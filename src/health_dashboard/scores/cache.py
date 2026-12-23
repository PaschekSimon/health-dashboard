"""Incremental cache of the raw-data aggregates the scores need, in health.db.

Re-reading every heart-rate sample (one every ~2 s since the watch's first
day) was most of `health scores`' time, and it grows with every day of data. This
keeps three aggregates per UTC day and rebuilds only the days whose raw rows
changed:

  score_minute_hr      per-minute median HR (>= 10 samples) + UTC offset of its
                       first sample, exactly what scores.common.minute_hr built
  score_hr_day_counts  watch HR samples per (UTC day, local date)
  score_steps_day      watch steps per (UTC day, local date)

SQLite triggers on hr_samples and steps_minute put the UTC day of every
inserted, updated or deleted row into score_dirty_days, whoever writes it
(health sync, a backfill, a manual fix). refresh() rebuilds those days and
clears the marks, writing only the cached rows that differ (a day that got a
few new minutes writes those minutes). Everything is rebuilt from scratch when the cache is new,
its version or the watch changed, a trigger is missing, or with full=True.

The scores themselves still run over the whole history from these
aggregates: rolling baselines, the sleep-debt chain and a few whole-history
values (the Recovery fallback spread, the first nights' calm thresholds) let
one changed day move later days, and that pass takes well under a second.
So the results are the same as a full recompute by construction.
"""

import statistics
from datetime import date

from ..analysis import baseline as bl
from ..writes import upsert_changed

VERSION = "2"  # 2: triggers that work under an upsert
DAY = 86400

SCHEMA = [
    "CREATE TABLE IF NOT EXISTS score_cache_meta (key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS score_dirty_days (tbl TEXT NOT NULL, day INTEGER NOT NULL, "
    "PRIMARY KEY (tbl, day)) WITHOUT ROWID",
    # bpm has no declared type, so a median keeps its Python type (int or float)
    "CREATE TABLE IF NOT EXISTS score_minute_hr (minute INTEGER PRIMARY KEY, bpm, utc_offset)",
    "CREATE TABLE IF NOT EXISTS score_hr_day_counts (utc_day INTEGER NOT NULL, local_date TEXT, "
    "n INTEGER NOT NULL, PRIMARY KEY (utc_day, local_date))",
    "CREATE TABLE IF NOT EXISTS score_steps_day (utc_day INTEGER NOT NULL, local_date TEXT NOT NULL, "
    "steps INTEGER NOT NULL, PRIMARY KEY (utc_day, local_date)) WITHOUT ROWID",
]

# (raw table, time column, dirty-mark name)
SOURCES = (("hr_samples", "t", "hr"), ("steps_minute", "t_start", "steps"))


def _triggers(table, col, name):
    """CREATE TRIGGER statements that mark the UTC day of every changed row."""
    # Not INSERT OR IGNORE: under an outer INSERT ... ON CONFLICT (the sync's
    # upsert) SQLite applies the outer statement's conflict policy to the
    # trigger's insert as well, so a repeated mark would abort the sync.
    def mark(row):
        day = f"{row}.{col} / {DAY}"
        return (f"INSERT INTO score_dirty_days SELECT '{name}', {day} WHERE NOT EXISTS "
                f"(SELECT 1 FROM score_dirty_days WHERE tbl = '{name}' AND day = {day});")
    return [f"CREATE TRIGGER IF NOT EXISTS score_dirty_{name}_ins AFTER INSERT ON {table} BEGIN {mark('NEW')} END",
            f"CREATE TRIGGER IF NOT EXISTS score_dirty_{name}_del AFTER DELETE ON {table} BEGIN {mark('OLD')} END",
            f"CREATE TRIGGER IF NOT EXISTS score_dirty_{name}_upd AFTER UPDATE ON {table} "
            f"BEGIN {mark('NEW')} {mark('OLD')} END"]


TRIGGERS = [f"score_dirty_{n}_{k}" for _, _, n in SOURCES for k in ("ins", "del", "upd")]


def upgrade_triggers(health):
    """Replace version-1 triggers (INSERT OR IGNORE, which aborts under the
    sync's upsert) with the current ones, keeping the dirty marks. The sync
    calls this before it writes; refresh() then rebuilds once for the new
    version, which costs reads but almost no writes."""
    old = [n for n, sql in health.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
           if n in TRIGGERS and "INSERT OR IGNORE" in sql]
    if not old:
        return False
    for name in old:
        health.execute(f"DROP TRIGGER {name}")
    for table, col, name in SOURCES:
        for stmt in _triggers(table, col, name):
            health.execute(stmt)
    health.commit()
    return True


def _meta(health):
    return dict(health.execute("SELECT key, value FROM score_cache_meta"))


def _needs_rebuild(health, watch):
    have = {r[0] for r in health.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    m = _meta(health)
    return (m.get("version") != VERSION or m.get("watch") != watch or m.get("complete") != "1"
            or not set(TRIGGERS) <= have)


def _raw_tables_exist(health):
    names = {r[0] for r in health.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return all(t in names for t, _, _ in SOURCES)


def _replace(health, table, key, where, args, rows):
    """Make the rows of `table` matching `where` equal `rows` (tuples in table
    column order, `key` their first len(key) values), writing only the
    differences: a re-read day is mostly unchanged. A key may hold NULL (a
    sample without a UTC offset has no local date), which ON CONFLICT never
    matches, so such rows are deleted and inserted instead."""
    k = len(key)
    old = {tuple(r) for r in health.execute(f"SELECT * FROM {table} WHERE {where}", args)}
    new = {tuple(r) for r in rows}
    if old == new:
        return
    new_keys = {r[:k] for r in new}
    changed = new - old
    gone = {r[:k] for r in old if r[:k] not in new_keys}
    gone |= {r[:k] for r in changed if None in r[:k]}
    if gone:
        health.executemany(f"DELETE FROM {table} WHERE {where} AND "
                           + " AND ".join(f"{c} IS ?" for c in key), [(*args, *g) for g in gone])
    nulls = [r for r in changed if None in r[:k]]
    if nulls:
        health.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(nulls[0]))})", nulls)
    upsert_changed(health, table, [r for r in changed if None not in r[:k]])


def _rebuild_hr_day(health, watch, day):
    t0, t1 = day * DAY, (day + 1) * DAY
    # same grouping as the old full scan of minute_hr: consecutive samples of
    # one minute, in time order; a UTC day holds whole minutes
    rows, cur, vals, off = [], None, [], 0
    for t, o, bpm in health.execute("SELECT t, utc_offset, bpm FROM hr_samples WHERE source = ? "
                                    "AND t >= ? AND t < ? ORDER BY t", (watch, t0, t1)):
        m = t // 60
        if m != cur:
            if cur is not None and len(vals) >= 10:
                rows.append((cur, statistics.median(vals), off))
            cur, vals, off = m, [], o
        vals.append(bpm)
    if cur is not None and len(vals) >= 10:
        rows.append((cur, statistics.median(vals), off))
    _replace(health, "score_minute_hr", ["minute"], "minute >= ? AND minute < ?", (t0 // 60, t1 // 60), rows)
    counts = health.execute("SELECT ?, date(t + utc_offset, 'unixepoch'), count(*) FROM hr_samples "
                            "WHERE source = ? AND t >= ? AND t < ? GROUP BY 2", (day, watch, t0, t1)).fetchall()
    _replace(health, "score_hr_day_counts", ["utc_day", "local_date"], "utc_day = ?", (day,), counts)


def _rebuild_steps_day(health, watch, day):
    t0, t1 = day * DAY, (day + 1) * DAY
    steps = {}
    for t, off, n in health.execute("SELECT t_start, utc_offset, steps FROM steps_minute WHERE source = ? "
                                    "AND t_start >= ? AND t_start < ?", (watch, t0, t1)):
        d = bl.local_date(t, off)
        steps[d] = steps.get(d, 0) + n
    _replace(health, "score_steps_day", ["utc_day", "local_date"], "utc_day = ?", (day,),
             [(day, d.isoformat(), n) for d, n in steps.items()])


REBUILD = {"hr": _rebuild_hr_day, "steps": _rebuild_steps_day}


def refresh(health, watch, full=False):
    """Bring the cache for `watch` (data source name) up to date. Returns {"rebuilt": "full" | "incremental",
    "days": {name: n}} for the log. One IMMEDIATE transaction, so no writer
    can slip rows in between the rebuild and the trigger install."""
    health.commit()
    health.execute("BEGIN IMMEDIATE")
    try:
        if not _raw_tables_exist(health):  # no sync yet: nothing to cache
            health.rollback()
            return {"rebuilt": None, "days": {}}
        for stmt in SCHEMA:
            health.execute(stmt)
        rebuild = full or _needs_rebuild(health, watch)
        if rebuild:
            # Every day with raw or cached rows gets rebuilt; days whose result
            # matches the cache cost no writes, days with no raw rows left are emptied.
            for name in TRIGGERS:   # an older version's triggers are replaced
                health.execute(f"DROP TRIGGER IF EXISTS {name}")
            for table, col, name in SOURCES:
                for stmt in _triggers(table, col, name):
                    health.execute(stmt)
            cached = {"hr": "SELECT minute * 60 / 86400 FROM score_minute_hr UNION SELECT utc_day FROM score_hr_day_counts",
                      "steps": "SELECT utc_day FROM score_steps_day"}
            for table, col, name in SOURCES:
                days = health.execute(f"SELECT DISTINCT {col} / {DAY} FROM {table} WHERE source = ? UNION "
                                      + cached[name], (watch,)).fetchall()
                health.executemany("INSERT OR IGNORE INTO score_dirty_days VALUES (?, ?)",
                                   [(name, d) for (d,) in days])
        done = {}
        for _, _, name in SOURCES:
            days = [d for (d,) in health.execute("SELECT day FROM score_dirty_days WHERE tbl = ? ORDER BY day",
                                                 (name,))]
            for d in days:
                REBUILD[name](health, watch, d)
            health.execute("DELETE FROM score_dirty_days WHERE tbl = ?", (name,))
            done[name] = len(days)
        upsert_changed(health, "score_cache_meta", [("version", VERSION), ("watch", watch), ("complete", "1")])
        health.commit()
    except BaseException:
        health.rollback()
        raise
    return {"rebuilt": "full" if rebuild else "incremental", "days": done}


def minute_hr(health):
    """{utc_minute: (median_bpm, utc_offset)}, in minute order."""
    return {m: (b, o) for m, b, o in health.execute("SELECT minute, bpm, utc_offset FROM score_minute_hr "
                                                    "ORDER BY minute")}


def hr_sample_counts(health):
    """{local date ISO (or None): watch HR samples that day}."""
    return dict(health.execute("SELECT local_date, sum(n) FROM score_hr_day_counts GROUP BY local_date"))


def watch_steps_by_day(health):
    """{local date: watch steps}."""
    out = {}
    for d, n in health.execute("SELECT local_date, steps FROM score_steps_day ORDER BY utc_day, local_date"):
        d = date.fromisoformat(d)
        out[d] = out.get(d, 0) + n
    return out
