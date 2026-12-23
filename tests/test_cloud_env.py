"""personal/cloud.env: the Turso settings the PC's `health` commands load."""

import os

from health_dashboard import cli, config
from health_dashboard.sync import on_access


def test_loads_keys_without_overriding(tmp_path, monkeypatch):
    f = tmp_path / "cloud.env"
    f.write_text("# Turso\n\nTURSO_HEALTH_URL=libsql://h.example\nexport TURSO_CACHE_URL = 'libsql://c.example'\n"
                 'TURSO_AUTH_TOKEN="abc=def"\nHEALTH_TZ=Europe/Vienna\nnot a setting\n', encoding="utf-8")
    monkeypatch.setenv("HEALTH_CLOUD_ENV", str(f))
    monkeypatch.setenv("HEALTH_TZ", "UTC")
    for k in ("TURSO_HEALTH_URL", "TURSO_CACHE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.setenv(k, "")   # so monkeypatch restores (removes) what the loader sets
        monkeypatch.delenv(k)
    names = config.load_cloud_env()
    assert names == ["TURSO_HEALTH_URL", "TURSO_CACHE_URL", "TURSO_AUTH_TOKEN"]
    assert os.environ["TURSO_CACHE_URL"] == "libsql://c.example"
    assert os.environ["TURSO_AUTH_TOKEN"] == "abc=def"
    assert os.environ["HEALTH_TZ"] == "UTC"  # already set: kept


def test_empty_setting_or_missing_file_loads_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("HEALTH_CLOUD_ENV", "")
    assert config.cloud_env_file() is None and config.load_cloud_env() == []
    monkeypatch.setenv("HEALTH_CLOUD_ENV", str(tmp_path / "missing.env"))
    assert config.load_cloud_env() == []
    monkeypatch.delenv("HEALTH_CLOUD_ENV")
    assert config.cloud_env_file() == config.REPO / "personal" / "cloud.env"


def test_cli_loads_it_before_the_command(tmp_path, monkeypatch):
    f = tmp_path / "cloud.env"
    f.write_text("HEALTH_TEST_CLOUD_ENV=1\n", encoding="utf-8")
    monkeypatch.setenv("HEALTH_CLOUD_ENV", str(f))
    monkeypatch.setenv("HEALTH_TEST_CLOUD_ENV", "")
    monkeypatch.delenv("HEALTH_TEST_CLOUD_ENV")
    seen = {}
    monkeypatch.setattr(cli.importlib, "import_module",
                        lambda name: type("M", (), {"main": staticmethod(
                            lambda argv: seen.setdefault("v", os.environ.get("HEALTH_TEST_CLOUD_ENV")))}))
    cli.main(["doctor"])
    assert seen["v"] == "1"


def test_sync_on_access_does_nothing_on_turso(tmp_path, monkeypatch):
    monkeypatch.setenv("TURSO_HEALTH_URL", "libsql://h.example")
    spawned = []
    monkeypatch.setattr(on_access.procs, "spawn", spawned.append)
    on_access.start(config.Paths(data=tmp_path, mcp_db=tmp_path / "c.db"))
    assert spawned == [] and not (tmp_path / ".sync.lock").exists()
