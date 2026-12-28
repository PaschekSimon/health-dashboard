"""Every GET route of the API on the synthetic data, through FastAPI's
TestClient: each answers 200, every key the queries return is listed in its
response model (so the generated TypeScript types know it), and the response
carries the query's answer unchanged. The checks are the ones
tests/check_api_models.py runs on your real data."""

import dataclasses
import shutil
import sqlite3

import check_api_models as cam  # tests/ is on sys.path (pyproject.toml)
import pytest
from conftest import fixture_context, run_scores
from fastapi.testclient import TestClient

from health_dashboard.analysis import daily_check, run_report, weekly_summary


@pytest.fixture(scope="module")
def api_data(fixture_data, tmp_path_factory):
    """A data folder with a copy of the fixture, scores and the run/day/week
    analyses computed, and the backend pointed at it (HEALTH_DATA_DIR)."""
    tmp = tmp_path_factory.mktemp("api")
    fx = dataclasses.replace(fixture_data, dir=tmp, health_db=tmp / "health.db", mcp_db=tmp / "mcp.db")
    shutil.copy2(fixture_data.health_db, fx.health_db)
    shutil.copy2(fixture_data.mcp_db, fx.mcp_db)
    (tmp / "settings.json").write_text(f'{{"watch": "{fx.watch}", "watch_start": "{fx.start}"}}',
                                       encoding="utf-8")
    with sqlite3.connect(fx.mcp_db) as mcp:  # the MCP cache always has it; run_report reads GPS tracks from it
        mcp.execute("CREATE TABLE IF NOT EXISTS exercise_routes (log_id TEXT PRIMARY KEY, date TEXT NOT NULL, "
                    "tcx TEXT, provider TEXT)")
    run_scores(fx)
    with fixture_context(fx) as ctx:
        daily_check.run(ctx)
        run_report.run(ctx)
        weekly_summary.run(ctx)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HEALTH_DATA_DIR", str(tmp))
        mp.setenv("GOOGLE_HEALTH_MCP_DB_PATH", str(fx.mcp_db))
        yield fx


def test_every_get_route_matches_its_model(api_data):
    todo = cam.routes(api_data.today, (api_data.today - api_data.start).days)
    assert any(url.startswith("/runs/") for url, _, _ in todo), "the fixture has no analysed runs"
    failures = {}
    with TestClient(cam.appmod.app) as client:
        for url, model, fn in todo:
            status, problems = cam.check(client, url, model, fn)
            if problems:
                failures[url] = (status, problems[:5])
    assert not failures


def test_run_detail_has_zone_minutes(api_data):
    fr, to = api_data.start.isoformat(), api_data.today.isoformat()
    with TestClient(cam.appmod.app) as client:
        runs = client.get("/runs", params={"from": fr, "to": to}).json()
        run = runs["runs"][-1]
        detail = client.get(f"/runs/{run['id']}").json()
    zones = detail["hr_zones"]["zones"]
    assert [z["zone"] for z in zones] == ["Z1", "Z2", "Z3", "Z4", "Z5"]
    counted = sum(run[k] or 0 for k in ("min_light", "min_moderate", "min_vigorous", "min_peak"))
    assert sum(z["minutes"] or 0 for z in zones) == pytest.approx(counted, abs=0.05)
    assert runs["running"]["runs"] == len(runs["runs"])


def test_non_run_workouts_have_zone_minutes(api_data):
    fr, to = api_data.start.isoformat(), api_data.today.isoformat()
    with TestClient(cam.appmod.app) as client:
        rows = client.get("/runs", params={"from": fr, "to": to, "all_types": True}).json()["runs"]
        other = next(r for r in rows if r["type"] != "RUNNING")
        detail = client.get(f"/runs/{other['id']}").json()
    assert sum(z["minutes"] or 0 for z in detail["hr_zones"]["zones"]) > 0
    assert other["pct_below_vigorous"] is None  # the easy share stays a running figure


def test_every_get_route_answers_under_api_too(api_data):
    """The web app calls /api/... (Vercel serves the function there); the PC's
    backend answers the same paths with the same data."""
    todo = cam.routes(api_data.today, (api_data.today - api_data.start).days)
    with TestClient(cam.appmod.app) as client:
        for url, _, _ in todo[:12]:
            plain, prefixed = client.get(url), client.get("/api" + url)
            assert prefixed.status_code == plain.status_code == 200, url
            a, b = prefixed.json(), plain.json()
            if url == "/status":  # its clock moves on between the two calls
                a.pop("now"), b.pop("now")
            assert a == b, url


