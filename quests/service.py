"""Quest board business logic."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid as _uuid_mod
from contextlib import closing
from datetime import date as _date
from datetime import datetime as _dt
from datetime import timedelta as _td
from datetime import timezone as _tz
from functools import lru_cache
from pathlib import Path

from config import (
    _API_TRACKING_DIR,
    _DONATION_LE_TO_EP_RATE,
    _ESI_BOT_DIR,
    _UPLOAD_DIR,
    _USERNAME_MATCHES_JSON,
    QUEST_BADGE_TIERS,
    _load_json_file,
    _mc_username,
)
from quests.db import db_conn, ensure_schema, row_to_dict
from shop.admin import (
    _load_current_guild_members,
    _load_player_identity_maps,
    admin_adjust_ep,
)
from shop.auction import _dm_card_in_background
from shop.bin import build_user_tags
from shop.ep_balance import resolve_uuid_for_user
from shop.items import _GUILD_RANKS, _is_visible

_ISO = lambda: _dt.now(_tz.utc).isoformat()
_HR_RANKS = {"strategist", "chief", "owner"}
_CADENCES = {"weekly", "monthly", "static"}
_STATUSES = {"draft", "active", "archived"}
_CLAIM_BLOCKING = {"pending", "rewarding"}
_GUILD_RAID_COLUMNS = {
    "guild_raids_total": ("total_graids", "Guild raids"),
    "guild_raids_notg": ("grootslangs", "Guild raids: NOTG"),
    "guild_raids_nol": ("orphions_nexus", "Guild raids: NOL"),
    "guild_raids_tcc": ("canyon_colossus", "Guild raids: TCC"),
    "guild_raids_tna": ("nameless_anomaly", "Guild raids: TNA"),
    "guild_raids_wtp": ("wartorn_palace", "Guild raids: WTP"),
}
_GUILD_RAID_TYPES = ("canyon_colossus", "orphions_nexus", "grootslangs", "nameless_anomaly", "wartorn_palace")
_METRIC_COLUMNS = {
    "wars": ("wars", "Wars"),
    "dungeons_total": ("dungeons_total", "Dungeons"),
    "raids_total": ("raids_total", "Raids"),
    **_GUILD_RAID_COLUMNS,
    "mobs_killed": ("mobs_killed", "Mobs killed"),
    "chests_found": ("chests_found", "Chests found"),
    "world_events": ("world_events", "World events"),
    "loot_runs": ("loot_runs", "Loot runs"),
    "caves": ("caves", "Caves"),
    "completed_quests": ("completed_quests", "Completed quests"),
}
_QUEST_PROGRESS_DB = os.path.join(_ESI_BOT_DIR, "databases", "recruited_data.db")


class QuestError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _send_quest_card(*args, **kwargs) -> None:
    try:
        _dm_card_in_background(*args, **kwargs)
    except Exception:
        pass


def ensure_quests_db() -> None:
    ensure_schema()


def get_metric_options() -> list[dict]:
    return [{"key": k, "label": v[1]} for k, v in _METRIC_COLUMNS.items()]


def _parse_iso(value: str | None) -> _dt | None:
    if not value:
        return None
    try:
        dt = _dt.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_tz.utc)
        return dt
    except (TypeError, ValueError):
        return None


def _cycle_bounds(cadence: str, now: _dt) -> tuple[_dt, _dt] | None:
    now = now.astimezone(_tz.utc)
    if cadence == "weekly":
        start = now.replace(hour=14, minute=0, second=0, microsecond=0) - _td(days=now.weekday())
        if now < start:
            start -= _td(days=7)
        return start, start + _td(days=7)
    if cadence == "monthly":
        start = now.replace(day=1, hour=14, minute=0, second=0, microsecond=0)
        if now < start:
            start = (start - _td(days=1)).replace(day=1)
        next_month = (start.replace(day=28) + _td(days=4)).replace(day=1)
        return start, next_month
    return None


def _effective_quest(quest: dict, now: _dt) -> dict:
    result = dict(quest)
    bounds = _cycle_bounds(quest.get("cadence"), now)
    if bounds:
        start, end = bounds
        legacy_start = _parse_iso(quest.get("starts_at"))
        legacy_end = _parse_iso(quest.get("ends_at"))
        if legacy_start:
            start = max(start, legacy_start)
        if legacy_end:
            end = min(end, legacy_end)
        result["starts_at"] = start.isoformat()
        result["ends_at"] = end.isoformat()
    return result


def _loads_tags(raw) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip().lower() for x in raw if str(x).strip()]
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(x).strip().lower() for x in data if str(x).strip()]
    except (TypeError, json.JSONDecodeError):
        pass
    return [p.strip().lower() for p in str(raw).split(",") if p.strip()]


def _dump_tags(tags) -> str:
    return json.dumps(_loads_tags(tags), ensure_ascii=False)


def _visibility_settings(payload: dict, existing: dict | None) -> tuple[str | None, str | None, str | None]:
    existing = existing or {}
    ranks = payload.get("visible_to_ranks", _loads_tags(existing.get("visible_to_ranks")))
    if ranks is None:
        ranks = []
    if not isinstance(ranks, list):
        raise QuestError("visible_to_ranks must be a list")
    normalised = []
    for rank in ranks:
        if not isinstance(rank, str):
            raise QuestError("Invalid quest rank")
        rank = rank.strip().lower()
        if rank.lstrip("!") not in _GUILD_RANKS or rank.startswith("!!"):
            raise QuestError("Invalid quest rank")
        if rank not in normalised:
            normalised.append(rank)
    dates = []
    for field in ("joined_from", "joined_to"):
        value = payload.get(field, existing.get(field))
        if value in (None, ""):
            dates.append(None)
            continue
        try:
            if not isinstance(value, str) or _date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError:
            raise QuestError(f"{field} must be a date in YYYY-MM-DD format")
        dates.append(value)
    if all(dates) and dates[0] > dates[1]:
        raise QuestError("joined_to must not be before joined_from")
    return json.dumps(normalised) if normalised else None, *dates


def _eligibility_context(quests, user_roles, mc_uuid, mc_username, join_dates_loader):
    tags = build_user_tags(user_roles)
    joined = None
    if mc_uuid and mc_username and join_dates_loader and any(
        (tags and (quest.get("joined_from") or quest.get("joined_to")))
        or quest.get("verification") == "tracked"
        for quest in quests
    ):
        dates = join_dates_loader()
        joined = _parse_iso(dates.get(mc_username.strip().lower()))
    return tags, joined


def _quest_visible(quest, tags, joined):
    ranks = _loads_tags(quest.get("visible_to_ranks"))
    joined_from, joined_to = quest.get("joined_from"), quest.get("joined_to")
    joined_day = joined.astimezone(_tz.utc).date().isoformat() if joined else None
    if (ranks or joined_from or joined_to) and not tags:
        return False
    if ranks and not _is_visible({"visible_to_ranks": ranks}, tags):
        return False
    if (joined_from or joined_to) and (
        not joined_day or (joined_from and joined_day < joined_from) or (joined_to and joined_day > joined_to)
    ):
        return False
    return True


def _log(conn: sqlite3.Connection, actor: str, action: str, target_id: str | None, details: dict | None = None):
    details = dict(details or {})
    if action.startswith(("claim_", "le_")):
        if action.startswith("claim_"):
            row = conn.execute("SELECT * FROM claims WHERE id = ?", (target_id,)).fetchone()
        else:
            row = conn.execute(
                "SELECT c.* FROM le_tickets t JOIN claims c ON c.id = t.claim_id WHERE t.id = ?",
                (target_id,),
            ).fetchone()
        if row:
            details.setdefault("username", row["username"])
            details.setdefault("quest_title", row["quest_title"])
            if action in ("claim_submitted", "claim_approved", "claim_override"):
                details.setdefault("reward_choice", row["reward_choice"])
    elif action in ("quest_created", "quest_updated", "quest_status"):
        row = conn.execute("SELECT title FROM quests WHERE id = ?", (target_id,)).fetchone()
        if row:
            details.setdefault("title", row["title"])
    if not details:
        details["message"] = "No additional details were recorded."
    conn.execute(
        "INSERT INTO quest_logs (timestamp, actor, action, target_id, details) VALUES (?, ?, ?, ?, ?)",
        (
            _ISO(),
            actor or "system",
            action,
            target_id,
            json.dumps(details, ensure_ascii=False),
        ),
    )


def _quest_public(q: dict, *, now: _dt | None = None) -> dict:
    now = now or _dt.now(_tz.utc)
    q = _effective_quest(q, now)
    starts = _parse_iso(q.get("starts_at"))
    ends = _parse_iso(q.get("ends_at"))
    window_open = True
    if starts and now < starts:
        window_open = False
    if ends and now >= ends:
        window_open = False
    base_ep = int(q.get("base_ep") or 0)
    le_amount = int(q.get("le_amount") or 0)
    ep_per_le = _DONATION_LE_TO_EP_RATE
    converted = le_amount * ep_per_le
    result = {
        "id": q["id"],
        "title": q["title"],
        "description": q.get("description") or "",
        "cadence": q["cadence"],
        "tags": _loads_tags(q.get("tags")),
        "visible_to_ranks": _loads_tags(q.get("visible_to_ranks")),
        "joined_from": q.get("joined_from"),
        "joined_to": q.get("joined_to"),
        "verification": q["verification"],
        "metric_key": q.get("metric_key"),
        "metric_label": (_METRIC_COLUMNS.get(q.get("metric_key") or "") or (None, None))[1],
        "metric_target": int(q["metric_target"] or 0) if q.get("metric_target") is not None else None,
        "starts_at": q.get("starts_at"),
        "ends_at": q.get("ends_at"),
        "once_only": bool(q.get("once_only")),
        "base_ep": base_ep,
        "le_amount": le_amount,
        "ep_per_le": ep_per_le,
        "converted_ep": converted,
        "all_ep_total": base_ep + converted,
        "quest_points": int(q["quest_points"]) if q.get("quest_points") is not None else 1,
        "allow_ep_alternative": bool(q.get("allow_ep_alternative", 1)),
        "image_url": q.get("image_url"),
        "status": q.get("status"),
        "sort_order": int(q.get("sort_order") or 0),
        "window_open": window_open,
        "is_open": q.get("status") == "active" and window_open,
    }
    if "introduced_at" in q:
        introduced = _parse_iso(q["introduced_at"])
        new_since = _cycle_bounds("weekly", now)[0] - _td(weeks=2)
        result["is_new"] = bool(q.get("status") == "active" and introduced and new_since <= introduced <= now)
    return result


def _list_quest_rows(conn, *, include_inactive: bool = False) -> list[dict]:
    if include_inactive:
        rows = conn.execute(
            "SELECT * FROM quests ORDER BY sort_order ASC, created_at DESC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM quests WHERE status = 'active' ORDER BY sort_order ASC, created_at DESC"
        ).fetchall()
    quests = [row_to_dict(r) for r in rows]
    if not quests:
        return quests
    introductions = {}
    logs = conn.execute(
        "SELECT l.target_id, l.action, l.timestamp, l.details FROM quests q "
        "CROSS JOIN quest_logs l ON l.target_id = q.id "
        "WHERE l.action IN ('quest_created', 'quest_status') "
        + ("" if include_inactive else "AND q.status = 'active' ")
        + "ORDER BY l.id"
    ).fetchall()
    for log in logs:
        if log["action"] == "quest_created":
            introductions.pop(log["target_id"], None)
        elif log["target_id"] not in introductions:
            try:
                details = json.loads(log["details"] or "{}")
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(details, dict) and details.get("status") == "active":
                introductions[log["target_id"]] = log["timestamp"]
    for quest in quests:
        quest["introduced_at"] = introductions.get(quest["id"]) or quest.get("created_at")
    return quests


def list_public_quests(discord_id: str = "", user_roles=None, join_dates_loader=None) -> list[dict]:
    with db_conn() as conn:
        rows = _list_quest_rows(conn, include_inactive=False)
    mc_uuid, mc_username = (None, None)
    if discord_id and any(q.get("joined_from") or q.get("joined_to") for q in rows):
        mc_uuid, mc_username = resolve_uuid_for_user(discord_id)
    tags, joined = _eligibility_context(rows, user_roles, mc_uuid, mc_username, join_dates_loader)
    now = _dt.now(_tz.utc)
    return [_quest_public(q, now=now) for q in rows if _quest_visible(q, tags, joined)]


def _snapshot_files() -> list[Path]:
    root = Path(_API_TRACKING_DIR)
    if not root.is_dir():
        return []
    files = []
    for day in root.iterdir():
        if not day.is_dir() or not day.name.startswith("api_"):
            continue
        for db in day.glob("ESI_*.db"):
            try:
                if db.stat().st_size > 0:
                    files.append(db)
            except OSError:
                continue
    files.sort(key=lambda p: p.stat().st_mtime)
    return files


def _snapshot_index(files: list[Path], when: _dt | None) -> int | None:
    if not files:
        return None
    if when is None:
        return len(files) - 1
    chosen = None
    target_ts = when.timestamp()
    for index, path in enumerate(files):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime <= target_ts + 120:
            chosen = index
        else:
            break
    return chosen if chosen is not None else 0


def _snapshot_time(stat) -> str:
    return _dt.fromtimestamp(stat.st_mtime, _tz.utc).isoformat()


def _starting_snapshot(files, start, read, *, at_or_after=False):
    start_index = _snapshot_index(files, start)
    if start_index is None:
        return None, None, None
    if start:
        while start_index > 0:
            try:
                if files[start_index - 1].stat().st_mtime < start.timestamp():
                    break
            except OSError:
                pass
            start_index -= 1
    for index in range(start_index, len(files)):
        try:
            stat = files[index].stat()
            if start and stat.st_mtime < start.timestamp() and (at_or_after or index != start_index):
                continue
            value = read(files[index], stat)
        except (sqlite3.Error, OSError):
            continue
        if value is not None:
            tracking_since = None
            if start and stat.st_mtime > start.timestamp():
                tracking_since = _snapshot_time(stat)
            return index, value, tracking_since
    return None, None, None


def _read_metric_snapshot(path: Path, uuid: str, col: str) -> int | None:
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as conn:
            row = conn.execute(
                f"SELECT {col} FROM player_stats WHERE LOWER(uuid) = LOWER(?) LIMIT 1",
                (uuid,),
            ).fetchone()
        if not row or row[0] is None:
            return None
        return int(row[0])
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return None


def _metric_progress_values(uuid: str, metric_key: str, start: _dt | None, *, at_or_after=False):
    col = (_METRIC_COLUMNS.get(metric_key) or (None, None))[0]
    if not col or not uuid or metric_key in _GUILD_RAID_COLUMNS:
        return None, None, False, None, None
    files = _snapshot_files()
    index, start_val, tracking_since = _starting_snapshot(
        files, start, lambda path, stat: _read_metric_snapshot(path, uuid, col),
        at_or_after=at_or_after,
    )
    if index is None:
        return None, None, False, None, None
    for end_index in range(len(files) - 1, index - 1, -1):
        end_val = _read_metric_snapshot(files[end_index], uuid, col)
        if end_val is not None:
            tracking_until = None
            if end_index != len(files) - 1:
                try:
                    tracking_until = _snapshot_time(files[end_index].stat())
                except OSError:
                    return start_val, None, False, tracking_since, None
            return start_val, end_val, True, tracking_since, tracking_until
    return start_val, None, False, tracking_since, None


@lru_cache(maxsize=16384)
def _read_guild_raid_snapshot(path: str, uuid: str, modified: int, size: int):
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(guild_raid_stats)")}
            if not {"username", "uuid", "total_graids"} <= columns:
                return None
            raid_columns = ", ".join(col if col in columns else "NULL" for col in _GUILD_RAID_TYPES)
            row = conn.execute(
                f"SELECT username, total_graids, {raid_columns} "
                "FROM guild_raid_stats WHERE LOWER(uuid) = LOWER(?) LIMIT 1",
                (uuid,),
            ).fetchone()
            if not row:
                return None
            values = tuple(int(value) if value is not None else None for value in row[1:])
            if any(value is not None and value < 0 for value in values):
                return None

            offset = 0
            offset_columns = {item[1] for item in conn.execute("PRAGMA table_info(graid_fault_offsets)")}
            if offset_columns:
                if "offset" not in offset_columns or not {"uuid", "username"} & offset_columns:
                    return None
                offset_row = None
                if "uuid" in offset_columns:
                    offset_row = conn.execute(
                        "SELECT offset FROM graid_fault_offsets WHERE LOWER(uuid) = LOWER(?) LIMIT 1",
                        (uuid,),
                    ).fetchone()
                if not offset_row and "username" in offset_columns and row[0]:
                    offset_row = conn.execute(
                        "SELECT offset FROM graid_fault_offsets WHERE LOWER(username) = LOWER(?) LIMIT 1",
                        (row[0],),
                    ).fetchone()
                if offset_row:
                    offset = int(offset_row[0] or 0)
                    if offset < 0:
                        return None
            return values, offset, "wartorn_palace" in columns
    except (TypeError, ValueError):
        return None


def _guild_raid_progress_values(uuid: str, metric: str, start: _dt | None, *, at_or_after=False):
    if not uuid or start is None:
        return None, None, False, None
    files = _snapshot_files()
    start_index, _, tracking_since = _starting_snapshot(
        files, start,
        lambda path, stat: _read_guild_raid_snapshot(str(path), uuid.lower(), stat.st_mtime_ns, stat.st_size),
        at_or_after=at_or_after,
    )
    if start_index is None:
        return None, None, False, None
    col = _GUILD_RAID_COLUMNS[metric][0]
    value_index = 0 if col == "total_graids" else _GUILD_RAID_TYPES.index(col) + 1
    start_val = end_val = previous = previous_offset = previous_raw = previous_applied = None
    late_baseline = False
    reliable = True
    for index in range(start_index, len(files)):
        path = files[index]
        try:
            stat = path.stat()
            sample = _read_guild_raid_snapshot(str(path), uuid.lower(), stat.st_mtime_ns, stat.st_size)
        except (sqlite3.Error, OSError):
            sample = None
        if sample is None:
            if index in (start_index, len(files) - 1):
                reliable = False
            continue
        values, offset, has_wtp_column = sample
        value = values[value_index]
        if index == start_index and metric == "guild_raids_wtp" and not has_wtp_column:
            late_baseline = True
        if late_baseline and start_val is None:
            if value is None:
                continue
            start_val = value
            tracking_since = _snapshot_time(stat)
        if value_index == 0:
            if value == 0 and all(item is None for item in values[1:]):
                value = None
            if value is not None:
                applied = 0 < offset < value
                if previous_raw is not None and (
                    value < previous_raw
                    or offset < previous_offset
                    or (offset == previous_offset and applied != previous_applied)
                ):
                    reliable = False
                previous_raw = value
                previous_applied = applied
                if applied:
                    value -= offset
        elif previous_offset is not None and offset != previous_offset:
            reliable = False
        if value_index != 0 or value is not None:
            previous_offset = offset
        if index == start_index:
            start_val = value
        if index == len(files) - 1:
            end_val = value
        if value is not None:
            if previous is not None and value < previous:
                reliable = False
            previous = value
    return start_val, end_val, reliable and start_val is not None and end_val is not None, tracking_since


def _player_rank(uuid: str) -> str:
    files = _snapshot_files()
    if not files or not uuid:
        return ""
    try:
        conn = sqlite3.connect(f"file:{files[-1]}?mode=ro", uri=True, timeout=5)
        row = conn.execute(
            "SELECT guild_rank FROM player_stats WHERE LOWER(uuid) = LOWER(?) LIMIT 1",
            (uuid,),
        ).fetchone()
        conn.close()
        return (row[0] or "").strip().lower() if row else ""
    except (sqlite3.Error, OSError):
        return ""


def _quest_tracking_start(quest: dict, joined: _dt | None):
    start = _parse_iso(quest.get("starts_at"))
    if start is None and quest.get("cadence") == "static":
        start = _parse_iso(quest.get("created_at"))
    joined_after_start = bool(joined and start and joined > start)
    return (joined if joined_after_start else start), joined_after_start


def _progress_for_quest(quest: dict, uuid: str, joined: _dt | None = None) -> dict:
    if quest.get("verification") != "tracked":
        return {"available": False, "current": 0, "target": 0, "ratio": 0, "complete": False}
    metric = quest.get("metric_key") or ""
    target = int(quest.get("metric_target") or 0)
    start, joined_after_start = _quest_tracking_start(quest, joined)
    tracking_since = None
    tracking_until = None
    if metric in _GUILD_RAID_COLUMNS:
        start_val, end_val, reliable, tracking_since = _guild_raid_progress_values(
            uuid, metric, start, at_or_after=joined_after_start,
        )
    else:
        start_val, end_val, reliable, tracking_since, tracking_until = _metric_progress_values(
            uuid, metric, start, at_or_after=joined_after_start,
        )
    if not reliable:
        progress = {
            "available": False,
            "current": 0,
            "target": target,
            "ratio": 0,
            "complete": False,
            "start": start_val,
            "end": end_val,
        }
    else:
        delta = max(0, end_val - start_val)
        ratio = 0.0 if target <= 0 else min(1.0, delta / target)
        progress = {
            "available": True,
            "current": delta,
            "target": target,
            "ratio": ratio,
            "complete": target > 0 and delta >= target,
            "start": start_val,
            "end": end_val,
        }
    if tracking_since:
        progress["tracking_since"] = tracking_since
    if tracking_until:
        progress["tracking_until"] = tracking_until
    return progress


def _claim_row(row) -> dict:
    claim = row_to_dict(row)
    try:
        files = json.loads(claim.get("proof_files") or "[]")
    except (TypeError, ValueError):
        files = []
    claim["proof_files"] = files if isinstance(files, list) else []
    return claim


def _claims_for_user(conn, discord_id: str, quest_id: str | None = None) -> list[dict]:
    if quest_id:
        rows = conn.execute(
            "SELECT * FROM claims WHERE discord_id = ? AND quest_id = ? ORDER BY created_at DESC",
            (discord_id, quest_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM claims WHERE discord_id = ? ORDER BY created_at DESC",
            (discord_id,),
        ).fetchall()
    return [_claim_row(r) for r in rows]


def _claim_in_window(claim: dict, quest: dict) -> bool:
    created = _parse_iso(claim.get("created_at"))
    if not created:
        return False
    starts = _parse_iso(quest.get("starts_at"))
    ends = _parse_iso(quest.get("ends_at"))
    return (not starts or created >= starts) and (not ends or created < ends)


def _active_claim(claims: list[dict], quest: dict | None = None) -> dict | None:
    for c in claims:
        if c.get("status") in _CLAIM_BLOCKING and (
            quest is None or quest.get("once_only") or _claim_in_window(c, quest)
        ):
            return c
    return None


def _completed_in_window(claims: list[dict], quest: dict) -> bool:
    for c in claims:
        if c.get("status") not in ("approved", "rewarded"):
            continue
        if quest.get("once_only"):
            return True
        if _claim_in_window(c, quest):
            return True
    return False


def _badge_for_points(points: int) -> str:
    current = "No Badge"
    for threshold, name in sorted(QUEST_BADGE_TIERS):
        if points >= threshold:
            current = name
        else:
            break
    return current


def _progress_badge(points: int, badge: str | None) -> str:
    badge = (badge or "").strip()
    return badge if badge and badge.lower() != "no badge" else _badge_for_points(points)


def _award_quest_points(uuid: str, points: int, claim_id: str) -> dict:
    if points == 0 or not uuid:
        return {"ok": True, "points": 0}
    os.makedirs(os.path.dirname(_QUEST_PROGRESS_DB), exist_ok=True)
    conn = sqlite3.connect(_QUEST_PROGRESS_DB, timeout=10)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS quest_progress (
                player TEXT PRIMARY KEY,
                points INTEGER NOT NULL,
                badge TEXT NOT NULL,
                last_updated TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS quest_reward_grants (
                claim_id TEXT PRIMARY KEY,
                player TEXT NOT NULL,
                points INTEGER NOT NULL,
                total_points INTEGER NOT NULL,
                badge TEXT NOT NULL,
                granted_at TEXT NOT NULL
            )
            """
        )
        granted = conn.execute(
            """
            SELECT total_points, badge FROM quest_reward_grants
            WHERE claim_id = ?
            """,
            (claim_id,),
        ).fetchone()
        if granted:
            conn.commit()
            return {
                "ok": True, "points": int(granted[0]), "badge": granted[1],
                "idempotent": True,
            }
        row = conn.execute(
            "SELECT points, badge FROM quest_progress WHERE player = ?",
            (uuid,),
        ).fetchone()
        current = int(row[0]) if row else 0
        new_points = max(0, current + int(points))
        badge = _badge_for_points(new_points)
        conn.execute(
            """
            INSERT INTO quest_progress (player, points, badge, last_updated)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(player) DO UPDATE SET
                points = excluded.points,
                badge = excluded.badge,
                last_updated = excluded.last_updated
            """,
            (uuid, new_points, badge, _ISO()),
        )
        conn.execute(
            """
            INSERT INTO quest_reward_grants
            (claim_id, player, points, total_points, badge, granted_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (claim_id, uuid, int(points), new_points, badge, _ISO()),
        )
        conn.commit()
        return {"ok": True, "points": new_points, "badge": badge, "previous": current}
    finally:
        conn.close()


def _grant_rewards(claim: dict, actor: str) -> dict:
    """Grant idempotent EP, LE ticket, and quest point rewards for a claim."""
    uuid = claim["uuid"]
    discord_id = claim["discord_id"]
    base_ep = int(claim.get("base_ep") or 0)
    le_amount = int(claim.get("le_amount") or 0)
    converted = int(claim.get("converted_ep") or 0)
    q_points = int(claim["quest_points"]) if claim.get("quest_points") is not None else 1
    choice = claim.get("reward_choice") or "ep_le"
    rank = _player_rank(uuid)
    base_type = "dirty" if rank in _HR_RANKS else "clean"
    results = {"base_ep": 0, "converted_ep": 0, "le_ticket": None, "quest_points": 0}

    if base_ep > 0:
        res = admin_adjust_ep(
            uuid,
            base_ep,
            base_type,
            f"Quest reward: {claim.get('quest_title') or claim.get('quest_id')}",
            actor,
            notify=False,
            adjustment_id=f"quest-{claim['id']}-base",
        )
        if res.get("error"):
            raise QuestError(res["error"], 500)
        results["base_ep"] = base_ep
        results["base_ep_type"] = base_type

    if choice == "all_ep" and converted > 0:
        res = admin_adjust_ep(
            uuid,
            converted,
            "clean",
            f"Quest LE converted: {claim.get('quest_title') or claim.get('quest_id')}",
            actor,
            notify=False,
            adjustment_id=f"quest-{claim['id']}-converted",
        )
        if res.get("error"):
            raise QuestError(res["error"], 500)
        results["converted_ep"] = converted
    elif choice == "ep_le" and le_amount > 0:
        ticket_id = str(_uuid_mod.uuid4())
        now = _ISO()
        with db_conn(write=True) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO le_tickets
                (id, claim_id, quest_id, discord_id, uuid, username, le_amount, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    ticket_id,
                    claim["id"],
                    claim["quest_id"],
                    discord_id,
                    uuid,
                    claim.get("username") or "",
                    le_amount,
                    now,
                    now,
                ),
            )
            ticket = conn.execute(
                "SELECT id FROM le_tickets WHERE claim_id = ?",
                (claim["id"],),
            ).fetchone()
            if ticket and ticket[0] == ticket_id:
                _log(conn, actor, "le_ticket_created", ticket_id, {"claim_id": claim["id"], "le": le_amount})
        results["le_ticket"] = ticket[0] if ticket else None

    if q_points:
        qp = _award_quest_points(uuid, q_points, claim["id"])
        results["quest_points"] = q_points
        results["quest_points_total"] = qp.get("points")
        results["badge"] = qp.get("badge")

    return results


def _send_reward_notifications(claim: dict, rewards: dict) -> None:
    quest_title = claim.get("quest_title") or "Quest"
    le_amount = int(claim.get("le_amount") or 0)
    choice = claim.get("reward_choice") or "ep_le"
    if choice == "ep_le" and le_amount > 0 and rewards.get("le_ticket"):
        _send_quest_card(
            claim["discord_id"],
            "quest_le_ready",
            quest_title,
            le_amount,
            amount_label="LE to collect",
            amount_unit="LE",
            fields=[
                ("QUEST", quest_title[:40]),
                ("LE", f"{le_amount} LE"),
                ("NEXT", "Contact HR / Strat / Chief"),
            ],
            fallback_text=(
                f"Quest '{quest_title}' approved. "
                f"Contact HR/Strat/Chief for your {le_amount} LE."
            ),
        )

    total_ep = int(rewards.get("base_ep") or 0) + int(rewards.get("converted_ep") or 0)
    _send_quest_card(
        claim["discord_id"],
        "quest_approved",
        quest_title,
        total_ep,
        fields=[
            ("QUEST", quest_title[:40]),
            ("REWARD", "EP + LE" if choice == "ep_le" else "All EP"),
            ("QUEST PTS", str(rewards.get("quest_points") or 0)),
        ],
        fallback_text=f"Quest '{quest_title}' reward granted.",
    )


def _mark_claim_rewarded(claim_id: str, actor: str, rewards: dict | None = None) -> bool:
    with db_conn(write=True) as conn:
        row = conn.execute("SELECT status FROM claims WHERE id = ?", (claim_id,)).fetchone()
        if not row:
            raise QuestError("Claim not found", 404)
        if row["status"] == "rewarded":
            return False
        if row["status"] != "rewarding":
            raise QuestError("Claim is not being rewarded", 409)
        now = _ISO()
        conn.execute(
            """
            UPDATE claims SET status = 'rewarded', reward_error = NULL,
            rewarded_at = ?, updated_at = ? WHERE id = ?
            """,
            (now, now, claim_id),
        )
        details = {key: rewards[key] for key in ("base_ep", "converted_ep", "quest_points") if key in (rewards or {})}
        if rewards and rewards.get("le_ticket"):
            claim = conn.execute("SELECT le_amount FROM claims WHERE id = ?", (claim_id,)).fetchone()
            details["le"] = claim["le_amount"]
        _log(conn, actor, "claim_rewarded", claim_id, details)
    return True


def _return_claim_to_queue(claim_id: str, actor: str, error: Exception) -> None:
    with db_conn(write=True) as conn:
        conn.execute(
            """
            UPDATE claims SET status = 'pending', reward_error = ?, updated_at = ?
            WHERE id = ? AND status = 'rewarding'
            """,
            (str(error)[:500], _ISO(), claim_id),
        )
        _log(conn, actor, "claim_reward_failed", claim_id, {"error": str(error)[:500]})


def get_player_board(discord_id: str, user_roles=None, join_dates_loader=None) -> dict:
    mc_uuid, mc_username = resolve_uuid_for_user(discord_id)
    with db_conn() as conn:
        quests = _list_quest_rows(conn, include_inactive=False)
        claims = _claims_for_user(conn, discord_id) if discord_id else []
    tags, joined = _eligibility_context(quests, user_roles, mc_uuid, mc_username, join_dates_loader)
    now = _dt.now(_tz.utc)
    by_quest: dict[str, list] = {}
    for c in claims:
        by_quest.setdefault(c["quest_id"], []).append(c)

    out = []
    for q in quests:
        if not _quest_visible(q, tags, joined):
            continue
        q = _effective_quest(q, now)
        pub = _quest_public(q, now=now)
        q_claims = by_quest.get(q["id"], [])
        active = _active_claim(q_claims, q)
        completed_once = _completed_in_window(q_claims, q)
        progress = None
        if pub["verification"] == "tracked" and mc_uuid:
            progress = _progress_for_quest(q, mc_uuid, joined)
        can_claim = False
        block_reason = None
        if not mc_uuid:
            block_reason = "Link a Minecraft account first."
        elif active:
            block_reason = f"Existing claim is {active.get('status')}."
        elif completed_once:
            block_reason = "Already completed." if pub.get("once_only") else "Already claimed this window."
        elif not pub["is_open"]:
            # Pending claims stay visible/actionable for staff even after the window ends.
            block_reason = "Quest window is closed."
        else:
            if pub["verification"] == "tracked":
                can_claim = bool(progress and progress.get("complete") and pub["is_open"])
                if not can_claim and pub["is_open"]:
                    block_reason = "Progress incomplete."
            else:
                can_claim = pub["is_open"]

        out.append({
            **pub,
            "progress": progress,
            "active_claim": active,
            "completed": completed_once,
            "can_claim": can_claim,
            "block_reason": block_reason,
        })

    quest_points = 0
    badge = "No Badge"
    if mc_uuid and os.path.isfile(_QUEST_PROGRESS_DB):
        try:
            conn = sqlite3.connect(_QUEST_PROGRESS_DB, timeout=5)
            row = conn.execute(
                "SELECT points, badge FROM quest_progress WHERE player = ?",
                (mc_uuid,),
            ).fetchone()
            conn.close()
            if row:
                quest_points = int(row[0] or 0)
                badge = _progress_badge(quest_points, row[1])
        except sqlite3.Error:
            pass

    return {
        "linked": bool(mc_uuid),
        "uuid": mc_uuid,
        "username": mc_username,
        "quest_points": quest_points,
        "badge": badge,
        "cycle_ends_at": {
            cadence: _cycle_bounds(cadence, now)[1].isoformat()
            for cadence in ("weekly", "monthly")
        },
        "quests": out,
        "claims": claims,
    }


def list_player_claims(discord_id: str) -> list[dict]:
    with db_conn() as conn:
        return _claims_for_user(conn, discord_id)


def submit_claim(
    discord_id: str,
    quest_id: str,
    reward_choice: str,
    proof_url: str | None = None,
    proof_note: str | None = None,
    *,
    proof_files=None,
    user_roles=None,
    join_dates_loader=None,
) -> dict:
    reward_choice = (reward_choice or "").strip().lower()
    proof_url = (proof_url or "").strip()
    if proof_files is None:
        proof_files = []
    if not isinstance(proof_files, list) or len(proof_files) > 3:
        raise QuestError("Choose up to 3 proof images")
    if any(not isinstance(url, str) or not re.fullmatch(
        r"/uploads/[a-f0-9]{16}_[\w.-]+\.(?:png|jpe?g|gif|webp|avif|pdf)", url, re.IGNORECASE,
    ) for url in proof_files):
        raise QuestError("Invalid proof file")
    attachments = list(proof_files)
    if proof_url.startswith("/uploads/") and proof_url not in attachments:
        attachments.append(proof_url)
    if len(attachments) > 3:
        raise QuestError("Choose up to 3 proof images")
    if len(attachments) > 1 and any(url.lower().endswith(".pdf") for url in attachments):
        raise QuestError("Choose up to 3 images or one PDF")
    if reward_choice not in ("ep_le", "all_ep"):
        raise QuestError("reward_choice must be ep_le or all_ep")
    mc_uuid, mc_username = resolve_uuid_for_user(discord_id)
    if not mc_uuid:
        raise QuestError("No linked Minecraft account", 400)

    with db_conn() as conn:
        qrow = conn.execute("SELECT * FROM quests WHERE id = ?", (quest_id,)).fetchone()
        if not qrow:
            raise QuestError("Quest not found", 404)
        eligibility_quest = row_to_dict(qrow)
    tags, joined = _eligibility_context(
        [eligibility_quest], user_roles, mc_uuid, mc_username, join_dates_loader,
    )

    with db_conn(write=True) as conn:
        qrow = conn.execute("SELECT * FROM quests WHERE id = ?", (quest_id,)).fetchone()
        if not qrow:
            raise QuestError("Quest not found", 404)
        now_dt = _dt.now(_tz.utc)
        quest = _effective_quest(row_to_dict(qrow), now_dt)
        if not _quest_visible(quest, tags, joined):
            raise QuestError("Quest not found", 404)
        pub = _quest_public(quest, now=now_dt)
        existing = _claims_for_user(conn, discord_id, quest_id)
        if _active_claim(existing, quest):
            raise QuestError("You already have an open claim for this quest", 409)
        if _completed_in_window(existing, quest):
            if quest.get("once_only"):
                raise QuestError("This quest can only be completed once", 409)
            raise QuestError("Already claimed for this quest window", 409)
        if not pub["is_open"]:
            raise QuestError("Quest is not currently available", 409)
        if reward_choice == "all_ep" and not pub.get("allow_ep_alternative", True):
            raise QuestError("EP alternative is disabled for this quest", 400)

        progress = None
        if quest["verification"] == "tracked":
            progress = _progress_for_quest(quest, mc_uuid, joined)
            if not progress.get("complete"):
                raise QuestError("Quest progress is incomplete", 409)
        else:
            if not proof_url and not proof_files and not (proof_note or "").strip():
                raise QuestError("Proof is required", 400)
        for url in [proof_url] + proof_files:
            if not url.startswith("/uploads/"):
                continue
            filename = url[len("/uploads/"):]
            if not re.fullmatch(r"[a-f0-9]{16}_[\w.-]+", filename, re.IGNORECASE) or not os.path.isfile(
                os.path.join(_UPLOAD_DIR, filename)
            ):
                raise QuestError("The proof file is missing. Please upload it again.", 400)

        base_ep = int(quest.get("base_ep") or 0)
        le_amount = int(quest.get("le_amount") or 0)
        ep_per_le = _DONATION_LE_TO_EP_RATE
        converted = le_amount * ep_per_le
        claim_id = str(_uuid_mod.uuid4())
        now = now_dt.isoformat()
        _, joined_after_start = _quest_tracking_start(quest, joined)
        claim = {
            "id": claim_id,
            "quest_id": quest_id,
            "discord_id": str(discord_id),
            "uuid": mc_uuid,
            "username": mc_username or "",
            "reward_choice": reward_choice,
            "status": "pending",
            "proof_url": proof_url or None,
            "proof_files": json.dumps(proof_files) if proof_files else None,
            "proof_note": (proof_note or "").strip()[:500] or None,
            "progress_start": (progress or {}).get("start"),
            "progress_end": (progress or {}).get("end"),
            "progress_delta": (progress or {}).get("current"),
            "progress_metric_key": quest.get("metric_key") if progress else None,
            "progress_target": (progress or {}).get("target"),
            "progress_started_at": (
                (progress or {}).get("tracking_since") or (joined.isoformat() if joined_after_start else None)
                or quest.get("starts_at") or (
                    quest.get("created_at") if quest.get("cadence") == "static" else None
                )
            ) if progress else None,
            "base_ep": base_ep,
            "le_amount": le_amount,
            "ep_per_le": ep_per_le,
            "converted_ep": converted,
            "quest_points": int(quest["quest_points"]) if quest.get("quest_points") is not None else 1,
            "quest_title": quest.get("title") or "",
            "quest_cadence": quest.get("cadence") or "",
            "quest_ends_at": quest.get("ends_at"),
            "is_override": 0,
            "created_at": now,
            "updated_at": now,
            "rewarded_at": None,
        }
        conn.execute(
            """
            INSERT INTO claims (
                id, quest_id, discord_id, uuid, username, reward_choice, status,
                proof_url, proof_files, proof_note, progress_start, progress_end, progress_delta,
                progress_metric_key, progress_target, progress_started_at,
                base_ep, le_amount, ep_per_le, converted_ep, quest_points,
                quest_title, quest_cadence, quest_ends_at, is_override,
                created_at, updated_at, rewarded_at
            ) VALUES (
                :id, :quest_id, :discord_id, :uuid, :username, :reward_choice, :status,
                :proof_url, :proof_files, :proof_note, :progress_start, :progress_end, :progress_delta,
                :progress_metric_key, :progress_target, :progress_started_at,
                :base_ep, :le_amount, :ep_per_le, :converted_ep, :quest_points,
                :quest_title, :quest_cadence, :quest_ends_at, :is_override,
                :created_at, :updated_at, :rewarded_at
            )
            """,
            claim,
        )
        _log(conn, mc_username or discord_id, "claim_submitted", claim_id, {
            "quest_id": quest_id,
            "reward_choice": reward_choice,
            "status": "pending",
        })

    _send_quest_card(
        discord_id,
        "quest_claim_submitted",
        claim.get("quest_title") or "Quest",
        0,
        fields=[
            ("QUEST", (claim.get("quest_title") or "")[:40]),
            ("STATUS", "Pending review"),
        ],
        fallback_text=f"Quest proof submitted for '{claim.get('quest_title')}'.",
    )

    claim["proof_files"] = proof_files
    return {"ok": True, "claim": claim}


def _slugify(title: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (title or "quest").lower()).strip("-") or "quest"
    return base[:48]


def admin_list_quests() -> list[dict]:
    with db_conn() as conn:
        rows = _list_quest_rows(conn, include_inactive=True)
    now = _dt.now(_tz.utc)
    return [_quest_public(q, now=now) | {
        "created_by": q.get("created_by"),
        "updated_by": q.get("updated_by"),
        "created_at": q.get("created_at"),
        "updated_at": q.get("updated_at"),
        "legacy_schedule": q.get("cadence") != "static" and bool(q.get("starts_at") or q.get("ends_at")),
    } for q in rows]


def admin_reorder_quests(ordered_ids: list, actor: str) -> dict:
    if not isinstance(ordered_ids, list) or not ordered_ids or any(not isinstance(qid, str) for qid in ordered_ids):
        raise QuestError("ordered_ids must be a non-empty list of quest IDs")
    with db_conn(write=True) as conn:
        current = [row["id"] for row in _list_quest_rows(conn, include_inactive=True)]
        if len(set(ordered_ids)) != len(ordered_ids) or any(qid not in current for qid in ordered_ids):
            raise QuestError("Invalid quest order")
        order = ordered_ids + [qid for qid in current if qid not in ordered_ids]
        if order != current:
            conn.executemany("UPDATE quests SET sort_order = ? WHERE id = ?", enumerate(order))
            names = {row["id"]: row["title"] for row in _list_quest_rows(conn, include_inactive=True)}
            _log(conn, actor, "quests_reordered", None, {
                "order": order, "quest_names": [names[qid] for qid in order],
            })
    return {"ok": True, "order": order}


def admin_upsert_quest(payload: dict, actor: str, quest_id: str | None = None) -> dict:
    title = (payload.get("title") or "").strip()
    if not title:
        raise QuestError("Title is required")
    cadence = (payload.get("cadence") or "").strip().lower()
    if cadence not in _CADENCES:
        raise QuestError("cadence must be weekly, monthly or static")
    metric_key = (payload.get("metric_key") or "").strip() or None
    metric_target = payload.get("metric_target")
    verification = "tracked" if metric_key else "proof"
    if verification == "tracked":
        if metric_key not in _METRIC_COLUMNS:
            raise QuestError("metric_key is required for tracked quests")
        try:
            metric_target = int(metric_target)
        except (TypeError, ValueError):
            raise QuestError("metric_target must be an integer")
        if metric_target <= 0:
            raise QuestError("metric_target must be positive")
    else:
        metric_key = None
        metric_target = None

    def _integer(name: str, default: int) -> int:
        value = payload.get(name)
        if value is None:
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            raise QuestError(f"{name} must be an integer")

    base_ep = _integer("base_ep", 40)
    le_amount = _integer("le_amount", 4)
    ep_per_le = _DONATION_LE_TO_EP_RATE
    quest_points = _integer("quest_points", 1)
    if base_ep < 0 or le_amount < 0 or ep_per_le < 0 or quest_points < 0:
        raise QuestError("Reward values cannot be negative")
    if base_ep > 100000 or le_amount > 100000 or quest_points > 1000:
        raise QuestError("Reward values too large")

    starts_at = (payload.get("starts_at") or None) if cadence == "static" else None
    ends_at = (payload.get("ends_at") or None) if cadence == "static" else None
    if starts_at and not _parse_iso(starts_at):
        raise QuestError("Invalid starts_at")
    if ends_at and not _parse_iso(ends_at):
        raise QuestError("Invalid ends_at")
    if starts_at and ends_at and _parse_iso(starts_at) >= _parse_iso(ends_at):
        raise QuestError("ends_at must be after starts_at")

    once_only = 1 if payload.get("once_only") in (True, 1, "1", "true") or cadence == "static" else 0
    if "once_only" in payload:
        once_only = 1 if payload.get("once_only") in (True, 1, "1", "true") else 0
    allow_alt = 1 if payload.get("allow_ep_alternative", True) not in (False, 0, "0", "false") else 0
    now = _ISO()

    with db_conn(write=True) as conn:
        if quest_id:
            existing = conn.execute("SELECT * FROM quests WHERE id = ?", (quest_id,)).fetchone()
            if not existing:
                raise QuestError("Quest not found", 404)
            visible_to_ranks, joined_from, joined_to = _visibility_settings(payload, dict(existing))
            if cadence != "static" and existing["cadence"] == cadence and payload.get("clear_legacy_schedule") not in (True, 1, "1", "true"):
                starts_at = existing["starts_at"]
                ends_at = existing["ends_at"]
            qid = quest_id
            status = existing["status"]
            sort_order = existing["sort_order"]
            conn.execute(
                """
                UPDATE quests SET
                    title=?, description=?, cadence=?, tags=?, verification=?,
                    metric_key=?, metric_target=?, starts_at=?, ends_at=?, once_only=?,
                    base_ep=?, le_amount=?, ep_per_le=?, quest_points=?, allow_ep_alternative=?,
                    image_url=?, status=?, sort_order=?, updated_by=?, updated_at=?,
                    visible_to_ranks=?, joined_from=?, joined_to=?
                WHERE id=?
                """,
                (
                    title,
                    (payload.get("description") or "")[:4000],
                    cadence,
                    _dump_tags(payload.get("tags")),
                    verification,
                    metric_key,
                    metric_target,
                    starts_at,
                    ends_at,
                    once_only,
                    base_ep,
                    le_amount,
                    ep_per_le,
                    quest_points,
                    allow_alt,
                    existing["image_url"],
                    status,
                    sort_order,
                    actor,
                    now,
                    visible_to_ranks,
                    joined_from,
                    joined_to,
                    qid,
                ),
            )
            updated = conn.execute("SELECT * FROM quests WHERE id = ?", (qid,)).fetchone()
            fields = (
                "title", "description", "cadence", "tags", "verification", "metric_key", "metric_target",
                "starts_at", "ends_at", "once_only", "base_ep", "le_amount", "quest_points", "allow_ep_alternative",
                "visible_to_ranks", "joined_from", "joined_to",
            )
            def audit_value(key, value):
                if key in ("tags", "visible_to_ranks"):
                    return _loads_tags(value)
                if key in ("once_only", "allow_ep_alternative"):
                    return bool(value)
                return value

            changes = {
                key: {"before": audit_value(key, existing[key]), "after": audit_value(key, updated[key])}
                for key in fields if existing[key] != updated[key]
            }
            _log(conn, actor, "quest_updated", qid, {
                "title": title, "changes": changes or "No quest fields changed",
            })
        else:
            visible_to_ranks, joined_from, joined_to = _visibility_settings(payload, None)
            qid = _slugify(title)
            n = 1
            base = qid
            while conn.execute("SELECT 1 FROM quests WHERE id = ?", (qid,)).fetchone():
                n += 1
                qid = f"{base}-{n}"
            status = "draft"
            conn.execute(
                """
                INSERT INTO quests (
                    id, title, description, cadence, tags, verification, metric_key, metric_target,
                    starts_at, ends_at, once_only, base_ep, le_amount, ep_per_le, quest_points,
                    allow_ep_alternative, image_url, status, sort_order, created_by, updated_by,
                    created_at, updated_at, visible_to_ranks, joined_from, joined_to
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    qid,
                    title,
                    (payload.get("description") or "")[:4000],
                    cadence,
                    _dump_tags(payload.get("tags")),
                    verification,
                    metric_key,
                    metric_target,
                    starts_at,
                    ends_at,
                    once_only,
                    base_ep,
                    le_amount,
                    ep_per_le,
                    quest_points,
                    allow_alt,
                    None,
                    status,
                    conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM quests").fetchone()[0],
                    actor,
                    actor,
                    now,
                    now,
                    visible_to_ranks,
                    joined_from,
                    joined_to,
                ),
            )
            _log(conn, actor, "quest_created", qid, {"title": title, "status": status})

        row = conn.execute("SELECT * FROM quests WHERE id = ?", (qid,)).fetchone()
    return {"ok": True, "quest": _quest_public(row_to_dict(row))}


