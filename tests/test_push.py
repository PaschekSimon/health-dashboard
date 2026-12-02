"""Morning push (push.py): the message per check-in card, subscriptions, and
one push per day at most."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from test_api import api_data  # noqa: F401  (module fixture: fixture data with scores)

from health_dashboard import app as appmod
from health_dashboard import push
from health_dashboard.core import queries

SUB = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "BPk", "auth": "xyz"}}


def test_message_only_for_ask_and_followup():
    ask = {"mode": "ask", "flag": "RED", "markers": [{"label": "HRV", "text": "−18%"},
                                                    {"label": "Resting HR", "text": "+6 bpm"}]}
    m = push.message(ask)
    assert m["title"] == "Second rough night in a row" and m["body"] == "HRV −18%, Resting HR +6 bpm. How do you feel?"
    assert push.message({"mode": "followup"})["title"] == "Still feeling ill?"
    assert push.message({"mode": "answered"}) is None and push.message(None) is None


def test_subscriptions_and_key(tmp_path):
    paths = type("P", (), {"data": tmp_path, "health_db": tmp_path / "h.db"})()
    conn = push.connect(paths)
    push.subscribe(conn, SUB, "test")
    push.subscribe(conn, SUB, "test")  # same endpoint once
    assert push.subscriptions(conn) == [SUB]
    with pytest.raises(ValueError):
        push.subscribe(conn, {"endpoint": "http://x"})
    push.unsubscribe(conn, SUB["endpoint"])
    assert push.subscriptions(conn) == []
    key = push.public_key(paths)
    assert len(key) == 87 and key == push.public_key(paths)  # 65-byte point, kept in data/push_vapid.pem


def test_morning_sends_once_a_day(api_data, monkeypatch):  # noqa: F811
    with queries.Db() as db:
        night = db.h.execute("SELECT night FROM analysis_daily WHERE flag IN ('AMBER', 'RED') "
                             "ORDER BY night DESC LIMIT 1").fetchone()[0]
    day = date.fromisoformat(night)
    sent = []
    monkeypatch.setattr(push, "send", lambda conn, msg, paths=None: sent.append(msg) or 1)
    monkeypatch.setattr(push, "_night_synced", lambda d: True)
    assert push.morning(day, dry_run=True).startswith("would send")
    assert push.morning(day).startswith("sent to 1")
    assert push.morning(day) == "already sent today"
    assert len(sent) == 1 and sent[0]["url"] == "/app/#/dashboard"


def test_morning_waits_for_last_night(api_data, monkeypatch):  # noqa: F811
    monkeypatch.setattr(push, "_night_synced", lambda d: False)
    monkeypatch.setattr(push, "_sync_and_wait", lambda paths: {"status": "ok"})
    assert "not synced yet" in push.morning(date(2030, 1, 1))


def test_push_routes(api_data):  # noqa: F811
    with TestClient(appmod.app) as client:
        assert client.get("/push/key").json()["devices"] == 0
        assert client.post("/push/subscribe", json=SUB).json()["devices"] == 1
        assert client.post("/push/subscribe", json={**SUB, "endpoint": "ftp://x"}).status_code == 400
        assert client.post("/push/unsubscribe", json=SUB).json()["devices"] == 0
