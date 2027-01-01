"""Is the user asleep, as far as the synced data shows, and is last night over?

A sync in the middle of the night brings a sleep session that ends where the
watch's data ends, so at 05:00 the night looks short. This tells such a
half-finished night from a finished one. Everything is judged at the newest
heart rate sample (`as_of`), not at the current time: the watch uploads now
and then, so the data can be hours old.

The night is over once something after the session's end shows it: steps, a
heart rate clearly above the sleeping one, or hours of newer data. The limits
come from 127 real nights (Aug to Dec 2026): in the first 20 minutes after the
final wake-up the heart rate was 10 bpm or more above the last hour of sleep in
85 % of them, while the same jump in the middle of sleep is under 1 %. Nights
without that jump are caught by the steps or by the hours of data.
"""

import sqlite3
from datetime import datetime, timedelta, timezone
from statistics import mean, median

MIN = 60
WAKE_HR = 10            # bpm above the sleeping heart rate: awake
SLEEP_HR = 3            # at most this much above it: like asleep
WAKE_STEPS = 20         # steps after the session's end: up
SETTLED = 60 * MIN      # data this long after the session's end: Google would have extended it
FINAL = 180 * MIN       # data this long after it: the session won't change any more
QUIET = 45 * MIN        # still and at the sleeping heart rate this long: asleep
EARLIEST_WAKE = 5       # up before 05:00 is a break in the night, not its end
NIGHT_HOURS = (22, 9)   # without a sleep session, only guess "asleep" between these hours


def _epoch(ts):
    return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())


def _rows(conn, sql, args):
    try:
        return [tuple(r) for r in conn.execute(sql, args)]
    except sqlite3.OperationalError:  # table not built yet
        return []


def _bpm(db, lo, hi):
    return [b for (b,) in _rows(db.h, "SELECT bpm FROM hr_samples WHERE t >= ? AND t < ? AND source = ?",
                                (lo, hi, db.watch))]


def _steps(db, lo, hi):
    rows = _rows(db.h, "SELECT sum(steps) FROM steps_minute WHERE t_start >= ? AND t_start < ? AND source = ?",
                 (lo, hi, db.watch))
    return (rows[0][0] or 0) if rows else 0


def _wake_date(moment):
    """The night a local moment belongs to: named by the morning it ends."""
    return (moment + timedelta(hours=6)).date().isoformat()


def current(db, now=None):
    """The sleep state at the newest watch data; see schemas.SleepState."""
    now = int((now or datetime.now(timezone.utc)).timestamp())
    newest = _rows(db.h, "SELECT t, utc_offset FROM hr_samples WHERE source = ? AND t <= ? ORDER BY t DESC LIMIT 1",
                   (db.watch, now))
    if not newest:
        return _state("unknown", reason="no heart rate data from the watch yet")
    last, offset = newest[0]
    zone = timezone(timedelta(seconds=offset or 0))

    def local(t):
        return datetime.fromtimestamp(t, zone)

    since = (local(last) - timedelta(days=2)).date().isoformat()
    sessions = [(_epoch(s), _epoch(e), d) for d, s, e in _rows(
        db.m, "SELECT date, start_time, end_time FROM sleep_sessions WHERE date >= ?", (since,)) if s and e]
    base = {"as_of": local(last).isoformat(timespec="minutes"), "data_age_min": max(0, now - last) // MIN}
    if not sessions:
        return _state("unknown", **base, reason="no sleep recorded in the last two days")

    start, end, date = max(sessions, key=lambda s: s[1])
    nap = 10 <= local(start).hour < 20
    if not nap:  # a night can come in pieces: asleep since the first one
        start = min(s for s, _, d in sessions if d == date and not 10 <= local(s).hour < 20)
    gap = last - end
    sleeping = median(_bpm(db, end - 60 * MIN, end) or [0])

    def quiet(lo):
        """Still and at the sleeping heart rate from `lo` to the newest data."""
        hr = _bpm(db, lo, last + 1)
        return bool(hr and sleeping and mean(hr) <= sleeping + SLEEP_HR and _steps(db, lo, last + 1) < WAKE_STEPS)

    def asleep(reason, since_t, confidence="high"):
        incomplete = [] if nap and since_t == start else [_wake_date(local(last))]
        # a night synced before midnight is still filed under the day that is ending
        if incomplete and since_t == start and date not in incomplete:
            incomplete.append(date)
        return _state("asleep", **base, confidence=confidence, reason=reason, incomplete=incomplete,
                      asleep_since=local(since_t).isoformat(timespec="minutes"),
                      night=incomplete[0] if incomplete else date)

    first_hour = min(last + 1, end + SETTLED)
    after = _bpm(db, end, min(last + 1, end + 20 * MIN))
    lift = mean(after) - sleeping if after and sleeping and gap >= 10 * MIN else 0
    got_up = gap > 0 and (_steps(db, end, first_hour) >= WAKE_STEPS or lift >= WAKE_HR)

    if not got_up and gap < SETTLED:
        return asleep("the recorded sleep runs up to the newest watch data, with no steps and no rise in "
                      "heart rate after it", start)
    if not got_up and gap < FINAL and quiet(end):
        return asleep("no steps since the recorded sleep, and the heart rate is still at its sleeping level", start)
    hour = local(last).hour
    if (hour >= NIGHT_HOURS[0] or hour < NIGHT_HOURS[1]) and gap >= QUIET and quiet(last - QUIET):
        return asleep("no sleep recorded for this yet, but no steps and a sleeping heart rate for the last "
                      "45 minutes", last - QUIET, "low")

    incomplete = []
    if not nap and (hour < EARLIEST_WAKE and date == local(last).date().isoformat()):
        incomplete = [date]
    elif not nap and not got_up and gap < FINAL and mean(_bpm(db, end, first_hour) or [0]) <= sleeping + SLEEP_HR:
        incomplete = [date]  # up now, but slept on after the recorded end: Google hasn't caught up
    return _state("awake", **base, confidence="high", incomplete=incomplete, night=date,
                  reason="steps or a waking heart rate after the recorded sleep" if got_up
                  else "newer watch data without sleep")


def _state(state, reason, as_of=None, data_age_min=None, confidence=None, asleep_since=None, night=None,
           incomplete=()):
    out = {"state": state, "as_of": as_of, "data_age_min": data_age_min, "confidence": confidence,
           "asleep_since": asleep_since, "night": night, "night_complete": not incomplete if night else None,
           "incomplete_nights": list(incomplete), "reason": reason, "note": None}
    if incomplete:
        out["note"] = (
            f"The night {night} is not finished in the data (synced up to {as_of[11:16]}"
            + (", while asleep" if state == "asleep" else "") + "). Its sleep time, Sleep Performance and Recovery "
            "cover only part of the night and will change: do not call it a short or bad night.")
        if (data_age_min or 0) >= 30:
            out["note"] += (f" The newest watch data is {data_age_min} minutes old, so they may be awake by now; "
                            "sync again for the full night.")
    return out


def for_day(db, day):
    """The state if it can say something about local date `day` (the last two
    days), else None: older nights are always finished."""
    from ..config import local_now
    return current(db) if (local_now().date() - day).days <= 1 else None


def is_incomplete(state, night):
    return bool(state) and night in state["incomplete_nights"]
