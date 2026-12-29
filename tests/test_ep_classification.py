import importlib
import json
import sqlite3
import sys
from contextlib import closing
from unittest import mock

import pytest

import config
from quests import service as quest_service
from shop import admin, cycle_announcement, effective_points, ep_balance


PLAYER_UUID = "11111111-1111-1111-1111-111111111111"


def _snapshot(path, rank="chief"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE player_stats (username TEXT, uuid TEXT, guild_rank TEXT, guild_prefix TEXT)"
        )
        conn.execute("INSERT INTO player_stats VALUES (?, ?, ?, 'ESI')", ("Player", PLAYER_UUID, rank))


def test_latest_api_db_skips_coverage_and_invalid_snapshots(tmp_path, monkeypatch):
    tracking = tmp_path / "api_tracking"
    older = tracking / "api_01-12-2026" / "ESI_01-12-2026_235900.db"
    latest = tracking / "api_02-12-2026" / "ESI_02-12-2026_120000.db"
    _snapshot(older)
    _snapshot(latest)
    (latest.parent / "coverage.db").write_bytes(b"coverage")
    (latest.parent / "ESI_02-12-2026_130000.db").write_bytes(b"broken")
    (latest.parent / "ESI_02-12-2026_140000.db").touch()
    _snapshot(latest.parent / "ESI_02-12-2026_150000.db", rank="")
    monkeypatch.setattr(config, "_API_TRACKING_DIR", str(tracking))

    assert config._get_latest_api_db() == str(latest)
    latest.unlink()
    assert config._get_latest_api_db() == str(older)
    older.unlink()
    assert config._get_latest_api_db() is None


@pytest.mark.parametrize("reason", ["War", "War bonus", "Guild Raid"])
def test_wars_and_guild_raids_use_rank_or_stored_flag(reason):
    assert effective_points.effective_is_dirty(reason, False, True)
    assert not effective_points.effective_is_dirty(reason, True, False)
    assert effective_points.effective_is_dirty(reason, True, None)
    assert not effective_points.effective_is_dirty(reason, False, None)


@pytest.fixture
def points_app(tmp_path, monkeypatch):
    with (
        mock.patch("threading.Thread.start"),
        mock.patch.dict("sys.modules", {"analytics": None}),
        mock.patch("config._get_secret_key", return_value="test"),
        mock.patch("quests.ensure_quests_db"),
    ):
        routes = importlib.import_module("routes")

    db = tmp_path / "points.db"
    table = "player_" + PLAYER_UUID.replace("-", "_")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE esi_points "
            "(uuid TEXT, username TEXT, cycle_id INTEGER, points INTEGER, clean_ep INTEGER, dirty_ep INTEGER)"
        )
        conn.execute(
            f'CREATE TABLE "{table}" '
            "(record_id TEXT, username TEXT, points_gained INTEGER, cycle_id INTEGER, "
            "reason TEXT, timestamp TEXT, is_dirty INTEGER)"
        )
        for cycle in (16, 17):
            conn.execute(
                "INSERT INTO esi_points VALUES (?, 'Player', ?, 18, 5, 13)",
                (PLAYER_UUID, cycle),
            )
            conn.executemany(
                f'INSERT INTO "{table}" VALUES (?, ?, ?, ?, ?, ?, ?)',
                [
                    (f"{cycle}-war", "Player", 3, cycle, "War", "2026-12-02T12:00:00+00:00", 1),
                    (f"{cycle}-raid", "Player", 10, cycle, "Guild Raid", "2026-12-02T12:00:00+00:00", 1),
                    (f"{cycle}-event", "Player", 5, cycle, "Event", "2026-12-02T12:00:00+00:00", 0),
                ],
            )

    monkeypatch.setattr(routes, "_POINTS_DB", str(db))
    monkeypatch.setattr(cycle_announcement, "_POINTS_DB", str(db))
    monkeypatch.setattr(routes, "_points_get_cycle_id", lambda: 17)
    monkeypatch.setattr(routes, "_get_latest_api_db", lambda: None)
    monkeypatch.setattr(routes, "_TRACKED_GUILD_JSON", str(tmp_path / "missing-tracked.json"))
    monkeypatch.setattr(routes, "_fetch_cache", lambda path: None)
    monkeypatch.setattr(routes, "apply_leaderboard_row_hooks", lambda row: None)
    monkeypatch.setattr(ep_balance, "_POINTS_DB", str(db))
    monkeypatch.setattr(ep_balance, "_SHOP_DB", str(tmp_path / "missing-shop.db"))
    monkeypatch.setattr(ep_balance, "_get_latest_api_db", lambda: None)
    monkeypatch.setattr(ep_balance, "_hr_uuid_cache", {"ts": 0.0, "statuses": {}})
    monkeypatch.setattr(ep_balance, "apply_ep_balance_hooks", lambda *args: None)
    monkeypatch.setattr(effective_points, "_cycle_board_cache", {})
    routes.app.config["TESTING"] = True
    routes._RATE_LIMIT_STORE.clear()
    return routes


