"""A small libSQL server stand-in for tests: the part of Hrana over HTTP
(/v2/pipeline) that mirror.Remote uses, on a local SQLite file.

    with FakeHrana(path) as server:
        server.url    # http://127.0.0.1:<port>
"""

import base64
import json
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _arg(v):
    t = v["type"]
    if t == "null":
        return None
    if t == "integer":
        return int(v["value"])
    if t == "float":
        return float(v["value"])
    if t == "text":
        return v["value"]
    if t == "blob":
        b = v["base64"]
        return base64.b64decode(b + "=" * (-len(b) % 4))
    raise ValueError(t)


def _val(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, str):
        return {"type": "text", "value": v}
    return {"type": "blob", "base64": base64.b64encode(v).decode()}


class FakeHrana:
    def __init__(self, path, fail_on=None, port=0, idle=10.0, max_rows=None):
        self.path = path
        self.idle = idle             # seconds a stream may sit unused
        self.fail_on = fail_on       # a substring: statements containing it fail
        self.max_rows = max_rows     # more rows than this don't fit in a pipeline reply
        self.cursors = 0             # /v3/cursor requests
        self.cut = False             # end cursor replies before their step_end
        self.streams = {}
        self.requests = 0
        self.statements = []         # every SQL text executed, in order
        self.lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"   # keep-alive, as Turso does
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/v3/cursor":
                    status, data = server.cursor(body)
                else:
                    status, out = server.pipeline(body)
                    data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.httpd.shutdown()
        for c, _ in self.streams.values():
            c.close()

    def _exec(self, conn, stmt):
        sql = stmt["sql"]
        self.statements.append(sql)
        if self.fail_on and self.fail_on in sql:
            raise sqlite3.OperationalError("refused by the test")
        before = conn.total_changes
        cur = conn.execute(sql, [_arg(a) for a in stmt.get("args", [])])
        cols, rows = [], []
        if cur.description:
            cols = [{"name": d[0], "decltype": None} for d in cur.description]
            rows = [[_val(v) for v in r] for r in cur.fetchall()] if stmt.get("want_rows", True) else []
        changed = conn.total_changes != before
        # Turso counts rows scanned; rows returned is close enough here
        return {"cols": cols, "rows": rows, "affected_row_count": max(cur.rowcount, 0),
                "rows_read": len(rows), "rows_written": max(cur.rowcount, 0),
                "last_insert_rowid": str(conn.execute("SELECT last_insert_rowid()").fetchone()[0]) if changed else None}

    @staticmethod
    def _cond(c, results, errors):
        t = c["type"]
        if t == "ok":
            return results[c["step"]] is not None
        if t == "error":
            return errors[c["step"]] is not None
        if t == "not":
            return not FakeHrana._cond(c["cond"], results, errors)
        if t == "and":
            return all(FakeHrana._cond(x, results, errors) for x in c["conds"])
        if t == "or":
            return any(FakeHrana._cond(x, results, errors) for x in c["conds"])
        raise ValueError(t)

    def cursor(self, body):
        """One SELECT on a stream, as lines of JSON."""
        with self.lock:
            self.cursors += 1
            conn, _ = self.streams.pop(body["baton"]) if body.get("baton") else (
                sqlite3.connect(self.path, isolation_level=None, check_same_thread=False), 0)
            baton = f"c{self.cursors}"
            self.streams[baton] = (conn, time.monotonic())
            lines = [{"baton": baton, "base_url": None}]
            try:
                r = self._exec(conn, body["batch"]["steps"][0]["stmt"])
                lines.append({"type": "step_begin", "step": 0, "cols": r["cols"]})
                lines += [{"type": "row", "row": row} for row in r["rows"]]
                if not self.cut:
                    lines.append({"type": "step_end", "affected_row_count": 0, "last_insert_rowid": None})
            except sqlite3.Error as e:
                lines.append({"type": "step_error", "step": 0, "error": {"message": str(e)}})
            return 200, "".join(json.dumps(x) + "\n" for x in lines).encode()

    def pipeline(self, body):
        with self.lock:
            self.requests += 1
            baton = body.get("baton")
            conn, last = self.streams.pop(baton, (None, 0)) if baton else (None, 0)
            if conn is not None and time.monotonic() - last > self.idle:   # Turso drops idle streams
                conn.close()
                conn = None
            if baton and conn is None:
                return 400, {"message": "The stream has expired due to inactivity", "code": "STREAM_EXPIRED"}
            if conn is None:
                conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
            results, closed = [], False
            for req in body["requests"]:
                if req["type"] == "close":
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    conn.close()
                    closed = True
                    results.append({"type": "ok", "response": {"type": "close"}})
                elif req["type"] == "execute":
                    try:
                        r = self._exec(conn, req["stmt"])
                        if self.max_rows is not None and len(r["rows"]) > self.max_rows:
                            results.append({"type": "error", "error": {"message": "Response is too large",
                                                                       "code": "RESPONSE_TOO_LARGE"}})
                            continue
                        results.append({"type": "ok", "response": {"type": "execute", "result": r}})
                    except sqlite3.Error as e:
                        results.append({"type": "error", "error": {"message": str(e)}})
                elif req["type"] == "sequence":
                    try:
                        self.statements.append(req["sql"])
                        conn.executescript(req["sql"])
                        results.append({"type": "ok", "response": {"type": "sequence"}})
                    except sqlite3.Error as e:
                        results.append({"type": "error", "error": {"message": str(e)}})
                elif req["type"] == "batch":
                    res, err = [], []
                    for step in req["batch"]["steps"]:
                        if "condition" in step and not self._cond(step["condition"], res, err):
                            res.append(None)
                            err.append(None)
                            continue
                        try:
                            res.append(self._exec(conn, step["stmt"]))
                            err.append(None)
                        except sqlite3.Error as e:
                            res.append(None)
                            err.append({"message": str(e)})
                    results.append({"type": "ok", "response": {"type": "batch",
                                                               "result": {"step_results": res, "step_errors": err}}})
                else:
                    raise ValueError(req["type"])
            new = None
            if not closed:
                new = secrets.token_hex(8)
                self.streams[new] = (conn, time.monotonic())
            return 200, {"baton": new, "base_url": None, "results": results}


if __name__ == "__main__":   # python tests/hrana_fake.py FILE PORT: serve FILE until stopped
    import sys
    with FakeHrana(sys.argv[1], port=int(sys.argv[2])):
        while True:
            time.sleep(3600)
