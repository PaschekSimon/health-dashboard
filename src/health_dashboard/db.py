"""One way to open the two databases, locally or on Turso.

    conn = db.connect("health")                  # data/health.db
    conn = db.connect("cache", readonly=True)    # the daily cache (google_health.db)
    conn = db.connect("health", path=paths.health_db)   # a Paths of your own (tests)

Without Turso settings this opens the local SQLite file with the standard
`sqlite3` module, exactly as before. With them it opens the Turso database
through the `libsql` client instead, wrapped so it behaves like a `sqlite3`
connection for the parts this app uses:

    TURSO_HEALTH_URL    libsql://health-<you>.turso.io   (instead of health.db)
    TURSO_CACHE_URL     libsql://health-cache-<you>.turso.io   (instead of the daily cache)
    TURSO_AUTH_TOKEN    a token with access to both

Each URL switches its own database; `path` is then ignored. An http:// URL
works too, e.g. a local libSQL server (`sqld`, `turso dev`) for tests. The
server is reached through hrana.py (one kept-alive HTTP connection, about a
quarter of the libsql client's time per statement); HEALTH_DB_CLIENT=libsql
uses the libsql package's client instead.

HEALTH_DB_DRIVER=libsql opens the local files through the libsql client and the
same wrapper. It exists so the test suite can run every query through the
wrapper without a server (see .github/workflows/tests.yml).

What the wrapper adds on top of libsql (0.1.x):
  * `row_factory = sqlite3.Row`, iterable cursors, `with conn:` (commit or
    roll back, like sqlite3);
  * date/datetime parameters (as sqlite3's default adapters store them);
  * read-only connections: anything but a read is refused;
  * errors as sqlite3's classes (OperationalError, IntegrityError), so the
    existing `except sqlite3.OperationalError` handlers keep working;
  * `executemany` of a plain INSERT sends a few hundred rows per statement,
    because over the network each statement is one round trip;
  * PRAGMAs that only make sense for a local file (journal_mode,
    busy_timeout) do nothing on a server.
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from .config import get_paths

HEALTH, CACHE = "health", "cache"
URL_ENV = {HEALTH: "TURSO_HEALTH_URL", CACHE: "TURSO_CACHE_URL"}
TOKEN_ENV = "TURSO_AUTH_TOKEN"
DRIVER_ENV = "HEALTH_DB_DRIVER"
CLIENT_ENV = "HEALTH_DB_CLIENT"   # "libsql": the libsql package's remote client instead of hrana.py

Connection = sqlite3.Connection  # what callers may annotate with; the wrapper quacks like it


def remote_url(which: str) -> str | None:
    """The Turso URL for `which`, or None when it is a local file."""
    if which not in URL_ENV:
        raise ValueError(f"unknown database {which!r}, expected one of {sorted(URL_ENV)}")
    return os.environ.get(URL_ENV[which]) or None


def is_remote(which: str) -> bool:
    return remote_url(which) is not None


def local_path(which: str, path: Path | str | None = None) -> Path:
    if path is not None:
        return Path(path)
    paths = get_paths()
    return paths.health_db if which == HEALTH else paths.mcp_db


def exists(which: str, path: Path | str | None = None) -> bool:
    """Is there a database to read? Always true for Turso (it is created in its
    dashboard); for a local file, whether the file is there yet."""
    return is_remote(which) or local_path(which, path).is_file()


def connect(which: str, readonly: bool = False, *, path: Path | str | None = None,
            timeout: float = 30.0):
    """A connection to `which` ("health" or "cache"). See the module docstring.

    readonly: refuse writes (and, locally, never create the file: a missing
    file raises sqlite3.OperationalError)."""
    from . import mirror   # a cloud sync's local copies (mirror.py)
    m = mirror.active(which)
    if m is not None:
        return m.connect(readonly=readonly, timeout=timeout)
    url = remote_url(which)
    if url:
        token = os.environ.get(TOKEN_ENV, "")
        if os.environ.get(CLIENT_ENV) == "libsql":
            import libsql

            def open_():
                return libsql.connect(url, auth_token=token)
        else:
            from . import hrana   # ~95 ms a statement from GitHub's runners, libsql's ~355 ms

            def open_():
                return hrana.RawConnection(url, token)
        return LibsqlConnection(open_(), readonly=readonly, remote=True, reopen=open_)
    p = local_path(which, path)
    if os.environ.get(DRIVER_ENV) == "libsql":
        if readonly and not p.is_file():
            raise sqlite3.OperationalError("unable to open database file")
        import libsql
        return LibsqlConnection(libsql.connect(str(p)), readonly=readonly, remote=False)
    if readonly:
        # A URI, so mode=ro applies. resolve() because as_uri() needs an absolute
        # path (GOOGLE_HEALTH_MCP_DB_PATH may be relative); as_uri() percent-encodes
        # '#' and '?' (which would cut the URI short) and non-UTF-8 bytes.
        return sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout)
    return sqlite3.connect(p, timeout=timeout)


# ------------------------------------------------------------- wrapper ----

_READ = re.compile(r"\s*(SELECT|WITH|EXPLAIN|VALUES)\b|\s*PRAGMA\s+[\w.]+\s*(\(\s*'?[\w.]+'?\s*\))?\s*;?\s*$", re.I)
_LOCAL_ONLY_PRAGMA = re.compile(r"\s*PRAGMA\s+(journal_mode|busy_timeout|synchronous|wal_checkpoint)\b", re.I)
# INSERT ... VALUES (?, ?, ...) [ON CONFLICT ...] with one row of placeholders
_INSERT = re.compile(r"(?is)^(\s*(?:INSERT|REPLACE)\b.*?\bVALUES\s*)(\(\s*\?(?:\s*,\s*\?)*\s*\))(\s*(?:ON\s+CONFLICT\b.*)?)$")
_MAX_VARS = 30000      # SQLite's limit is 32766
_MAX_ROWS = 2000       # rows per statement (one round trip each); keeps a request well under 1 MB


def _error(e: Exception) -> sqlite3.Error:
    if isinstance(e, sqlite3.Error):
        return e
    msg = str(e)
    low = msg.lower()
    if "constraint" in low:
        return sqlite3.IntegrityError(msg)
    if "expected a list" in low or "unsupported parameter" in low:
        return sqlite3.ProgrammingError(msg)
    return sqlite3.OperationalError(msg)


def _param(v):
    # sqlite3's default adapters (deprecated, but what the local files hold)
    if isinstance(v, datetime):
        return v.isoformat(" ")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Path):
        return str(v)
    return v


def _params(args) -> tuple:
    if args is None:
        return ()
    return tuple(_param(v) for v in args)


# a quoted string/name, a comment, or a :name / @name / $name parameter
_TOKEN = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/|[:@$]([A-Za-z_]\w*)""", re.S)