def test_missing_rank_preserves_dirty_wars_and_raids_in_both_cycles_and_shop(points_app, monkeypatch):
    routes = points_app
    response = routes.app.test_client().get("/api/player/Player/points")
    assert response.status_code == 200
    data = response.get_json()
    assert data["guild_rank"] is None
    for key in ("current_cycle", "previous_cycle"):
        section = data[key]
        assert (section["clean_ep"], section["dirty_ep"], section["le"]) == (5, 13, 0.5)
        assert all(row["is_dirty"] for row in section["history"] if row["reason"] in {"War", "Guild Raid"})

    balance = ep_balance.fetch_ep_balance(PLAYER_UUID, points_cycle_id=16, ignore_death_tax=True)
    assert (balance["clean_ep"], balance["dirty_ep"]) == (5, 13)
    monkeypatch.setattr(ep_balance, "get_user_cycle_totals", lambda *args: None)
    fallback = ep_balance.fetch_ep_balance(PLAYER_UUID, points_cycle_id=16, ignore_death_tax=True)
    assert (fallback["clean_ep"], fallback["dirty_ep"]) == (5, 13)


def test_war_history_preserves_recorded_ep_awards(points_app):
    rows = [
        {"record_id": "ffa-war", "reason": "War - FFA", "points_gained": 1},
        {"record_id": "normal-war", "reason": "War", "points_gained": 3},
    ]

    assert points_app._points_expand_grouped_reason_rows(rows) == rows


def test_boundary_day_raids_are_not_recovered_into_adjacent_cycles(points_app, monkeypatch):
    routes = points_app
    member = {
        "username": "Player",
        "metricDates": ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-28", "2026-12-29"],
        "guildRaids": [2, 6, 9, 3, 1, 7],
    }
    monkeypatch.setattr(routes, "_fetch_cache", lambda path: {"members": {"player": member}})
    graphs = {cycle: routes._points_graph_graid_ep_by_username(cycle) for cycle in (17, 18)}
    assert graphs[17]["player"]["total_ep"] == 20
    assert graphs[18]["player"]["total_ep"] == 40

    history = [
        {"cycle_id": 17, "timestamp": "2026-12-14T12:00:00+00:00", "points_gained": 20, "reason": "Guild Raid"},
        {"cycle_id": 17, "timestamp": "2026-12-15T05:00:00+00:00", "points_gained": 60, "reason": "Guild Raid"},
        {"cycle_id": 18, "timestamp": "2026-12-15T17:00:00+00:00", "points_gained": 10, "reason": "Guild Raid"},
        {"cycle_id": 18, "timestamp": "2026-12-16T12:00:00+00:00", "points_gained": 20, "reason": "Guild Raid"},
        {"cycle_id": 18, "timestamp": "2026-12-17T12:00:00+00:00", "points_gained": 20, "reason": "Guild Raid"},
        {"cycle_id": 18, "timestamp": "2026-12-28T12:00:00+00:00", "points_gained": 10, "reason": "Guild Raid"},
        {"cycle_id": 18, "timestamp": "2026-12-29T15:00:00+00:00", "points_gained": 30, "reason": "Guild Raid"},
    ]
    trimmed, removed = routes._points_trim_excess_graid_history("Player", [17, 18], history, graphs)
    assert trimmed == history
    assert removed == {}
    recovered, rows = routes._points_apply_graph_graid_fallback("Player", [17, 18], trimmed, graphs)
    assert recovered == 10
    assert [(row["cycle_id"], row["timestamp"][:10], row["points_gained"]) for row in rows] == [
        (18, "2026-12-17", 10),
    ]

    excess = {"cycle_id": 18, "timestamp": "2026-12-20T12:00:00+00:00", "points_gained": 20, "reason": "Guild Raid"}
    trimmed, removed = routes._points_trim_excess_graid_history("Player", [17, 18], history + [excess], graphs)
    assert trimmed == history
    assert removed == {18: 20}

    member["metricDates"] = ["2026-12-15", "2026-12-16"]
    member["guildRaids"] = [6, 9]
    assert routes._points_graph_graid_ep_by_username(17) == {}
    assert routes._points_graph_graid_ep_by_username(18) == {}


