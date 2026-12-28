"""Run a cloud sync on local copies of the Turso databases.

Over the network every statement is one round trip, about 0.3 s from a GitHub
runner to Turso in Frankfurt, and a sync sends ~1,650 of them (most steps read
row by row or day by day), so it took ~9 minutes where the PC took ~40 s.
With mirrors the steps run as they did on the PC:

  1. `open_mirrors()` downloads each database as a libSQL embedded replica
     (~20 s for health.db) into a temporary folder and copies it to a plain
     SQLite file;
  2. while they are open, `db.connect("health" | "cache")` returns a
     `MirrorConnection` on that file: reads are local, and every statement
     that changed something locally is also kept;
  3. a commit commits the copy and queues the kept statements; after each
     step `flush_mirrors()` sends the queue to Turso in one transaction, in a
     few HTTP requests (Hrana pipeline batches). If Turso refuses them, the
     copy is ahead of Turso, so the run stops there (cloud.py) and the copy
     is thrown away; the next sync fetches the same data again.

A statement that changed no row locally (an upsert whose values are already
there) is not sent: on the same data it changes nothing on Turso either.
Triggers run again on Turso, so their rows aren't sent. Statements are sent
in order, so Turso ends up with the same rows as the copy.

Nothing is kept after the run: `close_mirrors()` deletes the folder. The
copies only live on the runner, like the rows a step reads over the network.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import http.client
import urllib.parse
from pathlib import Path

from . import db

_MIRRORS: dict[str, Mirror] = {}
_FOLDER: list[Path] = []   # the temporary folder of the open mirrors

_CONTROL = re.compile(r"\s*(BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE)\b", re.I)
_MAX_REQUEST = 2_000_000   # bytes of JSON per HTTP request
_MAX_STEPS = 2000          # statements per HTTP request


# --------------------------------------------------------------- remote ----

def http_url(url: str) -> str:
    """libsql://host -> https://host (Turso); http(s):// stays."""
    if url.startswith("libsql://"):
        return "https://" + url[len("libsql://"):]
    if url.startswith("wss://"):
        return "https://" + url[len("wss://"):]
    if url.startswith("ws://"):
        return "http://" + url[len("ws://"):]
    return url


def _value(v):
    """A Hrana value (https://github.com/tursodatabase/libsql/blob/main/docs/HRANA_3_SPEC.md)."""
    v = db._param(v)
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, str):
        return {"type": "text", "value": v}
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"type": "blob", "base64": base64.b64encode(bytes(v)).decode().rstrip("=")}
    raise sqlite3.ProgrammingError(f"unsupported parameter type {type(v).__name__}")


# a quoted string/name, a comment, or a ? placeholder
_PLACEHOLDER = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/|(\?)""", re.S)
_POW = 62   # 2**62 still fits a 64-bit integer


def _exact_float(v: float):
    """(SQL, args) that make exactly the double v on the server.

    Turso parses the floats of a JSON request to within a unit in the last
    place, not exactly (seen: 74 of 600 random values came back different), so
    re-sent rows never matched what the next run computes. Every finite double
    is M * 2**-k with an integer |M| < 2**53; integers arrive exactly, and
    dividing by a power of two is exact, so the server computes v itself.
    None for the rare values out of that range (they go as JSON floats)."""
    if v != v or v in (float("inf"), float("-inf")):
        return None
    m, e = math.frexp(v)
    big, k = int(m * 2 ** 53), 53 - e
    if k < 0:
        k, op = -k, "*"
    else:
        op = "/"
    if k > 2 * _POW or big == 0:
        return ("?", (v,)) if big == 0 else None
    a, b = min(k, _POW), max(k - _POW, 0)
    return f"(CAST(? AS REAL) {op} ? {op} ?)", (big, 2 ** a, 2 ** b)


def _stmt(sql, args):
    out = {"sql": sql, "want_rows": False}
    if args:
        args = tuple(db._param(v) for v in args)
        if any(isinstance(v, float) for v in args):
            sql, args = _exact_floats(sql, args)
            out["sql"] = sql
        out["args"] = [_value(v) for v in args]
    return out


def _exact_floats(sql, args):
    """Rewrite the ? of each float parameter as _exact_float's expression."""
    it = iter(range(len(args)))
    new_args = []

    def sub(m):
        if m.group(1) is None:
            return m.group(0)
        i = next(it, None)
        if i is None:
            return "?"
        v = args[i]
        if isinstance(v, float) and not isinstance(v, bool):
            exact = _exact_float(v)
            if exact is not None:
                new_args.extend(exact[1])
                return exact[0]
        new_args.append(v)
        return "?"

    out = _PLACEHOLDER.sub(sub, sql)
    if len(new_args) < len(args):   # fewer ? than values: leave it to the server to complain
        return sql, args
    return out, tuple(new_args)


