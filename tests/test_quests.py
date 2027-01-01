import importlib
import io
import json
import logging
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from quests import access, announcement, db, service
from shop.bin import _RANK_ROLE_MAP
from shop import cycle_announcement


class QuestServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for target, value in (
            ("quests.db._QUESTS_DB", os.path.join(self.temp.name, "quests.db")),
            ("quests.db._init_done", False),
            ("quests.service._QUEST_PROGRESS_DB", os.path.join(self.temp.name, "progress.db")),
        ):
            mocked = patch(target, value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def test_creation_editing_and_shared_rewards(self):
        payload = {
            "title": "Sample Quest", "cadence": "weekly", "id": "manual",
            "status": "active", "verification": "tracked", "quest_points": 0,
            "base_ep": 40, "le_amount": 4, "ep_per_le": 999,
        }
        first = service.admin_upsert_quest(payload, "manager")["quest"]
        second = service.admin_upsert_quest(payload, "manager")["quest"]
        self.assertEqual((first["id"], second["id"]), ("sample-quest", "sample-quest-2"))
        self.assertEqual((first["status"], first["verification"]), ("draft", "proof"))
        self.assertEqual(first["quest_points"], 0)
        self.assertEqual(first["converted_ep"], 4 * service._DONATION_LE_TO_EP_RATE)
        self.assertEqual(service._badge_for_points(25), "Silver")
        self.assertEqual(service._badge_for_points(350), "[Name] Badge")

        service.admin_set_quest_active(first["id"], "active", "manager")
        tracked = dict(payload, metric_key="wars", metric_target=3)
        edited = service.admin_upsert_quest(tracked, "manager", first["id"])["quest"]
        self.assertEqual((edited["status"], edited["verification"], edited["metric_target"]), ("active", "tracked", 3))
        with self.assertRaises(service.QuestError):
            service.admin_upsert_quest(dict(tracked, metric_target=0), "manager", first["id"])

        service.admin_upsert_quest(payload, "manager", first["id"])
        with patch.object(service, "resolve_uuid_for_user", return_value=("PLAYER-A", "Player")), \
             patch.object(service, "_send_quest_card"):
            claim = service.submit_claim("123", first["id"], "all_ep", proof_note="proof")["claim"]
        self.assertEqual((claim["ep_per_le"], claim["quest_points"]), (service._DONATION_LE_TO_EP_RATE, 0))
        with closing(sqlite3.connect(service._QUEST_PROGRESS_DB)) as conn:
            conn.execute("CREATE TABLE quest_progress (player TEXT, points INTEGER, badge TEXT, last_updated TEXT)")
            conn.execute("INSERT INTO quest_progress VALUES (?, ?, ?, ?)", ("player-a", 5, "", "2026-01-01"))
            conn.commit()
        with patch.object(service, "_load_current_guild_members", return_value=({"player-a"}, set())), \
             patch.object(service, "_load_player_identity_maps", return_value=({}, {}, {}, {})):
            players = service.admin_list_players()
        self.assertEqual(len(players), 1)
        self.assertEqual((players[0]["username"], players[0]["quest_points"], players[0]["pending"]), ("Player", 5, 1))

    def test_quest_visibility_and_join_date_filters(self):
        roles = {rank: role for role, rank in _RANK_ROLE_MAP.items()}
        payload = {
            "title": "Restricted", "cadence": "weekly",
            "visible_to_ranks": ["knight", "!squire"],
            "joined_from": "2026-01-01", "joined_to": "2026-01-31",
        }
        quest = service.admin_upsert_quest(payload, "Manager")["quest"]
        qid = quest["id"]
        service.admin_set_quest_active(qid, "active", "Manager")
        self.assertEqual(service.admin_list_quests()[0]["visible_to_ranks"], ["knight", "!squire"])
        self.assertEqual(service.admin_list_quests()[0]["joined_to"], "2026-01-31")

        with patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_send_quest_card"):
            for role_ids, joined, visible in (
                ([roles["knight"]], "2026-01-01T00:00:00Z", True),
                ([roles["knight"]], "2026-01-31T23:59:59Z", True),
                ([roles["knight"]], "2025-12-31T23:59:59Z", False),
                ([roles["knight"]], None, False),
                ([roles["knight"], roles["squire"]], "2026-01-15T12:00:00Z", False),
            ):
                with self.subTest(roles=role_ids, joined=joined):
                    loader = lambda joined=joined: {"alice": joined}
                    board = service.get_player_board("123", role_ids, loader)
                    public = service.list_public_quests("123", role_ids, loader)
                    self.assertEqual(bool(board["quests"]), visible)
                    self.assertEqual(bool(public), visible)
            self.assertEqual(service.list_public_quests(), [])
            with self.assertRaises(service.QuestError) as error:
                service.submit_claim("123", qid, "ep_le", proof_note="proof",
                                     user_roles=[roles["knight"]],
                                     join_dates_loader=lambda: {"alice": "2026-02-01"})
            self.assertEqual(error.exception.status, 404)

        preserved = service.admin_upsert_quest({"title": "Restricted", "cadence": "weekly"}, "Manager", qid)["quest"]
        self.assertEqual((preserved["visible_to_ranks"], preserved["joined_from"]),
                         (["knight", "!squire"], "2026-01-01"))
        cleared = service.admin_upsert_quest(
            dict(payload, visible_to_ranks=[], joined_from=None, joined_to=None), "Manager", qid,
        )["quest"]
        self.assertEqual((cleared["visible_to_ranks"], cleared["joined_from"], cleared["joined_to"]), ([], None, None))
        changes = service.admin_query_logs({"view": "changes", "action": "quest_updated"})["logs"]
        self.assertEqual(changes[0]["details"]["changes"]["visible_to_ranks"]["after"], [])
        self.assertEqual([item["id"] for item in service.list_public_quests()], [qid])
        service.admin_upsert_quest(
            dict(payload, visible_to_ranks=["!squire"], joined_from=None, joined_to=None), "Manager", qid,
        )
        self.assertEqual(len(service.list_public_quests("123", [roles["knight"]])), 1)
        self.assertEqual(service.list_public_quests("123", [roles["squire"]]), [])
        service.admin_upsert_quest(
            dict(payload, visible_to_ranks=[], joined_from="2026-01-01", joined_to=None), "Manager", qid,
        )
        with patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")):
            self.assertEqual(len(service.list_public_quests(
                "123", [roles["squire"]], lambda: {"alice": "2025-12-31T23:30:00-01:00"},
            )), 1)
            self.assertEqual(service.list_public_quests(
                "123", [], lambda: {"alice": "2026-01-01"},
            ), [])
        for invalid in (
            {"visible_to_ranks": ["rankless"]},
            {"joined_from": "2026-02-01", "joined_to": "2026-01-01"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(service.QuestError):
                service.admin_upsert_quest(dict(payload, **invalid), "Manager", qid)

    def test_visibility_filters_are_applied_by_quest_routes(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        roles = {rank: role for role, rank in _RANK_ROLE_MAP.items()}
        qid = service.admin_upsert_quest({
            "title": "Filtered", "cadence": "weekly", "visible_to_ranks": ["knight"],
            "joined_from": "2026-01-01",
        }, "Manager")["quest"]["id"]
        service.admin_set_quest_active(qid, "active", "Manager")
        user = {"id": "123", "roles": [roles["knight"]]}
        with patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_send_quest_card"), \
             patch.object(routes, "_require_quest_member", return_value=(user, None)), \
             patch.object(routes, "_load_current_guild_join_dates", return_value={"alice": "2026-01-01"}), \
             patch.object(routes, "_track_server"):
            with routes.app.test_request_context("/api/quests"):
                routes.session["user"] = user
                self.assertEqual(len(routes.quests_list.__wrapped__().get_json()["quests"]), 1)
            with routes.app.test_request_context("/api/quests/me"):
                self.assertEqual(len(routes.quests_me.__wrapped__().get_json()["quests"]), 1)
            with routes.app.test_request_context("/api/quests/filtered/claim", method="POST",
                                                 json={"reward_choice": "ep_le", "proof_note": "proof"}):
                self.assertTrue(routes.quest_claim_submit.__wrapped__(qid).get_json()["ok"])
            user["roles"] = [roles["squire"]]
            with routes.app.test_request_context("/api/quests"):
                routes.session["user"] = user
                self.assertEqual(routes.quests_list.__wrapped__().get_json()["quests"], [])
            with routes.app.test_request_context("/api/quests/me"):
                self.assertEqual(routes.quests_me.__wrapped__().get_json()["quests"], [])
            with routes.app.test_request_context("/api/quests/filtered/claim", method="POST",
                                                 json={"reward_choice": "ep_le", "proof_note": "proof"}):
                self.assertEqual(routes.quest_claim_submit.__wrapped__(qid)[1], 404)

    def test_new_quests_follow_first_publication_and_weekly_resets(self):
        def utc(value):
            return datetime.fromisoformat(value + "+00:00")

        class Clock(datetime):
            current = utc("2026-11-01T12:00:00")

            @classmethod
            def now(cls, tz=None):
                return cls.current

        with patch.object(service, "_dt", Clock), \
             patch.object(service, "resolve_uuid_for_user", return_value=(None, None)):
            ids = [
                service.admin_upsert_quest({"title": cadence, "cadence": cadence}, "Manager")["quest"]["id"]
                for cadence in ("weekly", "monthly", "static")
            ]
            Clock.current = utc("2026-12-07T13:59:59")
            for qid in ids:
                service.admin_set_quest_active(qid, "active", "Manager")
            for method in (service.list_public_quests, lambda: service.get_player_board("123")["quests"]):
                self.assertEqual([quest["is_new"] for quest in method()], [True, True, True])

            Clock.current = utc("2026-12-21T13:59:59")
            self.assertTrue(all(quest["is_new"] for quest in service.list_public_quests()))
            Clock.current = utc("2026-12-21T14:00:00")
            self.assertFalse(any(quest["is_new"] for quest in service.list_public_quests()))
            service.admin_set_quest_active(ids[0], "archived", "Manager")
            service.admin_set_quest_active(ids[0], "active", "Manager")
            self.assertFalse(service.get_player_board("123")["quests"][0]["is_new"])

            service.admin_delete_quest(ids[0], "Manager")
            replacement = service.admin_upsert_quest({"title": "weekly", "cadence": "weekly"}, "Manager")["quest"]
            self.assertEqual(replacement["id"], ids[0])
            service.admin_set_quest_active(ids[0], "active", "Manager")
            board = service.get_player_board("123")["quests"]
            self.assertTrue(next(quest["is_new"] for quest in board if quest["id"] == ids[0]))

            with service.db_conn(write=True) as conn:
                conn.execute("DELETE FROM quest_logs WHERE target_id = ? AND action = 'quest_status'", (ids[1],))
            self.assertFalse(next(quest["is_new"] for quest in service.list_public_quests() if quest["id"] == ids[1]))

    def test_cycle_boundaries_and_claim_rollover(self):
        def utc(value):
            return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)

        self.assertEqual(
            service._cycle_bounds("weekly", utc("2026-12-07T13:59:59")),
            (utc("2026-11-30T14:00:00"), utc("2026-12-07T14:00:00")),
        )
        self.assertEqual(
            service._cycle_bounds("weekly", utc("2026-12-07T14:00:00")),
            (utc("2026-12-07T14:00:00"), utc("2026-12-14T14:00:00")),
        )
        self.assertEqual(
            service._cycle_bounds("monthly", utc("2028-03-01T13:59:59")),
            (utc("2028-02-01T14:00:00"), utc("2028-03-01T14:00:00")),
        )
        self.assertEqual(
            service._cycle_bounds("monthly", utc("2026-12-01T14:00:00")),
            (utc("2026-12-01T14:00:00"), utc("2027-01-01T14:00:00")),
        )

        class Clock(datetime):
            current = utc("2026-12-07T14:00:00")

            @classmethod
            def now(cls, tz=None):
                return cls.current

        with patch.object(service, "_dt", Clock), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player", "Player")), \
             patch.object(service, "_send_quest_card"), \
             patch.object(service, "_grant_rewards", return_value={}), \
             patch.object(service, "_send_reward_notifications"):
            payload = {"title": "Recurring", "cadence": "weekly", "starts_at": "2030-01-01T00:00:00Z",
                       "ends_at": "2030-01-02T00:00:00Z"}
            quest = service.admin_upsert_quest(payload, "Manager")["quest"]
            self.assertEqual(quest["starts_at"], "2026-12-07T14:00:00+00:00")
            service.admin_set_quest_active(quest["id"], "active", "Manager")
            first = service.submit_claim("123", quest["id"], "ep_le", proof_note="proof")["claim"]
            self.assertEqual(first["quest_ends_at"], "2026-12-14T14:00:00+00:00")
            with self.assertRaises(service.QuestError):
                service.submit_claim("123", quest["id"], "ep_le", proof_note="proof")
            Clock.current = utc("2026-12-14T14:00:00")
            board = service.get_player_board("123")["quests"][0]
            self.assertTrue(board["can_claim"])
            second = service.submit_claim("123", quest["id"], "ep_le", proof_note="next week")["claim"]
            service.admin_review_claim(first["id"], "approve", "Manager")
            with self.assertRaises(service.QuestError):
                service.submit_claim("123", quest["id"], "ep_le", proof_note="duplicate")
            self.assertEqual(service.admin_list_queue()["pending_claims"][0]["id"], second["id"])
            service.admin_review_claim(second["id"], "approve", "Manager")
            with self.assertRaises(service.QuestError):
                service.submit_claim("123", quest["id"], "ep_le", proof_note="duplicate")
            Clock.current = utc("2026-12-21T14:00:00")
            self.assertTrue(service.get_player_board("123")["quests"][0]["can_claim"])

            once = service.admin_upsert_quest({"title": "Once", "cadence": "monthly", "once_only": True}, "Manager")["quest"]
            service.admin_set_quest_active(once["id"], "active", "Manager")
            once_claim = service.submit_claim("123", once["id"], "ep_le", proof_note="proof")["claim"]
            service.admin_review_claim(once_claim["id"], "approve", "Manager")
            Clock.current = utc("2027-01-01T14:00:00")
            with self.assertRaises(service.QuestError):
                service.submit_claim("123", once["id"], "ep_le", proof_note="duplicate")

            tracked = service.admin_upsert_quest(
                {"title": "Tracked", "cadence": "monthly", "metric_key": "wars", "metric_target": 3}, "Manager"
            )["quest"]
            service.admin_set_quest_active(tracked["id"], "active", "Manager")
            with patch.object(service, "_metric_progress_values", return_value=(10, 13, True, None, None)) as metric:
                board = service.get_player_board("123")["quests"]
                progress = next(item for item in board if item["id"] == tracked["id"])["progress"]
                self.assertTrue(progress["complete"])
                self.assertEqual(metric.call_args_list[0].args[2], utc("2027-01-01T14:00:00"))

            with service.db_conn(write=True) as conn:
                conn.execute("UPDATE quests SET starts_at=?, ends_at=? WHERE id=?",
                             ("2026-12-01T14:00:00+00:00", "2026-12-31T14:00:00+00:00", quest["id"]))
            board = service.get_player_board("123")
            self.assertEqual(board["cycle_ends_at"], {
                "weekly": "2027-01-04T14:00:00+00:00",
                "monthly": "2027-02-01T14:00:00+00:00",
            })
            self.assertEqual(next(item for item in board["quests"] if item["id"] == quest["id"])["ends_at"],
                             "2026-12-31T14:00:00+00:00")
            edited = service.admin_upsert_quest(payload, "Manager", quest["id"])["quest"]
            self.assertFalse(edited["is_open"])
            with service.db_conn() as conn:
                row = conn.execute("SELECT starts_at, ends_at FROM quests WHERE id=?", (quest["id"],)).fetchone()
                self.assertEqual(tuple(row), ("2026-12-01T14:00:00+00:00", "2026-12-31T14:00:00+00:00"))
            self.assertTrue(next(item for item in service.admin_list_quests() if item["id"] == quest["id"])["legacy_schedule"])
            cleared = service.admin_upsert_quest(dict(payload, clear_legacy_schedule=True), "Manager", quest["id"])["quest"]
            self.assertTrue(cleared["is_open"])

    def test_weekly_announcement_uses_environment_and_cycle_boundary(self):
        before = datetime(2026, 12, 7, 13, 59, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)
        response = Mock(ok=True)
        response.json.return_value = {"id": "message"}
        with patch.object(announcement, "DISCORD_TOKEN", "test"), \
             patch("shop.cycle_announcement._requests.post", return_value=response) as post:
            for dev, channel in ((False, "1380986002419748905"), (True, "1516496360629862430")):
                with self.subTest(dev=dev), patch.object(announcement, "DEV_MODE", dev):
                    self.assertTrue(announcement.announce_weekly_quests_if_due(before)["skipped"])
                    self.assertTrue(announcement.announce_weekly_quests_if_due(before)["skipped"])
                    self.assertTrue(announcement.announce_weekly_quests_if_due(after)["ok"])
                    self.assertTrue(announcement.announce_weekly_quests_if_due(after)["skipped"])
                    args, kwargs = post.call_args
                    self.assertTrue(args[0].endswith(f"/channels/{channel}/messages"))
                    self.assertEqual(kwargs["json"], {
                        "content": "<@&1054877074491453510>\nNew Weekly quests are out!",
                        "allowed_mentions": {"parse": [], "roles": ["1054877074491453510"], "users": []},
                    })
            self.assertEqual(post.call_count, 2)
            with patch.object(announcement, "DEV_MODE", False):
                following_week = datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc)
                self.assertTrue(announcement.announce_weekly_quests_if_due(following_week)["ok"])
                self.assertTrue(announcement.announce_weekly_quests_if_due(following_week)["skipped"])
            self.assertEqual(post.call_count, 3)
            cycle_announcement._post_announcement("channel", "Shop update", {
                "citizen_role_id": "111", "flame_role_id": "222",
            })
            self.assertEqual(post.call_args.kwargs["json"]["allowed_mentions"]["roles"], ["111", "222"])

    def test_weekly_announcement_retries_and_prevents_concurrent_sends(self):
        before = datetime(2026, 12, 7, 13, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)
        with patch.object(announcement, "DEV_MODE", False), patch.object(announcement, "DISCORD_TOKEN", "test"), \
             patch.object(announcement, "_post_discord_message") as post:
            announcement.announce_weekly_quests_if_due(before)
            post.return_value = {"ok": False, "error": "unavailable"}
            self.assertFalse(announcement.announce_weekly_quests_if_due(after)["ok"])
            def send(*args):
                self.assertTrue(announcement.announce_weekly_quests_if_due(after)["skipped"])
                return {"ok": True}
            post.side_effect = send
            self.assertTrue(announcement.announce_weekly_quests_if_due(after)["ok"])
            self.assertTrue(announcement.announce_weekly_quests_if_due(after)["skipped"])
            self.assertEqual(post.call_count, 2)

    def test_ordering_and_filtered_logs(self):
        quests = [service.admin_upsert_quest({"title": name, "cadence": "weekly"}, "Manager")["quest"]
                  for name in ("First", "Second", "Third")]
        ids = [quest["id"] for quest in quests]
        service.admin_reorder_quests([ids[2], ids[0]], "Manager")
        self.assertEqual([quest["id"] for quest in service.admin_list_quests()], [ids[2], ids[0], ids[1]])
        with self.assertRaises(service.QuestError):
            service.admin_reorder_quests([ids[0], ids[0]], "Manager")
        changes = service.admin_query_logs({"view": "changes", "action": "quests_reordered", "actor": "mana"})
        self.assertEqual((changes["total"], changes["logs"][0]["details"]["order"]), (1, [ids[2], ids[0], ids[1]]))
        self.assertEqual(service.admin_query_logs({"view": "activity"})["total"], 0)
        self.assertEqual(service.admin_query_logs({"view": "changes", "target": "Third"})["total"], 2)

    def test_tracked_claim_requires_staff_review_before_rewards(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        from config import _ROLE_QUEST_MASTER

        quest = service.admin_upsert_quest({
            "title": "Tracked", "cadence": "weekly", "metric_key": "wars", "metric_target": 3,
        }, "Manager")["quest"]
        service.admin_set_quest_active(quest["id"], "active", "Manager")
        progress = {"complete": True, "start": 10, "end": 14, "current": 4, "target": 3}
        user = {"id": "123", "username": "Alice", "roles": []}
        with patch.dict(os.environ, {"OWNER": "owner"}), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_progress_for_quest", return_value=progress) as tracking, \
             patch.object(service, "_player_rank", return_value="recruit"), \
             patch.object(service, "admin_adjust_ep", return_value={}) as adjust, \
             patch.object(service, "_award_quest_points", return_value={}) as points, \
             patch.object(service, "_send_quest_card"), \
             patch.object(routes, "_require_login", return_value=(user, None)) as login:
            tracking.return_value = dict(progress, complete=False)
            with self.assertRaises(service.QuestError):
                service.submit_claim("123", quest["id"], "ep_le")
            tracking.return_value = progress
            claim = service.submit_claim("123", quest["id"], "ep_le")["claim"]
            self.assertEqual(claim["status"], "pending")
            self.assertEqual(service.admin_list_queue()["pending_claims"][0]["progress_delta"], 4)
            self.assertEqual(service.admin_list_queue()["le_tickets"], [])
            adjust.assert_not_called()
            points.assert_not_called()
            with routes.app.test_request_context("/", method="POST", json={"action": "approve"}):
                self.assertEqual(routes.admin_quests_review_claim.__wrapped__(claim["id"])[1], 403)
                login.return_value = ({"id": "456", "username": "Quest Master", "roles": [_ROLE_QUEST_MASTER]}, None)
                self.assertEqual(routes.admin_quests_review_claim.__wrapped__(claim["id"])[1], 403)
                access.resolve_approval(access.pending_approvals()[0]["id"], True, "Owner")
                reviewed = routes.admin_quests_review_claim.__wrapped__(claim["id"]).get_json()["claim"]
            self.assertEqual((reviewed["status"], reviewed["reviewed_by"]), ("rewarded", "Quest Master"))
            self.assertTrue(adjust.called)
            self.assertTrue(points.called)
            self.assertEqual(len(service.admin_list_queue()["le_tickets"]), 1)
            logs = service.admin_query_logs({"view": "activity"})["logs"]
            approved = next(entry for entry in logs if entry["action"] == "claim_approved")
            rewarded = next(entry for entry in logs if entry["action"] == "claim_rewarded")
            self.assertEqual((approved["actor"], rewarded["actor"]), ("Quest Master", "Quest Master"))
            self.assertNotIn("review", rewarded["display_details"])

    def test_historical_automatic_reward_logs_explain_no_staff_review(self):
        quest = service.admin_upsert_quest({
            "title": "Tracked", "cadence": "weekly", "metric_key": "wars", "metric_target": 3,
        }, "Manager")["quest"]
        service.admin_set_quest_active(quest["id"], "active", "Manager")
        progress = {"complete": True, "start": 10, "end": 14, "current": 4, "target": 3}
        with patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_progress_for_quest", return_value=progress), \
             patch.object(service, "_player_rank", return_value="recruit"), \
             patch.object(service, "admin_adjust_ep", return_value={}), \
             patch.object(service, "_award_quest_points", return_value={}), \
             patch.object(service, "_send_quest_card"):
            claim = service.submit_claim("123", quest["id"], "ep_le")["claim"]
            with service.db_conn(write=True) as conn:
                conn.execute("UPDATE claims SET status = 'rewarding' WHERE id = ?", (claim["id"],))
                conn.execute("UPDATE quest_logs SET details = ? WHERE target_id = ? AND action = 'claim_submitted'",
                             (json.dumps({"status": "rewarding"}), claim["id"]))
            rewards = service._grant_rewards(claim, actor="Alice")
            service._mark_claim_rewarded(claim["id"], "Alice", rewards)
            retried = service.submit_claim("456", quest["id"], "ep_le")["claim"]
            with service.db_conn(write=True) as conn:
                conn.execute("UPDATE quest_logs SET details = ? WHERE target_id = ? AND action = 'claim_submitted'",
                             (json.dumps({"status": "rewarding"}), retried["id"]))
            service.admin_review_claim(retried["id"], "approve", "Manager")

        logs = service.admin_query_logs({"view": "activity", "actor": "Alice"})["logs"]
        for action in ("claim_rewarded", "le_ticket_created"):
            entry = next(item for item in logs if item["action"] == action)
            self.assertEqual(entry["display_details"]["review"], "Automatically rewarded without staff review")
        reviewed_logs = service.admin_query_logs({"view": "activity", "actor": "Manager"})["logs"]
        for entry in reviewed_logs:
            self.assertNotIn("review", entry["display_details"])

    def test_log_names_details_and_historical_entries(self):
        quest = service.admin_upsert_quest({"title": "Dragon hunt", "cadence": "weekly"}, "Manager")["quest"]
        service.admin_set_quest_active(quest["id"], "active", "Manager")
        with patch.object(service, "resolve_uuid_for_user", return_value=("player-uuid", "Alice")), \
             patch.object(service, "_send_quest_card"), \
             patch.object(service, "_player_rank", return_value="recruit"), \
             patch.object(service, "admin_adjust_ep", return_value={}), \
             patch.object(service, "_award_quest_points", return_value={"points": 1, "badge": "None"}):
            claim = service.submit_claim("123", quest["id"], "ep_le", proof_note="proof")["claim"]
            service.admin_review_claim(claim["id"], "approve", "Manager")
            ticket = service.admin_list_queue()["le_tickets"][0]
            service.admin_mark_le_paid(ticket["id"], "Manager", "Collected")

        updated = service.admin_upsert_quest(
            {"title": "Dragon hunt", "description": "Updated", "cadence": "weekly"}, "Manager", quest["id"],
        )
        self.assertEqual(updated["quest"]["description"], "Updated")
        doomed = service.admin_upsert_quest({"title": "Old quest", "cadence": "weekly"}, "Manager")["quest"]
        service.admin_delete_quest(doomed["id"], "Manager")
        access.set_permission("456", 1, "Manager")
        access.set_ban("789", "board", False, "", "Manager", "Bob")
        activity = service.admin_query_logs({"view": "activity"})["logs"]
        rewarded = next(entry for entry in activity if entry["action"] == "claim_rewarded")
        self.assertEqual((rewarded["details"]["username"], rewarded["details"]["le"]), ("Alice", 4))
        self.assertEqual(
            next(entry for entry in service.admin_query_logs({"view": "changes"})["logs"]
                 if entry["action"] == "quest_deleted")["details"]["title"],
            "Old quest",
        )
        with service.db_conn(write=True) as conn:
            conn.execute("UPDATE quest_logs SET details = '{}' WHERE action IN ('claim_approved', 'claim_rewarded', 'quest_deleted')")
            conn.executemany(
                "INSERT INTO quest_logs (timestamp, actor, action, target_id, details) VALUES (?, ?, ?, ?, '{}')",
                [("2026-12-14", "Manager", "claim_approved", claim["id"])] * 27,
            )

        with patch.object(service, "_load_json_file", return_value={"456": {"username": "LinkedUser"}}):
            first = service.admin_query_logs({"view": "activity", "target": "Alice"})
            second = service.admin_query_logs({"view": "activity", "target": "Alice", "page": 2})
            self.assertGreater(first["total"], 25)
            self.assertEqual(len(first["logs"]), 25)
            self.assertEqual(second["page"], 2)
            entries = first["logs"] + second["logs"]
            self.assertTrue(all(entry["target_name"] == "Alice" for entry in entries))
            self.assertTrue(all(entry["display_details"] for entry in entries))
            rewarded = next(entry for entry in entries if entry["action"] == "claim_rewarded")
            self.assertEqual(rewarded["display_details"]["quest"], "Dragon hunt")
            self.assertEqual(rewarded["display_details"]["le"], 4)
            paid = next(entry for entry in entries if entry["action"] == "le_paid")
            self.assertEqual(paid["display_details"]["note"], "Collected")
            self.assertEqual(service.admin_query_logs({"view": "activity", "target": "Dragon hunt"})["total"], first["total"])

            changes = service.admin_query_logs({"view": "changes"})["logs"]
            deleted = next(entry for entry in changes if entry["action"] == "quest_deleted")
            self.assertEqual(deleted["target_name"], "Old quest")
            self.assertTrue(deleted["display_details"])
            edited = next(entry for entry in changes if entry["action"] == "quest_updated")
            self.assertEqual(edited["display_details"]["changes"]["description"], {"before": "", "after": "Updated"})
            self.assertEqual(service.admin_query_logs({"view": "changes", "target": "Old quest"})["total"], 2)
            linked = service.admin_query_logs({"view": "changes", "target": "LinkedUser"})
            self.assertEqual(linked["logs"][0]["target_name"], "LinkedUser")
            unbanned = service.admin_query_logs({"view": "changes", "target": "Bob"})["logs"][0]
            self.assertEqual((unbanned["target_name"], unbanned["display_details"]["access"]), ("Bob", "Restored"))

    def test_user_log_uses_verified_discord_name(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        access.set_permission("2", 2, "Owner")
        response = Mock(ok=True, json=lambda: {"nick": "Player Nick", "user": {"username": "Player"}, "roles": []})
        with routes.app.test_request_context("/", method="POST", json={"level": 1}), \
             patch.object(routes, "_require_login", return_value=({"id": "2", "username": "Manager", "roles": []}, None)), \
             patch.object(routes.requests, "get", return_value=response):
            self.assertTrue(routes.admin_quests_set_permissions.__wrapped__("3").get_json()["ok"])
        log = service.admin_query_logs({"view": "changes", "target": "Player Nick"})["logs"][0]
        self.assertEqual(log["target_name"], "Player Nick")
        self.assertEqual(log["display_details"]["level"], 1)

    def test_reorder_route_requires_quest_manager(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        first = service.admin_upsert_quest({"title": "First", "cadence": "weekly"}, "Manager")["quest"]["id"]
        second = service.admin_upsert_quest({"title": "Second", "cadence": "weekly"}, "Manager")["quest"]["id"]
        with routes.app.test_request_context("/api/admin/quests/reorder", method="POST",
                                             json={"ordered_ids": [second, first]}), \
             patch.object(routes, "_QUEST_ADMIN", {"manager"}), \
             patch.object(routes, "_require_login", return_value=({"id": "1", "roles": []}, None)) as login:
            self.assertEqual(routes.admin_quests_reorder.__wrapped__()[1], 403)
            self.assertEqual([quest["id"] for quest in service.admin_list_quests()], [first, second])
            login.return_value = ({"id": "1", "roles": ["manager"], "username": "Manager"}, None)
            self.assertEqual(routes.admin_quests_reorder.__wrapped__()[1], 403)
            request = access.pending_approvals()[0]
            access.resolve_approval(request["id"], True, "Owner")
            self.assertTrue(routes.admin_quests_reorder.__wrapped__().get_json()["ok"])
            self.assertEqual([quest["id"] for quest in service.admin_list_quests()], [second, first])

    def test_hr_quest_access_is_limited_to_le_payouts(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        from config import _CLIENT_CONFIG, _QUEST_HR_ACCESS, _ROLE_QUEST_MASTER

        quest = service.admin_upsert_quest({"title": "HR access", "cadence": "weekly"}, "Manager")["quest"]
        service.admin_set_quest_active(quest["id"], "active", "Manager")
        with patch.object(service, "resolve_uuid_for_user", side_effect=lambda did: ("player-" + did, "Player " + did)), \
             patch.object(service, "_player_rank", return_value="recruit"), \
             patch.object(service, "admin_adjust_ep", return_value={}), \
             patch.object(service, "_award_quest_points", return_value={}), \
             patch.object(service, "_send_quest_card"):
            paid_claim = service.submit_claim("101", quest["id"], "ep_le", proof_note="Proof")["claim"]
            pending_claim = service.submit_claim("102", quest["id"], "ep_le", proof_note="Private proof")["claim"]
            service.admin_review_claim(paid_claim["id"], "approve", "Manager")
        filename = "0123456789abcdef_proof.png"
        with open(os.path.join(self.temp.name, filename), "wb") as file:
            file.write(b"proof")
        with service.db_conn(write=True) as conn:
            conn.execute("UPDATE claims SET progress_delta = 1, proof_url = ? WHERE id IN (?, ?)",
                         ("/uploads/" + filename, paid_claim["id"], pending_claim["id"]))
        ticket = service.admin_list_queue()["le_tickets"][0]
        user = {"id": "hr", "username": "Duke", "roles": []}

        with patch.dict(os.environ, {"OWNER": "owner"}), \
             patch.object(routes, "_require_login", return_value=(user, None)), \
             patch.object(routes, "_UPLOAD_DIR", self.temp.name), \
             patch.object(service, "_send_quest_card"):
            for role in _QUEST_HR_ACCESS:
                with self.subTest(role=role), routes.app.test_request_context("/api/admin/quests/state"):
                    user["roles"] = [role]
                    state = routes.admin_quests_state.__wrapped__().get_json()
                    self.assertTrue(state["can_manage"])
                    self.assertTrue(state["le_only"])
                    self.assertFalse(state["effective_admin_settings"]["allow_quest_edit"])
                    self.assertFalse(state["effective_admin_settings"]["show_logs_tab"])
                    self.assertFalse(state["effective_admin_settings"]["show_users_tab"])
                    self.assertIn(role, _CLIENT_CONFIG["permissions"]["questManageAccess"])
            self.assertEqual(access.pending_approvals(), [])
            with routes.app.test_request_context("/api/admin/quests"):
                self.assertEqual(routes.admin_quests_list.__wrapped__().get_json()["quests"][0]["id"], quest["id"])
            with routes.app.test_request_context("/api/admin/quests/queue"):
                queue = routes.admin_quests_queue.__wrapped__().get_json()
                self.assertEqual(queue["pending_claims"], [])
                self.assertEqual([entry["id"] for entry in queue["le_tickets"]], [ticket["id"]])
            for func, args in (
                (routes.admin_quests_create, ()), (routes.admin_quests_update, (quest["id"],)),
                (routes.admin_quests_delete, (quest["id"],)), (routes.admin_quests_reorder, ()),
                (routes.admin_quests_status, (quest["id"],)), (routes.admin_quests_override, ()),
                (routes.admin_quests_review_claim, (pending_claim["id"],)),
                (routes.admin_quests_logs, ()), (routes.admin_quests_users, ()),
                (routes.admin_quests_players, ()), (routes.admin_quests_update_state, ()),
            ):
                with self.subTest(endpoint=func.__name__), routes.app.test_request_context("/", method="POST", json={}):
                    self.assertEqual(func.__wrapped__(*args)[1], 403)
            with routes.app.test_request_context("/"):
                self.assertEqual(routes.admin_quests_claim_proof.__wrapped__(pending_claim["id"])[1], 404)
                self.assertEqual(routes.admin_quests_claim_proof_file.__wrapped__(pending_claim["id"])[1], 404)
                self.assertEqual(routes.admin_quests_claim_proof.__wrapped__(paid_claim["id"]).status_code, 200)
                response = routes.admin_quests_claim_proof_file.__wrapped__(paid_claim["id"])
                self.assertEqual(response.status_code, 200)
                response.close()
            access.update_settings({"enabled": False, "admin": {"allow_queue_actions": False}}, "Owner")
            with routes.app.test_request_context("/", method="POST", json={}):
                self.assertEqual(routes.admin_quests_le_paid.__wrapped__(ticket["id"])[1], 403)
            access.update_settings({"enabled": True}, "Owner")
            with routes.app.test_request_context("/", method="POST", json={"note": "Collected"}):
                self.assertTrue(routes.admin_quests_le_paid.__wrapped__(ticket["id"]).get_json()["ok"])
            self.assertEqual(service.admin_list_queue()["le_tickets"], [])
            with service.db_conn() as conn:
                self.assertEqual(conn.execute("SELECT status FROM le_tickets WHERE id = ?",
                                              (ticket["id"],)).fetchone()[0], "paid")

            access.set_permission("hr", 0, "Owner")
            with routes.app.test_request_context("/api/admin/quests/state"):
                self.assertFalse(routes.admin_quests_state.__wrapped__().get_json()["can_manage"])
            access.set_permission("hr", None, "Owner")
            access.set_ban("hr", "admin", True, "Reason", "Owner")
            with routes.app.test_request_context("/api/admin/quests"):
                self.assertEqual(routes.admin_quests_list.__wrapped__()[1], 403)
            access.set_ban("hr", "admin", False, "", "Owner")

            user["roles"].append(_ROLE_QUEST_MASTER)
            with routes.app.test_request_context("/api/admin/quests/state"):
                state = routes.admin_quests_state.__wrapped__().get_json()
                self.assertTrue(state["privilege_pending"])
                self.assertTrue(state["le_only"])
            access.resolve_approval(access.pending_approvals()[0]["id"], True, "Owner")
            with routes.app.test_request_context("/api/admin/quests/queue"):
                self.assertEqual(routes.admin_quests_queue.__wrapped__().get_json()["pending_claims"][0]["id"],
                                 pending_claim["id"])
            user["roles"] = []
            with routes.app.test_request_context("/api/admin/quests"):
                self.assertEqual(routes.admin_quests_list.__wrapped__()[1], 403)

    def test_hr_access_is_reported_in_quest_user_management(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        from config import _ROLE_DUKE

        access.set_permission("manager", 2, "Owner")
        member = {"user": {"id": "hr", "username": "Duke"}, "roles": [_ROLE_DUKE]}
        with patch.object(routes, "_require_login", return_value=({"id": "manager", "roles": []}, None)), \
             patch.object(routes, "_admin_quest_players", return_value=[]), \
             patch.object(routes, "is_guild_member", return_value=True), \
             patch.object(routes, "DISCORD_TOKEN", "test"), patch.object(routes, "DISCORD_GUILD_ID", "test"), \
             patch.object(routes.requests, "get", return_value=Mock(ok=True, json=lambda: [member])):
            with routes.app.test_request_context("/api/admin/quests/users"):
                user = routes.admin_quests_users.__wrapped__().get_json()["users"][0]
                self.assertTrue(user["hr_role"])
                self.assertTrue(user["hr_access"])
            access.set_permission("hr", 0, "Owner")
            with routes.app.test_request_context("/api/admin/quests/users"):
                user = routes.admin_quests_users.__wrapped__().get_json()["users"][0]
                self.assertTrue(user["hr_role"])
                self.assertFalse(user["hr_access"])

    def test_permission_requests_preserve_approved_access_and_rejection(self):
        self.assertEqual(access.effective_level("1", "Manager", 1), (0, True))
        first = access.pending_approvals()[0]
        access.resolve_approval(first["id"], True, "Owner")
        self.assertEqual(access.effective_level("1", "Manager", 2), (1, True))
        promotion = access.pending_approvals()[0]
        access.resolve_approval(promotion["id"], False, "Owner", "Not yet")
        for _ in range(3):
            self.assertEqual(access.effective_level("1", "Manager", 2), (1, False))
        self.assertEqual(access.pending_approvals(), [])
        self.assertEqual(access.effective_level("1", "Manager", 1), (1, False))
        self.assertEqual(access.effective_level("1", "Manager", 2), (1, True))
        access.resolve_approval(access.pending_approvals()[0]["id"], True, "Owner")
        self.assertEqual(access.effective_level("1", "Manager", 0), (0, False))
        access.set_permission("1", 1, "Owner")
        self.assertEqual(access.effective_level("1", "Manager", 2), (1, False))
        access.set_permission("1", None, "Owner")
        self.assertEqual(access.effective_level("1", "Manager", 2), (2, False))

    def test_queue_includes_original_manual_and_tracked_proof(self):
        tracked = service.admin_upsert_quest(
            {"title": "Tracked", "cadence": "weekly", "metric_key": "wars", "metric_target": 3}, "Manager",
        )["quest"]
        manual = service.admin_upsert_quest({"title": "Manual", "cadence": "weekly"}, "Manager")["quest"]
        for quest in (tracked, manual):
            service.admin_set_quest_active(quest["id"], "active", "Manager")
        with patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_metric_progress_values", return_value=(10, 14, True, None, None)), \
             patch.object(service, "_player_rank", return_value="recruit"), \
             patch.object(service, "admin_adjust_ep", return_value={}), \
             patch.object(service, "_award_quest_points", return_value={}), \
             patch.object(service, "_send_quest_card"):
            tracked_claim = service.submit_claim("123", tracked["id"], "ep_le")["claim"]
            manual_claim = service.submit_claim("123", manual["id"], "ep_le", proof_note="Manual evidence")["claim"]
            service.admin_review_claim(tracked_claim["id"], "approve", "Manager")
            service.admin_review_claim(manual_claim["id"], "approve", "Manager")

        service.admin_upsert_quest(
            {"title": "Tracked", "cadence": "weekly", "metric_key": "caves", "metric_target": 20},
            "Manager", tracked["id"],
        )
        tickets = {item["claim_id"]: item for item in service.admin_list_queue()["le_tickets"]}
        proof = tickets[tracked_claim["id"]]
        self.assertEqual((proof["quest_title"], proof["progress_metric_key"], proof["progress_target"]),
                         ("Tracked", "wars", 3))
        self.assertEqual((proof["progress_start"], proof["progress_end"], proof["progress_delta"]), (10, 14, 4))
        self.assertEqual(proof["progress_started_at"], tracked["starts_at"])
        self.assertFalse(proof["progress_metric_inferred"])
        self.assertEqual(tickets[manual_claim["id"]]["proof_note"], "Manual evidence")

        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        with routes.app.test_request_context("/"), \
             patch.object(routes, "_require_login", return_value=({"id": "1", "roles": []}, None)):
            self.assertEqual(routes.admin_quests_claim_proof.__wrapped__(tracked_claim["id"])[1], 403)
            access.set_permission("1", 1, "Owner")
            response = routes.admin_quests_claim_proof.__wrapped__(tracked_claim["id"])
            self.assertEqual(response.get_json()["progress_metric_key"], "wars")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(routes.admin_quests_claim_proof.__wrapped__(manual_claim["id"])[1], 404)

        with service.db_conn(write=True) as conn:
            conn.execute("UPDATE claims SET status = 'pending', progress_metric_key = NULL, progress_target = NULL "
                         "WHERE id = ?", (tracked_claim["id"],))
        legacy = service.admin_list_queue()["pending_claims"][0]
        self.assertTrue(legacy["progress_metric_inferred"])
        self.assertEqual((legacy["progress_metric_key"], legacy["progress_target"]), ("caves", 20))

    def test_multiple_proof_files_are_saved_validated_and_retained(self):
        import cache

        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        names = [f"{index:016x}_proof.png" for index in range(1, 4)]
        urls = ["/uploads/" + name for name in names]
        for name in names:
            path = os.path.join(self.temp.name, name)
            with open(path, "wb") as file:
                file.write(b"proof")
            aged = datetime.now(timezone.utc).timestamp() - 7200
            os.utime(path, (aged, aged))
        quest = service.admin_upsert_quest({"title": "Multiple proof", "cadence": "weekly"}, "Manager")["quest"]
        service.admin_set_quest_active(quest["id"], "active", "Manager")
        user = {"id": "123", "roles": []}
        with patch.object(service, "_UPLOAD_DIR", self.temp.name), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_send_quest_card"), \
             patch.object(routes, "_require_quest_member", return_value=(user, None)), \
             patch.object(routes, "_track_server"):
            for files in (urls + [urls[0]], "invalid", ["/uploads/0123456789abcdef_proof.txt"],
                          [urls[0], "/uploads/0123456789abcdef_proof.pdf"],
                          [urls[0], "/uploads/0123456789abcdef_missing.png"]):
                with self.subTest(files=files), self.assertRaises(service.QuestError):
                    service.submit_claim("123", quest["id"], "ep_le", proof_files=files)
            with self.assertRaisesRegex(service.QuestError, "up to 3"):
                service.submit_claim("123", quest["id"], "ep_le",
                                     proof_url="/uploads/0123456789abcdef_extra.png", proof_files=urls)
            with routes.app.test_request_context(
                "/api/quests/multiple-proof/claim", method="POST",
                json={"reward_choice": "ep_le", "proof_url": "https://example.com/video", "proof_files": urls},
            ):
                response = routes.quest_claim_submit.__wrapped__(quest["id"])
                claim = response.get_json()["claim"]
            self.assertEqual(claim["proof_files"], urls)
            self.assertEqual(service.list_player_claims("123")[0]["proof_files"], urls)
            queued = service.admin_list_queue()["pending_claims"][0]
            self.assertEqual(queued["proof_files"], urls)
            self.assertEqual(queued["proof_url"], "https://example.com/video")
            with patch.object(routes, "_UPLOAD_DIR", self.temp.name), \
                 patch.object(routes, "_require_quest_admin", return_value=(user, None)), \
                 patch.object(routes, "_quest_user_level", return_value=(1, False)), \
                 patch.object(routes, "_quest_hr_access", return_value=False), \
                 routes.app.test_request_context("/?index=2"):
                preview = routes.admin_quests_claim_proof_file.__wrapped__(claim["id"])
                try:
                    self.assertEqual(preview.mimetype, "image/png")
                    preview.direct_passthrough = False
                    self.assertEqual(preview.get_data(), b"proof")
                finally:
                    preview.close()
            with patch.object(cache, "_UPLOAD_DIR", self.temp.name), \
                 patch.object(cache, "_QUESTS_DB", db._QUESTS_DB):
                cache._cleanup_orphaned_uploads()
                self.assertTrue(all(os.path.isfile(os.path.join(self.temp.name, name)) for name in names))
                with service.db_conn(write=True) as conn:
                    conn.execute("UPDATE claims SET status = 'rewarded', reviewed_at = ? WHERE id = ?",
                                 ("2020-01-01T00:00:00+00:00", claim["id"]))
                cache._cleanup_orphaned_uploads()
                self.assertTrue(all(not os.path.exists(os.path.join(self.temp.name, name)) for name in names))

    def test_legacy_proof_claims_survive_schema_upgrade(self):
        quest = service.admin_upsert_quest({"title": "Legacy proof", "cadence": "weekly"}, "Manager")["quest"]
        service.admin_set_quest_active(quest["id"], "active", "Manager")
        with patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_send_quest_card"):
            service.submit_claim("123", quest["id"], "ep_le", proof_url="https://example.com/proof")
        with service.db_conn(write=True) as conn:
            conn.execute("ALTER TABLE claims DROP COLUMN proof_files")
        with patch.object(db, "_init_done", False):
            db.ensure_schema()
            claim = service.list_player_claims("123")[0]
        self.assertEqual(claim["proof_url"], "https://example.com/proof")
        self.assertEqual(claim["proof_files"], [])

    def test_uploaded_claim_proofs_are_served_inline_by_gateway(self):
        import cache

        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        with patch.object(logging, "FileHandler", return_value=logging.NullHandler()):
            import main
        user = {"id": "123", "roles": []}
        uploads = (("proof.png", b"image bytes", "image/png", "DENY"),
                   ("proof.pdf", b"%PDF-1.4", "application/pdf", "SAMEORIGIN"),
                   ("proof.txt", b"text", "application/octet-stream", "DENY"))
        with patch.object(routes, "_UPLOAD_DIR", self.temp.name), \
             patch.object(main, "_UPLOAD_DIR", self.temp.name), \
             patch.object(service, "_UPLOAD_DIR", self.temp.name), \
             patch.object(routes, "DEV_MODE", True), \
             patch.object(routes, "_require_login", return_value=(user, None)), \
             patch.object(routes, "_require_quest_member", return_value=(user, None)), \
             patch.object(routes, "_track_server"), \
             patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_send_quest_card"), \
             patch.object(main, "_HAS_BAN", False), \
             patch.object(main, "_record_request", None), \
             patch.object(main, "_ensure_session_cookie", None):
            routes_client = routes.app.test_client()
            gateway_client = main.app.test_client()
            urls = []
            for filename, contents, mimetype, frame in uploads:
                with self.subTest(filename=filename):
                    with closing(routes_client.post(
                        "/api/upload", data={"file": (io.BytesIO(contents), filename)},
                        content_type="multipart/form-data",
                    )) as uploaded:
                        self.assertEqual(uploaded.status_code, 200)
                        url = uploaded.get_json()["url"]
                    if filename != "proof.txt":
                        quest = service.admin_upsert_quest(
                            {"title": filename, "cadence": "weekly"}, "Manager",
                        )["quest"]
                        service.admin_set_quest_active(quest["id"], "active", "Manager")
                        with closing(routes_client.post(
                            "/api/quests/" + quest["id"] + "/claim",
                            json={"reward_choice": "ep_le", "proof_url": url},
                        )) as submitted:
                            self.assertEqual(submitted.status_code, 200)
                            self.assertEqual(submitted.get_json()["claim"]["proof_url"], url)
                        path = os.path.join(self.temp.name, url[len("/uploads/"):])
                        aged = datetime.now(timezone.utc).timestamp() - 7200
                        os.utime(path, (aged, aged))
                        with patch.object(cache, "_UPLOAD_DIR", self.temp.name), \
                             patch.object(cache, "_QUESTS_DB", db._QUESTS_DB):
                            cache._cleanup_orphaned_uploads()
                        urls.append(url)
                    with closing(gateway_client.get(url)) as response:
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.data, contents)
                        self.assertEqual(response.mimetype, mimetype)
                        disposition = "attachment" if filename == "proof.txt" else "inline"
                        self.assertTrue(response.headers["Content-Disposition"].startswith(disposition))
                        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                        self.assertEqual(response.headers["X-Frame-Options"], frame)
                        if filename != "proof.txt":
                            self.assertEqual(response.headers["Cache-Control"], "no-store")
                            self.assertIn("sandbox", response.headers["Content-Security-Policy"])
            self.assertEqual({claim["proof_url"] for claim in service.admin_list_queue()["pending_claims"]},
                             set(urls))
            with closing(gateway_client.get("/uploads/0123456789abcdef_missing.png")) as response:
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.headers["X-Frame-Options"], "DENY")

    def test_quest_proof_cleanup_waits_for_approval_and_completed_rewards(self):
        import cache

        upload_dir = os.path.join(self.temp.name, "uploads")
        os.mkdir(upload_dir)
        now = datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp()
        names = {
            name: f"{index:016x}_{name}.png"
            for index, name in enumerate(
                ("pending", "rejected", "recent", "mature", "unpaid", "shared", "invalid", "orphan", "fresh"), 1
            )
        }
        for name, filename in names.items():
            path = os.path.join(upload_dir, filename)
            with open(path, "wb") as file:
                file.write(b"proof")
            timestamp = now if name == "fresh" else now - 10 * 86400
            os.utime(path, (timestamp, timestamp))

        quest = service.admin_upsert_quest(
            {"title": "Proof retention", "cadence": "weekly", "base_ep": 0, "le_amount": 1, "quest_points": 0},
            "Manager",
        )["quest"]
        service.admin_set_quest_active(quest["id"], "active", "Manager")
        with patch.object(service, "_UPLOAD_DIR", upload_dir), \
             patch.object(service, "resolve_uuid_for_user", side_effect=lambda user: ("player-" + user, user)), \
             patch.object(service, "_player_rank", return_value="recruit"), \
             patch.object(service, "admin_adjust_ep", return_value={}), \
             patch.object(service, "_send_quest_card"):
            claims = {}
            for name in ("pending", "rejected", "recent", "mature", "unpaid", "shared", "invalid"):
                choice = "ep_le" if name == "unpaid" else "all_ep"
                claims[name] = service.submit_claim(
                    name, quest["id"], choice, proof_url="/uploads/" + names[name],
                )["claim"]
            shared_pending = service.submit_claim(
                "shared-pending", quest["id"], "all_ep", proof_url="/uploads/" + names["shared"],
            )["claim"]
            with self.assertRaisesRegex(service.QuestError, "upload it again"):
                service.submit_claim("missing", quest["id"], "all_ep", proof_url="/uploads/0123456789abcdef_missing.png")
            service.admin_review_claim(claims["rejected"]["id"], "reject", "Manager", "Missing details")
            for name in ("recent", "mature", "unpaid", "shared", "invalid"):
                service.admin_review_claim(claims[name]["id"], "approve", "Manager")
            ticket = service.admin_list_queue()["le_tickets"][0]

            def reviewed(seconds_ago):
                return datetime.fromtimestamp(now - seconds_ago, timezone.utc).isoformat()

            with service.db_conn(write=True) as conn:
                for name in ("mature", "unpaid", "shared"):
                    conn.execute("UPDATE claims SET reviewed_at = ? WHERE id = ?",
                                 (reviewed(3 * 86400), claims[name]["id"]))
                conn.execute("UPDATE claims SET reviewed_at = ? WHERE id = ?",
                             (reviewed(2 * 86400 - 1), claims["recent"]["id"]))
                conn.execute("UPDATE claims SET reviewed_at = 'invalid' WHERE id = ?", (claims["invalid"]["id"],))

            with patch.object(cache, "_UPLOAD_DIR", upload_dir), \
                 patch.object(cache, "_QUESTS_DB", db._QUESTS_DB), \
                 patch.object(cache, "time", return_value=now) as clock:
                with patch.object(cache, "_QUESTS_DB", os.path.join(self.temp.name, "missing.db")):
                    cache._cleanup_orphaned_uploads()
                self.assertTrue(os.path.isfile(os.path.join(upload_dir, names["orphan"])))
                cache._cleanup_orphaned_uploads()
                for name in ("pending", "rejected", "recent", "unpaid", "shared", "invalid", "fresh"):
                    self.assertTrue(os.path.isfile(os.path.join(upload_dir, names[name])), name)
                for name in ("mature", "orphan"):
                    self.assertFalse(os.path.exists(os.path.join(upload_dir, names[name])), name)

                service.admin_mark_le_paid(ticket["id"], "Manager")
                service.admin_review_claim(shared_pending["id"], "approve", "Manager")
                with service.db_conn(write=True) as conn:
                    conn.execute("UPDATE claims SET reviewed_at = ? WHERE id = ?",
                                 (reviewed(3 * 86400), shared_pending["id"]))
                clock.return_value = now + 2
                cache._cleanup_orphaned_uploads()
                for name in ("recent", "unpaid", "shared"):
                    self.assertFalse(os.path.exists(os.path.join(upload_dir, names[name])), name)
                for name in ("pending", "rejected", "invalid"):
                    self.assertTrue(os.path.isfile(os.path.join(upload_dir, names[name])), name)

    def test_gateway_upload_accepts_large_proof_with_spaces_in_filename(self):
        import threading

        from werkzeug.serving import make_server

        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        with patch.object(logging, "FileHandler", return_value=logging.NullHandler()):
            import main
        user = {"id": "123", "roles": []}
        contents = b"x" * 1541763
        with patch.object(routes, "_UPLOAD_DIR", self.temp.name), \
             patch.object(routes, "DEV_MODE", True), \
             patch.object(routes, "_require_login", return_value=(user, None)), \
             patch.object(main, "_UPLOAD_DIR", self.temp.name), \
             patch.object(main, "_HAS_BAN", False), \
             patch.object(main, "_record_request", None), \
             patch.object(main, "_ensure_session_cookie", None):
            server = make_server("127.0.0.1", 0, routes.app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(main, "ROUTES_URL", f"http://127.0.0.1:{server.server_port}"):
                    client = main.app.test_client()
                    with closing(client.post(
                        "/api/upload",
                        data={"file": (io.BytesIO(contents), "Screenshot 2026-12-17 144701.jpeg")},
                        content_type="multipart/form-data",
                    )) as uploaded:
                        self.assertEqual(uploaded.status_code, 200)
                        url = uploaded.get_json()["url"]
                        self.assertTrue(url.endswith("_Screenshot_2026-12-17_144701.jpeg"))
                    with closing(client.get(url)) as response:
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.data, contents)
            finally:
                server.shutdown()
                thread.join()

    def test_queued_uploaded_proof_preview_permissions_and_headers(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        image = "0123456789abcdef_image.png"
        pdf = "fedcba9876543210_proof.pdf"
        for filename, contents in ((image, b"image"), (pdf, b"%PDF-1.4")):
            with open(os.path.join(self.temp.name, filename), "wb") as file:
                file.write(contents)
        queue = {
            "pending_claims": [
                {"id": "image", "proof_url": "/uploads/" + image},
                {"id": "bad", "proof_url": "/uploads/0123456789abcdef_../../secret.png"},
                {"id": "external", "proof_url": "https://example.com/proof.png"},
                {"id": "text", "proof_url": "/uploads/0123456789abcdef_file.txt"},
            ],
            "le_tickets": [{"id": "ticket", "claim_id": "pdf", "proof_url": "/uploads/" + pdf}],
        }
        user = {"id": "1", "roles": []}
        with patch.object(routes, "_UPLOAD_DIR", self.temp.name), \
             patch.object(routes, "_admin_quest_queue", return_value=queue), \
             patch.object(routes, "_require_login", return_value=(user, None)):
            with routes.app.test_request_context("/"):
                self.assertEqual(routes.admin_quests_claim_proof_file.__wrapped__("image")[1], 403)
            access.set_permission("1", 1, "Owner")
            for claim_id, mimetype, frame in (("image", "image/png", "DENY"), ("pdf", "application/pdf", "SAMEORIGIN")):
                with self.subTest(claim=claim_id), routes.app.test_request_context("/"):
                    response = routes.app.process_response(routes.admin_quests_claim_proof_file.__wrapped__(claim_id))
                    try:
                        self.assertEqual(response.mimetype, mimetype)
                        self.assertTrue(response.headers["Content-Disposition"].startswith("inline"))
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                        self.assertEqual(response.headers["X-Frame-Options"], frame)
                        self.assertIn("sandbox", response.headers["Content-Security-Policy"])
                    finally:
                        response.close()
            for claim_id in ("bad", "external", "text", "not-queued"):
                with self.subTest(claim=claim_id), routes.app.test_request_context("/"):
                    self.assertEqual(routes.admin_quests_claim_proof_file.__wrapped__(claim_id)[1], 404)
            with routes.app.test_request_context("/"), \
                 patch.object(routes, "_quest_effective_maintenance",
                              return_value={"admin_visible": True, "show_queue_tab": False}):
                self.assertEqual(routes.admin_quests_claim_proof_file.__wrapped__("image")[1], 403)

    def test_permission_denial_requires_reason_and_notifies_user(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        access.effective_level("4", "Manager", 1)
        approval = access.pending_approvals()[0]
        owner = {"id": "9", "username": "Owner", "roles": []}
        with patch.dict(os.environ, {"OWNER": "9"}), \
             patch.object(routes, "_require_login", return_value=(owner, None)), \
             patch.object(routes, "_dm_in_background") as dm:
            with routes.app.test_request_context("/", method="POST", json={}):
                self.assertEqual(routes.admin_quests_resolve_privilege.__wrapped__(approval["id"], "reject")[1], 400)
            self.assertEqual(len(access.pending_approvals()), 1)
            with routes.app.test_request_context("/", method="POST", json={"reason": "  Needs more experience  "}):
                self.assertEqual(routes.admin_quests_resolve_privilege.__wrapped__(approval["id"], "reject")[1], 200)
            dm.assert_called_once_with("4", "Your Manage Quests permission request was denied. Reason: Needs more experience")
        with service.db_conn() as conn:
            row = conn.execute("SELECT status, rejection_reason FROM quest_approvals WHERE id = ?",
                               (approval["id"],)).fetchone()
            self.assertEqual(tuple(row), ("rejected", "Needs more experience"))
        log = service.admin_query_logs({"view": "changes", "action": "quest_permission_rejected"})["logs"][0]
        self.assertEqual(log["display_details"]["reason"], "Needs more experience")

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 35), "SQLite DROP COLUMN is unavailable")
    def test_existing_quest_database_receives_proof_columns(self):
        service.admin_upsert_quest({"title": "Existing", "cadence": "weekly"}, "Manager")
        with service.db_conn(write=True) as conn:
            for column in ("progress_metric_key", "progress_target", "progress_started_at"):
                conn.execute(f"ALTER TABLE claims DROP COLUMN {column}")
            for column in ("visible_to_ranks", "joined_from", "joined_to"):
                conn.execute(f"ALTER TABLE quests DROP COLUMN {column}")
            conn.execute("ALTER TABLE quest_approvals DROP COLUMN rejection_reason")
        db._init_done = False
        service.ensure_quests_db()
        with service.db_conn() as conn:
            claim_columns = {row[1] for row in conn.execute("PRAGMA table_info(claims)")}
            approval_columns = {row[1] for row in conn.execute("PRAGMA table_info(quest_approvals)")}
            quest_columns = {row[1] for row in conn.execute("PRAGMA table_info(quests)")}
            self.assertTrue({"progress_metric_key", "progress_target", "progress_started_at"} <= claim_columns)
            self.assertTrue({"visible_to_ranks", "joined_from", "joined_to"} <= quest_columns)
            self.assertIn("rejection_reason", approval_columns)
            self.assertEqual(conn.execute("SELECT title FROM quests").fetchone()[0], "Existing")

    def test_failed_tracked_claim_can_be_denied_with_a_reason(self):
        quest = service.admin_upsert_quest(
            {"title": "Tracked", "cadence": "weekly", "metric_key": "guild_raids_wtp", "metric_target": 3},
            "Manager",
        )["quest"]
        service.admin_set_quest_active(quest["id"], "active", "Manager")
        progress = {"complete": True, "start": 10, "end": 14, "current": 4, "target": 3,
                    "tracking_since": "2026-12-01T14:00:00+00:00"}
        with patch.object(service, "resolve_uuid_for_user", return_value=("player", "Alice")), \
             patch.object(service, "_progress_for_quest", return_value=progress), \
             patch.object(service, "_grant_rewards", side_effect=RuntimeError("Unable to reward")), \
             patch.object(service, "_send_quest_card") as notify:
            claim = service.submit_claim("123", quest["id"], "ep_le")["claim"]
            with self.assertRaises(service.QuestError):
                service.admin_review_claim(claim["id"], "approve", "Manager")
            claim = service.admin_list_queue()["pending_claims"][0]
            self.assertEqual(claim["progress_started_at"], progress["tracking_since"])
            with self.assertRaises(service.QuestError):
                service.admin_review_claim(claim["id"], "reject", "Manager", " ")
            result = service.admin_review_claim(claim["id"], "reject", "Manager", "  Evidence incomplete  ")
            self.assertEqual(result["claim"]["rejection_reason"], "Evidence incomplete")
            self.assertEqual(service.list_player_claims("123")[0]["rejection_reason"], "Evidence incomplete")
            self.assertIn("Evidence incomplete", notify.call_args.kwargs["fallback_text"])

    def test_user_controls_and_owner_approvals_enforce_hierarchy(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        owner = {"id": "9", "username": "Owner", "roles": []}
        parliament = {"id": "2", "username": "Parliament", "roles": []}
        access.set_permission("2", 2, "Owner")

        def call(function, user, args=(), body=None):
            with routes.app.test_request_context("/", method="POST", json=body or {}), \
                 patch.object(routes, "_require_login", return_value=(user, None)), \
                 patch.object(routes, "_quest_target_role_level", return_value=1), \
                 patch.object(routes, "_dm_in_background"):
                result = function.__wrapped__(*args)
                return result[1] if isinstance(result, tuple) else result.status_code

        with patch.dict(os.environ, {"OWNER": "9"}):
            self.assertEqual(call(routes.admin_quests_set_permissions, parliament, ("2",), {"level": 1}), 403)
            self.assertEqual(call(routes.admin_quests_set_permissions, parliament, ("9",), {"level": 1}), 403)
            self.assertEqual(call(routes.admin_quests_set_permissions, parliament, ("3",), {"level": 2}), 403)
            self.assertEqual(call(routes.admin_quests_set_permissions, parliament, ("3",), {"level": 1}), 200)
            self.assertEqual(access.get_access("3")["override_level"], 1)
            self.assertEqual(call(routes.admin_quests_set_ban, parliament, ("3",),
                                  {"scope": "board", "banned": True, "reason": "Reason"}), 200)
            self.assertTrue(access.get_access("3")["board_banned"])

            access.effective_level("4", "Manager", 1)
            approval = access.pending_approvals()[0]
            self.assertEqual(call(routes.admin_quests_resolve_privilege, parliament, (approval["id"], "approve")), 403)
            with routes.app.test_request_context("/", method="POST"), \
                 patch.object(routes, "_require_login", return_value=(owner, None)), \
                 patch.object(routes, "_quest_target_role_level", return_value=0):
                self.assertEqual(routes.admin_quests_resolve_privilege.__wrapped__(approval["id"], "approve")[1], 409)
            self.assertEqual(call(routes.admin_quests_resolve_privilege, owner, (approval["id"], "approve")), 200)
            self.assertEqual(access.effective_level("4", "Manager", 1), (1, False))
            access.effective_level("5", "Banned", 1)
            access.set_ban("5", "admin", True, "Reason", "Owner")
            with routes.app.test_request_context("/api/admin/quests/state"), \
                 patch.object(routes, "_require_login", return_value=(
                     {"id": "5", "username": "Banned", "roles": ["manager"]}, None)), \
                 patch.object(routes, "_QUEST_ADMIN", {"manager"}):
                self.assertTrue(routes.admin_quests_state.__wrapped__().get_json()["admin_banned"])
            self.assertEqual(access.pending_approvals(), [])

    def test_maintenance_bans_and_unlinked_members(self):
        with patch("threading.Thread.start"), patch.dict("sys.modules", {"analytics": None}):
            routes = importlib.import_module("routes")
        owner = {"id": "9", "username": "Owner", "roles": []}
        manager = {"id": "1", "username": "Manager", "roles": []}
        access.set_permission("1", 1, "Owner")
        board = {"quests": [{"id": "quest", "active_claim": {"proof_note": "private"},
                             "completed": True, "can_claim": True}], "claims": [{"proof_note": "private"}],
                 "quest_points": 5, "badge": "Gold"}
        settings = {"enabled": False, "board": {"show_claims": False, "show_summary": False},
                    "admin": {"show_queue_tab": False, "allow_quest_edit": False}}
        access.update_settings(settings, "Owner")
        with patch.dict(os.environ, {"OWNER": "9"}), \
             patch.object(routes, "is_guild_member", return_value=True), \
             patch.object(routes, "_get_player_quest_board", side_effect=lambda *args: json.loads(json.dumps(board))), \
             patch.object(routes, "_require_login", return_value=(manager, None)) as login:
            with routes.app.test_request_context("/api/quests/me"):
                response = routes.quests_me.__wrapped__().get_json()
                self.assertEqual((response["claims"], response["quests"][0]["active_claim"]), ([], None))
                self.assertIsNone(response["quest_points"])
                self.assertFalse(response["quests"][0]["can_claim"])
            with routes.app.test_request_context("/api/quests/claims"):
                self.assertEqual(routes.quest_claims.__wrapped__()[1], 503)
            with routes.app.test_request_context("/api/admin/quests/queue"):
                self.assertEqual(routes.admin_quests_queue.__wrapped__()[1], 403)
            with routes.app.test_request_context("/api/admin/quests", method="POST", json={}):
                self.assertEqual(routes.admin_quests_create.__wrapped__()[1], 403)
            access.update_settings({"admin": {"affected_user_types": ["!quest_managers"]}}, "Owner")
            self.assertTrue(routes._quest_effective_maintenance(access.get_settings(), manager, "admin")["show_queue_tab"])
            access.update_settings({"admin": {"affected_user_types": None}}, "Owner")
            access.set_ban("1", "admin", True, "Reason", "Owner")
            with routes.app.test_request_context("/api/admin/quests"):
                self.assertEqual(routes.admin_quests_list.__wrapped__()[1], 403)
            access.set_ban("1", "board", True, "Reason", "Owner")
            with routes.app.test_request_context("/api/quests/me"):
                self.assertEqual(routes.quests_me.__wrapped__()[1], 403)
            login.return_value = (owner, None)
            with routes.app.test_request_context("/api/quests/me"):
                response = routes.quests_me.__wrapped__().get_json()
                self.assertEqual(response["claims"], board["claims"])
                self.assertTrue(response["quests"][0]["can_claim"])

            members = [{"user": {"id": "3", "username": "Unlinked"}, "roles": ["member"]}]
            with routes.app.test_request_context("/api/admin/quests/users"), \
                 patch.object(routes, "_admin_quest_players", return_value=[]), \
                 patch.object(routes, "DISCORD_TOKEN", "test"), patch.object(routes, "DISCORD_GUILD_ID", "test"), \
                 patch.object(routes.requests, "get", return_value=Mock(ok=True, json=lambda: members)):
                users = routes.admin_quests_users.__wrapped__().get_json()["users"]
                self.assertEqual((users[0]["uuid"], users[0]["discord_id"]), ("discord:3", "3"))
                self.assertTrue(users[0]["roles_verified"])

            access.update_settings({"board": {"eta_iso": "2020-01-01T00:00:00Z"}}, "Owner")
            with routes.app.test_request_context("/api/quests"), patch.object(routes, "_dm_in_background") as dm:
                routes.quests_list.__wrapped__()
                routes.quests_list.__wrapped__()
                self.assertEqual(dm.call_count, 1)

    def test_players_only_include_current_guild_members(self):
        snapshot = os.path.join(self.temp.name, "snapshot.db")
        matches = os.path.join(self.temp.name, "matches.json")
        points = os.path.join(self.temp.name, "points.db")
        first = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        second = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        third = "cccccccc-cccc-cccc-cccc-cccccccccccc"
        fourth = "dddddddd-dddd-dddd-dddd-dddddddddddd"
        fifth = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
        with open(matches, "w", encoding="utf-8") as file:
            json.dump({"123": {"uuid": first.upper(), "username": "OldName"},
                       "456": {"uuid": second, "username": "CurrentName"},
                       "789": {"uuid": fourth, "username": "MemberName"}}, file)
        with closing(sqlite3.connect(snapshot)) as conn:
            conn.execute("CREATE TABLE player_stats (uuid TEXT, username TEXT, guild_prefix TEXT)")
            conn.executemany("INSERT INTO player_stats VALUES (?, ?, ?)", [
                (first, "NewName", "ESI"), (second, "CurrentName", "OTHER"),
                (fourth, "MemberName", "esi"), (fifth, "OnlyClaim", "ESI"),
                (None, "NameOnly", "ESI"),
            ])
            conn.commit()
        with closing(sqlite3.connect(points)) as conn:
            conn.execute("CREATE TABLE esi_points (uuid TEXT, username TEXT)")
            conn.executemany("INSERT INTO esi_points VALUES (?, ?)", [
                (second, "LegacyName"), (second, "NewName"), (fourth, "MemberLegacy"),
            ])
            conn.commit()
        with closing(sqlite3.connect(service._QUEST_PROGRESS_DB)) as conn:
            conn.execute("CREATE TABLE quest_progress (player TEXT, points INTEGER, badge TEXT, last_updated TEXT)")
            conn.executemany("INSERT INTO quest_progress VALUES (?, ?, ?, ?)", [
                (first.upper(), 50, "No Badge", "2026-01-01"),
                ("LegacyName", 5, "", "2026-01-01"),
                (third, 2, "", "2026-01-01"),
                ("MemberLegacy", 25, " no badge ", "2026-01-01"),
                ("NAMEONLY", 3, "Special Badge", "2026-01-01"),
                ("NewName", 7, "", "2026-01-01"),
            ])
            conn.commit()
        quest = service.admin_upsert_quest({"title": "Claim test", "cadence": "weekly"}, "manager")["quest"]
        service.admin_set_quest_active(quest["id"], "active", "manager")
        identities = {"123": (first.upper(), "OldName"), "456": (second, "NewName"), "555": (fifth, "OnlyClaim")}
        with patch.object(service, "resolve_uuid_for_user", side_effect=lambda did: identities[did]), \
             patch.object(service, "_send_quest_card"):
            for discord_id in identities:
                service.submit_claim(discord_id, quest["id"], "ep_le", proof_note="proof")
        with patch("shop.admin._USERNAME_MATCHES_JSON", matches), \
             patch("shop.admin._POINTS_DB", points), \
             patch("shop.admin._get_latest_api_db", return_value=snapshot):
            players = {player["uuid"]: player for player in service.admin_list_players()}
            all_players = service.admin_list_players(include_all=True)
            self.assertEqual(sum(player["discord_id"] == "789" for player in all_players), 1)
            from shop.admin import _load_player_identity_maps
            discord, names, current, aliases = _load_player_identity_maps()
            self.assertEqual((discord[first], names[first], current[first]), ("123", "OldName", "NewName"))
            self.assertNotIn(second, current)
            self.assertIn("LegacyName", aliases[second])
        self.assertEqual(set(players), {first.upper(), "MemberLegacy", "NAMEONLY", fifth})
        self.assertEqual((players[first.upper()]["username"], players[first.upper()]["discord_id"],
                          players[first.upper()]["pending"]), ("NewName", "123", 1))
        self.assertIn("OldName", players[first.upper()]["aliases"])
        self.assertEqual((players["MemberLegacy"]["username"], players["MemberLegacy"]["discord_id"]),
                         ("MemberName", "789"))
        self.assertEqual((players[first.upper()]["badge"], players["MemberLegacy"]["badge"]), ("Gold", "Silver"))
        self.assertEqual(players["NAMEONLY"]["badge"], "Special Badge")
        self.assertEqual(players[fifth]["badge"], "No Badge")
        self.assertEqual(players["NAMEONLY"]["quest_points"], 3)
        self.assertEqual(players[fifth]["claims"], 1)
        with patch.object(service, "resolve_uuid_for_user", return_value=(first.upper(), "NewName")):
            board = service.get_player_board("123")
        self.assertEqual((board["quest_points"], board["badge"]), (50, "Gold"))
        with closing(sqlite3.connect(service._QUEST_PROGRESS_DB)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM quest_progress").fetchone()[0], 6)
            self.assertEqual(conn.execute("SELECT points, badge FROM quest_progress WHERE player = ?",
                                          (first.upper(),)).fetchone(), (50, "No Badge"))
        with service.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 3)

        old_snapshot = os.path.join(self.temp.name, "old_snapshot.db")
        with closing(sqlite3.connect(old_snapshot)) as conn:
            conn.execute("CREATE TABLE player_stats (uuid TEXT, username TEXT)")
            conn.execute("INSERT INTO player_stats VALUES (?, ?)", (first, "NewName"))
            conn.commit()
        with patch("shop.admin._get_latest_api_db", return_value=old_snapshot):
            self.assertEqual(service.admin_list_players(), [])
            from shop.admin import _load_current_guild_members
            self.assertIn(first, _load_current_guild_members()[0])


class QuestGatewayTests(unittest.TestCase):
    def test_pdf_preview_headers_are_scoped_to_successful_proof_files(self):
        with patch.object(logging, "FileHandler", return_value=logging.NullHandler()):
            import main
        proof_path = "/api/admin/quests/claims/claim/proof-file"
        with patch.object(main, "_HAS_BAN", False), \
             patch.object(main, "_record_request", None), \
             patch.object(main, "_ensure_session_cookie", None):
            for path, mimetype, status, frame in (
                (proof_path, "application/pdf", 200, "SAMEORIGIN"),
                (proof_path, "application/pdf", 206, "SAMEORIGIN"),
                (proof_path, "image/png", 200, "DENY"),
                (proof_path, "application/json", 403, "DENY"),
                ("/api/admin/quests/claims/claim/proof", "application/pdf", 200, "DENY"),
            ):
                with self.subTest(path=path, status=status, mimetype=mimetype), \
                     main.app.test_request_context(path):
                    response = main._after_request(main.Response(status=status, mimetype=mimetype))
                    self.assertEqual(response.headers["X-Frame-Options"], frame)
                    self.assertEqual("sandbox" in response.headers["Content-Security-Policy"], frame == "SAMEORIGIN")

    def test_quest_deep_links_are_served(self):
        with patch.object(logging, "FileHandler", return_value=logging.NullHandler()):
            import main
        with patch.object(main, "_HAS_BAN", False), \
             patch.object(main, "_record_request", None), \
             patch.object(main, "_ensure_session_cookie", None):
            client = main.app.test_client()
            for path in ("/quests", "/quests/", "/quests/manage", "/quests/manage/"):
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(b"<!DOCTYPE html>", response.data)
                    response.close()
            response = client.get("/unrecognised-page")
            self.assertEqual(response.status_code, 404)
            response.close()
            for path in ("/js/quest-art.js", "/images/questboard.png",
                         "/css/fonts/minecraft.css", "/public/fonts/Monocraft-Regular.ttf"):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()


if __name__ == "__main__":
    unittest.main()
