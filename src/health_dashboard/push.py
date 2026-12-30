"""Web push for the morning check-in: on a morning whose night is flagged
(AMBER/RED) or that follows a night logged as illness, your phone gets one
notification that opens the Dashboard's check-in card.

    health morning [--force] [--dry-run] [--window 7-12]
                                           sync if last night isn't in yet, then push if needed
    health morning --test                  send a test notification now

Meant for a scheduled task that runs every hour in the morning (e.g. 7:00 to
12:00). Each run does nothing once today's push went out, and waits for the
next run while last night's sleep isn't synced yet, so the push comes soon
after the watch has synced your night, whenever you woke up.

In the cloud, .github/workflows/morning.yml runs it every hour from 05:00 to
11:00 UTC with --window 7-12: the run only works between 7:00 and 12:00 in
HEALTH_TZ (Europe/Vienna), whatever the season, and runs the sync itself in
the same process (cloud.py) instead of starting a backend job.

Browsers subscribe through the app (Long-term tab, "Morning check-in"), which
needs the app on HTTPS (for example `tailscale serve`) or on localhost. The
VAPID key pair comes from VAPID_PRIVATE_KEY (the PEM text) when that is set,
otherwise it is made on first use and kept in data/push_vapid.pem; the push
itself goes through the browser's push service (Google's for Chrome on
Android), so the machine needs normal internet access but no open port.
"""

import argparse
import base64
import json
import os
import time
from urllib.parse import urlsplit

from . import db
from .config import get_paths, local_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint TEXT PRIMARY KEY,
    subscription TEXT NOT NULL,   -- the browser's PushSubscription JSON
    user_agent TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS push_sent (
    day TEXT PRIMARY KEY,         -- one morning push per day at most
    mode TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    delivered INTEGER NOT NULL
);
"""
SUBJECT = "mailto:noreply@health-dashboard.invalid"  # VAPID contact; push services don't mail it
SYNC_WAIT = 20 * 60
CLOUD_LOCK_WAIT = 10 * 60   # a scheduled sync may be running when the morning run starts


def _now():
    return local_now().isoformat(timespec="seconds")


def connect(paths=None):
    paths = paths or get_paths()
    conn = db.connect("health", path=paths.health_db)
    conn.executescript(SCHEMA)
    return conn


# ---------------------------------------------------------------- keys ----

def _key_file(paths):
    return paths.data / "push_vapid.pem"


def _env_key():
    """VAPID_PRIVATE_KEY as a Vapid, or None when unset. PEM text (newlines may
    come escaped as \\n from a one-line secret), or the raw/DER key in base64url."""
    from py_vapid import Vapid
    text = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    if not text:
        return None
    text = text.replace("\\n", "\n")
    try:
        return Vapid.from_pem(text.encode()) if "-----BEGIN" in text else Vapid.from_string(text)
    except Exception as e:
        # The message would quote the key; say only what is wrong.
        raise ValueError(f"VAPID_PRIVATE_KEY is set but is not a readable private key "
                         f"({type(e).__name__})") from None


def vapid(paths=None):
    """The VAPID key pair: from VAPID_PRIVATE_KEY, else data/push_vapid.pem,
    made there on first use."""
    from py_vapid import Vapid
    v = _env_key()
    if v is not None:
        return v
    f = _key_file(paths or get_paths())
    if f.exists():
        return Vapid.from_file(str(f))
    v = Vapid()
    v.generate_keys()
    f.parent.mkdir(parents=True, exist_ok=True)
    v.save_key(str(f))
    return v


def public_key(paths=None):
    """The applicationServerKey browsers subscribe with (base64url, raw point)."""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    raw = vapid(paths).public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


# ------------------------------------------------------- subscriptions ----

def subscribe(conn, subscription, user_agent=None):
    endpoint = subscription.get("endpoint")
    keys = subscription.get("keys") or {}
    if not endpoint or not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("not a push subscription (needs endpoint and keys.p256dh, keys.auth)")
    conn.execute("INSERT OR REPLACE INTO push_subscriptions VALUES (?, ?, ?, ?)",
                 (endpoint, json.dumps(subscription), user_agent, _now()))
    conn.commit()


def unsubscribe(conn, endpoint):
    conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
    conn.commit()


def subscriptions(conn):
    return [json.loads(s) for (s,) in conn.execute("SELECT subscription FROM push_subscriptions")]


def send(conn, payload, paths=None):
    """Send to every subscription. Gone ones (404/410) are removed. Returns
    how many were delivered."""
    from pywebpush import WebPushException, webpush
    key, ok = vapid(paths), 0
    for sub in subscriptions(conn):
        try:
            webpush(sub, json.dumps(payload), vapid_private_key=key, vapid_claims={"sub": SUBJECT}, ttl=6 * 3600)
            ok += 1
        except WebPushException as e:
            if e.response is not None and e.response.status_code in (404, 410):
                unsubscribe(conn, sub["endpoint"])
            else:
                # Host and status only: the endpoint and the response belong to the subscription.
                status = e.response.status_code if e.response is not None else "no answer"
                print(f"push via {urlsplit(sub['endpoint']).hostname} failed ({status})")
    return ok


# ------------------------------------------------------------- morning ----

def message(card):
    """Notification text for a check-in card, or None if there's nothing to ask."""
    if not card or card["mode"] not in ("ask", "followup"):
        return None
    if card["mode"] == "followup":
        return {"title": "Still feeling ill?", "body": "Tap to tell the app how you feel today.",
                "url": "/app/#/dashboard", "tag": "checkin"}
    off = ", ".join(f"{m['label']} {m['text']}" for m in card["markers"][:3] if m.get("text"))
    title = "Second rough night in a row" if card["flag"] == "RED" else "Rough night?"
    return {"title": title, "body": (off + ". " if off else "") + "How do you feel?",
            "url": "/app/#/dashboard", "tag": "checkin"}