def admin_set_quest_active(quest_id: str, status: str, actor: str) -> dict:
    status = (status or "").strip().lower()
    if status not in _STATUSES:
        raise QuestError("Invalid status")
    with db_conn(write=True) as conn:
        row = conn.execute("SELECT id, status FROM quests WHERE id = ?", (quest_id,)).fetchone()
        if not row:
            raise QuestError("Quest not found", 404)
        conn.execute(
            "UPDATE quests SET status = ?, updated_by = ?, updated_at = ? WHERE id = ?",
            (status, actor, _ISO(), quest_id),
        )
        _log(conn, actor, "quest_status", quest_id, {"previous_status": row["status"], "status": status})
    return {"ok": True, "id": quest_id, "status": status}


def admin_delete_quest(quest_id: str, actor: str) -> dict:
    with db_conn(write=True) as conn:
        open_claims = conn.execute(
            "SELECT COUNT(*) FROM claims WHERE quest_id = ? AND status IN ('pending','approved','rewarding')",
            (quest_id,),
        ).fetchone()[0]
        if open_claims:
            raise QuestError("Cannot delete quest with open claims; archive it instead", 409)
        quest = conn.execute("SELECT title, status FROM quests WHERE id = ?", (quest_id,)).fetchone()
        if not quest:
            raise QuestError("Quest not found", 404)
        conn.execute("DELETE FROM quests WHERE id = ?", (quest_id,))
        _log(conn, actor, "quest_deleted", quest_id, {"title": quest["title"], "status": quest["status"]})
    return {"ok": True}


