import importlib
import sqlite3
import threading
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import cache


def test_bulk_snapshot_filter_preserves_case_and_unicode_matching():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE playtime (username TEXT, playtime_seconds INTEGER)")
        conn.executemany(
            "INSERT INTO playtime VALUES (?, ?)",
            [("MiXeD_User", 3600), ("\u212aelvin", 7200), ("unrelated", 100)],
        )
        names = {"mixed_user", "kelvin"}
        rows = cache._matching_playtime_rows(conn, names)
        assert {(name.lower(), seconds) for name, seconds in rows if name.lower() in names} == {
            ("mixed_user", 3600), ("kelvin", 7200),
        }


def test_nonguild_playtime_uses_index_and_matches_names_case_insensitively(tmp_path, monkeypatch):
    tracking = tmp_path / "databases" / "playtime_tracking"
    for day, seconds in (("01-12-2026", 3600), ("02-12-2026", 7200)):
        folder = tracking / f"playtime_{day}"
        folder.mkdir(parents=True)
        path = folder / "snapshot.db"
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE playtime (username TEXT PRIMARY KEY, playtime_seconds INTEGER)")
            conn.executemany(
                "INSERT INTO playtime VALUES (?, ?)",
                [("MiXeD_User", seconds), ("_Other", 1800), ("123Player", 900)],
            )
            for name, expected in (("mixed_user", seconds), ("_other", 1800), ("123player", 900)):
                query, params = cache._playtime_lookup_query(name)
                assert conn.execute(query, params).fetchone() == (expected,)
                plan = conn.execute("EXPLAIN QUERY PLAN " + query, params).fetchall()
                assert any("SEARCH playtime USING INDEX" in row[3] for row in plan)
                assert not any("SCAN playtime" in row[3] for row in plan)
    monkeypatch.setattr(cache, "_ESI_BOT_DIR", str(tmp_path))
    monkeypatch.setattr(cache, "_nonguild_pt_cache", {})
    result = cache._read_nonguild_playtime("mixed_user")
    assert result == {
        "username": "mixed_user",
        "data": [1.0, 2.0],
        "dates": ["2026-12-01", "2026-12-02"],
    }
    monkeypatch.setattr(cache, "_scan_nonguild_playtime", Mock(side_effect=AssertionError("Cache missed")))
    assert cache._read_nonguild_playtime("mixed_user") == result


