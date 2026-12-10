"""Weekly quest cycle announcements."""

import json
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone

from config import DEV_MODE, DISCORD_TOKEN, _DISCORD_ENV_TARGETS, _QUEST_ANNOUNCEMENT_ROLE_ID
from quests.db import db_conn
from quests.service import _cycle_bounds, _parse_iso
from shop.cycle_announcement import _post_discord_message

_worker_started = False


def announce_weekly_quests_if_due(now=None):
    now = now or datetime.now(timezone.utc)
    cycle = _cycle_bounds("weekly", now)[0].isoformat()
    environment = "dev" if DEV_MODE else "prod"
    key = "weekly_announcement_" + environment
    claim = uuid.uuid4().hex
    with db_conn(write=True) as conn:
        row = conn.execute("SELECT value FROM quest_settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            conn.execute("INSERT INTO quest_settings (key, value) VALUES (?, ?)",
                         (key, json.dumps({"last_cycle": cycle})))
            return {"ok": True, "skipped": True}
        state = json.loads(row["value"])
        if cycle <= state["last_cycle"]:
            return {"ok": True, "skipped": True}
        lease_until = _parse_iso(state.get("lease_until"))
        if lease_until and now < lease_until:
            return {"ok": True, "skipped": True}
        state.update({"claim": claim, "lease_until": (now + timedelta(minutes=2)).isoformat()})
        conn.execute("UPDATE quest_settings SET value = ? WHERE key = ?", (json.dumps(state), key))

    try:
        if not DISCORD_TOKEN:
            result = {"ok": False, "error": "DISCORD_TOKEN is not configured"}
        else:
            channel = _DISCORD_ENV_TARGETS[environment]["quest_announcement_channel_id"]
            message = f"<@&{_QUEST_ANNOUNCEMENT_ROLE_ID}>\nNew Weekly quests are out!"
            result = _post_discord_message(channel, message, [_QUEST_ANNOUNCEMENT_ROLE_ID])
    except Exception as exc:
        result = {"ok": False, "error": str(exc)}

    with db_conn(write=True) as conn:
        row = conn.execute("SELECT value FROM quest_settings WHERE key = ?", (key,)).fetchone()
        state = json.loads(row["value"])
        if state.get("claim") == claim:
            if result.get("ok"):
                state["last_cycle"] = cycle
            state.pop("claim", None)
            state.pop("lease_until", None)
            conn.execute("UPDATE quest_settings SET value = ? WHERE key = ?", (json.dumps(state), key))
    return result


def _announcement_loop():
    while True:
        try:
            result = announce_weekly_quests_if_due()
            if not result.get("ok"):
                print(f"[QUESTS] Weekly announcement failed: {result.get('error', 'unknown error')}", file=sys.stderr)
        except Exception as exc:
            print(f"[QUESTS] Weekly announcement worker error: {exc}", file=sys.stderr)
        threading.Event().wait(60)


def start_weekly_quest_announcement_worker():
    global _worker_started
    if _worker_started:
        return False
    _worker_started = True
    threading.Thread(target=_announcement_loop, daemon=True).start()
    return True
