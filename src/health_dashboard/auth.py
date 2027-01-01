"""Password login for the API, for when it runs somewhere public (Vercel).

Three modes, read from the environment on every request:

- open: no APP_PASSWORD and no SESSION_SECRET, and not on Vercel. The PC's
  local app: no login, as before (the Host/Origin guard in app.py still holds).
- login: APP_PASSWORD and SESSION_SECRET are both set. Every API route needs
  the session cookie that POST /login hands out.
- closed: login is wanted (one of the two is set, we run on Vercel, or
  HEALTH_REQUIRE_LOGIN=1) but something is missing. Every API route answers
  503, so a deployment without its secrets never opens up.

The session cookie is stateless: an expiry time signed with a key made from
SESSION_SECRET and the password, so changing either one logs every device
out. /cron/* routes take `Authorization: Bearer CRON_SECRET` instead.

`Authorization: Bearer READ_TOKEN` (optional, off unless it is set) opens the
app for looking only: Claude uses it to check the live pages. It can't change
anything, start a sync or read the raw tables under /data.

Failed logins are counted in health.db (Vercel functions share no memory):
after FAIL_LIMIT failures from one address, or GLOBAL_LIMIT from everyone,
within FAIL_WINDOW, logins answer 429 until the window has passed. Devices
that already have a session cookie keep working meanwhile.
"""

import base64
import hashlib
import hmac
import os
import time

from . import db
from .config import get_paths

COOKIE = "health_session"
SESSION_DAYS = 90
FAIL_WINDOW = 15 * 60
FAIL_LIMIT = 5        # per address
GLOBAL_LIMIT = 30     # from all addresses together
FAIL_DELAY = 1.0      # seconds every wrong password waits before its answer
MIN_READ_TOKEN = 32   # a shorter READ_TOKEN counts as missing (nothing slows down guesses at it)
MIN_SECRET = 16       # shorter SESSION_SECRET / CRON_SECRET counts as missing

SCHEMA = """
CREATE TABLE IF NOT EXISTS login_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client TEXT NOT NULL,         -- the address the try came from
    at REAL NOT NULL              -- unix time
);
CREATE INDEX IF NOT EXISTS login_failures_at ON login_failures(at);
"""


# ---------------------------------------------------------------- mode ----

def on_vercel():
    return any(os.environ.get(k) for k in ("VERCEL", "VERCEL_ENV", "VERCEL_URL"))


def _password():
    return os.environ.get("APP_PASSWORD", "")


def _secret():
    return os.environ.get("SESSION_SECRET", "")


def mode():
    """'open', 'login' or 'closed' (see the module docstring)."""
    pw, secret = _password(), _secret()
    wanted = bool(pw or secret) or on_vercel() or os.environ.get("HEALTH_REQUIRE_LOGIN") == "1"
    if not wanted:
        return "open"
    if pw and len(secret) >= MIN_SECRET:
        return "login"
    return "closed"


def same(a, b):
    """Constant-time comparison of two strings of any length."""
    return hmac.compare_digest(hashlib.sha256(a.encode()).digest(), hashlib.sha256(b.encode()).digest())


# ------------------------------------------------------------- session ----

def _key():
    pw_hash = hashlib.sha256(_password().encode()).digest()
    return hmac.new(_secret().encode(), b"health-session\0" + pw_hash, hashlib.sha256).digest()


def _sign(msg):
    sig = hmac.new(_key(), msg.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig).rstrip(b"=").decode()


def make_session(now=None):
    exp = int((now or time.time()) + SESSION_DAYS * 86400)
    msg = f"v1.{exp}"
    return f"{msg}.{_sign(msg)}"


def valid_session(token, now=None):
    if mode() != "login" or not token:
        return False
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "v1" or not parts[1].isdigit():
        return False
    msg = f"v1.{parts[1]}"
    return hmac.compare_digest(_sign(msg), parts[2]) and int(parts[1]) > (now or time.time())


def cookie_args(token):
    return dict(key=COOKIE, value=token, max_age=SESSION_DAYS * 86400, path="/",
                httponly=True, secure=True, samesite="strict")


# ---------------------------------------------------------------- cron ----

def cron_allowed(authorization):
    secret = os.environ.get("CRON_SECRET", "")
    if len(secret) < MIN_SECRET:
        return False
    return same(authorization or "", f"Bearer {secret}")


# ----------------------------------------------------------- read token ----

def read_only(authorization):
    """Whether this Authorization header carries the READ_TOKEN."""
    want = os.environ.get("READ_TOKEN", "")
    if mode() != "login" or len(want) < MIN_READ_TOKEN:
        return False
    return same(authorization or "", f"Bearer {want}")


# -------------------------------------------------------------- throttle ----

def client_address(request):
    """The caller's address. On Vercel the proxy sets x-real-ip (and replaces
    any the caller sent); elsewhere the headers could be forged, so the socket
    address counts (behind tailscale serve that's 127.0.0.1 for everyone)."""
    if on_vercel():
        ip = request.headers.get("x-real-ip") or request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if ip:
            return ip
    return request.client.host if request.client else "unknown"


def connect(paths=None):
    paths = paths or get_paths()
    conn = db.connect("health", path=paths.health_db)
    conn.executescript(SCHEMA)
    return conn


def wait_seconds(conn, client, now=None):
    """0 if this address may try a password now, else how long it must wait."""
    now = now or time.time()
    since = now - FAIL_WINDOW
    waits = []
    for where, args, limit in (("client = ? AND at > ?", (client, since), FAIL_LIMIT),
                               ("at > ?", (since,), GLOBAL_LIMIT)):
        rows = conn.execute(f"SELECT at FROM login_failures WHERE {where} ORDER BY at DESC LIMIT ?",
                            (*args, limit)).fetchall()
        if len(rows) >= limit:   # free again once the oldest of the last `limit` leaves the window
            waits.append(rows[-1][0] + FAIL_WINDOW - now)
    return max([0, *waits])


def record_failure(conn, client, now=None):
    now = now or time.time()
    with conn:
        conn.execute("INSERT INTO login_failures (client, at) VALUES (?, ?)", (client, now))
        conn.execute("DELETE FROM login_failures WHERE at < ?", (now - 86400,))


def clear_failures(conn, client):
    with conn:
        conn.execute("DELETE FROM login_failures WHERE client = ?", (client,))
