"""A small client for libSQL's Hrana protocol over HTTP (what Turso speaks).

Why not the `libsql` package's remote connections: from a GitHub runner in
the US to Turso in Frankfurt they cost ~355 ms a statement, where one POST on
a kept-alive connection costs ~95 ms (one round trip; measured 2026-12-28).
A sync sends ~1,650 statements, so this alone takes it from ~9 to ~3 minutes.

`RawConnection` stands in for a libsql connection under db.LibsqlConnection
(execute / executescript / commit / rollback / close / in_transaction, cursors
with description, rowcount, lastrowid, fetchone, fetchall). Like sqlite3 and
libsql in their default mode it opens a transaction before INSERT, UPDATE,
DELETE and REPLACE; the transaction lives on one Hrana stream (a baton), and
statements outside one each use a stream of their own, so idle connections
never hold a stream that the server would expire.

Floats are sent as an integer and a power of two the server divides back
into the same double (`_exact_float`): Turso parses JSON floats only to within
the last digit.
"""

from __future__ import annotations

import base64
import http.client
import json
import math
import re
import sqlite3
import threading
import urllib.parse

from . import db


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


class Client:
    """Hrana over HTTP (/v2/pipeline) on one kept-alive connection."""

    def __init__(self, url: str, token: str, timeout: float = 120):
        self.base = http_url(url).rstrip("/")
        self.token = token
        self.timeout = timeout
        self.requests = 0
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

    def _post(self, body, base=None, path="/v2/pipeline", parse=json.loads):
        data = json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self.requests += 1
        for attempt in (1, 2):
            conn, prefix = self._connection(base or self.base)
            reused = conn.sock is not None
            try:
                conn.request("POST", prefix + path, body=data, headers=headers)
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
                if r.will_close:
                    self._close()
                raise _http_error(r.status, payload)
            out = parse(payload)
            _count(out.get("results") or ())
            return out


# Rows read and written as Turso reports them, over every client in this
# process: the free plan caps both per month, so cloud-sync prints them per step.
usage = {"rows_read": 0, "rows_written": 0}


def _count(results):
    for res in results:
        r = res.get("response") or {}
        if r.get("type") == "execute":
            found = [r.get("result")]
        elif r.get("type") == "batch":
            found = (r.get("result") or {}).get("step_results") or []
        else:
            found = []
        for x in found:
            if x:
                usage["rows_read"] += int(x.get("rows_read") or 0)
                usage["rows_written"] += int(x.get("rows_written") or 0)


def _cursor_result(payload):
    """/v3/cursor's reply: a line with the baton, then one line per entry."""
    head, *lines = [json.loads(line) for line in payload.splitlines() if line]
    result, done = {"cols": [], "rows": []}, False
    for e in lines:
        kind = e["type"]
        if kind == "step_begin":
            result["cols"] = e["cols"]
        elif kind == "row":
            result["rows"].append(e["row"])
        elif kind == "step_end":
            done = True
        elif kind in ("step_error", "error"):
            return {**head, "cursor": {"type": "error", "error": e["error"]}}
    if not done:   # cut off: never pass part of the rows on as all of them
        return {**head, "cursor": {"type": "error", "error": {"message": "the server's reply ended early"}}}
    return {**head, "cursor": {"type": "ok", "response": {"result": result}}}


def _error(msg: str, code: str | None = None) -> sqlite3.Error:
    text = f"{msg} ({code})" if code and code not in msg else msg
    return sqlite3.IntegrityError(text) if "constraint" in text.lower() else sqlite3.OperationalError(text)


def _http_error(status, payload) -> sqlite3.Error:
    try:
        body = json.loads(payload)
        msg, code = body.get("message") or body.get("error") or "", body.get("code")
    except (ValueError, AttributeError):
        msg, code = "", None
    return _error(f"the database server answered HTTP {status}" + (f": {msg}" if msg else ""), code)


def _from_value(v):
    t = v.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(v["value"])
    if t == "float":
        return float(v["value"])
    if t == "text":
        return v["value"]
    if t == "blob":
        b = v.get("base64", "")
        return base64.b64decode(b + "=" * (-len(b) % 4))
    raise sqlite3.InterfaceError(f"unknown value type {t!r}")


def _result(res) -> sqlite3.Error | dict:
    if res.get("type") != "ok":
        err = res.get("error") or {}
        return _error(err.get("message", "request failed"), err.get("code"))
    return res["response"]


_AUTOBEGIN = re.compile(r"\s*(INSERT|UPDATE|DELETE|REPLACE)\b", re.I)
_SELECT = re.compile(r"\s*SELECT\b", re.I)
_TXN = re.compile(r"\s*(BEGIN|COMMIT|END|ROLLBACK)\b(?!\s+TO\b)", re.I)


