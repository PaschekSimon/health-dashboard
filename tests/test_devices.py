"""Google renamed the watch ("Pixel Watch 3" -> "Google Pixel Watch 3") in
December 2026. Both names must land on one series, or the scores stop there."""

import json
import shutil
import sqlite3

import pytest

from health_dashboard.analysis import baseline
from health_dashboard.config import Paths
from health_dashboard.context import Context
from health_dashboard.devices import device_name
from health_dashboard.settings import load_settings
from health_dashboard.sync import health_sync, takeout_import

NEW = "Google Pixel Watch 3"


@pytest.mark.parametrize("name, expected", [
    (NEW, "Pixel Watch 3"), ("Pixel Watch 3", "Pixel Watch 3"), ("MobileTrack", "MobileTrack"),
    ("Google Fit", "Google Fit"), (None, None)])
def test_only_the_watch_loses_its_prefix(name, expected):
    assert device_name(name) == expected


def test_samples_keep_the_old_name():
    assert health_sync.source({"dataSource": {"device": {"displayName": NEW}}}) == "Pixel Watch 3"


def test_takeout_rows_keep_the_old_name(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text(f"timestamp,data source\n2026-12-16T00:00:00Z,{NEW}\n", encoding="utf-8")
    assert [r["data source"] for r in takeout_import.rows(f)] == ["Pixel Watch 3"]


def test_settings_accept_either_name(tmp_path):
    paths = Paths(data=tmp_path, mcp_db=tmp_path / "mcp.db")
    paths.settings.write_text(json.dumps({"watch": NEW, "watch_start": "2026-08-19"}), encoding="utf-8")
    assert load_settings(paths).watch == "Pixel Watch 3"


def test_nights_under_the_new_name_are_still_read(fixture_data, tmp_path):
    shutil.copy2(fixture_data.health_db, tmp_path / "health.db")
    shutil.copy2(fixture_data.mcp_db, tmp_path / "mcp.db")
    (tmp_path / "settings.json").write_text(
        json.dumps({"watch": fixture_data.watch, "watch_start": str(fixture_data.start)}), encoding="utf-8")
    paths = Paths(data=tmp_path, mcp_db=tmp_path / "mcp.db")
    with Context.open(paths) as ctx:
        before = baseline.sleep_sessions(ctx)
    with sqlite3.connect(paths.mcp_db) as mcp:
        mcp.execute("UPDATE sleep_sessions SET record = replace(record, 'Pixel Watch 3', ?)", (NEW,))
    mcp.close()
    with Context.open(paths) as ctx:
        assert before and baseline.sleep_sessions(ctx) == before
