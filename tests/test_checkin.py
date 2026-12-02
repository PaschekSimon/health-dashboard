"""The morning check-in (core/checkin.py): which card a night gets, how the
reasons are ordered, and what an answer writes to the annotations."""

import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from test_api import api_data  # noqa: F401  (module fixture: fixture data with scores)

from health_dashboard import app as appmod
from health_dashboard.core import annotations as ann
from health_dashboard.core import checkin, jobs, queries

N = date(2026, 11, 7)  # a Saturday wake date
OK = {"flag": "OK"}


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    ann.ensure_schema(c)
    yield c
    c.close()


def amber(**z):
    return {"flag": "AMBER", **{f"z_{k}": v for k, v in z.items()}}


def test_temperature_and_breathing_put_getting_sick_first():
    r = checkin.rank_reasons(N, {**amber(skin_temp=2.4, breathing=1.8, rhr=1.6),
                                 "d_skin_temp": 0.6, "d_breathing": 1.2}, strain_before=6)
    assert r[0]["key"] == "getting_sick"
    assert "+0.6 °C" in r[0]["why"] and "+1.2/min" in r[0]["why"]
    assert r[-1]["key"] == checkin.NOTHING


def test_a_hard_day_before_puts_hard_training_first():
    r = checkin.rank_reasons(N - timedelta(days=3), amber(rhr=2.2), strain_before=16.4)
    assert r[0]["key"] == "hard_training" and "16.4" in r[0]["why"]
    assert {x["key"] for x in r} == set(checkin.REASONS) | {checkin.NOTHING}


def test_markers_lists_only_signals_off_worst_first():
    m = checkin.markers({**amber(rhr=1.7, ln_rmssd=2.5, breathing=0.3), "d_rhr": 6.2, "d_ln_rmssd": -18.4})
    assert [x["key"] for x in m] == ["ln_rmssd", "rhr"]
    assert m[0]["text"] == "−18%" and m[1]["text"] == "+6 bpm"


def test_card_modes(conn):
    assert checkin.card(conn, N, amber(rhr=2.5), None)["mode"] == "ask"
    back = checkin.card(conn, N, OK, None, flagged_before=2)
    assert back["mode"] == "recovered" and back["flagged_nights"] == 2
    assert checkin.card(conn, N, OK, None) is None
    assert checkin.card(conn, N, None, None) is None


def test_an_answer_writes_confirmed_annotations_and_can_be_changed(conn):
    c, changed = checkin.answer(conn, N, feel=2, reasons=["drank", "hard_training"], note="party")
    assert changed  # alcohol takes the night out of the baselines
    rows = ann.list_(conn)
    alcohol = next(a for a in rows if a["kind"] == "alcohol")
    assert alcohol["status"] == "confirmed" and alcohol["source"] == "user"
    assert alcohol["target"] == f"night:{N}" and alcohol["excludes_nights"] == [str(N), str(N)]
    assert c["attrs"] == {"feel": 2, "reasons": ["drank", "hard_training"], "created": [alcohol["id"]]}
    assert c["note"] == "party"
    assert checkin.card(conn, N, amber(rhr=2.5), None)["mode"] == "answered"

    _, changed = checkin.answer(conn, N, feel=4, reasons=["nothing"])
    assert changed  # the alcohol night is back in the baselines
    assert [a["kind"] for a in ann.list_(conn)] == ["checkin"]


def test_illness_follow_up_extends_and_closes_the_period(conn):
    checkin.answer(conn, N, feel=2, reasons=["getting_sick"])
    assert checkin.ill_on(conn, N) and not checkin.ill_on(conn, N + timedelta(days=1))

    day2 = N + timedelta(days=1)
    card = checkin.card(conn, day2, amber(rhr=2.5), None)
    assert card["mode"] == "followup" and card["ill_since"] == str(N)
    _, changed = checkin.answer(conn, day2, feel=2, still_ill=True)
    assert changed and checkin.ill_on(conn, day2)

    day3 = day2 + timedelta(days=1)
    assert checkin.card(conn, day3, OK, None, flagged_before=2)["mode"] == "followup"
    _, changed = checkin.answer(conn, day3, feel=4, still_ill=False)
    assert not changed and not checkin.ill_on(conn, day3)
    assert checkin.card(conn, day3, OK, None, flagged_before=2)["mode"] == "answered"

    # changing day 2's answer to "not ill" shrinks the period back to one night
    _, changed = checkin.answer(conn, day2, feel=3, still_ill=False)
    assert changed and not checkin.ill_on(conn, day2) and checkin.ill_on(conn, N)


def test_bad_answers_are_refused(conn):
    with pytest.raises(ann.AnnotationError):
        checkin.answer(conn, N, feel=7)
    with pytest.raises(ann.AnnotationError):
        checkin.answer(conn, N, reasons=["aliens"])


def test_ill_target_replaces_the_band():
    assert queries.strain_target("green", ill=True)["high"] == 8.0
    assert queries.strain_target("green")["high"] == 18.0


def test_checkin_through_the_api(api_data, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "start_recompute", lambda **kw: None)
    with queries.Db() as db:
        flagged = db.h.execute("SELECT night FROM analysis_daily WHERE flag IN ('AMBER', 'RED') "
                               "ORDER BY night DESC LIMIT 1").fetchone()
    assert flagged, "the fixture has no flagged night"
    night = flagged[0]
    with TestClient(appmod.app) as client:
        dash = client.get("/dashboard", params={"date": night}).json()
        assert dash["checkin"]["mode"] in ("ask", "followup")
        r = client.post("/checkin", json={"night": night, "feel": 2, "reasons": ["getting_sick"]})
        assert r.status_code == 200 and r.json()["checkin"]["mode"] == "answered"
        dash = client.get("/dashboard", params={"date": night}).json()
        assert dash["strain"]["target"]["label"].startswith("rest")
        assert client.post("/checkin", json={"night": night, "feel": 9}).status_code == 422
        # leave the shared fixture as it was
        client.post("/checkin", json={"night": night, "reasons": []})
        for a in client.get("/annotations", params={"from": night, "to": night}).json():
            if a["kind"] == "checkin":
                client.delete(f"/annotations/{a['id']}")


def test_getting_sick_drops_without_temperature_or_breathing():
    r = [x["key"] for x in checkin.rank_reasons(N - timedelta(days=3), amber(rhr=2.2), strain_before=6)]
    assert r.index("getting_sick") > r.index("late_meal")