class Remote:
    """Sends statements to a libSQL server in one transaction (Hrana over HTTP)."""

    def __init__(self, url: str, token: str, timeout: float = 120):
        self.base = http_url(url).rstrip("/")
        self.token = token
        self.timeout = timeout
        self.requests = 0
        self.statements = 0
        self._conn = None
        self._conn_key = None

    def _connection(self, base):
        """One kept-alive HTTP connection per server: a new TLS handshake for
        every request would cost two or three more round trips."""
        u = urllib.parse.urlsplit(base)
        key = (u.scheme, u.netloc)
        if self._conn is None or self._conn_key != key:
            self._close()
            cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
            self._conn, self._conn_key = cls(u.netloc, timeout=self.timeout), key
        return self._conn, u.path.rstrip("/")

    def _close(self):
        if self._conn is not None:
            self._conn.close()
        self._conn = None

    def _post(self, body, base=None):
        data = json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self.requests += 1
        for attempt in (1, 2):
            conn, prefix = self._connection(base or self.base)
            reused = conn.sock is not None
            try:
                conn.request("POST", prefix + "/v2/pipeline", body=data, headers=headers)
                r = conn.getresponse()
                payload = r.read()
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as e:
                # the server closed the kept-alive connection before reading
                # this request: send it again once on a new one
                self._close()
                if reused and attempt == 1:
                    continue
                raise sqlite3.OperationalError(f"could not reach the database server ({type(e).__name__})") from None
            except (OSError, http.client.HTTPException) as e:
                self._close()
                raise sqlite3.OperationalError(f"could not reach the database server ({type(e).__name__})") from None
            if r.status != 200:
                self._close()
                raise sqlite3.OperationalError(f"the database server answered HTTP {r.status}")
            return json.loads(payload)

    @staticmethod
    def _batch(stmts):
        """One batch whose steps each run only if the one before succeeded."""
        steps = [{"stmt": s} for s in stmts]
        for i in range(1, len(steps)):
            steps[i]["condition"] = {"type": "ok", "step": i - 1}
        return {"type": "batch", "batch": {"steps": steps}}

    @staticmethod
    def _check(result, sent):
        if result.get("type") != "ok":
            msg = (result.get("error") or {}).get("message", "request failed")
            raise _error(msg)
        res = result["response"]["result"]
        for err in res.get("step_errors") or []:
            if err:
                raise _error(err.get("message", "statement failed"))
        if len(res.get("step_results") or []) != sent or any(r is None for r in res["step_results"]):
            raise sqlite3.OperationalError("the database server skipped statements")

    def apply(self, statements: list[tuple[str, tuple]]):
        """Run `statements` [(sql, args)] in one transaction: all or nothing."""
        if not statements:
            return
        chunks, chunk, size = [], [_stmt("BEGIN", ())], 0
        for sql, args in statements:
            s = _stmt(sql, args)
            n = len(sql) + 40 * len(args or ())
            if chunk and (size + n > _MAX_REQUEST or len(chunk) >= _MAX_STEPS):
                chunks.append(chunk)
                chunk, size = [], 0
            chunk.append(s)
            size += n
        chunk.append(_stmt("COMMIT", ()))
        chunks.append(chunk)
        baton, base = None, None
        try:
            for i, stmts in enumerate(chunks):
                last = i == len(chunks) - 1
                reqs = [self._batch(stmts)]
                if last:
                    reqs.append({"type": "close"})
                out = self._post({"baton": baton, "requests": reqs}, base)
                baton, base = out.get("baton"), out.get("base_url") or base
                self._check(out["results"][0], len(stmts))
            baton = None
            self.statements += len(statements)
        finally:
            if baton:  # an error part-way: the open transaction is dropped with its stream
                try:
                    self._post({"baton": baton, "requests": [{"type": "execute", "stmt": _stmt("ROLLBACK", ())},
                                                             {"type": "close"}]}, base)
                except sqlite3.Error:
                    pass


