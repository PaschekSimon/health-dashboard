"""The Vercel deployment: api/index.py exports the app, the /api prefix works
with the login guard, and vercel.json routes /api to the function and keeps
tests, data and web sources out of it."""

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from health_dashboard import app as appmod
from health_dashboard import auth

REPO = Path(__file__).resolve().parent.parent
HOST = "health-dashboard-abc123-simon.vercel.app"


@pytest.fixture
def vercel(tmp_path, monkeypatch):
    """Like a Vercel deployment: its own host name and the login secrets."""
    for k in ("HEALTH_REQUIRE_LOGIN", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL", "HEALTH_ALLOWED_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HEALTH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_URL", HOST)
    monkeypatch.setenv("APP_PASSWORD", "a long test password")
    monkeypatch.setenv("SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("CRON_SECRET", "c" * 40)
    monkeypatch.setattr(auth, "FAIL_DELAY", 0)
    sqlite3.connect(tmp_path / "health.db").close()
    return TestClient(appmod.app, base_url=f"https://{HOST}")


def test_api_index_exports_the_app():
    spec = importlib.util.spec_from_file_location("vercel_entry", REPO / "api" / "index.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.app is appmod.app


def test_routes_under_api_need_the_login(vercel):
    assert vercel.get("/api/session").json() == {"mode": "login", "logged_in": False}
    assert vercel.get("/api/meta").status_code == 401
    assert vercel.get("/api/openapi.json").status_code == 401
    r = vercel.post("/api/login", json={"password": "a long test password"},
                    headers={"Origin": f"https://{HOST}"})
    assert r.status_code == 200
    assert vercel.get("/api/meta").status_code == 200
    assert vercel.get("/api/docs").status_code == 200


def test_cron_under_api_needs_the_bearer(vercel):
    assert vercel.get("/api/cron/anything").status_code == 401
    r = vercel.get("/api/cron/anything", headers={"Authorization": "Bearer " + "c" * 40})
    assert r.status_code == 404  # past the guard; the route itself comes with the Actions sync


def test_other_vercel_sites_are_turned_away(vercel):
    other = TestClient(appmod.app, base_url="https://someone-else.vercel.app")
    assert other.get("/api/session").status_code == 403


def test_vercel_json_routes_api_to_the_function():
    cfg = json.loads((REPO / "vercel.json").read_text(encoding="utf-8"))
    assert cfg["regions"] == ["fra1"]
    assert {"source": "/api/:path*", "destination": "/api/index"} in cfg["rewrites"]
    fn = cfg["functions"]["api/index.py"]
    for folder in ("tests/**", "data/**", "docs/**", "web/**", "personal/**"):
        assert folder in fn["excludeFiles"]
    assert "--outDir ../public/app" in cfg["buildCommand"] and cfg["outputDirectory"] == "public"


def test_the_function_installs_what_the_app_imports():
    reqs = (REPO / "api" / "requirements.txt").read_text(encoding="utf-8")
    for pkg in ("fastapi", "pywebpush", "libsql"):
        assert pkg in reqs
