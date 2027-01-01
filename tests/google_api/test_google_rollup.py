"""Daily rollups: the read path for types that refuse to be listed.

Measured against the live API: `floors`, `total-calories` and
`calories-in-heart-rate-zone` answer a list request with "List is not supported
for data type X". `floors` is a column this package already syncs, so without
this path it cannot be filled at all.
"""

import json
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from health_dashboard.google import api


@pytest.fixture(autouse=True)
def _a_token_without_the_network(monkeypatch):
    monkeypatch.setattr(api, "refresh_google_token", lambda: "fake-access-token")
    monkeypatch.delenv("GOOGLE_HEALTH_MCP_OFFLINE", raising=False)


def _rollup(points):
    resp = MagicMock()
    resp.read.return_value = json.dumps({"rollupDataPoints": points}).encode()
    resp.__enter__ = lambda s: s
    resp.__exit__ = lambda *a: None
    return resp


def _bodies(mock):
    return [json.loads(call.args[0].data.decode()) for call in mock.call_args_list]


def _day(point):
    return point["civilStartTime"]


class TestTheResponseKey:

    def test_a_rollup_field_of_the_wrong_shape_is_refused(self):
        resp = MagicMock()
        resp.read.return_value = json.dumps({"rollupDataPoints": {"floors": 1}}).encode()
        resp.__enter__ = lambda s: s
        resp.__exit__ = lambda *a: None
        with patch("urllib.request.urlopen", side_effect=[resp]):
            with pytest.raises(api.HealthAPIError, match="shape"):
                api.daily_roll_up("floors", date(2026, 3, 1), date(2026, 3, 2))


class TestTheRequest:
    def test_it_posts_a_civil_range(self):
        with patch("urllib.request.urlopen", side_effect=[_rollup([])]) as m:
            api.daily_roll_up("floors", date(2026, 3, 1), date(2026, 3, 4))
        body = _bodies(m)[0]
        assert body["range"]["start"]["date"] == {"year": 2026, "month": 3, "day": 1}
        assert body["range"]["end"]["date"] == {"year": 2026, "month": 3, "day": 4}
        assert body["windowSizeDays"] == 1

    def test_it_never_sends_a_page_size(self):
        """Measured: dailyRollUp answers `total-calories` with 400 when pageSize
        is present and succeeds without it. The response carries no page token,
        and a capped window cannot overflow one anyway.
        """
        with patch("urllib.request.urlopen", side_effect=[_rollup([])]) as m:
            api.daily_roll_up("total-calories", date(2026, 3, 1), date(2026, 3, 4))
        assert "pageSize" not in _bodies(m)[0]

    def test_an_unexpected_page_token_is_loud(self):
        """The response schema has no such field; one appearing means the
        assumption that a capped window is never paged has stopped holding.
        """
        resp = MagicMock()
        resp.read.return_value = json.dumps(
            {"rollupDataPoints": [], "nextPageToken": "surprise"}
        ).encode()
        resp.__enter__ = lambda s: s
        resp.__exit__ = lambda *a: None
        with patch("urllib.request.urlopen", side_effect=[resp]):
            with pytest.raises(api.HealthAPIError, match="page token"):
                api.daily_roll_up("floors", date(2026, 3, 1), date(2026, 3, 4))


class TestChunking:

    def test_the_chunks_are_closed_open_and_do_not_overlap(self):
        pages = [_rollup([]) for _ in range(5)]
        with patch("urllib.request.urlopen", side_effect=pages) as m:
            api.daily_roll_up("total-calories", date(2026, 3, 1), date(2026, 3, 31))
        edges = [
            (b["range"]["start"]["date"]["day"], b["range"]["end"]["date"]["day"])
            for b in _bodies(m)
        ]
        for (_, previous_end), (next_start, _) in zip(edges, edges[1:]):
            assert previous_end == next_start
        assert len(edges) == 3   # 30 days on a type capped at 14
        assert edges[0][0] == 1

    def test_points_from_every_chunk_come_back(self):
        pages = [
            _rollup([{"civilStartTime": "2026-03-01", "totalCalories": {}}]),
            _rollup([{"civilStartTime": "2026-03-15", "totalCalories": {}}]),
            _rollup([{"civilStartTime": "2026-03-29", "totalCalories": {}}]),
        ]
        with patch("urllib.request.urlopen", side_effect=pages):
            got = api.daily_roll_up("total-calories", date(2026, 3, 1), date(2026, 3, 31))
        assert [_day(p) for p in got] == ["2026-03-01", "2026-03-15", "2026-03-29"]


class TestTheTwoReadPathsDoNotCross:
    def test_listing_a_rollup_only_type_is_refused_before_the_network(self):
        with patch("urllib.request.urlopen") as m:
            with pytest.raises(ValueError, match="daily_roll_up"):
                api.list_google_data_points("floors", date(2026, 3, 1), date(2026, 3, 2))
        assert not m.called

    def test_rolling_up_a_type_that_has_no_rollup_is_refused_before_the_network(self):
        with patch("urllib.request.urlopen") as m:
            with pytest.raises(ValueError, match="sleep"):
                api.daily_roll_up("sleep", date(2026, 3, 1), date(2026, 3, 2))
        assert not m.called

    def test_offline_mode_refuses_before_any_request(self, monkeypatch):
        monkeypatch.setenv("GOOGLE_HEALTH_MCP_OFFLINE", "1")
        with patch("urllib.request.urlopen") as m:
            with pytest.raises(api.HealthOfflineError):
                api.daily_roll_up("floors", date(2026, 3, 1), date(2026, 3, 2))
        assert not m.called
