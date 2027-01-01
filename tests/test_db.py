"""db.connect and its libsql wrapper behave like the sqlite3 connections the app
was written for.

Each test runs on plain SQLite (the reference), on the libsql client with a
local file, and on a libSQL server when TURSO_TEST_HEALTH_URL is set (CI starts
one, see .github/workflows/tests.yml). The libsql runs skip where libsql isn't
installed (`uv sync --extra turso`).
"""

import importlib.util
import os
import sqlite3
import time
from datetime import date, datetime

import pytest

from health_dashboard import db

HAS_LIBSQL = importlib.util.find_spec("libsql") is not None
SERVER = os.environ.get("TURSO_TEST_HEALTH_URL")

DRIVERS = ["sqlite",
           pytest.param("libsql-file", marks=pytest.mark.skipif(not HAS_LIBSQL, reason="libsql not installed")),
           pytest.param("server", marks=pytest.mark.skipif(not (HAS_LIBSQL and SERVER),
                                                            reason="no libSQL server (TURSO_TEST_HEALTH_URL)"))]


def wipe(conn):
    """Drop everything in a server database, so each test starts empty."""
    objs = conn.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
                        "AND type IN ('table', 'view', 'trigger')").fetchall()
    for kind, name in sorted(objs, key=lambda o: o[0] != "trigger"):
        conn.execute(f'DROP {kind.upper()} IF EXISTS "{name}"')
    conn.commit()


@pytest.fixture(params=DRIVERS)
def opener(request, tmp_path, monkeypatch):
    """opener(readonly=False) -> a connection to the same database each call."""
    monkeypatch.delenv("TURSO_HEALTH_URL", raising=False)
    monkeypatch.delenv(db.DRIVER_ENV, raising=False)
    path = tmp_path / "t.db"
    if request.param == "libsql-file":
        monkeypatch.setenv(db.DRIVER_ENV, "libsql")
    elif request.param == "server":
        monkeypatch.setenv("TURSO_HEALTH_URL", SERVER)
        monkeypatch.setenv("TURSO_AUTH_TOKEN", os.environ.get("TURSO_TEST_AUTH_TOKEN", ""))
        c = db.connect("health")
        wipe(c)
        c.close()
    sqlite3.connect(path).close()  # the file exists, like a database a sync already made

    def open_(readonly=False):
        return db.connect("health", readonly=readonly, path=path)

    open_.driver = request.param
    return open_


@pytest.fixture
def conn(opener):
    c = opener()
    c.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT UNIQUE, v REAL);"
                    "CREATE TABLE dirty (day TEXT PRIMARY KEY);"
                    "CREATE TRIGGER t_ins AFTER INSERT ON t BEGIN "
                    "INSERT OR IGNORE INTO dirty VALUES (NEW.day); END;")
    yield c
    c.close()


def test_local_is_plain_sqlite(tmp_path, monkeypatch):
    for k in ("TURSO_HEALTH_URL", "TURSO_CACHE_URL", db.DRIVER_ENV):
        monkeypatch.delenv(k, raising=False)
    c = db.connect("health", path=tmp_path / "x.db")
    assert type(c) is sqlite3.Connection
    c.close()
    assert not db.is_remote("health") and not db.is_remote("cache")


def test_url_switches_each_database_on_its_own(monkeypatch):
    monkeypatch.setenv("TURSO_HEALTH_URL", "libsql://health-x.turso.io")
    monkeypatch.delenv("TURSO_CACHE_URL", raising=False)
    assert db.is_remote("health") and db.exists("health", "/nowhere.db")
    assert not db.is_remote("cache")
    with pytest.raises(ValueError):
        db.remote_url("other")


def test_rows_by_name_and_index(conn):
    conn.execute("INSERT INTO t (day, v) VALUES (?, ?)", ("2026-01-01", 1.5))
    conn.row_factory = sqlite3.Row
    r = conn.execute("SELECT day, v FROM t").fetchone()
    assert r["day"] == "2026-01-01" and r[1] == 1.5 and r["DAY"] == "2026-01-01"
    assert dict(r) == {"day": "2026-01-01", "v": 1.5} and r.keys() == ["day", "v"]
    assert list(r) == ["2026-01-01", 1.5] and len(r) == 2


def test_cursor_api(conn):
    cur = conn.execute("INSERT INTO t (day, v) VALUES ('a', 1)")
    assert cur.rowcount == 1 and cur.lastrowid == 1
    conn.execute("INSERT INTO t (day, v) VALUES ('b', 2)")
    assert [r for r in conn.execute("SELECT day FROM t ORDER BY day")] == [("a",), ("b",)]
    assert conn.execute("SELECT day FROM t ORDER BY day").fetchmany(1) == [("a",)]
    assert conn.execute("SELECT day, v FROM t").description[1][0] == "v"
    assert conn.execute("SELECT 1 WHERE 0").fetchone() is None
    assert conn.execute("UPDATE t SET v = v + 1").rowcount == 2


@pytest.mark.filterwarnings("ignore:The default date:DeprecationWarning")
def test_parameters(conn):
    conn.execute("INSERT INTO t (day, v) VALUES (:day, :v)", {"day": date(2026, 1, 2), "v": 3})
    assert conn.execute("SELECT day FROM t WHERE v = :v AND day != ':v'", {"v": 3}).fetchone() == ("2026-01-02",)
    assert conn.execute("SELECT ?", (datetime(2026, 1, 2, 3, 4, 5),)).fetchone() == ("2026-01-02 03:04:05",)
    for v in (0.1 + 0.2, 1e-7 / 3, -7.25, 1e300):   # a server's JSON floats lose the last digit (hrana._exact_float)
        assert conn.execute("SELECT ?", (v,)).fetchone() == (v,)
    assert conn.execute("SELECT ?, ?, ?", (None, b"\x00\x01", True)).fetchone() == (None, b"\x00\x01", 1)


