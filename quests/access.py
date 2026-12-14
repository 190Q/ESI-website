"""Quest management access and maintenance settings."""

import json
import uuid
from datetime import datetime, timezone

from quests.db import db_conn
from quests.service import _log
from shop.state import _as_bool, _normalize_audience_tokens, _parse_iso_utc

BOARD_FIELDS = ("board_visible", "show_quests", "show_summary", "show_claims")
ADMIN_FIELDS = (
    "admin_visible", "show_quests_tab", "allow_quest_edit", "show_queue_tab",
    "allow_queue_actions", "show_logs_tab", "show_users_tab", "allow_user_edit",
)
AUDIENCES = ("normal_users", "quest_managers", "parliament_admins")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _access(conn, discord_id):
    row = conn.execute("SELECT * FROM quest_access WHERE discord_id = ?", (discord_id,)).fetchone()
    return dict(row) if row else {
        "discord_id": discord_id, "approved_level": 0, "override_level": None,
        "board_banned": 0, "admin_banned": 0,
    }


def get_access(discord_id):
    with db_conn() as conn:
        return _access(conn, str(discord_id))


def get_all_access():
    with db_conn() as conn:
        return {row["discord_id"]: dict(row) for row in conn.execute("SELECT * FROM quest_access")}


def effective_level(discord_id, username, role_level, *, create_request=True):
    role_level = max(0, min(2, int(role_level)))
    with db_conn(write=create_request) as conn:
        access = _access(conn, discord_id)
        if access["override_level"] is not None:
            return int(access["override_level"]), False
        approved = int(access["approved_level"])
        pending = role_level > approved
        latest = conn.execute(
            "SELECT id, requested_level, status FROM quest_approvals "
            "WHERE discord_id = ? ORDER BY rowid DESC LIMIT 1", (discord_id,),
        ).fetchone()
        rejected = bool(latest and latest["status"] == "rejected" and latest["requested_level"] == role_level)
        if create_request and pending and discord_id:
            if not rejected and not (latest and latest["status"] == "pending" and latest["requested_level"] == role_level):
                conn.execute(
                    "UPDATE quest_approvals SET status = 'superseded', resolved_at = ? "
                    "WHERE discord_id = ? AND status = 'pending'", (_now(), discord_id),
                )
                conn.execute(
                    "INSERT INTO quest_approvals (id, discord_id, username, requested_level, previous_level, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (str(uuid.uuid4()), discord_id, str(username or "")[:80], role_level, approved, _now()),
                )
                _log(conn, "system", "quest_permission_requested", discord_id, {
                    "username": username, "requested_level": role_level, "previous_level": approved,
                })
        elif create_request and discord_id:
            conn.execute(
                "UPDATE quest_approvals SET status = 'superseded', resolved_at = ? "
                "WHERE discord_id = ? AND status = 'pending'", (_now(), discord_id),
            )
            if latest and latest["status"] == "rejected" and latest["requested_level"] != role_level:
                conn.execute("UPDATE quest_approvals SET status = 'superseded' WHERE id = ?", (latest["id"],))
        return min(role_level, approved), pending and not rejected


def pending_approvals():
    with db_conn() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM quest_approvals WHERE status = 'pending' ORDER BY created_at"
        ).fetchall()]


def resolve_approval(approval_id, approved, actor, reason=None):
    reason = str(reason or "").strip()[:300]
    if not approved and not reason:
        return {"error": "Reason is required"}
    with db_conn(write=True) as conn:
        row = conn.execute(
            "SELECT * FROM quest_approvals WHERE id = ? AND status = 'pending'", (approval_id,),
        ).fetchone()
        if not row:
            return {"error": "Approval not found or already resolved"}
        status = "approved" if approved else "rejected"
        conn.execute(
            "UPDATE quest_approvals SET status = ?, resolved_at = ?, resolved_by = ?, rejection_reason = ? WHERE id = ?",
            (status, _now(), actor, reason if not approved else None, approval_id),
        )
        if approved:
            conn.execute(
                "INSERT INTO quest_access (discord_id, approved_level) VALUES (?, ?) "
                "ON CONFLICT(discord_id) DO UPDATE SET approved_level = excluded.approved_level",
                (row["discord_id"], row["requested_level"]),
            )
        _log(conn, actor, "quest_permission_" + status, row["discord_id"], {
            "username": row["username"], "level": row["requested_level"], **({"reason": reason} if not approved else {}),
        })
    return {"ok": True, "discord_id": row["discord_id"]}