def admin_list_queue() -> dict:
    with db_conn() as conn:
        pending = [_claim_row(r) for r in conn.execute(
            "SELECT c.*, q.metric_key AS current_metric_key, q.metric_target AS current_metric_target "
            "FROM claims c LEFT JOIN quests q ON q.id = c.quest_id "
            "WHERE c.status = 'pending' ORDER BY c.created_at ASC"
        ).fetchall()]
        le_tickets = [_claim_row(r) for r in conn.execute(
            "SELECT t.*, c.quest_title, c.proof_url, c.proof_files, c.proof_note, c.is_override, c.override_note, "
            "c.progress_start, c.progress_end, c.progress_delta, c.progress_metric_key, c.progress_target, "
            "c.progress_started_at, c.created_at AS claim_created_at, "
            "q.metric_key AS current_metric_key, q.metric_target AS current_metric_target "
            "FROM le_tickets t JOIN claims c ON c.id = t.claim_id LEFT JOIN quests q ON q.id = c.quest_id "
            "WHERE t.status = 'pending' ORDER BY t.created_at ASC"
        ).fetchall()]
    for item in pending + le_tickets:
        recorded_key = item.get("progress_metric_key")
        item["progress_metric_inferred"] = bool(item.get("progress_delta") is not None and not recorded_key)
        if item["progress_metric_inferred"]:
            item["progress_metric_key"] = item.get("current_metric_key")
            item["progress_target"] = item.get("current_metric_target")
        item["progress_metric_label"] = (
            _METRIC_COLUMNS.get(item.get("progress_metric_key")) or (None, None)
        )[1]
        item.pop("current_metric_key", None)
        item.pop("current_metric_target", None)
    return {"pending_claims": pending, "le_tickets": le_tickets}