def test_nonguild_overload_returns_503_and_releases_slots(tmp_path, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(cache, "_nonguild_pt_slots", slots)
    monkeypatch.setattr(cache, "_nonguild_pt_cache", {})
    monkeypatch.setattr(cache, "_ESI_BOT_DIR", str(tmp_path))
    monkeypatch.setattr(cache, "_bulk_playtime_cache", {"data": None, "json": None, "debug": None, "ts": 0})
    assert slots.acquire(blocking=False)
    try:
        response = cache.app.test_client().get("/cache/activity/member/other")
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "5"
        assert response.headers["Cache-Control"] == "no-store"
    finally:
        slots.release()

    monkeypatch.setattr(cache, "_scan_nonguild_playtime", Mock(side_effect=RuntimeError("scan failed")))
    with pytest.raises(RuntimeError, match="scan failed"):
        cache._read_nonguild_playtime("other")
    assert slots.acquire(blocking=False)
    slots.release()


def test_routes_do_not_cache_temporary_activity_failures(monkeypatch):
    with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
        routes = importlib.import_module("routes")

    monkeypatch.setattr(routes, "DEV_MODE", True)
    monkeypatch.setattr(routes, "_RATE_LIMIT_STORE", {})
    monkeypatch.setattr(routes, "_ACTIVITY_RATE", {})
    response = Mock(status_code=503, ok=False)
    request = Mock(return_value=response)
    monkeypatch.setattr(routes.requests, "get", request)
    client = routes.app.test_client()

    for path in ("/api/player/Other/metrics-history", "/api/player/Other/playtime-history"):
        failed = client.get(path)
        assert failed.status_code == 503
        assert failed.headers["Retry-After"] == "5"
        assert failed.headers["Cache-Control"] == "no-store"

    request.return_value = Mock(
        status_code=200,
        ok=True,
        json=Mock(return_value={"username": "Other", "data": [1.0], "dates": ["2026-12-01"]}),
    )
    recovered = client.get("/api/player/Other/metrics-history")
    assert recovered.status_code == 200
    assert recovered.get_json()["metrics"]["playtime"] == [1.0]


def test_bulk_warmup_finishes_before_periodic_refresh(monkeypatch):
    events = []

    class StopLoop(Exception):
        pass

    def wait(_timeout):
        events.append("wait")
        if events.count("wait") == 2:
            raise StopLoop

    monkeypatch.setattr(cache, "threading", SimpleNamespace(Event=lambda: SimpleNamespace(wait=wait)))
    monkeypatch.setattr(cache, "_warm_cache", lambda: events.append("warm"))
    monkeypatch.setattr(cache, "_compute_bulk_playtime", lambda: events.append("refresh"))
    with pytest.raises(StopLoop):
        cache._bulk_playtime_loop()
    assert events == ["warm", "wait", "refresh", "wait"]


class ActivityCacheTests(unittest.TestCase):
    def test_bulk_response_tracks_snapshot_refresh(self):
        snapshot = {"data": None, "json": None, "debug": None, "ts": 0}
        with patch.object(cache, "_bulk_playtime_cache", snapshot):
            client = cache.app.test_client()
            self.assertEqual(client.get("/cache/activity").get_json(), {"members": {}, "guild": {}})

            data = {"members": {"player": {"playtime": [4]}}, "guild": {"wars": [2]}}
            cache._publish_bulk_playtime(data, {"members": {"player": {}}})
            with patch.object(cache.app.json, "dumps", side_effect=AssertionError("Repeated serialization")):
                self.assertEqual(client.get("/cache/activity").get_json(), data)
                self.assertEqual(client.get("/cache/activity").get_json(), data)

            with patch.object(cache, "_get_latest_api_db", return_value=None):
                cache._compute_bulk_playtime()
            self.assertEqual(client.get("/cache/activity").get_json()["members"], {})
            self.assertEqual(client.get("/cache/activity/debug").get_json(), {})


@pytest.mark.parametrize(
    ("faulty_totals", "invalid", "expected_offset", "guild_total"),
    [
        ([(0, 500, 0), (0, 600, 0)], False, 0, 1),
        ([(100, 160, 160)] * 3, True, 60, 1),
        ([(100, 130, 100)] * 2, True, 0, 1),
        ([(100, 160, 100)], False, 0, 16),
    ],
)
def test_raid_faults_do_not_hide_other_members(
    tmp_path, monkeypatch, faulty_totals, invalid, expected_offset, guild_total
):
    days = [datetime.now().date() - timedelta(days=offset) for offset in (2, 1, 0)]
    players = {"player": (70, 74, 78)}
    players.update({f"fault{index}": totals for index, totals in enumerate(faulty_totals)})
    snapshots = []
    for day_index, day in enumerate(days):
        folder = tmp_path / "databases" / "api_tracking" / day.strftime("api_%d-%m-%Y")
        folder.mkdir(parents=True)
        path = folder / day.strftime("ESI_%d-%m-%Y_120000.db")
        playtime_folder = tmp_path / "databases" / "playtime_tracking" / day.strftime("playtime_%d-%m-%Y")
        playtime_folder.mkdir(parents=True)
        with sqlite3.connect(playtime_folder / "snapshot.db") as conn:
            conn.execute("CREATE TABLE playtime (username TEXT PRIMARY KEY, playtime_seconds INTEGER)")
            conn.executemany(
                "INSERT INTO playtime VALUES (?, ?)",
                [("PlAyEr", (day_index + 1) * 3600), ("unrelated", 9999)],
            )
        with sqlite3.connect(path) as conn:
            conn.executescript("""
                CREATE TABLE player_stats (
                    uuid TEXT, username TEXT, guild_prefix TEXT, wars INTEGER,
                    mobs_killed INTEGER, chests_found INTEGER, total_level INTEGER,
                    completed_quests INTEGER, dungeons_total INTEGER, raids_total INTEGER,
                    world_events INTEGER, caves INTEGER
                );
                CREATE TABLE guild_raid_stats (username TEXT, total_graids INTEGER);
            """)
            for name, totals in players.items():
                wars = 10 + day_index if name == "player" else 1
                conn.execute(
                    "INSERT INTO player_stats VALUES (?, ?, 'ESI', ?, 1, 1, 1, 1, 1, 1, 1, 1)",
                    (f"{name}-uuid", name, wars),
                )
                conn.execute("INSERT INTO guild_raid_stats VALUES (?, ?)", (name, totals[day_index]))
        snapshots.append(path)

    monkeypatch.setattr(cache, "_ESI_BOT_DIR", str(tmp_path))
    monkeypatch.setattr(cache, "_get_latest_api_db", lambda: str(snapshots[-1]))
    monkeypatch.setattr(cache, "_GRAID_EXTREME_DELTA_THRESHOLD", 50)
    monkeypatch.setattr(cache, "_GRAID_INVALID_DAY_MIN_EXTREME_USERS", 3)
    monkeypatch.setattr(cache, "_GRAID_ROLLBACK_MIN_USERS", 2)
    monkeypatch.setattr(cache, "_GRAID_ROLLBACK_MATCH_PERCENT", 60)
    monkeypatch.setattr(cache, "_bulk_playtime_cache", {"data": None, "json": None, "debug": None, "ts": 0})
    monkeypatch.setattr(cache, "_hours_cache", {})
    cache._compute_bulk_playtime()

    data = cache._bulk_playtime_cache["data"]
    index = data["guild"]["metricDates"].index(days[1].isoformat())
    player = data["members"]["player"]
    assert player["data"] == [1.0, 2.0, 3.0]
    assert player["guildRaids"][index:index + 2] == [4, 4]
    assert player["guildRaidDynamicOffset"] == 0
    assert data["guild"]["guildRaids"][index] == guild_total
    assert data["guild"]["wars"][index:index + 2] == [1, 1]
    assert (days[1].isoformat() in data["guild"]["invalidGuildRaidDays"]) is invalid
    for name in players.keys() - {"player"}:
        assert data["members"][name]["guildRaidDynamicOffset"] == expected_offset