def set_permission(discord_id, level, actor, username=None):
    with db_conn(write=True) as conn:
        conn.execute(
            "INSERT INTO quest_access (discord_id, override_level) VALUES (?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET override_level = excluded.override_level",
            (discord_id, level),
        )
        conn.execute(
            "UPDATE quest_approvals SET status = 'superseded', resolved_at = ? "
            "WHERE discord_id = ? AND status = 'pending'", (_now(), discord_id),
        )
        if level is None:
            conn.execute(
                "UPDATE quest_approvals SET status = 'superseded' WHERE discord_id = ? AND status = 'rejected'",
                (discord_id,),
            )
        _log(conn, actor, "quest_permission_set" if level is not None else "quest_permission_reset",
             discord_id, {"username": username, "level": level if level is not None else "Default"})
    return {"ok": True}


def set_ban(discord_id, scope, banned, reason, actor, username=None):
    field = "board_banned" if scope == "board" else "admin_banned"
    with db_conn(write=True) as conn:
        conn.execute(
            f"INSERT INTO quest_access (discord_id, {field}) VALUES (?, ?) "
            f"ON CONFLICT(discord_id) DO UPDATE SET {field} = excluded.{field}",
            (discord_id, int(banned)),
        )
        if scope == "admin" and banned:
            conn.execute(
                "UPDATE quest_approvals SET status = 'superseded', resolved_at = ? "
                "WHERE discord_id = ? AND status = 'pending'", (_now(), discord_id),
            )
        _log(conn, actor, "quest_" + scope + ("_banned" if banned else "_unbanned"),
             discord_id, {"username": username, "reason": reason, "access": "Removed" if banned else "Restored"})
    return {"ok": True}


def _get_settings(conn):
    defaults = {
        "enabled": True,
        "board": {**dict.fromkeys(BOARD_FIELDS, True), "affected_user_types": None,
                  "eta_iso": None, "owner_notified_for_eta": None},
        "admin": {**dict.fromkeys(ADMIN_FIELDS, True), "affected_user_types": None},
    }
    rows = conn.execute("SELECT key, value FROM quest_settings").fetchall()
    for row in rows:
        if row["key"] in defaults:
            try:
                value = json.loads(row["value"])
                if isinstance(defaults[row["key"]], dict) and isinstance(value, dict):
                    defaults[row["key"]].update(value)
                elif row["key"] == "enabled" and isinstance(value, bool):
                    defaults["enabled"] = value
            except (TypeError, ValueError):
                pass
    return defaults


def get_settings():
    with db_conn() as conn:
        return _get_settings(conn)


def update_settings(changes, actor):
    with db_conn(write=True) as conn:
        settings = _get_settings(conn)
        if "enabled" in changes:
            settings["enabled"] = _as_bool(changes["enabled"])
        for key, fields in (("board", BOARD_FIELDS), ("admin", ADMIN_FIELDS)):
            incoming = changes.get(key)
            if not isinstance(incoming, dict):
                continue
            target = settings[key]
            for field in fields:
                if field in incoming:
                    target[field] = _as_bool(incoming[field])
            if "affected_user_types" in incoming:
                target["affected_user_types"] = _normalize_audience_tokens(incoming["affected_user_types"], AUDIENCES)
            if key == "board" and "eta_iso" in incoming:
                eta = _parse_iso_utc(incoming["eta_iso"])
                eta_iso = eta.isoformat() if eta else None
                if eta_iso != target["eta_iso"]:
                    target["owner_notified_for_eta"] = None
                target["eta_iso"] = eta_iso
        for key, value in settings.items():
            conn.execute(
                "INSERT INTO quest_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )
        _log(conn, actor, "quest_settings_updated", None, changes or {"message": "No settings changed"})
    return settings


def claim_due_eta():
    with db_conn(write=True) as conn:
        enabled_row = conn.execute("SELECT value FROM quest_settings WHERE key = 'enabled'").fetchone()
        board_row = conn.execute("SELECT value FROM quest_settings WHERE key = 'board'").fetchone()
        if not enabled_row or json.loads(enabled_row["value"]) or not board_row:
            return None
        board = json.loads(board_row["value"])
        eta_iso = board.get("eta_iso")
        eta = _parse_iso_utc(eta_iso)
        if not eta or eta > datetime.now(timezone.utc) or board.get("owner_notified_for_eta") == eta_iso:
            return None
        board["owner_notified_for_eta"] = eta_iso
        conn.execute("UPDATE quest_settings SET value = ? WHERE key = 'board'", (json.dumps(board),))
        return eta_iso