def _error(msg: str) -> sqlite3.Error:
    return sqlite3.IntegrityError(msg) if "constraint" in msg.lower() else sqlite3.OperationalError(msg)


# ------------------------------------------------------------ connection ----

class MirrorConnection:
    """A sqlite3 connection on the local copy whose writes also go to Turso at
    commit (see the module docstring). Anything else is the sqlite3 connection's."""

    def __init__(self, local: sqlite3.Connection, mirror: Mirror):
        self._local = local
        self._mirror = mirror
        self._pending: list[tuple[str, tuple]] = []
        self.remote = True

    # sqlite3 attributes the app sets or reads
    @property
    def row_factory(self):
        return self._local.row_factory

    @row_factory.setter
    def row_factory(self, value):
        self._local.row_factory = value

    @property
    def total_changes(self):
        return self._local.total_changes

    @property
    def in_transaction(self):
        return self._local.in_transaction

    def __getattr__(self, name):
        return getattr(self._local, name)

    def _keep(self, sql, args):
        if isinstance(args, dict):
            sql, args = db._named(sql, args)
        self._pending.append((sql, db._params(args)))

    def _autocommit(self):
        """sqlite3 commits a statement outside a transaction (DDL) at once: queue it."""
        if not self._local.in_transaction:
            self._queue()

    def _queue(self):
        pending, self._pending = self._pending, []
        self._mirror.enqueue(pending)

    def execute(self, sql, args=()):
        m = _CONTROL.match(sql)
        if m:
            word = m.group(1).upper()
            if word in ("COMMIT", "END"):
                self.commit()
                return self._local.execute("SELECT 1 WHERE 0")
            if word == "ROLLBACK" and not re.match(r"\s*ROLLBACK\s+TO\b", sql, re.I):
                self.rollback()
                return self._local.execute("SELECT 1 WHERE 0")
            if word in ("SAVEPOINT", "RELEASE") or word == "ROLLBACK":
                raise sqlite3.NotSupportedError("savepoints aren't supported on the cloud copy")
            return self._local.execute(sql, args)   # BEGIN: Turso's transaction starts at commit
        cur = self._local.execute(sql, args)
        if db._READ.match(sql) or db._LOCAL_ONLY_PRAGMA.match(sql):
            return cur
        if cur.rowcount != 0:
            self._keep(sql, args)
            self._autocommit()
        return cur

    def executemany(self, sql, seq):
        """Row by row locally (fast), keeping only the rows that changed something;
        plain INSERTs go to Turso as multi-row statements."""
        cur = self._local.cursor()
        changed, total = [], 0
        for args in seq:
            cur.execute(sql, args)
            if cur.rowcount != 0:
                total += max(cur.rowcount, 0)
                changed.append(args)
        if changed:
            prepared = [db._prepare(sql, a) for a in changed]
            psql = prepared[0][0]
            rows = [a for _, a in prepared]
            m = db._INSERT.match(psql)
            if m:
                head, group, tail = m.groups()
                width = len(rows[0]) or 1
                per = max(1, min(db._MAX_ROWS, db._MAX_VARS // width))
                for i in range(0, len(rows), per):
                    part = rows[i:i + per]
                    self._pending.append((head + ", ".join([group] * len(part)) + tail,
                                          tuple(v for r in part for v in r)))
            else:
                self._pending.extend((psql, r) for r in rows)
            self._autocommit()
        return db.Cursor(self, rows=[], rowcount=total)

    def executescript(self, script):
        self.commit()   # like sqlite3: what is pending is committed first
        self._local.executescript(script)
        for stmt in db._split(script):
            if not (_CONTROL.match(stmt) or db._READ.match(stmt) or db._LOCAL_ONLY_PRAGMA.match(stmt)):
                self._pending.append((stmt, ()))
        self._autocommit()
        return db.Cursor(self, rows=[])

    def cursor(self):
        return db._CursorFactory(self)

    def commit(self):
        self._local.commit()
        self._queue()

    def rollback(self):
        self._pending = []
        self._local.rollback()

    def close(self):
        self._pending = []   # like sqlite3: uncommitted writes are dropped
        self._local.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


# ------------------------------------------------------------- mirrors ----

class Mirror:
    """One database's copy, its server, and the committed statements not sent yet."""

    def __init__(self, which: str, path: Path, remote: Remote):
        self.which, self.path, self.remote = which, path, remote
        self.queue: list[tuple[str, tuple]] = []
        self.broken: Exception | None = None   # a flush failed: the copy is ahead of the server
        self._lock = threading.Lock()

    def connect(self, readonly=False, timeout=30.0):
        if self.broken:
            raise sqlite3.OperationalError("the cloud copy is out of step with the database server")
        if readonly:
            return sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout)
        return MirrorConnection(sqlite3.connect(self.path, timeout=timeout), self)

    def enqueue(self, statements):
        with self._lock:
            self.queue.extend(statements)

    def flush(self):
        """Send the queue in one transaction. Raises (and stays broken) if the server refuses it."""
        with self._lock:
            if self.broken:
                raise sqlite3.OperationalError("the cloud copy is out of step with the database server")
            queue, self.queue = self.queue, []
            try:
                self.remote.apply(queue)
            except Exception as e:
                self.broken = e
                raise


def active(which: str) -> Mirror | None:
    return _MIRRORS.get(which)


def register(which: str, path: Path | str, url: str, token: str = "") -> Mirror:
    """Route db.connect(which) to the copy at `path`, its writes to `url`."""
    m = _MIRRORS[which] = Mirror(which, Path(path), Remote(url, token))
    return m


def _download(which: str, folder: Path) -> Path:
    """An embedded replica of `which`, then a plain SQLite copy of it (the
    replica's own files stay untouched)."""
    import libsql
    url, token = db.remote_url(which), os.environ.get(db.TOKEN_ENV, "")
    replica = folder / f"{which}-replica.db"
    conn = libsql.connect(str(replica), sync_url=url, auth_token=token)
    try:
        conn.sync()
    finally:
        conn.close()
    copy = folder / f"{which}.db"
    src = sqlite3.connect(replica.resolve().as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(copy)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return copy


def open_mirrors(which=(db.HEALTH, db.CACHE)) -> dict[str, float]:
    """Download the remote databases in `which` (in parallel) and route
    db.connect to the copies. Returns seconds per database. Raises if any
    download fails, with no mirror left open."""
    close_mirrors()
    folder = Path(tempfile.mkdtemp(prefix="health-mirror-"))
    token = os.environ.get(db.TOKEN_ENV, "")
    names = [w for w in which if db.is_remote(w)]
    paths, errors, took = {}, {}, {}

    def one(w):
        t0 = time.time()
        try:
            paths[w] = _download(w, folder)
        except Exception as e:  # noqa: BLE001 - reported below
            errors[w] = e
        took[w] = round(time.time() - t0, 1)

    threads = [threading.Thread(target=one, args=(w,)) for w in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        shutil.rmtree(folder, ignore_errors=True)
        raise next(iter(errors.values()))
    for w in names:
        register(w, paths[w], db.remote_url(w), token)
    _FOLDER.append(folder)
    return took


def flush_mirrors():
    """Send what the steps committed so far (see the module docstring)."""
    for m in list(_MIRRORS.values()):
        m.flush()


def close_mirrors(flush=False) -> dict[str, tuple[int, int]]:
    """Stop routing to the copies and delete them, after sending what is
    queued if `flush`. Returns, per database, (statements sent, HTTP requests)."""
    try:
        if flush:
            flush_mirrors()
    finally:
        stats = _close()
    return stats


def _close():
    stats = {w: (m.remote.statements, m.remote.requests) for w, m in _MIRRORS.items()}
    for m in _MIRRORS.values():
        m.remote._close()
    _MIRRORS.clear()
    while _FOLDER:
        shutil.rmtree(_FOLDER.pop(), ignore_errors=True)
    return stats
