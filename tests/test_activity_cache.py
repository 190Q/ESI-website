import sqlite3
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import cache
import pytest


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
    cache._compute_bulk_playtime()

    data = cache._bulk_playtime_cache["data"]
    index = data["guild"]["metricDates"].index(days[1].isoformat())
    player = data["members"]["player"]
    assert player["guildRaids"][index:index + 2] == [4, 4]
    assert player["guildRaidDynamicOffset"] == 0
    assert data["guild"]["guildRaids"][index] == guild_total
    assert data["guild"]["wars"][index:index + 2] == [1, 1]
    assert (days[1].isoformat() in data["guild"]["invalidGuildRaidDays"]) is invalid
    for name in players.keys() - {"player"}:
        assert data["members"][name]["guildRaidDynamicOffset"] == expected_offset