def admin_review_claim(claim_id: str, action: str, actor: str, reason: str | None = None) -> dict:
    action = (action or "").strip().lower()
    reason = str(reason or "").strip()[:300]
    if action not in ("approve", "reject"):
        raise QuestError("action must be approve or reject")
    with db_conn(write=True) as conn:
        row = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
        if not row:
            raise QuestError("Claim not found", 404)
        claim = _claim_row(row)
        if claim["status"] != "pending":
            raise QuestError("Claim is not pending", 409)
        now = _ISO()
        if action == "reject":
            if not reason:
                raise QuestError("Rejection reason is required")
            conn.execute(
                """
                UPDATE claims SET status = 'rejected', rejection_reason = ?, reviewed_by = ?,
                reviewed_at = ?, updated_at = ? WHERE id = ?
                """,
                (reason, actor, now, now, claim_id),
            )
            _log(conn, actor, "claim_rejected", claim_id, {"reason": reason})
            claim["status"] = "rejected"
            claim["rejection_reason"] = reason
            claim["reviewed_by"] = actor
            claim["reviewed_at"] = now
        else:
            conn.execute(
                """
                UPDATE claims SET status = 'rewarding', reviewed_by = ?, reviewed_at = ?,
                reward_error = NULL, updated_at = ? WHERE id = ?
                """,
                (actor, now, now, claim_id),
            )
            _log(conn, actor, "claim_approved", claim_id, {})
            claim["status"] = "rewarding"
            claim["reviewed_by"] = actor

    if action == "reject":
        _send_quest_card(
            claim["discord_id"],
            "quest_rejected",
            claim.get("quest_title") or "Quest",
            0,
            fields=[
                ("QUEST", (claim.get("quest_title") or "")[:40]),
                ("REASON", (reason or "")[:50]),
            ],
            fallback_text=f"Quest proof rejected: {reason}",
        )
        return {"ok": True, "claim": claim}

    try:
        rewards = _grant_rewards(claim, actor=actor)
        if _mark_claim_rewarded(claim_id, actor, rewards):
            _send_reward_notifications(claim, rewards)
        claim["status"] = "rewarded"
        claim["rewarded_at"] = _ISO()
    except Exception as exc:
        _return_claim_to_queue(claim_id, actor, exc)
        if isinstance(exc, QuestError):
            raise
        raise QuestError("Unable to grant quest rewards", 500) from exc
    return {"ok": True, "claim": claim, "rewards": rewards}


