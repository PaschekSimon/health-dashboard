"""The cloud sync's local copies (mirror.py): the steps run on a SQLite copy,
and what they write reaches the server in a few requests, so the server ends
up holding exactly what the copy holds. The server here is tests/hrana_fake.py
on a SQLite file; the libSQL CI job runs test_mirror_on_libsql_server against
a real libSQL server (sqld), downloads included."""

import os
import shutil
import sqlite3

import pytest
from conftest import fixture_context, read_scores, run_scores
from fixture_db import make_fixture
from hrana_fake import FakeHrana

from health_dashboard import db, mirror
from health_dashboard.analysis import daily_check, run_report, weekly_summary
from health_dashboard.scores import healthspan, recovery, strain


@pytest.fixture(autouse=True)
def _closed():
    yield
    mirror.close_mirrors()


def dump(path):
    """Every table's rows, sorted, plus the schema: what 'the same database' means here."""
    conn = sqlite3.connect(path)
    try:
        out = {}
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            out[name] = sorted(conn.execute(f'SELECT * FROM "{name}"').fetchall(), key=repr)
        out["schema"] = sorted(conn.execute("SELECT type, name, sql FROM sqlite_master "
                                            "WHERE name NOT LIKE 'sqlite_%'").fetchall(), key=repr)
        return out
    finally:
        conn.close()


def run_all(fx):
    with fixture_context(fx) as ctx:
        strain.compute(ctx, verbose=False)
        recovery.compute(ctx, verbose=False)
        healthspan.compute(ctx, verbose=False)
        daily_check.run(ctx)
        run_report.run(ctx)
        weekly_summary.run(ctx)


@pytest.fixture(scope="module")
def synced(tmp_path_factory):
    """The fixture scored on plain SQLite (the reference), and the same raw data
    scored through a mirror whose server is a fake on a third copy."""
    ref = make_fixture(tmp_path_factory.mktemp("ref"), days=14)
    expected = run_scores(ref)["tables"]
    server_dir = tmp_path_factory.mktemp("server")
    copy_dir = tmp_path_factory.mktemp("copy")
    raw = make_fixture(tmp_path_factory.mktemp("raw"), days=14)
    with sqlite3.connect(raw.mcp_db) as mcp:  # run_report reads GPS tracks from it
        mcp.execute("CREATE TABLE IF NOT EXISTS exercise_routes (log_id TEXT PRIMARY KEY, date TEXT NOT NULL, "
                    "tcx TEXT, provider TEXT)")
    for d in (server_dir, copy_dir):
        shutil.copy2(raw.health_db, d / "health.db")
        shutil.copy2(raw.mcp_db, d / "google_health.db")
    with FakeHrana(server_dir / "health.db") as hs, FakeHrana(server_dir / "google_health.db") as cs:
        mirror.register("health", copy_dir / "health.db", hs.url)
        mirror.register("cache", copy_dir / "google_health.db", cs.url)
        run_all(raw)       # raw's paths are ignored: db.connect goes to the copies
        sent = mirror.close_mirrors(flush=True)
        yield {"expected": expected, "server": server_dir, "copy": copy_dir, "sent": sent, "requests": hs.requests}


def test_server_holds_exactly_what_the_copy_holds(synced):
    assert dump(synced["server"] / "health.db") == dump(synced["copy"] / "health.db")
    assert dump(synced["server"] / "google_health.db") == dump(synced["copy"] / "google_health.db")


def test_scores_match_plain_sqlite(synced):
    assert read_scores(synced["server"] / "health.db") == synced["expected"]


def test_writes_go_in_few_requests(synced):
    statements, requests = synced["sent"]["health"]
    assert statements > 0
    assert requests == synced["requests"]
    assert requests < statements / 3   # batched, not one round trip per statement


def test_a_second_run_sends_almost_nothing(synced, tmp_path):
    """Upserts of unchanged rows change nothing locally, so they aren't sent."""
    shutil.copy2(synced["server"] / "health.db", tmp_path / "health.db")
    shutil.copy2(synced["server"] / "google_health.db", tmp_path / "google_health.db")
    server = tmp_path / "server.db"
    shutil.copy2(tmp_path / "health.db", server)
    with FakeHrana(server) as hs:
        mirror.register("health", tmp_path / "health.db", hs.url)
        mirror.register("cache", tmp_path / "google_health.db", hs.url + "/unused")
        fx = make_fixture(tmp_path / "fx", days=14)
        with fixture_context(fx) as ctx:
            strain.compute(ctx, verbose=False)
        statements, _ = mirror.close_mirrors(flush=True)["health"]
    assert statements < 20
    assert dump(server) == dump(tmp_path / "health.db")