def test_raid_progress_and_cycle_history_use_preserved_activity(points_app, tmp_path, monkeypatch):
    routes = points_app
    snapshot = tmp_path / "snapshot.db"
    _snapshot(snapshot, rank="captain")
    with closing(sqlite3.connect(snapshot)) as conn, conn:
        conn.execute("ALTER TABLE player_stats ADD COLUMN wars INTEGER")
        conn.execute("UPDATE player_stats SET wars = 79")
        conn.execute("CREATE TABLE guild_raid_stats (username TEXT, uuid TEXT, total_graids INTEGER)")
        conn.execute("INSERT INTO guild_raid_stats VALUES ('Player', ?, 104)", (PLAYER_UUID,))

    table = "player_" + PLAYER_UUID.replace("-", "_")
    with closing(sqlite3.connect(routes._POINTS_DB)) as conn, conn:
        conn.execute("DELETE FROM esi_points")
        conn.execute(f'DELETE FROM "{table}"')
        conn.executemany(
            "INSERT INTO esi_points VALUES (?, 'Player', ?, ?, ?, 0)",
            [(PLAYER_UUID, 18, 270, 270), (PLAYER_UUID, 19, 40, 40)],
        )
        conn.executemany(
            f'INSERT INTO "{table}" VALUES (?, ?, ?, ?, ?, ?, ?)',
            [
                ("a", "Player", 160, 18, "Guild Raid", "2026-12-24T12:00:00+00:00", 0),
                ("b", "Player", 40, 18, "Guild Raid", "2026-12-27T12:00:00+00:00", 0),
                ("c", "Player", 70, 18, "Guild Raid", "2026-12-29T15:00:00+00:00", 0),
                ("d", "Player", 40, 19, "Guild Raid", "2026-12-29T17:00:00+00:00", 0),
            ],
        )
    activity = {
        "guild": {"invalidGuildRaidDays": ["2026-12-24"]},
        "members": {"player": {
            "username": "Player",
            "metricDates": ["2026-12-24", "2026-12-27", "2026-12-29"],
            "guildRaids": [16, 4, 11],
            "guildRaidDynamicOffset": 0,
        }},
    }
    monkeypatch.setattr(routes, "_get_latest_api_db", lambda: str(snapshot))
    monkeypatch.setattr(routes, "_get_graid_fault_offsets", dict)
    monkeypatch.setattr(routes, "_graid_activity_offsets_cache", {"ts": 0, "offsets": {}, "invalid_days": []})
    monkeypatch.setattr(routes, "_fetch_cache", lambda path: activity)
    monkeypatch.setattr(routes, "_points_get_cycle_id", lambda: 19)
    monkeypatch.setattr(routes, "_require_login", lambda: ({"id": "1"}, None))
    monkeypatch.setattr(routes, "_load_json_file", lambda path: {"1": "Player"})

    client = routes.app.test_client()
    assert client.get("/api/me/badge-progress").get_json()["counts"]["guild_raids"] == 104
    player = client.get("/api/player/Player/points").get_json()
    assert player["previous_cycle"]["points"] == 270
    assert player["current_cycle"]["points"] == 40
    assert player["both"]["points"] == 310
    guild = client.get("/api/guild/points").get_json()
    assert guild["current_cycle"]["players"][0]["points"] == 40


