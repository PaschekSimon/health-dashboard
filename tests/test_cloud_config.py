"""Settings and secrets without a data folder (appconfig.py, push.py's
VAPID_PRIVATE_KEY, google/auth.py's GOOGLE_* login, HEALTH_LOG_STDOUT): the
cloud reads them from the database or the environment, the PC keeps its files."""

import io
import json
import sqlite3
import urllib.request
from datetime import date

import pytest

from health_dashboard import appconfig, push
from health_dashboard.config import Paths, append_log
from health_dashboard.google import auth
from health_dashboard.settings import load_settings


def _paths(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    sqlite3.connect(data / "health.db").close()
    return Paths(data=data, mcp_db=tmp_path / "cache.db")


def _table(paths):
    conn = sqlite3.connect(paths.health_db)
    try:
        return dict(conn.execute("SELECT key, value FROM app_config"))
    finally:
        conn.close()


# ------------------------------------------------------------ app_config ----

def test_file_is_copied_to_the_table_and_read_from_there_once_gone(tmp_path):
    paths = _paths(tmp_path)
    paths.settings.write_text('{"watch": "Pixel Watch 3", "watch_start": "2026-08-19"}', encoding="utf-8")
    assert load_settings(paths).watch_start == date(2026, 8, 19)
    assert json.loads(_table(paths)["settings"]) == {"watch": "Pixel Watch 3", "watch_start": "2026-08-19"}

    paths.settings.unlink()  # like Vercel: only the database
    s = load_settings(paths)
    assert (s.watch, s.watch_start) == ("Pixel Watch 3", date(2026, 8, 19))


def test_the_file_wins_and_an_edit_reaches_the_table(tmp_path):
    paths = _paths(tmp_path)
    paths.settings.write_text('{"watch_start": "2026-08-19"}', encoding="utf-8")
    load_settings(paths)
    paths.settings.write_text('{"watch_start": "2026-09-01"}', encoding="utf-8")
    assert load_settings(paths).watch_start == date(2026, 9, 1)
    assert json.loads(_table(paths)["settings"]) == {"watch_start": "2026-09-01"}


def test_an_unchanged_file_is_not_written_again(tmp_path):
    paths = _paths(tmp_path)
    paths.scores_config.write_text('{"strain": {"k": 300}}', encoding="utf-8")
    appconfig.load(paths, "scores_config")
    appconfig._mirrored.clear()  # a new process
    assert appconfig._write_table(paths, "scores_config", appconfig._canonical({"strain": {"k": 300}})) is False


def test_environment_wins(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    paths.settings.write_text('{"watch_start": "2026-08-19"}', encoding="utf-8")
    monkeypatch.setenv("HEALTH_SETTINGS_JSON", '{"watch_start": "2026-10-01"}')
    assert load_settings(paths).watch_start == date(2026, 10, 1)
    monkeypatch.setenv("HEALTH_SETTINGS_JSON", "not json")  # ignored, not fatal
    assert load_settings(paths).watch_start == date(2026, 8, 19)


def test_save_writes_table_and_file(tmp_path):
    paths = _paths(tmp_path)
    appconfig.save(paths, "scores_config", {"strain": {"k": 250.5}})
    assert json.loads(paths.scores_config.read_text(encoding="utf-8")) == {"strain": {"k": 250.5}}
    assert json.loads(_table(paths)["scores_config"]) == {"strain": {"k": 250.5}}


def test_nothing_is_created_without_a_data_folder(tmp_path):
    paths = Paths(data=tmp_path / "missing", mcp_db=tmp_path / "cache.db")
    assert appconfig.load(paths, "settings") == {}
    assert load_settings(paths).watch == "Pixel Watch 3"
    with pytest.raises(OSError):
        appconfig.save(paths, "scores_config", {"strain": {"k": 1}})
    assert not paths.data.exists()


# ----------------------------------------------------------------- VAPID ----

def _pem():
    from py_vapid import Vapid
    v = Vapid()
    v.generate_keys()
    return v.private_pem().decode()


def test_vapid_key_from_the_environment_writes_no_file(tmp_path, monkeypatch):
    paths = Paths(data=tmp_path / "data", mcp_db=tmp_path / "cache.db")
    pem = _pem()
    monkeypatch.setenv("VAPID_PRIVATE_KEY", pem)
    key = push.public_key(paths)
    assert len(key) == 87
    assert not paths.data.exists()
    # a one-line secret with the newlines escaped is the same key
    monkeypatch.setenv("VAPID_PRIVATE_KEY", pem.replace("\n", "\\n"))
    assert push.public_key(paths) == key


def test_a_bad_vapid_key_does_not_echo_it(monkeypatch, tmp_path):
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "-----BEGIN PRIVATE KEY-----\nsecretgarbage\n-----END PRIVATE KEY-----")
    with pytest.raises(ValueError) as e:
        push.vapid(Paths(data=tmp_path, mcp_db=tmp_path / "c.db"))
    assert "secretgarbage" not in str(e.value) and e.value.__cause__ is None


# ---------------------------------------------------------- Google login ----

@pytest.fixture
def google_env(monkeypatch, tmp_path):
    monkeypatch.setenv("GOOGLE_HEALTH_MCP_CONFIG_DIR", str(tmp_path / "google"))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("GOOGLE_REFRESH_TOKEN", "refresh-from-env")
    auth.invalidate_google_token_cache()
    yield tmp_path / "google"
    auth.invalidate_google_token_cache()


def test_google_login_from_the_environment_is_never_written(google_env, monkeypatch):
    sent = []

    def fake_urlopen(req, timeout=None):
        sent.append(req.data.decode())
        body = {"access_token": "fresh", "expires_in": 3600, "scope": "a b"}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert auth.refresh_google_token() == "fresh"
    assert "refresh_token=refresh-from-env" in sent[0] and "client_id=id.apps" in sent[0]
    assert not google_env.exists()  # no token file, no folder
    assert auth.granted_scopes() == "a b"
    assert auth.refresh_google_token() == "fresh" and len(sent) == 1  # cached in memory


def test_a_partial_google_login_names_what_is_missing(google_env, monkeypatch):
    monkeypatch.delenv("GOOGLE_REFRESH_TOKEN")
    with pytest.raises(auth.TokenRefused) as e:
        auth.refresh_google_token()
    assert "GOOGLE_REFRESH_TOKEN" in str(e.value) and "client-secret" not in str(e.value)


# ------------------------------------------------------------------ logs ----

def test_logs_go_to_stdout_when_asked(tmp_path, monkeypatch, capsys):
    log = tmp_path / "logs" / "sync.log"
    append_log(log, "to the file\n")
    assert log.read_text(encoding="utf-8") == "to the file\n"
    monkeypatch.setenv("HEALTH_LOG_STDOUT", "1")
    append_log(tmp_path / "other" / "sync.log", "to stdout\n")
    assert capsys.readouterr().out == "to stdout\n"
    assert not (tmp_path / "other").exists()