def test_today_is_the_app_clocks_day(api_data, monkeypatch):
    """Without ?date= the dashboard shows today in HEALTH_TZ (config.local_now),
    not the server's day: Vercel runs in UTC, a day behind Vienna after midnight."""
    from datetime import datetime, time

    from health_dashboard.core import queries
    monkeypatch.setattr(queries, "local_now", lambda: datetime.combine(api_data.today, time(0, 30)))
    with TestClient(cam.appmod.app) as client:
        plain = client.get("/dashboard").json()
        dated = client.get(f"/dashboard?date={api_data.today}").json()
    assert plain == dated


def test_healthspan_for_the_mcp(api_data, monkeypatch):
    """get_healthspan / explain_score healthspan and the healthspan trend."""
    from health_dashboard import mcp_server
    from health_dashboard.core import queries
    day = api_data.today.isoformat()
    with queries.Db() as db:
        hs = queries.healthspan(db, day)
        assert queries.explain_score(db, day, "healthspan") == hs
        trend = queries.trend(db, "healthspan_age", api_data.start.isoformat(), day)
        before = queries.healthspan(db, api_data.start.isoformat())
    assert hs["computed_on"] <= day and hs["value"] is not None and hs["actual_age"]
    assert set(hs["variants"]) == set(queries.HEALTHSPAN_VARIANTS)
    m = hs["variants"]["all"]["metrics"]
    assert {"vo2max", "rhr", "steps"} <= {x["metric"] for x in m}
    assert [x["years_adjusted"] or 0 for x in m] == sorted((x["years_adjusted"] or 0 for x in m), reverse=True)
    assert trend["points"][-1]["value"] == pytest.approx(hs["value"], abs=0.01)
    assert "error" in before
    monkeypatch.setattr(mcp_server, "_sync_if_stale", lambda: None)
    assert mcp_server.get_healthspan(day) == hs
    assert "error" in mcp_server.get_healthspan("not a date")


MCP_TOKEN = "t" * 40
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _rpc(client, url, method, params=None, headers=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post(url, json=body, headers={**MCP_HEADERS, **(headers or {})})


def _mcp_init(client, url, headers=None):
    return _rpc(client, url, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                            "clientInfo": {"name": "test", "version": "1"}}, headers)


def test_remote_mcp_needs_its_token(api_data, monkeypatch):
    with TestClient(cam.appmod.app) as client:
        monkeypatch.delenv("MCP_TOKEN", raising=False)
        assert _mcp_init(client, "/api/mcp").status_code == 404           # off without a token
        monkeypatch.setenv("MCP_TOKEN", "short")
        assert _mcp_init(client, "/api/mcp", {"Authorization": "Bearer short"}).status_code == 404
        monkeypatch.setenv("MCP_TOKEN", MCP_TOKEN)
        assert _mcp_init(client, "/api/mcp").status_code == 401
        assert _mcp_init(client, "/api/mcp", {"Authorization": "Bearer " + "x" * 40}).status_code == 401
        assert _mcp_init(client, "/api/mcp/" + "x" * 40).status_code == 401
        assert _mcp_init(client, "/api/mcp", {"Host": "evil.example.com",
                                              "Authorization": f"Bearer {MCP_TOKEN}"}).status_code == 403
        # the MCP token doesn't open the rest of the API when a login is set up
        monkeypatch.setenv("APP_PASSWORD", "pw")
        monkeypatch.setenv("SESSION_SECRET", "s" * 20)
        assert client.get("/api/status", headers={"Authorization": f"Bearer {MCP_TOKEN}"}).status_code == 401
        r = _mcp_init(client, "/api/mcp", {"Authorization": f"Bearer {MCP_TOKEN}", "Origin": "https://muse.ai"})
        assert r.status_code == 200, r.text


@pytest.mark.parametrize("how", ["header", "path"])
def test_remote_mcp_serves_read_tools(api_data, monkeypatch, how):
    from health_dashboard import mcp_server
    monkeypatch.setenv("MCP_TOKEN", MCP_TOKEN)
    monkeypatch.setattr(mcp_server, "_sync_if_stale", lambda: None)
    url, headers = (("/api/mcp", {"Authorization": f"Bearer {MCP_TOKEN}"}) if how == "header"
                    else (f"/api/mcp/{MCP_TOKEN}", {}))
    with TestClient(cam.appmod.app) as client:
        r = _mcp_init(client, url, headers)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["serverInfo"]["name"] == "health-app"
        tools = {t["name"] for t in _rpc(client, url, "tools/list", None, headers).json()["result"]["tools"]}
        assert {"get_day", "get_trend", "explain_score", "get_healthspan"} <= tools
        assert not tools & {"add_annotation", "delete_annotation", "sync_now"}
        r = _rpc(client, url, "tools/call", {"name": "get_healthspan",
                                             "arguments": {"date": api_data.today.isoformat()}}, headers)
        res = r.json()["result"]
        assert not res.get("isError"), res
        import json
        assert json.loads(res["content"][0]["text"])["score"] == "healthspan"