def test_guild_ranks_use_tracked_roster_when_snapshot_rank_is_invalid(points_app, tmp_path, monkeypatch):
    routes = points_app
    snapshot = tmp_path / "snapshot.db"
    _snapshot(snapshot, rank="Player")
    with closing(sqlite3.connect(snapshot)) as conn, conn:
        conn.executemany(
            "INSERT INTO player_stats VALUES (?, ?, ?, 'ESI')",
            [
                ("Known", "22222222-2222-2222-2222-222222222222", "chief"),
                ("Mismatch", "33333333-3333-3333-3333-333333333333", "Player"),
            ],
        )
    tracked = {"previous_data": {"members": {"captain": [
        {"username": "OldName", "uuid": PLAYER_UUID},
        {"username": "Known", "uuid": "22222222-2222-2222-2222-222222222222"},
        {"username": "Mismatch", "uuid": "44444444-4444-4444-4444-444444444444"},
    ]}}}
    monkeypatch.setattr(routes, "_get_latest_api_db", lambda: str(snapshot))
    monkeypatch.setattr(routes, "_load_json_file", lambda path: tracked)

    ranks, members, uuids = routes._points_guild_ranks_and_members()
    assert ranks == {"player": "captain", "known": "chief", "mismatch": ""}
    assert members == {"player", "known", "mismatch"}
    assert uuids["player"] == PLAYER_UUID

    monkeypatch.setattr(routes, "_get_latest_api_db", lambda: None)
    ranks, members, uuids = routes._points_guild_ranks_and_members()
    assert ranks["oldname"] == "captain"
    assert "oldname" in members
    assert uuids["oldname"] == PLAYER_UUID


def test_hr_wars_and_raids_are_dirty_even_if_stored_as_clean(points_app, tmp_path, monkeypatch):
    routes = points_app
    table = "player_" + PLAYER_UUID.replace("-", "_")
    with closing(sqlite3.connect(routes._POINTS_DB)) as conn, conn:
        conn.execute(f'UPDATE "{table}" SET is_dirty = 0')
        conn.execute("UPDATE esi_points SET clean_ep = 18, dirty_ep = 0")

    snapshot = tmp_path / "snapshot.db"
    _snapshot(snapshot)
    monkeypatch.setattr(routes, "_get_latest_api_db", lambda: str(snapshot))
    monkeypatch.setattr(ep_balance, "_get_latest_api_db", lambda: str(snapshot))

    response = routes.app.test_client().get("/api/player/Player/points")
    assert response.status_code == 200
    for key in ("current_cycle", "previous_cycle"):
        section = response.get_json()[key]
        assert (section["clean_ep"], section["dirty_ep"], section["le"]) == (5, 13, 0.5)

    balance = ep_balance.fetch_ep_balance(PLAYER_UUID, points_cycle_id=16, ignore_death_tax=True)
    assert (balance["clean_ep"], balance["dirty_ep"]) == (5, 13)
    monkeypatch.setattr(ep_balance, "get_user_cycle_totals", lambda *args: None)
    fallback = ep_balance.fetch_ep_balance(PLAYER_UUID, points_cycle_id=16, ignore_death_tax=True)
    assert (fallback["clean_ep"], fallback["dirty_ep"]) == (5, 13)
    with closing(sqlite3.connect(routes._POINTS_DB)) as conn:
        assert conn.execute(f'SELECT SUM(is_dirty) FROM "{table}"').fetchone()[0] == 0


@pytest.mark.parametrize(
    ("rank", "expected_clean", "expected_dirty"),
    [("chief", 5, 23), ("captain", 28, 0), (None, 5, 23)],
)
def test_graph_recovered_raids_keep_rank_aware_classification(points_app, rank, expected_clean, expected_dirty):
    ranks = {"player": rank} if rank else {}
    graph = {16: {"player": {"total_ep": 20, "daily_ep": []}}}
    board = points_app._points_build_leaderboard([16], ranks, set(), {}, cycle_graid_ep_by_user=graph)
    player = board["players"][0]
    assert (player["clean_ep"], player["dirty_ep"]) == (expected_clean, expected_dirty)