def _named(sql: str, args: dict) -> tuple[str, tuple]:
    """libsql 0.1 takes only positional parameters: turn :name into ?."""
    order = []

    def sub(m):
        if m.group(1) is None:
            return m.group(0)
        order.append(m.group(1))
        return "?"

    out = _TOKEN.sub(sub, sql)
    try:
        return out, tuple(args[n] for n in order)
    except KeyError as e:
        raise sqlite3.ProgrammingError(f"You did not supply a value for binding parameter :{e.args[0]}.") from None


def _prepare(sql: str, args) -> tuple[str, tuple]:
    if isinstance(args, dict):
        sql, args = _named(sql, args)
    return sql, _params(args)


class Row:
    """sqlite3.Row's behaviour for libsql rows: index, name, keys(), dict(row)."""

    __slots__ = ("_names", "_values")

    def __init__(self, names: tuple, values: tuple):
        self._names = names
        self._values = values

    def keys(self):
        return list(self._names)

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return self._values[self._names.index(key)]
            except ValueError:
                low = key.lower()  # sqlite3.Row matches names case-insensitively
                for i, n in enumerate(self._names):
                    if n.lower() == low:
                        return self._values[i]
                raise IndexError("No item with that key") from None
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __eq__(self, other):
        if isinstance(other, Row):
            return self._names == other._names and self._values == other._values
        return NotImplemented

    def __hash__(self):
        return hash((self._names, self._values))

    def __repr__(self):
        return f"<Row {dict(zip(self._names, self._values))}>"