@pytest.fixture
def one_table(tmp_path):
    local, remote = tmp_path / "local.db", tmp_path / "remote.db"
    for p in (local, remote):
        with sqlite3.connect(p) as c:
            c.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v)")
            c.execute("INSERT INTO t VALUES (1, 'a')")
    return local, remote


def test_values_of_every_type_arrive_unchanged(one_table):
    local, remote = one_table
    with FakeHrana(remote) as s:
        mirror.register("health", local, s.url)
        conn = db.connect("health")
        rows = [(2, None), (3, 7), (4, 2.5), (5, "x'y"), (6, b"\x00\xff"), (7, 2**62), (8, 0.1 + 0.2)]
        conn.executemany("INSERT INTO t VALUES (?, ?)", rows)
        conn.execute("UPDATE t SET v = :v WHERE k = :k", {"v": "named", "k": 1})
        conn.commit()
        conn.close()
        mirror.flush_mirrors()
    assert dump(remote) == dump(local)


def test_a_refused_flush_leaves_the_server_unchanged_and_stops_the_copy(one_table):
    local, remote = one_table
    before = dump(remote)
    with FakeHrana(remote, fail_on="'boom'") as s:
        m = mirror.register("health", local, s.url)
        conn = db.connect("health")
        conn.execute("INSERT INTO t VALUES (2, 'fine')")
        conn.commit()
        conn.execute("INSERT INTO t VALUES (3, 'boom')")
        conn.commit()
        conn.close()
        with pytest.raises(sqlite3.OperationalError):
            mirror.flush_mirrors()
        assert m.broken
        with pytest.raises(sqlite3.OperationalError):
            db.connect("health")
    assert dump(remote) == before   # all of it or nothing


def test_unchanged_rows_and_reads_are_not_sent(one_table):
    local, remote = one_table
    with FakeHrana(remote) as s:
        mirror.register("health", local, s.url)
        conn = db.connect("health")
        conn.execute("SELECT * FROM t").fetchall()
        conn.execute("INSERT INTO t VALUES (1, 'a') ON CONFLICT(k) DO UPDATE SET v = excluded.v "
                     "WHERE t.v IS NOT excluded.v")
        conn.execute("DELETE FROM t WHERE k = 99")
        conn.commit()
        conn.close()
        assert s.requests == 0


def test_schema_changes_outside_a_transaction_are_sent_at_once(one_table):
    local, remote = one_table
    with FakeHrana(remote) as s:
        mirror.register("health", local, s.url)
        conn = db.connect("health")
        conn.execute("CREATE TABLE u (x)")
        conn.executescript("CREATE TABLE IF NOT EXISTS w (y); CREATE INDEX IF NOT EXISTS wy ON w (y);")
        conn.close()   # no commit: sqlite3 has committed DDL already, so must the server
        mirror.flush_mirrors()
    assert dump(remote) == dump(local)


def test_read_only_connections_read_the_copy(one_table):
    local, remote = one_table
    mirror.register("health", local, "http://127.0.0.1:9")
    conn = db.connect("health", readonly=True)
    assert conn.execute("SELECT v FROM t").fetchone()[0] == "a"
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO t VALUES (5, 'no')")
    conn.close()


def test_rows_read_and_written_are_counted(one_table):
    from health_dashboard import hrana
    _, remote = one_table
    with FakeHrana(remote) as s:
        conn = hrana.RawConnection(s.url)
        read0, written0 = hrana.usage["rows_read"], hrana.usage["rows_written"]
        conn.execute("INSERT INTO t VALUES (2, 'b')")
        conn.commit()
        assert conn.execute("SELECT * FROM t").fetchall() == [(1, "a"), (2, "b")]
        conn.close()
    assert hrana.usage["rows_read"] - read0 == 2
    assert hrana.usage["rows_written"] - written0 == 1


