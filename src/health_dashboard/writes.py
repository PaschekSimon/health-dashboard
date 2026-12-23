"""Write only what changed.

Turso's free plan counts every row written and blocks the database past 10M a
month. A sync re-reads the last two days and the derived steps recompute their
whole history, so writing every row each time (INSERT OR REPLACE, DROP TABLE +
rebuild) would cost ~100k writes a run. These helpers insert new rows and
update a row only when one of its values differs, so re-writing data that is
already there writes nothing:

    upsert_changed(conn, "hr_samples", rows)          # columns and key from the table
    sync_table(conn, "analysis_daily", columns, "night", rows)   # derived table

Every step prints `rows written: N` at its end (see `report`), which the job
runner stores per step in sync_runs.
"""

ROWS_WRITTEN = "rows written: "


def table_info(conn, table):
    """(columns, primary-key columns) of `table`, in table order."""
    info = conn.execute(f"PRAGMA table_info('{table}')").fetchall()
    columns = [r[1] for r in info]
    key = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
    return columns, key


def upsert_sql(table, columns, key):
    """INSERT ... ON CONFLICT(key) DO UPDATE ... WHERE a value differs. `IS NOT`
    treats two NULLs as equal and NULL vs a value as different."""
    columns, key = list(columns), list(key)
    sql = (f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
           f"ON CONFLICT({', '.join(key)}) DO ")
    rest = [c for c in columns if c not in key]
    if not rest:
        return sql + "NOTHING"
    return (sql + "UPDATE SET " + ", ".join(f"{c} = excluded.{c}" for c in rest)
            + " WHERE " + " OR ".join(f"{table}.{c} IS NOT excluded.{c}" for c in rest))


def _count(cur):
    n = getattr(cur, "rowcount", -1)
    return n if n and n > 0 else 0


def upsert_changed(conn, table, rows, columns=None, key=None):
    """Insert rows that are new and update rows whose values changed. Rows are
    sequences in `columns` order (default: all the table's columns). Returns
    the rows written."""
    if columns is None or key is None:
        all_cols, pk = table_info(conn, table)
        columns = all_cols if columns is None else columns
        key = pk if key is None else key
    return _count(conn.executemany(upsert_sql(table, columns, key), rows))


def sync_table(conn, table, columns, key, rows):
    """Make derived `table` hold exactly `rows` (dicts or sequences in
    `columns` order), keyed by the single column `key`, writing only the
    differences: new rows, changed rows and rows that are gone. The table is
    created untyped (key TEXT PRIMARY KEY), and recreated if its columns
    changed. Returns the rows written; doesn't commit."""
    columns = list(columns)
    have, pk = table_info(conn, table)
    if have and (have != columns or pk != [key]):
        conn.execute(f"DROP TABLE {table}")
        have = []
    if not have:
        conn.execute(f"CREATE TABLE {table} ("
                     + ", ".join(c + (" TEXT PRIMARY KEY" if c == key else "") for c in columns) + ")")
    values = [tuple(r[c] for c in columns) if isinstance(r, dict) else tuple(r) for r in rows]
    i = columns.index(key)
    keep = {v[i] for v in values}
    gone = [(k,) for (k,) in conn.execute(f"SELECT {key} FROM {table}") if k not in keep]
    n = _count(conn.executemany(f"DELETE FROM {table} WHERE {key} = ?", gone)) if gone else 0
    return n + upsert_changed(conn, table, values, columns, [key])


def changes(conn):
    """Rows this connection has written so far, triggers included."""
    return getattr(conn, "total_changes", 0)


def report(n):
    """Print the line the job runner reads into sync_runs."""
    print(f"{ROWS_WRITTEN}{n}", flush=True)