class Cursor:
    def __init__(self, conn: LibsqlConnection, cur=None, rows=None, rowcount=-1, lastrowid=None):
        self._conn = conn
        self._factory = conn.row_factory
        self._cur = cur
        self._rows = rows             # pre-fetched rows (no libsql cursor)
        self._rowcount = rowcount
        self._lastrowid = lastrowid
        self._names = None

    @property
    def description(self):
        return self._cur.description if self._cur is not None else None

    @property
    def rowcount(self):
        if self._cur is not None and self._rowcount == -1:
            return self._cur.rowcount
        return self._rowcount

    @property
    def lastrowid(self):
        if self._cur is not None and self._lastrowid is None:
            return self._cur.lastrowid
        return self._lastrowid

    def _make(self, raw):
        if raw is None or self._factory is None:
            return raw
        if self._names is None:
            self._names = tuple(d[0] for d in (self.description or ()))
        if self._factory is sqlite3.Row or self._factory is Row:
            return Row(self._names, tuple(raw))
        return self._factory(self, tuple(raw))

    def fetchone(self):
        if self._cur is None:
            return self._make(self._rows.pop(0)) if self._rows else None
        try:
            return self._make(self._cur.fetchone())
        except Exception as e:
            raise _error(e) from e

    def fetchmany(self, size=1):
        out = []
        for _ in range(size):
            r = self.fetchone()
            if r is None:
                break
            out.append(r)
        return out

    def fetchall(self):
        if self._cur is None:
            rows, self._rows = self._rows or [], []
            return [self._make(r) for r in rows]
        try:
            return [self._make(r) for r in self._cur.fetchall()]
        except Exception as e:
            raise _error(e) from e

    def __iter__(self):
        while (r := self.fetchone()) is not None:
            yield r

    def close(self):
        if self._cur is not None:
            self._cur.close()


def _expired(e: Exception) -> bool:
    return "STREAM_EXPIRED" in str(e) or "stream has expired" in str(e).lower()