class RawCursor:
    def __init__(self, result):
        cols = result.get("cols") or []
        self.description = tuple((c.get("name"), None, None, None, None, None, None) for c in cols) or None
        self._rows = [tuple(_from_value(v) for v in row) for row in result.get("rows") or []]
        self._i = 0
        self.rowcount = result.get("affected_row_count", -1) if not cols else -1
        lid = result.get("last_insert_rowid")
        self.lastrowid = int(lid) if lid is not None else None

    def fetchone(self):
        if self._i >= len(self._rows):
            return None
        self._i += 1
        return self._rows[self._i - 1]

    def fetchall(self):
        rows, self._i = self._rows[self._i:], len(self._rows)
        return rows

    def close(self):
        self._rows = []


class RawConnection:
    """A libsql-style connection over Hrana (see the module docstring)."""

    def __init__(self, url: str, token: str = "", timeout: float = 120):
        self._client = Client(url, token, timeout)
        self._baton = None
        self._base = None
        self._in_txn = False
        self._lock = threading.Lock()

    @property
    def in_transaction(self):
        return self._in_txn

    def _send(self, requests, keep):
        """POST requests on the transaction's stream (or a new one); keep the
        stream open only if `keep`. Returns the results."""
        if not keep:
            requests = [*requests, {"type": "close"}]
        try:
            out = self._client._post({"baton": self._baton, "requests": requests}, self._base)
        except sqlite3.Error:
            self._baton, self._in_txn = None, False   # the stream (and its transaction) is gone
            raise
        self._baton = out.get("baton") if keep else None
        self._base = (out.get("base_url") or self._base) if keep else None
        return out["results"]

    def execute(self, sql, params=()):
        with self._lock:
            m = _TXN.match(sql)
            word = m.group(1).upper() if m else None
            stmt = _stmt(sql, tuple(params or ()))
            stmt["want_rows"] = True
            reqs = []
            begin = word is None and not self._in_txn and _AUTOBEGIN.match(sql)
            if begin:
                reqs.append({"type": "execute", "stmt": {"sql": "BEGIN", "want_rows": False}})
            reqs.append({"type": "execute", "stmt": stmt})
            opens = bool(begin) or word == "BEGIN"
            closes = word in ("COMMIT", "END", "ROLLBACK")
            keep = (self._in_txn or opens) and not closes
            results = self._send(reqs, keep)
            res = _result(results[len(reqs) - 1])   # the statement's (a close may follow)
            if isinstance(res, sqlite3.Error) and _SELECT.match(sql) \
                    and (results[len(reqs) - 1]["error"].get("code") == "RESPONSE_TOO_LARGE"):
                res = self._stream(stmt)
            if begin:
                b = _result(results[0])
                if isinstance(b, sqlite3.Error):
                    self._close_stream()
                    raise b
            if isinstance(res, sqlite3.Error):
                if begin:   # the statement failed: its implicit transaction holds nothing
                    self._rollback_locked()
                elif not self._in_txn and keep:
                    self._close_stream()
                raise res
            if opens:
                self._in_txn = True
            if closes:
                self._in_txn = False
            return RawCursor(res["result"])

    def _stream(self, stmt):
        """A SELECT whose rows don't fit in one pipeline reply (the server caps
        its size): the same statement on /v3/cursor, which has no such cap. Its
        rows read aren't reported, so `usage` misses them."""
        body = {"baton": self._baton, "batch": {"steps": [{"stmt": stmt}]}}
        try:
            out = self._client._post(body, self._base, "/v3/cursor", _cursor_result)
        except sqlite3.Error:
            self._baton, self._in_txn = None, False
            raise
        self._baton, self._base = out.get("baton"), out.get("base_url") or self._base
        if not self._in_txn:
            self._close_stream()
        return _result(out["cursor"])

    def executescript(self, script):
        with self._lock:
            keep = self._in_txn
            res = _result(self._send([{"type": "sequence", "sql": script}], keep)[0])
            if isinstance(res, sqlite3.Error):
                raise res
            return RawCursor({})

    def _close_stream(self):
        if self._baton:
            try:
                self._send([], keep=False)
            except sqlite3.Error:
                pass
        self._baton, self._in_txn = None, False

    def _rollback_locked(self):
        if self._in_txn and self._baton:
            try:
                self._send([{"type": "execute", "stmt": {"sql": "ROLLBACK"}}], keep=False)
            except sqlite3.Error:
                pass
        self._baton, self._in_txn = None, False

    def commit(self):
        with self._lock:
            if not self._in_txn:
                return
            res = _result(self._send([{"type": "execute", "stmt": {"sql": "COMMIT"}}], keep=False)[0])
            self._in_txn = False
            if isinstance(res, sqlite3.Error):
                raise res

    def rollback(self):
        with self._lock:
            self._rollback_locked()

    def close(self):
        with self._lock:
            self._rollback_locked()
            self._client._close()
