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


class FakeHrana:
    def __init__(self, path, fail_on=None):
        self.path = path
        self.fail_on = fail_on       # a substring: statements containing it fail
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
                out = server.pipeline(body)
                data = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.httpd.shutdown()
        for c in self.streams.values():
            c.close()

    def _exec(self, conn, stmt):
        sql = stmt["sql"]
        self.statements.append(sql)
        if self.fail_on and self.fail_on in sql:
            raise sqlite3.OperationalError("refused by the test")
        cur = conn.execute(sql, [_arg(a) for a in stmt.get("args", [])])
        return {"cols": [], "rows": [], "affected_row_count": max(cur.rowcount, 0), "last_insert_rowid": None}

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

    def pipeline(self, body):
        with self.lock:
            self.requests += 1
            baton = body.get("baton")
            conn = self.streams.pop(baton, None) if baton else None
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
                        results.append({"type": "ok", "response": {"type": "execute", "result": r}})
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
                self.streams[new] = conn
            return {"baton": new, "base_url": None, "results": results}