class LibsqlConnection:
    """A libsql connection that behaves like the sqlite3 connections the app used.

    Over the network a connection is a Hrana stream, which the server drops
    after a few seconds without a request (STREAM_EXPIRED); long-lived
    connections (Context, the API's Db) sit idle that long all the time. When
    nothing is waiting to be committed, the wrapper opens a new stream and
    repeats the statement. If writes were pending they are lost, so that
    raises sqlite3.OperationalError: commit before slow work in between."""

    def __init__(self, raw, readonly=False, remote=False, reopen=None):
        self._raw = raw
        self._reopen_fn = reopen
        self.readonly = readonly
        self.remote = remote
        self.row_factory = None
        self._closed = False
        self._dirty = False   # writes since the last commit/rollback
        # total_changes across reopened streams: what earlier streams wrote,
        # the stream's own count when last read, rows written since then
        self._base = self._snap = self._since = 0

    def _reopen(self):
        try:
            self._raw.close()
        except Exception:
            pass
        self._raw = self._reopen_fn()
        self._dirty = False
        self._base += self._snap + self._since
        self._snap = self._since = 0

    def _run(self, fn, write=False):
        """fn() against the current raw connection, with the expiry handling above."""
        try:
            out = fn()
        except Exception as e:
            if not (self.remote and self._reopen_fn and _expired(e)):
                raise _error(e) from e
            lost = self._dirty
            self._reopen()
            if lost:
                raise sqlite3.OperationalError(
                    "the database connection was idle too long inside a transaction, so its "
                    f"uncommitted writes were dropped ({e})") from e
            try:
                out = fn()
            except Exception as e2:
                raise _error(e2) from e2
        if write:
            self._dirty = True
            self._since += max(getattr(out, "rowcount", 0) or 0, 0)
        return out

    # -- statements ---------------------------------------------------------
    def _check(self, sql: str):
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        if self.readonly and not _READ.match(sql):
            raise sqlite3.OperationalError("attempt to write a readonly database")

    def execute(self, sql: str, args=()):
        if self.remote and not self._closed and _LOCAL_ONLY_PRAGMA.match(sql):
            return Cursor(self, rows=[])
        self._check(sql)
        sql, params = _prepare(sql, args)
        return Cursor(self, self._run(lambda: self._raw.execute(sql, params), write=not _READ.match(sql)))

    def executemany(self, sql: str, seq):
        self._check(sql)
        prepared = [_prepare(sql, r) for r in seq]
        if prepared:
            sql = prepared[0][0]
        rows = [r for _, r in prepared]
        m = _INSERT.match(sql)
        total = 0
        if not m or not rows:
            for r in rows:
                total += max(self._run(lambda r=r: self._raw.execute(sql, r), write=True).rowcount, 0)
            return Cursor(self, rows=[], rowcount=total)
        head, group, tail = m.groups()
        width = len(rows[0]) or 1
        per = max(1, min(_MAX_ROWS, _MAX_VARS // (3 * width)))  # a float becomes 3 values (hrana._exact_float)
        for i in range(0, len(rows), per):
            chunk = rows[i:i + per]
            stmt = head + ", ".join([group] * len(chunk)) + tail
            flat = tuple(v for r in chunk for v in r)
            total += max(self._run(lambda stmt=stmt, flat=flat: self._raw.execute(stmt, flat), write=True).rowcount, 0)
        return Cursor(self, rows=[], rowcount=total)

    def executescript(self, script: str):
        self._check(script)
        if self.remote:
            script = "\n".join(s for s in _split(script) if not _LOCAL_ONLY_PRAGMA.match(s))
        # like sqlite3: commit what is pending first, then run the script as is
        self.commit()
        self._run(lambda: self._raw.executescript(script))
        self._dirty = bool(self._raw.in_transaction)
        return Cursor(self, rows=[])

    def cursor(self):
        return _CursorFactory(self)

    @property
    def total_changes(self):
        """Rows written by this connection, like sqlite3's (writes.changes
        reports it per sync step: the early warning for Turso's monthly write
        limit). On a server, SQLite's total_changes() is per server connection
        and the client doesn't keep one, so this sums the rowcounts of the
        writes instead: rows changed by triggers aren't in it."""
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        if self.remote:
            return self._base + self._since
        n = self._run(lambda: self._raw.execute("SELECT total_changes()").fetchone()[0])
        self._snap, self._since = n, 0
        return self._base + n

    # -- transactions -------------------------------------------------------
    @property
    def in_transaction(self):
        return self._dirty or self._raw.in_transaction

    def commit(self):
        if self._raw.in_transaction or self._dirty:
            self._run(lambda: self._raw.commit())
        self._dirty = False

    def rollback(self):
        try:
            if self._raw.in_transaction or self._dirty:
                self._raw.rollback()
        except Exception as e:
            if not (self.remote and self._reopen_fn and _expired(e)):
                raise _error(e) from e
            self._reopen()   # the server already dropped what was pending
        self._dirty = False

    def close(self):
        if not self._closed:
            self._closed = True
            self._raw.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        # sqlite3 semantics: commit or roll back, but leave the connection open
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


class _CursorFactory:
    """conn.cursor(): a thin object with execute/executemany that returns the cursor."""

    def __init__(self, conn):
        self._conn = conn
        self._last = None

    def execute(self, sql, args=()):
        self._last = self._conn.execute(sql, args)
        return self._last

    def executemany(self, sql, seq):
        self._last = self._conn.executemany(sql, seq)
        return self._last

    def __getattr__(self, name):
        if self._last is None:
            raise AttributeError(name)
        return getattr(self._last, name)


def _split(script: str) -> list[str]:
    """Split a script into statements, keeping CREATE TRIGGER ... END together."""
    out, buf = [], ""
    for part in script.split(";"):
        buf += part + ";"
        if sqlite3.complete_statement(buf):
            if buf.strip(" \n\t;"):
                out.append(buf.strip())
            buf = ""
    if buf.strip(" \n\t;"):
        out.append(buf.strip())
    return out