def _night_synced(day):
    """True once the daily cache has the main sleep that ended this morning,
    all of it: a sync while still asleep brings only the first part."""
    from .core import queries, sleep_state
    with queries.Db() as db:
        row = queries._one(db.m, "SELECT 1 FROM sleep WHERE date = ?", (day.isoformat(),))
        return row is not None and not sleep_state.is_incomplete(sleep_state.for_day(db, day), day.isoformat())


def _sync_and_wait(paths):
    from .core import jobs
    if jobs.cloud():
        from . import cloud
        return cloud.run("morning", origin="morning", wait=CLOUD_LOCK_WAIT)
    run = jobs.start_sync("morning", origin="morning", paths=paths)
    deadline = time.time() + SYNC_WAIT
    while run["status"] in ("running", "queued") and time.time() < deadline:
        time.sleep(10)
        conn = jobs.connect(paths)
        try:
            run = jobs.get_run(conn, run["id"], paths)
        finally:
            conn.close()
    return run


def morning(day=None, force=False, dry_run=False, paths=None):
    """One scheduled run. Returns a short status string."""
    from .core import queries
    paths = paths or get_paths()
    day = day or local_now().date()
    conn = connect(paths)
    try:
        if not force and conn.execute("SELECT 1 FROM push_sent WHERE day = ?", (day.isoformat(),)).fetchone():
            return "already sent today"
        if not _night_synced(day):
            run = _sync_and_wait(paths)
            if not _night_synced(day):
                return f"last night not synced yet (sync {run['status']}); next run tries again"
        with queries.Db() as db:
            card = queries.checkin_card(db, day)
        msg = message(card)
        if msg is None:
            return f"nothing to ask ({card['mode'] if card else 'no card'})"
        if dry_run:
            return f"would send: {msg['title']} / {msg['body']}"
        n = send(conn, msg, paths)
        conn.execute("INSERT OR REPLACE INTO push_sent VALUES (?, ?, ?, ?)", (day.isoformat(), card["mode"], _now(), n))
        conn.commit()
        return f"sent to {n} device(s): {msg['title']}"
    finally:
        conn.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--force", action="store_true", help="send even if today's push already went out")
    ap.add_argument("--dry-run", action="store_true", help="print what would be sent, send nothing")
    ap.add_argument("--test", action="store_true", help="send a test notification now")
    ap.add_argument("--window", metavar="FROM-TO", help="only run between these hours (local time, "
                    "HEALTH_TZ), e.g. 7-12; for a schedule that is set in UTC")
    args = ap.parse_args(argv)
    if args.window and not args.test:
        start, end = (int(h) for h in args.window.split("-"))
        hour = local_now().hour
        if not start <= hour < end:
            print(f"outside {start}:00 to {end}:00 local time (now {hour}:xx); nothing to do")
            return 0
    from .core import jobs
    if jobs.cloud():
        from . import cloud
        if problem := cloud.not_ready():
            print(f"skipped: {problem}")
            return 0
    if args.test:
        conn = connect()
        try:
            n = send(conn, {"title": "Health", "body": "Test notification: morning check-ins reach this device.",
                            "url": "/app/#/dashboard", "tag": "test"})
        finally:
            conn.close()
        print(f"sent to {n} device(s)")
        return 0 if n else 1
    print(morning(force=args.force, dry_run=args.dry_run))
    return 0


if __name__ == "__main__":
    main()
