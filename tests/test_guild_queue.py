import importlib
import json
import sqlite3
from unittest import mock

import pytest


@pytest.fixture
def guild_queue_app(tmp_path, monkeypatch):
    with mock.patch("threading.Thread.start"), mock.patch.dict("sys.modules", {"analytics": None}):
        routes = importlib.import_module("routes")

    db = tmp_path / "snapshot.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE player_stats (
                username TEXT, uuid TEXT, guild_prefix TEXT, guild_rank TEXT,
                playtime INTEGER, wars INTEGER, total_level INTEGER, mobs_killed INTEGER,
                chests_found INTEGER, dungeons_total INTEGER, raids_total INTEGER,
                world_events INTEGER, loot_runs INTEGER, caves INTEGER,
                completed_quests INTEGER, pvp_kills INTEGER, pvp_deaths INTEGER
            );
            CREATE TABLE queue_stats (total_count INTEGER, timestamp TEXT);
            INSERT INTO queue_stats VALUES (1, '2026-01-01T00:00:00+00:00');
        """)

    monkeypatch.setattr(routes, "_DATA_FOLDER", str(tmp_path))
    monkeypatch.setattr(routes, "_get_latest_api_db", lambda: str(db))
    monkeypatch.setattr(routes, "_statistics_esi_points_by_user", dict)
    monkeypatch.setattr(routes, "_statistics_ep_by_day", lambda uuids: {})
    monkeypatch.setattr(routes, "_get_graid_fault_offsets", dict)
    monkeypatch.setattr(routes, "_get_dynamic_graid_offsets_from_activity", lambda: ({}, []))
    monkeypatch.setattr(routes, "_load_json_file", lambda path: {})
    monkeypatch.setattr(routes, "_load_snipes_by_uuid", dict)
    monkeypatch.setattr(routes, "_statistics_queue_history", lambda days: [
        {"date": "2026-01-01", "total": 1},
    ])
    routes.app.config["TESTING"] = True
    routes._RATE_LIMIT_STORE.clear()
    return routes.app.test_client(), tmp_path / "guild_member_queue.json"


def test_current_queue_uses_live_file_and_keeps_history(guild_queue_app):
    client, queue_file = guild_queue_app
    queue_file.write_text(json.dumps({"veteran": [{}], "normal": [{}, {}]}), encoding="utf-8")
    assert client.get("/api/guild/queue").get_json()["total"] == 3
    assert client.get("/api/guild/stats").get_json()["queueTotal"] == 3

    queue_file.write_text(json.dumps({"veteran": [], "normal": []}), encoding="utf-8")
    response = client.get("/api/guild/queue")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.get_json()["total"] == 0
    assert client.get("/api/guild/stats").get_json()["queueTotal"] == 0
    queue = client.get("/api/guild/statistics").get_json()["queue"]
    assert queue["current"]["total"] == 0
    assert queue["history"] == [{"date": "2026-01-01", "total": 1}]


def test_missing_invalid_and_legacy_queue_files(guild_queue_app):
    client, queue_file = guild_queue_app
    assert client.get("/api/guild/queue").get_json()["total"] is None
    queue_file.write_text("{", encoding="utf-8")
    assert client.get("/api/guild/stats").get_json()["queueTotal"] is None
    queue_file.write_text(json.dumps([{}, {}]), encoding="utf-8")
    assert client.get("/api/guild/queue").get_json()["total"] == 2