def test_a_read_too_large_for_one_reply_is_streamed(one_table):
    from health_dashboard import hrana
    _, remote = one_table
    rows = [(1, "a"), (2, None), (3, 2.5), (4, "x\ny"), (5, b"\x00\xff")]
    with FakeHrana(remote, max_rows=3) as s:
        conn = hrana.RawConnection(s.url)
        for r in rows[1:]:
            conn.execute("INSERT INTO t VALUES (?, ?)", r)
        cur = conn.execute("SELECT * FROM t WHERE k > ?", (0,))   # inside the open transaction
        assert cur.fetchall() == rows and [d[0] for d in cur.description] == ["k", "v"]
        assert conn.in_transaction
        conn.commit()
        assert conn.execute("SELECT * FROM t").fetchall() == rows
        assert s.cursors == 2 and not s.streams   # no stream left open
        assert conn.execute("SELECT * FROM t WHERE k < 3").fetchall() == rows[:2] and s.cursors == 2
        s.cut = True
        with pytest.raises(sqlite3.OperationalError, match="ended early"):
            conn.execute("SELECT * FROM t")
        conn.close()
    assert dump(remote)["t"] == sorted(rows, key=repr)


def test_http_url():
    assert mirror.http_url("libsql://db-me.turso.io") == "https://db-me.turso.io"
    assert mirror.http_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"


HEALTH_URL = os.environ.get("TURSO_TEST_HEALTH_URL")
CACHE_URL = os.environ.get("TURSO_TEST_CACHE_URL")


@pytest.mark.skipif(not (HEALTH_URL and CACHE_URL), reason="no libSQL server (TURSO_TEST_HEALTH_URL)")
def test_mirror_on_libsql_server(tmp_path, monkeypatch):
    """The writes against a real libSQL server (Hrana, floats included). The
    download needs Turso's export endpoint, which a local server doesn't have,
    so the copies are made from the same files that are uploaded."""
    import test_db_remote as tdr
    monkeypatch.delenv(db.DRIVER_ENV, raising=False)
    monkeypatch.setenv("TURSO_HEALTH_URL", HEALTH_URL)
    monkeypatch.setenv("TURSO_CACHE_URL", CACHE_URL)
    monkeypatch.setenv("TURSO_AUTH_TOKEN", os.environ.get("TURSO_TEST_AUTH_TOKEN", ""))
    fx = make_fixture(tmp_path / "fx", days=14)
    with sqlite3.connect(fx.mcp_db) as mcp:
        mcp.execute("CREATE TABLE IF NOT EXISTS exercise_routes (log_id TEXT PRIMARY KEY, date TEXT NOT NULL, "
                    "tcx TEXT, provider TEXT)")
    tdr.upload(fx.health_db, "health")
    tdr.upload(fx.mcp_db, "cache")
    token = os.environ.get("TURSO_TEST_AUTH_TOKEN", "")
    mirror.register("health", fx.health_db, HEALTH_URL, token)
    mirror.register("cache", fx.mcp_db, CACHE_URL, token)
    run_all(fx)
    local = dump(fx.health_db)
    statements, requests = mirror.close_mirrors(flush=True)["health"]
    assert statements > 0 and requests < statements
    conn = db.connect("health")
    try:
        for table, rows in local.items():
            if table == "schema":
                continue
            got = sorted((tuple(r) for r in conn.execute(f'SELECT * FROM "{table}"').fetchall()), key=repr)
            assert got == rows, table   # floats too: bit for bit
    finally:
        conn.close()
    assert any(local[t] for t in ("score_strain_daily", "score_recovery_daily", "analysis_daily"))


def test_floats_are_rebuilt_exactly_by_the_server():
    """Turso parses JSON floats only to within the last digit, so floats go as
    integers and the server computes the double (mirror._exact_float)."""
    import random

    from hrana_fake import _arg
    rnd = random.Random(2)
    values = ([rnd.uniform(-100, 100) for _ in range(2000)]
              + [rnd.uniform(0, 1) * 10 ** rnd.randint(-30, 30) for _ in range(2000)]
              + [0.0, 5.0, 0.1 + 0.2, -7.25, 1e300, 2.5e-300])
    conn = sqlite3.connect(":memory:")
    for v in values:
        stmt = mirror._stmt("SELECT ? -- a '?' in a comment", (v,))
        got = conn.execute(stmt["sql"], [_arg(a) for a in stmt["args"]]).fetchone()[0]
        assert got == v and isinstance(got, float), v
    stmt = mirror._stmt("INSERT INTO t VALUES (?, '?', ?)", (1, 0.3))
    assert stmt["sql"] == "INSERT INTO t VALUES (?, '?', (CAST(? AS REAL) / ? / ?))"
    assert all(a["type"] == "integer" for a in stmt["args"])
