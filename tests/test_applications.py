import importlib
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import requests

with mock.patch("threading.Thread.start"), mock.patch.dict("sys.modules", {"analytics": None}):
    routes = importlib.import_module("routes")
    gateway = importlib.import_module("main")


def response(data=None, status=200):
    result = mock.Mock(ok=200 <= status < 300, status_code=status)
    result.json.return_value = {} if data is None else data
    return result


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Path(self.temp.name) / "applications.json"
        self.patches = [
            mock.patch.object(routes, "_APPLICATIONS_JSON", str(self.store)),
            mock.patch.object(routes, "DEV_MODE", True),
            mock.patch.object(routes, "DISCORD_TOKEN", "test"),
            mock.patch.object(routes, "_load_json_file", return_value={}),
            mock.patch.object(routes, "_user_has_min_rank", return_value=True),
            mock.patch.dict("os.environ", {"ESI_APPLICATION_BOT_TOKEN": "test-monitor-token"}),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        routes.app.config["TESTING"] = True
        routes._RATE_LIMIT_STORE.clear()
        self.client = routes.app.test_client()
        self.headers = {"X-ESI-Application-Token": "test-monitor-token"}
        self.user = {"id": "123", "username": "Alice", "roles": [routes._ROLE_CITIZEN]}

    def login(self, user=None):
        with self.client.session_transaction() as session:
            session["user"] = user or self.user

    def write(self, entries):
        self.store.write_text(json.dumps({"applications": entries}), encoding="utf-8")

    def entries(self):
        return json.loads(self.store.read_text(encoding="utf-8"))["applications"]

    def entry(self, form_type="count", application_id="one"):
        form = routes._APPLICATION_FORMS[form_type]
        return {
            "id": application_id, "type": form_type, "title": form["title"],
            "discord_id": "123", "username": "Alice", "mc_username": "Player",
            "questions": form["questions"], "answers": ["Answer"] * len(form["questions"]),
            "submitted_at": "2026-01-01T12:00:00+00:00", "status": "pending",
        }

    def body(self, form_type):
        return {"type": form_type, "answers": ["Answer"] * len(routes._APPLICATION_FORMS[form_type]["questions"])}

    def test_private_listing_duplicate_completion_and_reapplication(self):
        self.assertEqual(self.client.get("/api/applications").status_code, 401)
        self.login()
        with mock.patch.object(routes, "_post_application_discord"):
            first = self.client.post("/api/applications", json=self.body("count"))
            self.assertEqual(first.status_code, 200)
            self.assertEqual(self.client.post("/api/applications", json=self.body("count")).status_code, 409)
            self.assertEqual(self.client.post("/api/applications", json=self.body("pride")).status_code, 200)
            first_id = first.get_json()["id"]
            routes._update_application(first_id, poll_channel_id="44", poll_message_id="55", delivery_status="posted")
            listing = self.client.get("/api/applications")
            self.assertEqual(listing.headers["Cache-Control"], "no-store")
            self.assertEqual({entry["type"] for entry in listing.get_json()["applications"]}, {"count", "pride"})
            self.login({"id": "456", "roles": []})
            self.assertEqual(self.client.get("/api/applications").get_json()["applications"], [])
            self.assertEqual(self.client.get("/api/internal/application-polls").status_code, 403)
            self.assertEqual(len(self.client.get("/api/internal/application-polls", headers=self.headers).get_json()["applications"]), 1)
            path = f"/api/internal/application-polls/{first_id}/complete"
            self.assertFalse(self.client.post(path, headers=self.headers, json={"poll_message_id": "wrong"}).get_json()["removed"])
            self.assertTrue(self.client.post(path, headers=self.headers, json={"poll_message_id": "55"}).get_json()["removed"])
            self.assertFalse(self.client.post(path, headers=self.headers, json={"poll_message_id": "55"}).get_json()["removed"])
            self.login()
            replacement = self.client.post("/api/applications", json=self.body("count"))
            self.assertEqual(replacement.status_code, 200)
            self.assertNotEqual(replacement.get_json()["id"], first_id)
            self.assertFalse(self.client.post(path, headers=self.headers, json={"poll_message_id": "55"}).get_json()["removed"])
            self.assertEqual({entry["type"] for entry in self.entries()}, {"count", "pride"})

    def test_invalid_store_fails_closed(self):
        self.store.write_text("{invalid", encoding="utf-8")
        self.login()
        self.assertEqual(self.client.get("/api/applications").status_code, 503)
        self.assertEqual(self.client.post("/api/applications", json=self.body("count")).status_code, 503)
        self.assertEqual(self.client.get("/api/internal/application-polls", headers=self.headers).status_code, 503)
        self.assertEqual(self.store.read_text(encoding="utf-8"), "{invalid")

    def test_standard_and_grand_duke_poll_references(self):
        for form_type, private in (("count", False), ("grand_duke", False), ("grand_duke", True)):
            with self.subTest(form_type=form_type, private=private):
                entry = self.entry(form_type)
                self.write([entry])
                calls = []

                def post(url, *, calls=calls, **kwargs):
                    calls.append((url, kwargs.get("json", {})))
                    body = kwargs.get("json", {})
                    if "poll" in body:
                        return response({"id": "55", "poll": {"expiry": "2026-01-02T12:00:00Z"}})
                    if url.endswith("/threads"):
                        return response({"id": "44"})
                    return response({"id": "33"})

                roles = [routes._PARLI_PARLI_ROLE] if private else []
                with mock.patch.object(routes.requests, "post", side_effect=post), \
                     mock.patch.object(routes.requests, "get", side_effect=lambda url, roles=roles, **kwargs:
                                       response([] if url.endswith("/members") else {"roles": roles})):
                    routes._do_post_application_discord(entry)
                stored = self.entries()[0]
                self.assertEqual((stored["poll_message_id"], stored["delivery_status"]), ("55", "posted"))
                self.assertEqual(stored["poll_expires_at"], "2026-01-02T12:00:00Z")
                poll_call = next(call for call in calls if "poll" in call[1])
                self.assertIn("Application ID: one", poll_call[1]["content"])
                self.assertEqual(stored["poll_channel_id"], "44" if form_type == "grand_duke" else routes._APPLICATION_DISCORD["count"]["dev_channel"])

    def test_uncertain_poll_delivery_recovers_without_reposting(self):
        entry = self.entry()
        self.write([entry])
        with mock.patch.object(routes.requests, "post", side_effect=[response({"id": "33"}), requests.Timeout()]), \
             mock.patch.object(routes._threading, "Thread") as thread:
            thread.side_effect = lambda **kwargs: mock.Mock(start=kwargs["target"])
            routes._post_application_discord(entry)
        stored = self.entries()[0]
        self.assertEqual(stored["delivery_status"], "needs_review")
        self.assertNotIn("poll_message_id", stored)
        stored["poll_requested_at"] = "2026-01-01T12:00:00Z"
        self.write([stored])
        poll = {"id": "55", "content": stored["poll_marker"], "author": {"id": "bot"},
                "poll": {"expiry": "2026-01-02T12:00:00Z"}}
        with mock.patch.object(routes, "_application_message_history", return_value=[poll]):
            self.assertTrue(routes._recover_marked_application_poll(stored, "bot"))
        self.assertEqual(self.entries()[0]["poll_message_id"], "55")

    def test_rejected_discord_post_is_reported_without_a_poll(self):
        entry = self.entry()
        self.write([entry])
        with mock.patch.object(routes.requests, "post", side_effect=[response({"id": "33"}), response(status=400)]), \
             mock.patch.object(routes._threading, "Thread") as thread:
            thread.side_effect = lambda **kwargs: mock.Mock(start=kwargs["target"])
            routes._post_application_discord(entry)
        stored = self.entries()[0]
        self.assertEqual(stored["delivery_status"], "failed")
        self.assertNotIn("poll_message_id", stored)

    def test_legacy_recovery_requires_an_unambiguous_match(self):
        entry = self.entry()
        self.write([entry])
        timestamp = datetime(2026, 1, 1, 12, 1, tzinfo=UTC).isoformat()
        header = {"id": "40", "timestamp": timestamp, "author": {"id": "bot"},
                  "content": "# Count Application\nSubmitted by `Player` (<@123>)"}
        poll = {"id": "41", "timestamp": (datetime.fromisoformat(timestamp) + timedelta(seconds=1)).isoformat(),
                "author": {"id": "bot"}, "poll": {"question": {"text": "Player Count"}, "expiry": None}}
        with mock.patch.object(routes, "_application_message_history", return_value=[poll, header]):
            self.assertTrue(routes._recover_legacy_application_poll(entry, "bot"))
        self.assertEqual(self.entries()[0]["poll_message_id"], "41")
        self.write([entry])
        with mock.patch.object(routes, "_application_message_history", return_value=[poll, dict(poll, id="42"), header]):
            self.assertFalse(routes._recover_legacy_application_poll(entry, "bot"))
        self.assertNotIn("poll_message_id", self.entries()[0])

    def test_recovery_operations_require_confirmation_and_preserve_linked_polls(self):
        entry = self.entry()
        entry["delivery_status"] = "needs_review"
        self.write([entry])
        path = "/api/internal/application-polls/one/clear-unlinked"
        self.assertEqual(self.client.post(path, headers=self.headers, json={}).status_code, 400)
        with mock.patch.object(routes.requests, "get", return_value=response({"id": "55", "poll": {}})):
            linked = self.client.post("/api/internal/application-polls/one/link", headers=self.headers,
                                      json={"channel_id": "44", "poll_message_id": "55"})
        self.assertTrue(linked.get_json()["linked"])
        self.assertFalse(self.client.post(path, headers=self.headers, json={"confirm": True}).get_json()["removed"])
        self.assertEqual(self.entries()[0]["poll_message_id"], "55")

    def test_restart_marks_interrupted_poll_for_review_and_blocks_inflight_link(self):
        entry = self.entry()
        entry["delivery_status"] = "poll_posting"
        self.write([entry])
        with mock.patch.object(routes.requests, "get", return_value=response({"id": "55", "poll": {}})):
            linked = self.client.post("/api/internal/application-polls/one/link", headers=self.headers,
                                      json={"channel_id": "44", "poll_message_id": "55"})
        self.assertEqual(linked.status_code, 409)
        routes._mark_interrupted_application_deliveries()
        self.assertEqual(self.entries()[0]["delivery_status"], "needs_review")
        result = self.client.post("/api/internal/application-polls/one/clear-unlinked",
                                  headers=self.headers, json={"confirm": True})
        self.assertTrue(result.get_json()["removed"])

    def test_gateway_refresh_and_loopback_only(self):
        gateway.app.config["TESTING"] = True
        with mock.patch.object(gateway, "_HAS_BAN", False), \
             mock.patch.object(gateway, "_record_analytics"), \
             mock.patch.object(gateway, "_ensure_session_cookie", None), \
             mock.patch.object(gateway, "_proxy_to_routes", side_effect=lambda: gateway.jsonify({"ok": True})):
            client = gateway.app.test_client()
            for url in ("/applications", "/applications/"):
                result = client.get(url)
                self.assertEqual(result.status_code, 200)
                result.close()
            path = "/api/internal/application-polls"
            self.assertEqual(client.get(path, environ_base={"REMOTE_ADDR": "127.0.0.1"}).status_code, 200)
            self.assertEqual(client.get(path, environ_base={"REMOTE_ADDR": "198.51.100.1"}).status_code, 403)
            self.assertEqual(client.get(path, headers={"X-Forwarded-For": "198.51.100.1"},
                                        environ_base={"REMOTE_ADDR": "127.0.0.1"}).status_code, 403)
            with mock.patch.object(gateway, "_get_wynnpiece_custom_link_definition",
                                   return_value={"target": path}):
                self.assertEqual(client.get("/custom", environ_base={"REMOTE_ADDR": "198.51.100.1"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