def test_quest_rewards_appear_in_both_panels_without_changing_shop_balance(points_app, tmp_path, monkeypatch):
    routes = points_app
    monkeypatch.setattr(effective_points, "_resolve_points_runtime_module", lambda: routes)
    quest_only_uuid = "22222222-2222-2222-2222-222222222222"
    outsider_uuid = "33333333-3333-3333-3333-333333333333"
    snapshot = tmp_path / "snapshot.db"
    _snapshot(snapshot)
    with closing(sqlite3.connect(snapshot)) as conn, conn:
        conn.execute("INSERT INTO player_stats VALUES (?, ?, 'captain', 'ESI')", ("QuestOnly", quest_only_uuid))

    shop_db = tmp_path / "shop.db"
    with closing(sqlite3.connect(shop_db)) as conn, conn:
        ep_balance._ensure_ep_adjustments_table(conn)
        conn.executescript(
            """
            CREATE TABLE bin_purchases (
                uuid TEXT, status TEXT, purchased_at TEXT,
                clean_ep_spent INTEGER, dirty_ep_spent INTEGER
            );
            CREATE TABLE donation_tickets (
                uuid TEXT, status TEXT, dirty_ep_to_grant INTEGER,
                resolved_at TEXT, submitted_at TEXT
            );
            """
        )
    for module in (routes, admin, ep_balance):
        monkeypatch.setattr(module, "_SHOP_DB", str(shop_db))
    monkeypatch.setattr(routes, "_get_latest_api_db", lambda: str(snapshot))
    monkeypatch.setattr(ep_balance, "_get_latest_api_db", lambda: str(snapshot))
    monkeypatch.setattr(admin, "_cfg_load_json", lambda path: {})
    monkeypatch.setattr(admin, "_log_admin_action", lambda *args: None)
    monkeypatch.setattr(admin, "_invalidate_users_cache", lambda: None)
    monkeypatch.setattr(routes, "_load_json_file", lambda path: {
        "1": {"uuid": PLAYER_UUID, "username": "Player"},
        "2": {"uuid": quest_only_uuid, "username": "QuestOnly"},
        "3": {"uuid": outsider_uuid, "username": "Outsider"},
    })

    previous_start, current_start = routes._points_get_cycle_bounds(16)
    current_end = routes._points_get_cycle_bounds(17)[1]

    def grant(claim_id, uuid, base, converted, rank, timestamp):
        monkeypatch.setattr(admin, "_now_iso", lambda: timestamp.isoformat())
        monkeypatch.setattr(quest_service, "_player_rank", lambda player_uuid: rank)
        return quest_service._grant_rewards({
            "id": claim_id, "quest_id": "test", "quest_title": "Test",
            "uuid": uuid, "discord_id": "123", "base_ep": base,
            "le_amount": 0, "converted_ep": converted, "quest_points": 0,
            "reward_choice": "all_ep",
        }, "Manager")

    grant("previous", PLAYER_UUID, 40, 60, "chief", previous_start)
    grant("current", PLAYER_UUID, 7, 30, "chief", current_start)
    grant("current", PLAYER_UUID, 7, 30, "chief", current_start)
    grant("only", quest_only_uuid, 60, 0, "captain", current_start)
    grant("outsider", outsider_uuid, 100, 0, "captain", current_start)
    grant("outside", PLAYER_UUID, 500, 0, "chief", current_end)
    with closing(sqlite3.connect(shop_db)) as conn, conn:
        conn.execute(
            "INSERT INTO ep_adjustments VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("manual", PLAYER_UUID, 200, "clean", "Manual adjustment", "Manager", current_start.isoformat()),
        )

    balance_before = ep_balance.fetch_ep_balance(PLAYER_UUID, points_cycle_id=16, ignore_death_tax=True)
    assert (balance_before["clean_ep"], balance_before["dirty_ep"]) == (235, 620)
    client = routes.app.test_client()
    guild = client.get("/api/guild/points").get_json()
    player = client.get("/api/player/Player/points").get_json()
    quest_only = client.get("/api/player/QuestOnly/points").get_json()

    for key, expected in (
        ("previous_cycle", (118, 65, 53, 0.5)),
        ("current_cycle", (55, 35, 20, 0.5)),
        ("both", (173, 100, 73, 1.0)),
    ):
        section = player[key]
        assert (section["points"], section["clean_ep"], section["dirty_ep"], section["le"]) == expected
        board_entry = next(row for row in guild[key]["players"] if row["uuid"] == PLAYER_UUID)
        assert (board_entry["points"], board_entry["clean_ep"], board_entry["dirty_ep"], board_entry["le"]) == expected
        assert section["leaderboard_position"] == board_entry["position"]
        assert section["metric_points"]["questsDone"] == 0

    assert [row["points"] for row in guild["current_cycle"]["players"]] == [60, 55]
    assert player["current_cycle"]["leaderboard_position"] == 2
    assert quest_only["current_cycle"]["points"] == 60
    assert quest_only["current_cycle"]["leaderboard_position"] == 1
    assert quest_only["previous_cycle"]["points"] == 0
    assert len([row for row in player["both"]["history"] if row.get("source") == "quest_reward"]) == 4

    monkeypatch.setattr(cycle_announcement, "_uuid_to_discord_map", lambda: {
        PLAYER_UUID: "1", quest_only_uuid: "2",
    })
    monkeypatch.setattr(cycle_announcement, "_fetch_cycle_auction_winners", lambda *args: [])
    monkeypatch.setattr(cycle_announcement, "_fetch_cycle_winning_auctions", lambda *args: [])
    monkeypatch.setattr(cycle_announcement, "_fetch_cycle_created_items", lambda *args: [])
    message, stats = cycle_announcement._build_cycle_message(17, {
        "ep_emoji": "EP", "citizen_role_id": "3", "flame_role_id": "4", "shop_url": "https://example.com",
    })
    assert "> 🥇 <@2> - 60 EP" in message
    assert "> 🥈 <@1> - 55 EP" in message
    assert stats["total_ep"] == guild["current_cycle"]["total_points"] == 115
    assert effective_points.get_user_cycle_totals(PLAYER_UUID, 17)["points"] == 18
    previous_rows = cycle_announcement._fetch_cycle_points_rows(16)
    assert [(row["uuid"], row["points"]) for row in previous_rows] == [
        (row["uuid"], row["points"]) for row in guild["previous_cycle"]["players"]
    ]
    assert ep_balance.fetch_ep_balance(PLAYER_UUID, points_cycle_id=16, ignore_death_tax=True) == balance_before

    graph_board = routes._points_build_leaderboard(
        [17], {"questonly": "captain"}, set(), {},
        cycle_graid_ep_by_user={17: {"questonly": {"total_ep": 10, "daily_ep": []}}},
        quest_rewards=routes._points_quest_reward_history([16, 17]),
    )
    graph_entries = [row for row in graph_board["players"] if row["username"].lower() == "questonly"]
    assert len(graph_entries) == 1
    assert (graph_entries[0]["uuid"], graph_entries[0]["points"]) == (quest_only_uuid, 70)


