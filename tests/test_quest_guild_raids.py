import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from quests import service

START = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)


class GuildRaidQuestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for target, value in (
            ("quests.db._QUESTS_DB", str(self.root / "quests.db")),
            ("quests.db._init_done", False),
            ("quests.service._API_TRACKING_DIR", str(self.root)),
            ("quests.service._QUEST_PROGRESS_DB", str(self.root / "quest_progress.db")),
        ):
            mocked = patch(target, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        service._read_guild_raid_snapshot.cache_clear()
        self.addCleanup(service._read_guild_raid_snapshot.cache_clear)

    def snapshot(self, time, total, tcc, nol, notg, tna, *, wtp=0, legacy=False, offset=None,
                 normal_raids=0, wars=0, present=True):
        stamp = datetime.fromisoformat(time).replace(tzinfo=UTC)
        folder = self.root / stamp.strftime("api_%d-%m-%Y")
        folder.mkdir(exist_ok=True)
        path = folder / f"ESI_{stamp.strftime('%H%M%S')}.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                "CREATE TABLE guild_raid_stats (username TEXT, uuid TEXT, total_graids INTEGER, "
                "canyon_colossus INTEGER, orphions_nexus INTEGER, grootslangs INTEGER, nameless_anomaly INTEGER)"
            )
            if present:
                conn.execute(
                    "INSERT INTO guild_raid_stats VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("Player", "PLAYER-A", total, tcc, nol, notg, tna),
                )
            if not legacy:
                conn.execute("ALTER TABLE guild_raid_stats ADD COLUMN wartorn_palace INTEGER")
                conn.execute("UPDATE guild_raid_stats SET wartorn_palace = ?", (wtp,))
            conn.execute("CREATE TABLE player_stats (uuid TEXT, raids_total INTEGER, wars INTEGER)")
            if present:
                conn.execute("INSERT INTO player_stats VALUES (?, ?, ?)", ("PLAYER-A", normal_raids, wars))
            if offset is not None:
                conn.execute("CREATE TABLE graid_fault_offsets (username TEXT, uuid TEXT, offset INTEGER)")
                conn.execute("INSERT INTO graid_fault_offsets VALUES (?, ?, ?)", ("Player", "PLAYER-A", offset))
            conn.commit()
        os.utime(path, (stamp.timestamp(), stamp.timestamp()))
        return path

    def progress(self, metric, target=1):
        return service._progress_for_quest({
            "verification": "tracked", "metric_key": metric, "metric_target": target,
            "cadence": "static", "created_at": START.isoformat(),
        }, "player-a")

    def test_metric_options_and_individual_progress(self):
        self.snapshot("2026-12-07T13:59:00", 24, 2, 3, 10, 5, wtp=4, normal_raids=500)
        self.snapshot("2026-12-07T14:05:00", 33, 2, 5, 13, 7, wtp=6, normal_raids=501)
        expected = {
            "guild_raids_total": 9,
            "guild_raids_notg": 3,
            "guild_raids_nol": 2,
            "guild_raids_tcc": 0,
            "guild_raids_tna": 2,
            "guild_raids_wtp": 2,
        }
        options = {option["key"]: option["label"] for option in service.get_metric_options()}
        self.assertEqual(set(expected) - set(options), set())
        for metric, delta in expected.items():
            with self.subTest(metric=metric):
                progress = self.progress(metric, target=2)
                self.assertTrue(progress["available"])
                self.assertEqual(progress["current"], delta)
                self.assertEqual(progress["complete"], delta >= 2)

        ordinary = service._progress_for_quest({
            "verification": "tracked", "metric_key": "raids_total", "metric_target": 2,
            "starts_at": START.isoformat(),
        }, "player-a")
        self.assertEqual(ordinary["current"], 1)
        self.assertFalse(ordinary["complete"])

    def test_creation_editing_and_tracked_claim(self):
        self.snapshot("2026-12-07T13:59:00", 20, 2, 3, 10, 5, wtp=4)
        self.snapshot("2026-12-07T14:05:00", 23, 2, 3, 10, 5, wtp=7)
        payload = {
            "title": "WTP quest", "cadence": "static", "metric_key": "guild_raids_wtp",
            "metric_target": 4,
        }
        with patch.object(service, "_ISO", return_value=START.isoformat()), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player-a", "Player")), \
             patch.object(service, "_grant_rewards", return_value={}), \
             patch.object(service, "_send_quest_card"), \
             patch.object(service, "_send_reward_notifications"):
            quest = service.admin_upsert_quest(payload, "Manager")["quest"]
            self.assertEqual((quest["verification"], quest["metric_label"]), ("tracked", "Guild raids: WTP"))
            service.admin_set_quest_active(quest["id"], "active", "Manager")
            board = service.get_player_board("123")["quests"][0]
            self.assertEqual((board["progress"]["current"], board["can_claim"]), (3, False))
            with self.assertRaises(service.QuestError):
                service.submit_claim("123", quest["id"], "ep_le")
            edited = service.admin_upsert_quest(dict(payload, metric_target=3), "Manager", quest["id"])["quest"]
            self.assertEqual((edited["metric_key"], edited["metric_target"]), ("guild_raids_wtp", 3))
            self.assertTrue(service.get_player_board("123")["quests"][0]["can_claim"])
            claim = service.submit_claim("123", quest["id"], "ep_le")["claim"]
            self.assertEqual((claim["status"], claim["progress_start"], claim["progress_end"]), ("pending", 4, 7))
            self.assertEqual(claim["progress_delta"], 3)
            self.assertEqual(service.admin_review_claim(claim["id"], "approve", "Manager")["claim"]["status"], "rewarded")

    def test_wtp_legacy_baseline_starts_at_first_valid_new_snapshot(self):
        self.snapshot("2026-12-07T13:59:00", 20, 2, 3, 10, 5, legacy=True)
        self.snapshot("2026-12-07T14:05:00", 20, 2, 3, 10, 5, wtp=None)
        self.assertFalse(self.progress("guild_raids_wtp")["available"])
        self.snapshot("2026-12-07T14:10:00", 32, 2, 3, 10, 5, wtp=12, offset=10)
        first = self.progress("guild_raids_wtp", target=2)
        self.assertEqual((first["available"], first["current"], first["complete"]), (True, 0, False))
        self.assertEqual(first["tracking_since"], "2026-12-07T14:10:00+00:00")
        self.snapshot("2026-12-07T14:15:00", 34, 2, 3, 10, 5, wtp=14, offset=10)
        progress = self.progress("guild_raids_wtp", target=2)
        self.assertEqual((progress["available"], progress["current"], progress["complete"]), (True, 2, True))
        self.assertEqual(progress["tracking_since"], first["tracking_since"])
        self.snapshot("2026-12-07T14:20:00", 45, 2, 3, 10, 5, wtp=15, offset=20)
        self.assertFalse(self.progress("guild_raids_wtp")["available"])

    def test_wtp_unavailable_baseline_is_not_treated_as_legacy(self):
        self.snapshot("2026-12-07T13:59:00", 20, 2, 3, 10, 5, wtp=None)
        self.snapshot("2026-12-07T14:05:00", 30, 2, 3, 10, 5, wtp=10)
        progress = self.progress("guild_raids_wtp")
        self.assertFalse(progress["available"])
        self.assertNotIn("tracking_since", progress)

    def test_wtp_first_snapshot_after_start_shows_partial_history(self):
        self.snapshot("2026-12-07T14:05:00", 30, 2, 3, 10, 5, wtp=10)
        self.snapshot("2026-12-07T14:10:00", 32, 2, 3, 10, 5, wtp=12)
        progress = self.progress("guild_raids_wtp", target=2)
        self.assertEqual((progress["available"], progress["current"], progress["complete"]), (True, 2, True))
        self.assertEqual(progress["tracking_since"], "2026-12-07T14:05:00+00:00")

    def test_recurring_quests_use_their_cycle_start(self):
        self.snapshot("2026-12-01T13:59:00", 10, 2, 3, 1, 4)
        self.snapshot("2026-12-07T13:59:00", 20, 2, 3, 10, 5)
        self.snapshot("2026-12-07T14:05:00", 23, 2, 3, 13, 5)
        now = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
        for cadence, expected in (("weekly", 3), ("monthly", 12)):
            with self.subTest(cadence=cadence):
                quest = service._effective_quest({
                    "verification": "tracked", "metric_key": "guild_raids_notg",
                    "metric_target": 1, "cadence": cadence,
                }, now)
                progress = service._progress_for_quest(quest, "player-a")
                self.assertTrue(progress["available"])
                self.assertEqual(progress["current"], expected)

    def test_monthly_progress_and_claims_start_at_guild_join(self):
        self.snapshot("2026-12-01T13:59:00", 10, 2, 3, 3, 2, wars=200, normal_raids=20)
        self.snapshot("2026-12-07T09:59:00", 100, 2, 3, 90, 5, wars=800, normal_raids=200)
        self.snapshot("2026-12-07T10:00:00", 105, 2, 3, 95, 5, wars=820, normal_raids=205)
        self.snapshot("2026-12-07T10:01:00", 120, 2, 3, 110, 5, wars=900, normal_raids=220)
        self.snapshot("2026-12-09T17:00:00", 155, 2, 3, 145, 5, wars=1000, normal_raids=270)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 10, tzinfo=UTC)

        join_time = "2026-12-07T10:00:00+00:00"
        with patch.object(service, "_dt", Clock), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player-a", "Player")), \
             patch.object(service, "_send_quest_card"):
            quests = {}
            for title, metric, target in (
                ("Wars", "wars", 100), ("Raids", "raids_total", 50), ("Guild raids", "guild_raids_total", 50),
            ):
                quest = service.admin_upsert_quest({
                    "title": title, "cadence": "monthly", "metric_key": metric, "metric_target": target,
                }, "Manager")["quest"]
                service.admin_set_quest_active(quest["id"], "active", "Manager")
                quests[title] = quest

            weekly = service.admin_upsert_quest({
                "title": "Weekly wars", "cadence": "weekly", "metric_key": "wars", "metric_target": 20,
            }, "Manager")["quest"]
            service.admin_set_quest_active(weekly["id"], "active", "Manager")
            loader = lambda: {"player": join_time}
            board = {q["title"]: q for q in service.get_player_board("123", join_dates_loader=loader)["quests"]}
            self.assertEqual(board["Weekly wars"]["progress"]["start"], 900)
            partial = service.get_player_board(
                "456", join_dates_loader=lambda: {"player": "2026-12-07T09:59:30Z"},
            )
            partial_wars = next(q for q in partial["quests"] if q["title"] == "Wars")
            self.assertEqual(partial_wars["progress"]["start"], 820)
            self.assertEqual(partial_wars["progress"]["tracking_since"], join_time)
            for title, start, end in (("Wars", 820, 1000), ("Raids", 205, 270), ("Guild raids", 105, 155)):
                with self.subTest(quest=title):
                    quest = board[title]
                    self.assertEqual((quest["progress"]["start"], quest["progress"]["end"]), (start, end))
                    self.assertTrue(quest["can_claim"])
                    self.assertEqual(quest["starts_at"], "2026-12-01T14:00:00+00:00")
                    claim = service.submit_claim("123", quests[title]["id"], "ep_le", join_dates_loader=loader)["claim"]
                    self.assertEqual((claim["progress_start"], claim["progress_end"]), (start, end))
                    self.assertEqual(claim["progress_started_at"], join_time)

            established = service.get_player_board(
                "456", join_dates_loader=lambda: {"player": "2026-11-20T10:00:00Z"},
            )
            wars = next(q for q in established["quests"] if q["title"] == "Wars")
            self.assertEqual(wars["progress"]["start"], 200)
            no_join_date = service.get_player_board("456", join_dates_loader=dict)
            wars = next(q for q in no_join_date["quests"] if q["title"] == "Wars")
            self.assertEqual(wars["progress"]["start"], 200)

    def test_monthly_progress_requires_a_post_join_snapshot(self):
        self.snapshot("2026-12-01T13:59:00", 20, 2, 3, 10, 5, wars=100)
        self.snapshot("2026-12-07T09:59:00", 40, 2, 3, 30, 5, wars=300)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 10, tzinfo=UTC)

        with patch.object(service, "_dt", Clock), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player-a", "Player")):
            quests = []
            for title, metric in (("Wars", "wars"), ("Guild raids", "guild_raids_total")):
                quest = service.admin_upsert_quest({
                    "title": title, "cadence": "monthly", "metric_key": metric, "metric_target": 100,
                }, "Manager")["quest"]
                service.admin_set_quest_active(quest["id"], "active", "Manager")
                quests.append(quest)
            loader = lambda: {"player": "2026-12-07T10:00:00Z"}
            board = service.get_player_board("123", join_dates_loader=loader)["quests"]
            for item in board:
                self.assertFalse(item["progress"]["available"])
                self.assertFalse(item["can_claim"])
            for quest in quests:
                with self.assertRaises(service.QuestError):
                    service.submit_claim("123", quest["id"], "ep_le", join_dates_loader=loader)

    def test_missing_player_at_cycle_start_uses_first_later_snapshot(self):
        self.snapshot("2026-12-01T13:45:00", 0, 0, 0, 0, 0, wars=0)
        self.snapshot("2026-12-01T13:59:00", 0, 0, 0, 0, 0, present=False)
        self.snapshot("2026-12-08T14:00:00", 0, 0, 0, 0, 0, present=False)
        self.snapshot("2026-12-14T23:59:00", 39, 2, 3, 30, 4, wars=70, normal_raids=196)
        self.snapshot("2026-12-29T17:34:00", 63, 2, 3, 54, 4, wars=587, normal_raids=228)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 30, tzinfo=UTC)

        with patch.object(service, "_dt", Clock), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player-a", "Player")), \
             patch.object(service, "_send_quest_card"):
            quests = []
            for title, metric, target in (("Wars", "wars", 100), ("Guild raids", "guild_raids_total", 50)):
                quest = service.admin_upsert_quest({
                    "title": title, "cadence": "monthly",
                    "metric_key": metric, "metric_target": target,
                }, "Manager")["quest"]
                service.admin_set_quest_active(quest["id"], "active", "Manager")
                quests.append(quest)
            loader = lambda: {"player": "2026-12-07T10:00:00Z"}
            for join_dates_loader in (None, loader):
                board = {
                    quest["title"]: quest
                    for quest in service.get_player_board("123", join_dates_loader=join_dates_loader)["quests"]
                }
                self.assertEqual((board["Wars"]["progress"]["current"], board["Wars"]["can_claim"]), (517, True))
                self.assertEqual((board["Guild raids"]["progress"]["current"], board["Guild raids"]["can_claim"]),
                                 (24, False))
                for quest in board.values():
                    self.assertEqual(quest["progress"]["tracking_since"], "2026-12-14T23:59:00+00:00")
            claim = service.submit_claim("123", quests[0]["id"], "ep_le", join_dates_loader=loader)["claim"]
            self.assertEqual((claim["progress_start"], claim["progress_end"], claim["progress_delta"]), (70, 587, 517))
            self.assertEqual(claim["progress_started_at"], "2026-12-14T23:59:00+00:00")
            with self.assertRaises(service.QuestError):
                service.submit_claim("123", quests[1]["id"], "ep_le", join_dates_loader=loader)

            self.snapshot("2026-12-29T17:40:00", 89, 2, 3, 80, 4, wars=587, normal_raids=254)
            claim = service.submit_claim("123", quests[1]["id"], "ep_le", join_dates_loader=loader)["claim"]
            self.assertEqual((claim["progress_start"], claim["progress_end"], claim["progress_delta"]), (39, 89, 50))
            self.assertEqual(claim["progress_started_at"], "2026-12-14T23:59:00+00:00")

    def test_monthly_progress_skips_missing_metric_until_api_data_appears(self):
        self.snapshot("2026-12-08T14:00:00", 0, 0, 0, 0, 0, wars=None)
        self.snapshot("2026-12-14T23:59:00", 0, 0, 0, 0, 0, wars=70)
        self.snapshot("2026-12-29T17:34:00", 0, 0, 0, 0, 0, wars=200)
        quest = {
            "verification": "tracked", "metric_key": "wars", "metric_target": 100,
            "cadence": "monthly", "starts_at": "2026-12-01T14:00:00+00:00",
        }
        joined = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
        progress = service._progress_for_quest(quest, "player-a", joined)
        self.assertEqual((progress["available"], progress["start"], progress["current"]), (True, 70, 130))
        self.assertEqual(progress["tracking_since"], "2026-12-14T23:59:00+00:00")

    def test_progress_uses_first_available_snapshot_after_start(self):
        self.snapshot("2026-12-01T13:59:00", 0, 0, 0, 0, 0, present=False)
        self.snapshot("2026-12-01T14:00:20", 70, 0, 0, 0, 0, wars=70)
        self.snapshot("2026-12-01T14:01:40", 100, 0, 0, 0, 0, wars=100)
        self.snapshot("2026-12-29T17:34:00", 200, 0, 0, 0, 0, wars=200)
        joined = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
        for cadence in ("weekly", "monthly", "static"):
            for metric in ("wars", "guild_raids_total"):
                with self.subTest(cadence=cadence, metric=metric):
                    quest = {
                        "verification": "tracked", "metric_key": metric, "metric_target": 100,
                        "cadence": cadence, "starts_at": "2026-12-01T14:00:00+00:00",
                    }
                    progress = service._progress_for_quest(quest, "player-a", joined)
                    self.assertEqual((progress["start"], progress["current"]), (70, 130))
                    self.assertEqual(progress["tracking_since"], "2026-12-01T14:00:20+00:00")

    def test_weekly_and_static_quests_use_first_available_post_join_data(self):
        self.snapshot("2026-12-07T13:59:00", 40, 0, 0, 0, 0, wars=400)
        self.snapshot("2026-12-08T09:59:00", 100, 0, 0, 0, 0, wars=800)
        self.snapshot("2026-12-08T10:05:00", 0, 0, 0, 0, 0, present=False)
        self.snapshot("2026-12-09T00:00:00", 105, 0, 0, 0, 0, wars=820)
        self.snapshot("2026-12-11T12:00:00", 155, 0, 0, 0, 0, wars=1000)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 12, tzinfo=UTC)

        loader = lambda: {"player": "2026-12-08T10:00:00Z"}
        with patch.object(service, "_dt", Clock), \
             patch.object(service, "_ISO", return_value=START.isoformat()), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player-a", "Player")), \
             patch.object(service, "_send_quest_card"):
            quests = {}
            for cadence in ("weekly", "static"):
                for metric, target in (("wars", 100), ("guild_raids_total", 50)):
                    title = f"{cadence} {metric}"
                    quest = service.admin_upsert_quest({
                        "title": title, "cadence": cadence, "metric_key": metric, "metric_target": target,
                    }, "Manager")["quest"]
                    service.admin_set_quest_active(quest["id"], "active", "Manager")
                    quests[title] = quest
            board = {
                quest["title"]: quest for quest in service.get_player_board("123", join_dates_loader=loader)["quests"]
            }
            for title, quest in quests.items():
                start, end = (820, 1000) if title.endswith("wars") else (105, 155)
                progress = board[title]["progress"]
                self.assertEqual((progress["start"], progress["end"]), (start, end))
                self.assertEqual(progress["tracking_since"], "2026-12-09T00:00:00+00:00")
                self.assertTrue(board[title]["can_claim"])
                claim = service.submit_claim("123", quest["id"], "ep_le", join_dates_loader=loader)["claim"]
                self.assertEqual((claim["progress_start"], claim["progress_end"]), (start, end))
                self.assertEqual(claim["progress_started_at"], progress["tracking_since"])

    def test_static_ordinary_metric_without_schedule_tracks_from_creation(self):
        self.snapshot("2026-12-07T14:00:00", 0, 0, 0, 0, 0, wars=70)
        self.snapshot("2026-12-08T14:00:00", 0, 0, 0, 0, 0, wars=200)
        with patch.object(service, "_ISO", return_value=START.isoformat()), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player-a", "Player")), \
             patch.object(service, "_send_quest_card"):
            quest = service.admin_upsert_quest({
                "title": "Static wars", "cadence": "static", "metric_key": "wars", "metric_target": 100,
            }, "Manager")["quest"]
            service.admin_set_quest_active(quest["id"], "active", "Manager")
            board = service.get_player_board("123")["quests"][0]
            self.assertEqual((board["progress"]["start"], board["progress"]["current"]), (70, 130))
            claim = service.submit_claim("123", quest["id"], "ep_le")["claim"]
            self.assertEqual(claim["progress_started_at"], START.isoformat())

    def test_incomplete_latest_snapshot_uses_last_available_ordinary_metrics(self):
        self.snapshot("2026-12-07T13:59:00", 20, 2, 3, 10, 5, wars=70, normal_raids=196)
        self.snapshot("2026-12-07T14:05:00", 24, 2, 3, 14, 5, wars=180, normal_raids=246)
        self.snapshot("2026-12-07T14:10:00", 0, 0, 0, 0, 0, present=False)
        for metric, target, expected in (("wars", 100, 110), ("raids_total", 50, 50)):
            with self.subTest(metric=metric):
                progress = service._progress_for_quest({
                    "verification": "tracked", "metric_key": metric, "metric_target": target,
                    "starts_at": START.isoformat(), "cadence": "monthly",
                }, "player-a")
                self.assertEqual((progress["available"], progress["current"], progress["complete"]),
                                 (True, expected, True))
                self.assertEqual(progress["tracking_until"], "2026-12-07T14:05:00+00:00")
        self.assertFalse(self.progress("guild_raids_total")["available"])

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 7, 15, 0, tzinfo=UTC)

        with patch.object(service, "_dt", Clock), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player-a", "Player")), \
             patch.object(service, "_send_quest_card"):
            quest = service.admin_upsert_quest({
                "title": "Wars", "cadence": "monthly", "metric_key": "wars", "metric_target": 100,
            }, "Manager")["quest"]
            service.admin_set_quest_active(quest["id"], "active", "Manager")
            board = service.get_player_board("123")["quests"][0]
            self.assertTrue(board["can_claim"])
            self.assertEqual(board["progress"]["tracking_until"], "2026-12-07T14:05:00+00:00")
            claim = service.submit_claim("123", quest["id"], "ep_le")["claim"]
            self.assertEqual((claim["progress_start"], claim["progress_end"], claim["progress_delta"]),
                             (70, 180, 110))

        self.snapshot("2026-12-07T14:15:00", 25, 2, 3, 15, 5, wars=185, normal_raids=247)
        progress = service._progress_for_quest({
            "verification": "tracked", "metric_key": "wars", "metric_target": 100,
            "starts_at": START.isoformat(), "cadence": "monthly",
        }, "player-a")
        self.assertEqual(progress["current"], 115)
        self.assertNotIn("tracking_until", progress)

    def test_offsets_correct_total_and_block_specific_raids(self):
        self.snapshot("2026-12-07T13:59:00", 100, 10, 10, 30, 10, offset=10)
        self.snapshot("2026-12-07T14:05:00", 154, 10, 10, 32, 10, offset=60)
        total = self.progress("guild_raids_total", target=4)
        self.assertEqual((total["available"], total["current"], total["complete"]), (True, 4, True))
        self.assertFalse(self.progress("guild_raids_notg")["available"])
        with patch.object(service, "_ISO", return_value=START.isoformat()), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player-a", "Player")):
            quest = service.admin_upsert_quest({
                "title": "NOTG fault", "cadence": "static",
                "metric_key": "guild_raids_notg", "metric_target": 1,
            }, "Manager")["quest"]
            service.admin_set_quest_active(quest["id"], "active", "Manager")
            with self.assertRaises(service.QuestError):
                service.submit_claim("123", quest["id"], "ep_le")
        self.snapshot("2026-12-07T14:10:00", 160, 10, 10, 35, 10, offset=10)
        self.assertFalse(self.progress("guild_raids_notg")["available"])
        self.assertFalse(self.progress("guild_raids_total")["available"])

    def test_missing_breakdowns_and_intermediate_resets_cannot_complete(self):
        self.snapshot("2026-12-07T13:59:00", 20, 2, 3, 10, 5)
        self.snapshot("2026-12-07T14:05:00", 0, None, None, None, None, wtp=None)
        self.assertFalse(self.progress("guild_raids_notg")["available"])
        self.assertFalse(self.progress("guild_raids_total")["available"])
        self.snapshot("2026-12-07T14:10:00", 21, 2, 3, 2, 5)
        self.snapshot("2026-12-07T14:15:00", 40, 2, 3, 15, 5)
        progress = self.progress("guild_raids_notg")
        self.assertFalse(progress["available"])
        self.assertFalse(progress["complete"])

    def test_missing_old_snapshot_column_does_not_change_total_tracking(self):
        self.snapshot("2026-12-07T13:59:00", 20, 2, 3, 10, 5)
        latest = self.snapshot("2026-12-07T14:05:00", 23, 2, 3, 13, 5)
        modified = latest.stat().st_mtime
        with closing(sqlite3.connect(latest)) as conn:
            conn.execute("ALTER TABLE guild_raid_stats DROP COLUMN grootslangs")
            conn.commit()
        os.utime(latest, (modified, modified))
        self.assertFalse(self.progress("guild_raids_notg")["available"])
        total = self.progress("guild_raids_total", target=3)
        self.assertEqual((total["available"], total["current"]), (True, 3))

    def test_temporary_snapshot_read_failure_is_retried(self):
        self.snapshot("2026-12-07T13:59:00", 20, 2, 3, 10, 5)
        self.snapshot("2026-12-07T14:05:00", 23, 2, 3, 13, 5)
        with patch.object(service.sqlite3, "connect", side_effect=sqlite3.OperationalError("busy")):
            self.assertFalse(self.progress("guild_raids_notg")["available"])
        self.assertTrue(self.progress("guild_raids_notg")["complete"])


if __name__ == "__main__":
    unittest.main()
