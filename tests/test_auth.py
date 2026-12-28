"""Password login (auth.py and its guard in app.py): open on the PC without a
password, closed when a deployment lacks its secrets, a signed session cookie
otherwise, the cron bearer token and the failed-try throttle."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from health_dashboard import app as appmod
from health_dashboard import auth

PASSWORD = "correct horse battery staple"
SECRET = "s" * 40
CRON = "c" * 40
VERCEL_HOST = "health-dashboard-git-master-simon.vercel.app"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """An empty data folder, no login variables and no Vercel variables."""
    for k in ("APP_PASSWORD", "SESSION_SECRET", "CRON_SECRET", "READ_TOKEN", "HEALTH_REQUIRE_LOGIN", "VERCEL", "VERCEL_ENV",
              "VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL", "HEALTH_ALLOWED_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HEALTH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "FAIL_DELAY", 0)
    sqlite3.connect(tmp_path / "health.db").close()
    return monkeypatch


@pytest.fixture
def login_env(env):
    env.setenv("APP_PASSWORD", PASSWORD)
    env.setenv("SESSION_SECRET", SECRET)
    return env


def client(base="https://testserver"):
    # https, so the client sends back the Secure cookie
    return TestClient(appmod.app, base_url=base)


# ---------------------------------------------------------------- mode ----

def test_the_pc_without_a_password_stays_open(env):
    assert auth.mode() == "open"
    c = client()
    assert c.get("/session").json() == {"mode": "open", "logged_in": True}
    assert c.get("/meta").status_code == 200


@pytest.mark.parametrize("variables", [
    {"VERCEL": "1"},                                   # on Vercel, nothing set
    {"VERCEL": "1", "APP_PASSWORD": PASSWORD},         # secret missing
    {"VERCEL": "1", "SESSION_SECRET": SECRET},         # password missing
    {"APP_PASSWORD": PASSWORD},                        # on the PC, secret missing
    {"APP_PASSWORD": PASSWORD, "SESSION_SECRET": "short"},
    {"HEALTH_REQUIRE_LOGIN": "1"},
])
def test_a_half_set_up_login_refuses_everything(env, variables):
    for k, v in variables.items():
        env.setenv(k, v)
    assert auth.mode() == "closed"
    c = client()
    assert c.get("/meta").status_code == 503
    assert c.post("/login", json={"password": PASSWORD}).status_code == 503
    assert c.get("/session").json() == {"mode": "closed", "logged_in": False}


# ------------------------------------------------------------- session ----

def test_every_api_route_needs_the_login(login_env):
    c = client()
    for method, path in [("GET", "/meta"), ("GET", "/status"), ("POST", "/sync"), ("GET", "/push/key"),
                         ("POST", "/push/subscribe"), ("GET", "/openapi.json"), ("GET", "/docs"),
                         ("GET", "/api/meta"), ("GET", "/annotations")]:
        assert c.request(method, path).status_code == 401, path
    assert c.get("/session").json() == {"mode": "login", "logged_in": False}


def test_login_sets_a_strict_secure_cookie_that_opens_the_api(login_env):
    c = client()
    r = c.post("/login", json={"password": PASSWORD})
    assert r.status_code == 200 and r.json() == {"mode": "login", "logged_in": True}
    cookie = r.headers["set-cookie"].lower()
    for part in ("health_session=", "httponly", "secure", "samesite=strict", "max-age=7776000", "path=/"):
        assert part in cookie
    assert c.get("/meta").status_code == 200
    assert c.get("/api/meta").status_code != 401   # past the guard behind Vercel's /api prefix (routed in task 6)
    assert c.get("/session").json()["logged_in"]
    c.post("/logout")
    assert c.get("/meta").status_code == 401


def test_the_web_app_and_login_page_need_no_login(login_env):
    c = client()
    assert c.get("/", follow_redirects=False).status_code == 307
    assert c.get("/app/").status_code in (200, 503)   # 503 = not built, still not 401


def test_wrong_password_is_refused(login_env):
    c = client()
    assert c.post("/login", json={"password": "wrong"}).status_code == 401
    assert c.post("/login", json={"password": ""}).status_code == 401
    assert c.get("/meta").status_code == 401


def test_forged_expired_or_old_cookies_are_refused(login_env):
    good = auth.make_session()
    assert auth.valid_session(good)
    exp, sig = good.split(".")[1:]
    assert not auth.valid_session(f"v1.{int(exp) + 1}.{sig}")          # longer life, same signature
    assert not auth.valid_session(auth.make_session(now=1_000_000))    # expired long ago
    assert not auth.valid_session("v1.99999999999.")
    assert not auth.valid_session("garbage")
    login_env.setenv("APP_PASSWORD", "a new password")                  # a new password logs everyone out
    assert not auth.valid_session(good)
    login_env.setenv("APP_PASSWORD", PASSWORD)
    login_env.setenv("SESSION_SECRET", "t" * 40)                        # and so does a new secret
    assert not auth.valid_session(good)


def test_a_session_from_a_closed_setup_does_not_count(login_env):
    good = auth.make_session()
    login_env.delenv("APP_PASSWORD")
    login_env.setenv("VERCEL", "1")
    c = client()
    c.cookies.set(auth.COOKIE, good)
    assert c.get("/meta").status_code == 503


# ---------------------------------------------------------------- cron ----

def test_cron_routes_need_the_bearer_token_not_the_cookie(login_env):
    c = client()
    # no route there yet: past the guard a cron path gets 404, before it 401
    assert c.get("/cron/sync").status_code == 401
    assert c.get("/api/cron/sync", headers={"Authorization": "Bearer x"}).status_code == 401
    login_env.setenv("CRON_SECRET", CRON)
    assert c.get("/cron/sync", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/cron/sync", headers={"Authorization": f"Bearer {CRON}"}).status_code == 404
    assert c.get("/api/cron/sync", headers={"Authorization": f"Bearer {CRON}"}).status_code == 404
    c.post("/login", json={"password": PASSWORD})
    assert c.get("/cron/sync").status_code == 401   # a login cookie is not a cron token


def test_the_read_token_only_reads(login_env):
    token = "r" * 40
    login_env.setenv("READ_TOKEN", token)
    c = client()
    assert c.get("/meta").status_code == 401
    for wrong in (token, "Bearer " + "x" * 40, "Bearer ", f"Bearer {token} "[:-2]):
        assert c.get("/meta", headers={"Authorization": wrong}).status_code == 401
    c.headers["Authorization"] = f"Bearer {token}"
    assert c.get("/session").json() == {"mode": "login", "logged_in": True}
    assert c.get("/meta").status_code == 200
    assert c.get("/data").status_code == c.get("/data/health/push_subscriptions").status_code == 403
    assert c.get("/cron/keepalive").status_code == 401
    writes = {(m, r.path) for r in appmod.app.routes for m in getattr(r, "methods", None) or ()
              if m not in ("GET", "HEAD", "OPTIONS")} - {("POST", "/login"), ("POST", "/logout")}
    assert ("POST", "/sync") in writes and ("POST", "/annotations") in writes
    for method, path in writes:
        assert c.request(method, path, json={}).status_code == 403, path


@pytest.mark.parametrize("token", ["", "short", "r" * 31])
def test_a_missing_or_short_read_token_opens_nothing(login_env, token):
    login_env.setenv("READ_TOKEN", token)
    assert client().get("/meta", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_the_read_token_needs_the_login_set_up(env):
    env.setenv("VERCEL", "1")
    env.setenv("READ_TOKEN", "r" * 40)
    assert client().get("/meta", headers={"Authorization": "Bearer " + "r" * 40}).status_code == 503


def test_cron_refuses_a_short_secret(env):
    env.setenv("CRON_SECRET", "short")
    assert client().get("/cron/x", headers={"Authorization": "Bearer short"}).status_code == 401


# -------------------------------------------------------------- throttle ----

def test_too_many_wrong_passwords_slow_down_logins(login_env):
    c = client()
    for _ in range(auth.FAIL_LIMIT):
        assert c.post("/login", json={"password": "wrong"}).status_code == 401
    r = c.post("/login", json={"password": PASSWORD})   # even the right one waits now
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    assert "set-cookie" not in r.headers


def test_the_throttle_lifts_after_the_window(login_env, tmp_path):
    conn = auth.connect()
    for i in range(auth.FAIL_LIMIT):
        auth.record_failure(conn, "1.2.3.4", now=1000 + i)
    assert auth.wait_seconds(conn, "1.2.3.4", now=1010) > 0
    assert auth.wait_seconds(conn, "5.6.7.8", now=1010) == 0             # another address may still try
    assert auth.wait_seconds(conn, "1.2.3.4", now=1000 + auth.FAIL_WINDOW + 1) == 0
    conn.close()


def test_the_global_limit_holds_across_addresses(login_env):
    conn = auth.connect()
    for i in range(auth.GLOBAL_LIMIT):
        auth.record_failure(conn, f"10.0.0.{i}", now=1000 + i)
    assert auth.wait_seconds(conn, "9.9.9.9", now=1100) > 0
    conn.close()


def test_a_good_login_clears_its_address(login_env):
    c = client()
    for _ in range(auth.FAIL_LIMIT - 1):
        c.post("/login", json={"password": "wrong"})
    assert c.post("/login", json={"password": PASSWORD}).status_code == 200
    conn = auth.connect()
    assert conn.execute("SELECT COUNT(*) FROM login_failures").fetchone()[0] == 0
    conn.close()


def test_vercel_takes_the_address_from_its_proxy(login_env):
    login_env.setenv("VERCEL", "1")
    login_env.setenv("VERCEL_URL", "testserver")
    c = client()
    for _ in range(auth.FAIL_LIMIT):
        c.post("/login", json={"password": "wrong"}, headers={"x-real-ip": "203.0.113.9"})
    assert c.post("/login", json={"password": PASSWORD}, headers={"x-real-ip": "203.0.113.9"}).status_code == 429
    assert c.post("/login", json={"password": PASSWORD}, headers={"x-real-ip": "198.51.100.1"}).status_code == 200


# ------------------------------------------------------------- hosts ----

def test_the_vercel_domains_are_allowed_but_not_all_of_vercel_app(env):
    assert not appmod.allowed_host(VERCEL_HOST)
    env.setenv("VERCEL_BRANCH_URL", VERCEL_HOST)
    env.setenv("VERCEL_PROJECT_PRODUCTION_URL", "health.example.org")
    assert appmod.allowed_host(VERCEL_HOST)
    assert appmod.allowed_host("health.example.org")
    assert appmod.allowed_origin(f"https://{VERCEL_HOST}")
    assert not appmod.allowed_origin("https://evil.vercel.app")


def test_login_from_another_site_is_refused(login_env):
    r = client().post("/login", json={"password": PASSWORD}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