def admin_mark_le_paid(ticket_id: str, actor: str, note: str | None = None) -> dict:
    with db_conn(write=True) as conn:
        row = conn.execute("SELECT * FROM le_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise QuestError("LE ticket not found", 404)
        ticket = row_to_dict(row)
        if ticket["status"] != "pending":
            raise QuestError("Ticket is not pending", 409)
        now = _ISO()
        conn.execute(
            """
            UPDATE le_tickets SET status = 'paid', paid_by = ?, paid_at = ?, note = ?, updated_at = ?
            WHERE id = ?
            """,
            (actor, now, (note or "").strip()[:200] or None, now, ticket_id),
        )
        _log(conn, actor, "le_paid", ticket_id, {
            "le": ticket.get("le_amount"), "note": (note or "").strip()[:200] or None,
        })
    _send_quest_card(
        ticket["discord_id"],
        "quest_le_paid",
        ticket.get("username") or "Quest LE",
        int(ticket.get("le_amount") or 0),
        amount_label="LE paid",
        amount_unit="LE",
        fields=[
            ("LE", f"{ticket.get('le_amount')} LE"),
            ("BY", actor[:30]),
        ],
        fallback_text=f"Your {ticket.get('le_amount')} LE quest reward was marked as paid.",
    )
    return {"ok": True, "ticket_id": ticket_id}


def admin_override_grant(
    discord_id: str,
    quest_id: str,
    reward_choice: str,
    actor: str,
    note: str | None = None,
) -> dict:
    reward_choice = (reward_choice or "ep_le").strip().lower()
    if reward_choice not in ("ep_le", "all_ep"):
        raise QuestError("reward_choice must be ep_le or all_ep")
    mc_uuid, mc_username = resolve_uuid_for_user(discord_id)
    if not mc_uuid:
        raise QuestError("Player has no linked Minecraft account", 400)

    with db_conn(write=True) as conn:
        qrow = conn.execute("SELECT * FROM quests WHERE id = ?", (quest_id,)).fetchone()
        if not qrow:
            raise QuestError("Quest not found", 404)
        now_dt = _dt.now(_tz.utc)
        quest = _effective_quest(row_to_dict(qrow), now_dt)
        existing = _claims_for_user(conn, str(discord_id), quest_id)
        if _active_claim(existing):
            raise QuestError("Player already has an open claim for this quest", 409)

        base_ep = int(quest.get("base_ep") or 0)
        le_amount = int(quest.get("le_amount") or 0)
        ep_per_le = _DONATION_LE_TO_EP_RATE
        claim_id = str(_uuid_mod.uuid4())
        now = now_dt.isoformat()
        claim = {
            "id": claim_id,
            "quest_id": quest_id,
            "discord_id": str(discord_id),
            "uuid": mc_uuid,
            "username": mc_username or "",
            "reward_choice": reward_choice,
            "status": "rewarding",
            "base_ep": base_ep,
            "le_amount": le_amount,
            "ep_per_le": ep_per_le,
            "converted_ep": le_amount * ep_per_le,
            "quest_points": int(quest["quest_points"]) if quest.get("quest_points") is not None else 1,
            "quest_title": quest.get("title") or "",
            "quest_cadence": quest.get("cadence") or "",
            "quest_ends_at": quest.get("ends_at"),
            "is_override": 1,
            "override_note": (note or "").strip()[:300] or None,
            "reviewed_by": actor,
            "reviewed_at": now,
            "rewarded_at": None,
            "created_at": now,
            "updated_at": now,
        }
        conn.execute(
            """
            INSERT INTO claims (
                id, quest_id, discord_id, uuid, username, reward_choice, status,
                base_ep, le_amount, ep_per_le, converted_ep, quest_points,
                quest_title, quest_cadence, quest_ends_at, is_override, override_note,
                reviewed_by, reviewed_at, rewarded_at, created_at, updated_at
            ) VALUES (
                :id, :quest_id, :discord_id, :uuid, :username, :reward_choice, :status,
                :base_ep, :le_amount, :ep_per_le, :converted_ep, :quest_points,
                :quest_title, :quest_cadence, :quest_ends_at, :is_override, :override_note,
                :reviewed_by, :reviewed_at, :rewarded_at, :created_at, :updated_at
            )
            """,
            claim,
        )
        _log(conn, actor, "claim_override", claim_id, {
            "quest_id": quest_id,
            "discord_id": discord_id,
            "note": note,
        })

    try:
        rewards = _grant_rewards(claim, actor=actor)
        if _mark_claim_rewarded(claim_id, actor):
            _send_reward_notifications(claim, rewards)
        claim["status"] = "rewarded"
        claim["rewarded_at"] = _ISO()
    except Exception as exc:
        _return_claim_to_queue(claim_id, actor, exc)
        if isinstance(exc, QuestError):
            raise
        raise QuestError("Unable to grant quest rewards", 500) from exc
    return {"ok": True, "claim": claim, "rewards": rewards}


def admin_list_logs(limit: int = 100) -> list[dict]:
    limit = max(1, min(int(limit or 100), 500))
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM quest_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out = []
    for r in rows:
        d = row_to_dict(r)
        try:
            d["details"] = json.loads(d.get("details") or "{}")
        except (TypeError, json.JSONDecodeError):
            d["details"] = {}
        out.append(d)
    return out


_LOG_JOINS = """
    FROM quest_logs l
    LEFT JOIN le_tickets t ON l.action LIKE 'le_%' AND t.id = l.target_id
    LEFT JOIN claims c ON c.id = CASE
        WHEN l.action LIKE 'claim_%' THEN l.target_id
        WHEN l.action LIKE 'le_%' THEN t.claim_id END
    LEFT JOIN quests q ON q.id = CASE
        WHEN l.action IN ('quest_created', 'quest_updated', 'quest_status', 'quest_deleted') THEN l.target_id
        ELSE c.quest_id END
    LEFT JOIN quest_approvals a ON a.id = (
        SELECT id FROM quest_approvals
        WHERE discord_id = l.target_id AND username != '' ORDER BY rowid DESC LIMIT 1
    ) AND (l.action LIKE 'quest_permission_%' OR l.action LIKE 'quest_board_%' OR l.action LIKE 'quest_admin_%')
    LEFT JOIN claims u ON u.id = (
        SELECT id FROM claims WHERE discord_id = l.target_id AND username != '' ORDER BY rowid DESC LIMIT 1
    ) AND (l.action LIKE 'quest_permission_%' OR l.action LIKE 'quest_board_%' OR l.action LIKE 'quest_admin_%')
"""


def _quest_log_title(conn, quest_id, before_id):
    rows = conn.execute(
        "SELECT details FROM quest_logs WHERE target_id = ? AND id <= ? "
        "AND action IN ('quest_created', 'quest_updated', 'quest_status', 'quest_deleted') ORDER BY id DESC",
        (quest_id, before_id),
    ).fetchall()
    for row in rows:
        try:
            details = json.loads(row["details"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(details, dict) and details.get("title"):
            return details["title"]
    row = conn.execute("SELECT title FROM quests WHERE id = ?", (quest_id,)).fetchone()
    return row["title"] if row else None


def _display_log(conn, row, usernames):
    entry = row_to_dict(row)
    try:
        details = json.loads(entry.get("details") or "{}")
    except (TypeError, json.JSONDecodeError):
        details = {}
    if not isinstance(details, dict):
        details = {}
    entry["details"] = details
    action = entry["action"]
    display = {key: value for key, value in details.items()
               if key not in ("quest_id", "claim_id", "discord_id", "username", "quest_title", "title", "quest_names")
               and value is not None and value != ""}
    if action.startswith(("claim_", "le_")):
        entry["target_name"] = (details.get("username") or entry["_claim_username"] or entry["_ticket_username"]
                                or usernames.get(entry["_claim_discord_id"] or entry["_ticket_discord_id"])
                                or "Unknown player")
        title = details.get("quest_title") or entry["_claim_title"] or entry["_quest_title"]
        if title:
            display = {"quest": title, **display}
        if action in ("claim_rewarded", "le_ticket_created") and entry["_claim_id"]:
            submitted = conn.execute(
                "SELECT details FROM quest_logs WHERE target_id = ? AND action = 'claim_submitted' "
                "AND id < ? ORDER BY id LIMIT 1", (entry["_claim_id"], entry["id"]),
            ).fetchone()
            reviewed = conn.execute(
                "SELECT 1 FROM quest_logs WHERE target_id = ? AND action IN ('claim_approved', 'claim_override') "
                "AND id < ? LIMIT 1", (entry["_claim_id"], entry["id"]),
            ).fetchone()
            if submitted and not reviewed:
                try:
                    submission_details = json.loads(submitted["details"] or "{}")
                except (TypeError, json.JSONDecodeError):
                    submission_details = {}
                if isinstance(submission_details, dict) and submission_details.get("status") == "rewarding":
                    display["review"] = "Automatically rewarded without staff review"
        if action == "claim_rewarded" and entry["_reward_choice"]:
            display.setdefault("base_ep", entry["_base_ep"])
            display.setdefault("quest_points", entry["_quest_points"])
            if entry["_reward_choice"] == "all_ep":
                display.setdefault("converted_ep", entry["_converted_ep"])
            else:
                display.setdefault("le", entry["_le_amount"])
        if action == "le_paid" and entry["_ticket_note"]:
            display.setdefault("note", entry["_ticket_note"])
    elif action in ("quest_created", "quest_updated", "quest_status", "quest_deleted"):
        entry["target_name"] = details.get("title") or _quest_log_title(conn, entry["target_id"], entry["id"]) or "Unknown quest"
        if not display and action == "quest_deleted":
            display["quest"] = entry["target_name"]
    elif action.startswith(("quest_permission_", "quest_board_", "quest_admin_")):
        entry["target_name"] = (details.get("username") or entry["_approval_username"] or entry["_user_username"]
                                or usernames.get(entry["target_id"]) or "Unknown user")
        if action == "quest_permission_reset" and not display.get("level"):
            display["level"] = "Default"
        if action.endswith("_unbanned") and not display:
            display["access"] = "Restored"
    else:
        entry["target_name"] = "Quest board"
    if action == "quests_reordered" and isinstance(display.get("order"), list):
        display["order"] = details.get("quest_names") or [
            _quest_log_title(conn, quest_id, entry["id"]) or "Unknown quest" for quest_id in display["order"]
        ]
    entry["display_details"] = display or {"message": "No additional details were recorded."}
    for key in list(entry):
        if key.startswith("_"):
            del entry[key]
    return entry


def admin_query_logs(filters: dict) -> dict:
    try:
        page = max(1, int(filters.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    per_page = 25
    clauses = []
    values = []
    view = filters.get("view", "activity")
    if view == "activity":
        clauses.append("(l.action LIKE 'claim_%' OR l.action LIKE 'le_%')")
    elif view == "changes":
        clauses.append("(l.action LIKE 'quest_%' OR l.action = 'quests_reordered')")
    for key, column in (("actor", "l.actor"), ("target", "l.target_id")):
        value = str(filters.get(key) or "").strip()[:100]
        if value:
            if key == "target":
                clauses.append(
                    "(l.target_id LIKE ? OR l.details LIKE ? OR c.username LIKE ? OR c.quest_title LIKE ? "
                    "OR t.username LIKE ? OR q.title LIKE ? OR a.username LIKE ? OR u.username LIKE ? "
                    "OR quest_username(c.discord_id) LIKE ? OR quest_username(t.discord_id) LIKE ? "
                    "OR ((l.action LIKE 'quest_permission_%' OR l.action LIKE 'quest_board_%' OR l.action LIKE 'quest_admin_%') "
                    "AND quest_username(l.target_id) LIKE ?) "
                    "OR (l.action IN ('quest_created', 'quest_updated', 'quest_status', 'quest_deleted') "
                    "AND EXISTS (SELECT 1 FROM quest_logs history WHERE history.target_id = l.target_id "
                    "AND history.id <= l.id AND history.action IN ('quest_created', 'quest_updated', 'quest_status', 'quest_deleted') "
                    "AND history.details LIKE ?)))"
                )
                values.extend([f"%{value}%"] * 12)
            else:
                clauses.append(f"{column} LIKE ?")
                values.append(f"%{value}%")
    action = str(filters.get("action") or "").strip()
    if action:
        clauses.append("l.action = ?")
        values.append(action)
    for key, operator in (("date_from", ">="), ("date_to", "<=")):
        value = str(filters.get(key) or "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            clauses.append(f"substr(l.timestamp, 1, 10) {operator} ?")
            values.append(value)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    usernames = {}
    if isinstance(matches, dict):
        for did in matches:
            username = _mc_username(did, matches)
            if isinstance(username, str) and username:
                usernames[str(did)] = username
    with db_conn() as conn:
        conn.create_function("quest_username", 1, lambda discord_id: usernames.get(discord_id))
        total = conn.execute("SELECT COUNT(*) " + _LOG_JOINS + where, values).fetchone()[0]
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        rows = conn.execute(
            """SELECT l.*, c.id AS _claim_id, c.username AS _claim_username, c.quest_title AS _claim_title,
                c.reward_choice AS _reward_choice, c.base_ep AS _base_ep, c.converted_ep AS _converted_ep,
                c.le_amount AS _le_amount, c.quest_points AS _quest_points, c.discord_id AS _claim_discord_id,
                t.username AS _ticket_username, t.discord_id AS _ticket_discord_id,
                t.note AS _ticket_note, q.title AS _quest_title,
                a.username AS _approval_username, u.username AS _user_username """ +
            _LOG_JOINS + where + " ORDER BY l.id DESC LIMIT ? OFFSET ?",
            values + [per_page, (page - 1) * per_page],
        ).fetchall()
        logs = [_display_log(conn, row, usernames) for row in rows]
    return {"logs": logs, "page": page, "total_pages": pages, "total": total}


def admin_list_players(*, include_all: bool = False) -> list[dict]:
    member_uuids, member_usernames = _load_current_guild_members(require_guild_prefix=True)
    if not member_uuids and not member_usernames:
        return []
    rows = []
    if os.path.isfile(_QUEST_PROGRESS_DB):
        try:
            with closing(sqlite3.connect(_QUEST_PROGRESS_DB, timeout=5)) as conn:
                rows = conn.execute(
                    "SELECT player, points, badge, last_updated FROM quest_progress"
                ).fetchall()
        except sqlite3.Error:
            pass
    with db_conn() as qconn:
        claim_rows = qconn.execute(
            """SELECT uuid, username, discord_id, quest_title, quest_id, status, created_at
               FROM claims ORDER BY created_at DESC"""
        ).fetchall()
    uuid_to_discord, uuid_to_username, uuid_to_latest_username, uuid_aliases = _load_player_identity_maps(
        guild_only=False
    )
    alias_uuids = {}
    for uuid, aliases in uuid_aliases.items():
        for alias in aliases:
            alias_uuids.setdefault(alias.strip().lower(), set()).add(uuid)
    players = {}
    for player, points, badge, updated in rows:
        players[player.lower()] = {
            "uuid": player,
            "username": "",
            "discord_id": "",
            "quest_points": int(points or 0),
            "badge": _progress_badge(int(points or 0), badge),
            "claims": 0,
            "pending": 0,
            "completed": 0,
            "history": [],
            "last_updated": updated,
        }
    for row in claim_rows:
        player = players.setdefault(row["uuid"].lower(), {
            "uuid": row["uuid"], "username": "", "discord_id": "",
            "quest_points": 0, "badge": _badge_for_points(0), "claims": 0,
            "pending": 0, "completed": 0, "history": [], "last_updated": None,
        })
        player["username"] = player["username"] or row["username"] or ""
        player["discord_id"] = player["discord_id"] or row["discord_id"] or ""
        player["claims"] += 1
        player["pending"] += row["status"] in ("pending", "rewarding")
        player["completed"] += row["status"] in ("approved", "rewarded")
        if not player["last_updated"] or row["created_at"] > player["last_updated"]:
            player["last_updated"] = row["created_at"]
        if len(player["history"]) < 10:
            player["history"].append({
                "quest": row["quest_title"] or row["quest_id"],
                "status": row["status"],
                "created_at": row["created_at"],
            })
    if include_all:
        represented = set()
        for key in players:
            aliases = alias_uuids.get(key.strip(), set())
            represented.add(next(iter(aliases)) if len(aliases) == 1 else key.strip())
        for member_uuid in member_uuids:
            if member_uuid in represented:
                continue
            players.setdefault(member_uuid, {
                "uuid": member_uuid, "username": "", "discord_id": "",
                "quest_points": 0, "badge": _badge_for_points(0), "claims": 0,
                "pending": 0, "completed": 0, "history": [], "last_updated": None,
            })
        for name in member_usernames:
            if not (alias_uuids.get(name, set()) & member_uuids):
                players.setdefault(name, {
                    "uuid": name, "username": name, "discord_id": "",
                    "quest_points": 0, "badge": _badge_for_points(0), "claims": 0,
                    "pending": 0, "completed": 0, "history": [], "last_updated": None,
                })
    current_players = []
    for key, player in players.items():
        key = key.strip()
        aliases = alias_uuids.get(key, set())
        identity_uuid = next(iter(aliases)) if len(aliases) == 1 else key
        if identity_uuid not in member_uuids and (aliases or key not in member_usernames):
            continue
        player["username"] = (
            uuid_to_latest_username.get(identity_uuid)
            or uuid_to_username.get(identity_uuid)
            or player["username"]
            or (sorted(uuid_aliases.get(identity_uuid, set()), key=str.lower) or [""])[0]
        )
        player["discord_id"] = uuid_to_discord.get(identity_uuid) or player["discord_id"]
        player["aliases"] = sorted(uuid_aliases.get(identity_uuid, set()), key=str.lower)
        current_players.append(player)
    return current_players
