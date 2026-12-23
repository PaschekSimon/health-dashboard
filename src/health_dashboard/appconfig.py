"""Small JSON settings kept with the data rather than only as files:
settings.json (watch, first day) and scores_config.json (score calibration).

Where a value is read from, first hit wins:

    1. the environment: HEALTH_SETTINGS_JSON / HEALTH_SCORES_CONFIG_JSON,
       each a JSON object (for a host without a data folder)
    2. the file in the data folder (data/settings.json, data/scores_config.json),
       which is copied into the app_config table whenever the two differ, so a
       copy of health.db (or the cloud database) carries it along
    3. the app_config table in health.db

So on the PC the file stays the thing to edit, and a host with no data folder
(Vercel, GitHub Actions) reads the copy in the database. Saving writes the
table, and the file too when the data folder exists. Nothing here needs a
writable data folder: a database that can't be reached or written is skipped
and the value comes from the next place, or is missing.
"""

import json
import logging
import os
import sqlite3
from datetime import datetime

from . import db
from .config import Paths

logger = logging.getLogger(__name__)

SCHEMA = """CREATE TABLE IF NOT EXISTS app_config (
    key TEXT PRIMARY KEY,         -- 'settings' or 'scores_config'
    value TEXT NOT NULL,          -- the JSON object
    updated_at TEXT NOT NULL
)"""

# key -> (environment variable, file name in the data folder)
KEYS = {
    "settings": ("HEALTH_SETTINGS_JSON", "settings.json"),
    "scores_config": ("HEALTH_SCORES_CONFIG_JSON", "scores_config.json"),
}


def _connect(paths: Paths, timeout=10):
    """A connection to health.db, or None when there is none. The one place
    this module opens the database."""
    if not db.exists("health", paths.health_db):
        return None
    return db.connect("health", path=paths.health_db, timeout=timeout)


# (database, key) -> the text last copied there from the file, so reading
# settings on every request doesn't touch the database each time.
_mirrored: dict = {}


def _read_table(paths, key):
    try:
        conn = _connect(paths)
    except sqlite3.Error:
        return None
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT value FROM app_config WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:  # no table yet
        return None
    finally:
        conn.close()
    return row[0] if row else None


def _write_table(paths, key, text, timeout=10):
    """Store text under key unless it is already there. Returns True if it wrote."""
    try:
        conn = _connect(paths, timeout)
        if conn is None:
            return False
        try:
            conn.execute(SCHEMA)
            cur = conn.execute(
                "INSERT INTO app_config (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at "
                "WHERE app_config.value IS NOT excluded.value",
                (key, text, datetime.now().isoformat(timespec="seconds")))
            conn.commit()
            _mirrored[(str(paths.health_db), key)] = text
            return cur.rowcount > 0
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.debug("could not store %s in app_config: %s", key, type(e).__name__)
        return False


def _parse(text, where):
    try:
        value = json.loads(text)
    except ValueError:
        logger.warning("%s is not valid JSON; ignored", where)
        return None
    if not isinstance(value, dict):
        logger.warning("%s is not a JSON object; ignored", where)
        return None
    return value


def load(paths: Paths, key: str) -> dict:
    """The JSON object stored under key ('settings' or 'scores_config'), or {}."""
    env_name, file_name = KEYS[key]
    env = os.environ.get(env_name, "").strip()
    if env:
        value = _parse(env, env_name)
        if value is not None:
            return value
    f = paths.data / file_name
    if f.is_file():
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            text = None
        value = _parse(text, str(f)) if text is not None else None
        if value is not None:
            text = _canonical(value)
            if _mirrored.get((str(paths.health_db), key)) != text:
                # A short wait: a sync holding the database must not stall a
                # request; the copy is tried again on the next read.
                _write_table(paths, key, text, timeout=1)
            return value
    text = _read_table(paths, key)
    if text is not None:
        value = _parse(text, f"app_config[{key}]")
        if value is not None:
            return value
    return {}


def save(paths: Paths, key: str, value: dict) -> None:
    """Store value under key: in app_config, and in the file when the data
    folder exists (the PC). Fails only if neither could be written."""
    text = json.dumps(value, indent=2, default=str)
    in_table = _write_table(paths, key, _canonical(json.loads(text)))
    if paths.data.is_dir():
        (paths.data / KEYS[key][1]).write_text(text, encoding="utf-8")
    elif not in_table and _read_table(paths, key) != _canonical(json.loads(text)):
        raise OSError(f"nowhere to save {key}: no data folder and no database")


def _canonical(value) -> str:
    """One spelling per value, so an unchanged file is never rewritten into the table."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
