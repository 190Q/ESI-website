import unittest
from unittest.mock import patch

import cache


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