def test_cycle_announcement_does_not_post_an_incomplete_leaderboard(points_app, monkeypatch):
    monkeypatch.setattr(cycle_announcement, "_uuid_to_discord_map", dict)
    monkeypatch.setattr(cycle_announcement, "get_cycle_leaderboard_rows", lambda *args, **kwargs: None)
    post = mock.Mock()
    monkeypatch.setattr(cycle_announcement, "_post_announcement", post)

    result = cycle_announcement.send_cycle_end_announcement(17, respect_sent=False)
    assert result["ok"] is False
    assert result["error"] == "Cycle leaderboard is unavailable"
    post.assert_not_called()


def test_manual_cycle_announcement_loads_shared_runtime(points_app, tmp_path, monkeypatch, capsys):
    from scripts import send_cycle_announcement

    monkeypatch.delitem(sys.modules, "routes", raising=False)
    monkeypatch.setattr(points_app, "_SHOP_DB", str(tmp_path / "missing-shop.db"))
    monkeypatch.setattr(cycle_announcement, "_SHOP_DB", str(tmp_path / "missing-shop.db"))
    monkeypatch.setattr(cycle_announcement, "_uuid_to_discord_map", lambda: {})

    def load_runtime(name):
        assert name == "routes"
        monkeypatch.setitem(sys.modules, name, points_app)
        return points_app

    monkeypatch.setattr(send_cycle_announcement.importlib, "import_module", load_runtime)
    monkeypatch.setattr(sys, "argv", ["send_cycle_announcement.py", "--cycle", "17", "--dry-run"])

    assert send_cycle_announcement.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["dry_run"] is True
    assert "> 🥇 `Player` - 18 " in result["announcement_text"]