def test_executemany_batches_and_fires_triggers(conn):
    rows = [(f"d{i:05d}", i * 0.5) for i in range(1234)]
    cur = conn.executemany("INSERT INTO t (day, v) VALUES (?, ?)", rows)
    assert cur.rowcount == 1234
    conn.executemany("INSERT INTO t (day, v) VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET v = excluded.v",
                     [("d00000", 99.0), ("new", 1.0)])
    conn.executemany("INSERT OR IGNORE INTO t (day, v) VALUES (?, ?)", [("d00001", -1.0)])
    conn.executemany("UPDATE t SET v = ? WHERE day = ?", [(7.0, "d00002"), (8.0, "d00003")])
    conn.executemany("INSERT INTO t (day, v) VALUES (:d, :v)", [{"d": "named", "v": 2}])
    conn.commit()
    assert conn.execute("SELECT count(*) FROM t").fetchone() == (1236,)
    assert conn.execute("SELECT count(*) FROM dirty").fetchone() == (1236,)
    got = dict(conn.execute("SELECT day, v FROM t WHERE day IN ('d00000', 'd00001', 'd00002', 'd00003')"))
    assert got == {"d00000": 99.0, "d00001": 0.5, "d00002": 7.0, "d00003": 8.0}


def test_commit_rollback_and_with(opener, conn):
    conn.execute("INSERT INTO t (day) VALUES ('kept')")
    conn.commit()
    conn.execute("INSERT INTO t (day) VALUES ('dropped')")
    conn.rollback()
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute("INSERT INTO t (day) VALUES ('also dropped')")
            conn.execute("INSERT INTO t (day) VALUES ('kept')")  # UNIQUE fails
    with conn:
        conn.execute("INSERT INTO t (day) VALUES ('committed by with')")
    other = opener()
    assert sorted(d for (d,) in other.execute("SELECT day FROM t")) == ["committed by with", "kept"]
    other.close()


def test_errors_are_sqlite3_errors(conn):
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("SELECT * FROM missing")
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("SELEKT 1")
    conn.close()
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_readonly_refuses_writes(opener, conn):
    conn.execute("INSERT INTO t (day) VALUES ('x')")
    conn.commit()
    ro = opener(readonly=True)
    try:
        assert ro.execute("SELECT count(*) FROM t").fetchone() == (1,)
        assert [r[1] for r in ro.execute("PRAGMA table_info(t)")] == ["id", "day", "v"]
        for sql in ("INSERT INTO t (day) VALUES ('y')", "DELETE FROM t", "DROP TABLE t",
                    "CREATE TABLE u (a)", "PRAGMA user_version = 3"):
            with pytest.raises(sqlite3.OperationalError):
                ro.execute(sql)
    finally:
        ro.close()


def test_readonly_never_creates_a_local_file(tmp_path, monkeypatch, opener):
    if opener.driver == "server":
        pytest.skip("a server database always exists")
    with pytest.raises(sqlite3.OperationalError):
        db.connect("health", readonly=True, path=tmp_path / "missing.db")
    assert not (tmp_path / "missing.db").exists()


def test_executescript_with_its_own_transaction(conn):
    conn.execute("INSERT INTO t (day) VALUES ('before')")   # pending, committed first like sqlite3
    conn.executescript("BEGIN; ALTER TABLE t RENAME TO t_old; "
                       "CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT UNIQUE, v REAL, w TEXT); "
                       "INSERT INTO t (id, day, v) SELECT id, day, v FROM t_old; DROP TABLE t_old; COMMIT;")
    assert conn.execute("SELECT day, w FROM t").fetchall() == [("before", None)]


def test_local_only_pragmas_are_harmless(conn):
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("PRAGMA busy_timeout = 1000; CREATE TABLE IF NOT EXISTS z (a);")
    assert conn.execute("SELECT count(*) FROM z").fetchone() == (0,)


@pytest.mark.skipif(not (HAS_LIBSQL and SERVER), reason="no libSQL server (TURSO_TEST_HEALTH_URL)")
def test_idle_server_connection(opener, monkeypatch):
    """The server drops a stream after some idle seconds. Reads go on on a
    new one; pending writes can't be saved, so that is an error, not silence."""
    if opener.driver != "server":
        pytest.skip("only a server drops idle connections")
    idle = float(os.environ.get("TURSO_TEST_IDLE_SECONDS", "15"))
    c, saved = opener(), opener()
    c.execute("CREATE TABLE q (a)")
    c.execute("INSERT INTO q VALUES (1)")
    c.commit()
    assert saved.execute("SELECT count(*) FROM q").fetchone() == (1,)
    c.execute("INSERT INTO q VALUES (2)")
    time.sleep(idle)
    saved.commit()  # nothing pending: fine
    assert saved.execute("SELECT count(*) FROM q").fetchone() == (1,)
    saved.close()
    with pytest.raises(sqlite3.OperationalError, match="idle too long"):
        c.execute("INSERT INTO q VALUES (3)")
    assert c.execute("SELECT a FROM q").fetchall() == [(1,)]
    c.close()


def test_total_changes(opener, conn):
    start = conn.total_changes
    conn.executemany("INSERT INTO t (day, v) VALUES (?, ?)", [("a", 1), ("b", 2)])
    conn.execute("UPDATE t SET v = 5 WHERE day = 'a'")
    conn.commit()
    # 2 rows + 1 update, + 2 trigger rows except on a server (see db.py)
    assert conn.total_changes - start == (3 if opener.driver == "server" else 5)
