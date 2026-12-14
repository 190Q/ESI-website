import importlib
import sqlite3
from contextlib import closing
from unittest import mock

import pytest

import config
from shop import effective_points, ep_balance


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
    monkeypatch.setattr(routes, "_points_get_cycle_id", lambda: 17)
    monkeypatch.setattr(routes, "_get_latest_api_db", lambda: None)
    monkeypatch.setattr(routes, "_points_graph_graid_ep_by_username", lambda cycle_id: {})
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
