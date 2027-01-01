"""
cache.py - Cache computation service.
Runs on port 5002. Periodically computes bulk playtime / metrics
and exposes the results via HTTP for the routes service.

    python cache.py
"""

import json
import os
import threading
import sqlite3 as _sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from time import time, sleep
from urllib.parse import unquote, urlsplit
from flask import Flask, jsonify

from config import (
    _BASE_DIR, _ESI_BOT_DIR, _API_TRACKING_DIR, _UPLOAD_DIR,
    _QUESTS_DB,
    _safe_number, _is_player_api_off, _is_reactivation_spike,
    _get_latest_api_db, RESET_SPIKE_MIN_BY_METRIC,
    BULK_PLAYTIME_REFRESH, CACHE_PORT,
)

app = Flask(__name__)

# in-process cache

_bulk_playtime_cache = {"data": None, "json": None, "debug": None, "ts": 0}
_bulk_playtime_lock  = threading.Lock()

# Parsed playtime snapshots, keyed by (path, mtime, size). Snapshots from past
# days never change, so re-reading all of them on every refresh was pure waste.
_hours_cache = {}
_hours_cache_lock = threading.Lock()
_HOURS_CACHE_MAX = 6000

# TTL cache for non-guild player playtime lookups
_nonguild_pt_cache = {}
_nonguild_pt_lock  = threading.Lock()
_NONGUILD_PT_TTL   = 300
_nonguild_pt_slots = threading.BoundedSemaphore(2)


class _PlaytimeCacheBusy(Exception):
    pass


def _parse_int_env(name, default, minimum=0):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return max(minimum, int(default))
    try:
        return max(minimum, int(raw))
    except (TypeError, ValueError):
        return max(minimum, int(default))

def _parse_max_graids_per_day():
    return _parse_int_env("ESI_MAX_GRAIDS_PER_DAY", 10, minimum=1)

_MAX_GRAIDS_PER_DAY = _parse_max_graids_per_day()
_GRAID_EXTREME_DELTA_MULTIPLIER = _parse_int_env("ESI_GRAID_EXTREME_DELTA_MULTIPLIER", 5, minimum=2)
_GRAID_INVALID_DAY_MIN_EXTREME_USERS = _parse_int_env("ESI_GRAID_INVALID_DAY_MIN_EXTREME_USERS", 3, minimum=2)
_GRAID_EXTREME_DELTA_THRESHOLD = _MAX_GRAIDS_PER_DAY * _GRAID_EXTREME_DELTA_MULTIPLIER
_GRAID_ROLLBACK_MIN_USERS = _parse_int_env("ESI_GRAID_ROLLBACK_MIN_USERS", 2, minimum=2)
_GRAID_ROLLBACK_MATCH_PERCENT = _parse_int_env("ESI_GRAID_ROLLBACK_MATCH_PERCENT", 60, minimum=50)


# bulk computation (transplanted verbatim from server.py)

def _publish_bulk_playtime(data, debug=None):
    # The bulk endpoint serves this same snapshot until the next refresh.
    payload = app.json.response(data).get_data()
    with _bulk_playtime_lock:
        _bulk_playtime_cache.update(data=data, json=payload, debug=debug, ts=time())


def _matching_playtime_rows(conn, usernames):
    names = tuple(usernames)
    for start in range(0, len(names), 900):
        batch = names[start:start + 900]
        placeholders = ", ".join("?" for _ in batch)
        # Non-ASCII names still need Python's Unicode-aware lowercasing.
        query = (
            f"SELECT username, playtime_seconds FROM playtime WHERE LOWER(username) IN ({placeholders}) "
            "OR length(username) != length(CAST(username AS BLOB))"
        )
        yield from conn.execute(query, batch)


def _compute_bulk_playtime():
    """Crunches playtime + stat deltas for every guild member and caches the result."""
    from datetime import datetime as _dt
    from datetime import timedelta as _td
    from concurrent.futures import ThreadPoolExecutor

    _latest_db = _get_latest_api_db()
    member_rows = []
    if _latest_db:
        with closing(_sqlite3.connect(_latest_db)) as conn:
            member_rows = conn.execute(
                "SELECT username, uuid FROM player_stats WHERE UPPER(guild_prefix) = 'ESI' ORDER BY username"
            ).fetchall()

    if not member_rows:
        _publish_bulk_playtime({
            "members": {},
            "guild": {
                "dates": [], "metricDates": [], "playerCount": [],
                "wars": [], "guildRaids": [], "newMembers": [],
                "totalMembers": [], "overflowMembers": [],
            },
        })
        return

    usernames = [r[0] for r in member_rows if r[0]]
    member_uuid_map = {r[0].lower(): (r[1] or "").strip().lower() for r in member_rows if r[0]}

    # Build comprehensive UUID <-> username aliases
    uuid_to_all_names = {}
    name_to_uuid = {}
    for uname, uid in member_rows:
        if not uname:
            continue
        un_norm = uname.strip().lower()
        uid_norm = (uid or "").strip().lower()
        if uid_norm:
            uuid_to_all_names.setdefault(uid_norm, set()).add(un_norm)
            name_to_uuid[un_norm] = uid_norm

    points_db = os.path.join(_ESI_BOT_DIR, "databases", "esi_points.db")
    if os.path.exists(points_db):
        try:
            pconn = _sqlite3.connect(points_db)
            for puid, puname in pconn.execute("SELECT DISTINCT uuid, username FROM esi_points WHERE uuid IS NOT NULL").fetchall():
                if puid and puname:
                    puid_norm = str(puid).strip().lower()
                    puname_norm = str(puname).strip().lower()
                    if puid_norm in uuid_to_all_names or puname_norm in name_to_uuid:
                        target_uuid = puid_norm if puid_norm in uuid_to_all_names else name_to_uuid[puname_norm]
                        uuid_to_all_names.setdefault(target_uuid, set()).add(puname_norm)
                        name_to_uuid[puname_norm] = target_uuid
            pconn.close()
        except Exception:
            pass

    # playtime tracking
    tracking_folder = os.path.join(_ESI_BOT_DIR, "databases", "playtime_tracking")
    all_snapshots = []
    if os.path.isdir(tracking_folder):
        for day_folder_name in os.listdir(tracking_folder):
            if not day_folder_name.startswith("playtime_"):
                continue
            day_folder_path = os.path.join(tracking_folder, day_folder_name)
            if not os.path.isdir(day_folder_path):
                continue
            date_str = day_folder_name.replace("playtime_", "")
            try:
                day_dt = _dt.strptime(date_str, "%d-%m-%Y")
            except ValueError:
                continue
            for fname in os.listdir(day_folder_path):
                if not fname.endswith(".db"):
                    continue
                all_snapshots.append((day_dt, fname, os.path.join(day_folder_path, fname)))

    dates = []
    all_results = []
    if all_snapshots:
        all_snapshots.sort(key=lambda x: (x[0], x[1]))

        day_groups = {}
        for day_dt, fname, db_path in all_snapshots:
            day_key = day_dt.date()
            day_groups.setdefault(day_key, []).append((fname, db_path))

        sorted_days = sorted(day_groups.keys())[-60:]
        # Newest snapshot first, then earlier ones as fallbacks within the same day.
        daily_candidates = [
            [p for _f, p in reversed(day_groups[d])]
            for d in sorted_days
        ]
        daily_paths = [paths[0] for paths in daily_candidates]
        username_set = {u.lower() for u in usernames}
        for names in uuid_to_all_names.values():
            username_set.update(names)

        def read_all_hours(db_path):
            try:
                stat = os.stat(db_path)
                key = (db_path, stat.st_mtime_ns, stat.st_size)
            except OSError:
                key = None
            if key is not None:
                with _hours_cache_lock:
                    cached = _hours_cache.get(key)
                if cached is not None:
                    return cached
            try:
                res = {}
                with closing(_sqlite3.connect(db_path, check_same_thread=False)) as c:
                    for row in _matching_playtime_rows(c, username_set):
                        if not row[0]:
                            continue
                        r_low = row[0].lower()
                        if r_low in username_set:
                            pts = round((row[1] or 0) / 3600, 1)
                            uid = name_to_uuid.get(r_low)
                            if uid:
                                res[uid] = max(res.get(uid, 0.0), pts)
                            res[r_low] = max(res.get(r_low, 0.0), pts)
                if key is not None:
                    with _hours_cache_lock:
                        if len(_hours_cache) >= _HOURS_CACHE_MAX:
                            _hours_cache.clear()
                        _hours_cache[key] = res
                return res
            except Exception:
                return {}

        def _snapshot_has_players(result):
            """True if the snapshot returned at least one player with playtime > 0.
            An empty dict OR a dict where every value is 0 means the file is
            effectively useless and we should fall back to an earlier one."""
            if not result:
                return False
            for v in result.values():
                if v > 0:
                    return True
            return False

        def read_day(candidate_paths):
            """Try newest snapshot; if it's empty/unreadable or has no players
            with playtime, fall back to earlier snapshots of the same day."""
            if not candidate_paths:
                return {}
            newest = candidate_paths[0]
            result = read_all_hours(newest)
            if _snapshot_has_players(result):
                return result
            # Newest file may be mid-write - wait briefly and try again.
            sleep(1)
            result = read_all_hours(newest)
            if _snapshot_has_players(result):
                return result
            # Still nothing - fall back to earlier snapshots for this same day.
            for path in candidate_paths[1:]:
                result = read_all_hours(path)
                if _snapshot_has_players(result):
                    return result
            return result or {}

        with ThreadPoolExecutor(max_workers=8) as ex:
            all_results = list(zip(daily_paths, ex.map(read_day, daily_candidates)))

        dates = [d.isoformat() for d in sorted_days]

    members = {}
    for username in usernames:
        ulow = username.lower()
        muid = member_uuid_map.get(ulow)
        data = [
            result.get(muid, result.get(ulow, 0.0)) if muid else result.get(ulow, 0.0)
            for _, result in all_results
        ]
        members[ulow] = {"username": username, "uuid": muid, "data": data, "dates": dates}

    # stat deltas from api_tracking snapshots
    _STAT_COLS = [
        ("wars",             "wars"),
        ("mobs_killed",      "mobsKilled"),
        ("chests_found",     "chestsFound"),
        ("total_level",      "totalLevel"),
        ("completed_quests", "questsDone"),
        ("dungeons_total",   "dungeons"),
        ("raids_total",      "raids"),
        ("world_events",     "worldEvents"),
        ("caves",            "caves"),
    ]
    api_folder = os.path.join(_ESI_BOT_DIR, "databases", "api_tracking")
    api_snapshots = []
    metric_dates = []
    debug_members = {}
    invalid_transitions = set()
    _init_intervals = {}
    queue_totals_by_day = []
    pending_totals_by_day = []
    api_days = []
    api_day_candidates = []
    recovered_alloc_by_user = {}
    recovered_graid_days = set()
    recovered_guild_graids_by_idx = []
    metric_idx_by_day = {}
    if os.path.isdir(api_folder):
        for name in os.listdir(api_folder):
            if not name.startswith("api_"):
                continue
            path = os.path.join(api_folder, name)
            if not os.path.isdir(path):
                continue
            try:
                day_dt = _dt.strptime(name[4:], "%d-%m-%Y")
            except ValueError:
                continue
            files = sorted(f for f in os.listdir(path) if f.endswith(".db"))
            if files:
                candidate_paths = [
                    os.path.join(path, fname) for fname in reversed(files)
                ]
                api_day_candidates.append((day_dt, candidate_paths))

        api_day_candidates.sort(key=lambda x: x[0])
        api_day_candidates = api_day_candidates[-61:]

        cols_sql = ", ".join(c[0] for c in _STAT_COLS)
        metric_keys = [c[1] for c in _STAT_COLS] + ["guildRaids"]

        def read_api_day(db_path):
            try:
                c = _sqlite3.connect(db_path, check_same_thread=False)
                stats = {}
                for row in c.execute(
                    f"SELECT uuid, username, guild_prefix, {cols_sql} FROM player_stats"
                    " WHERE UPPER(guild_prefix) = 'ESI'"
                ).fetchall():
                    row_uuid = (row[0] or "").strip().lower()
                    ulow = (row[1] or "").strip().lower()
                    entry = {"guildPrefix": (row[2] or "").upper(), "uuid": row_uuid, "username": row[1]}
                    for i in range(len(_STAT_COLS)):
                        entry[_STAT_COLS[i][1]] = row[i + 3] or 0
                    if row_uuid:
                        stats[row_uuid] = entry
                        uuid_to_all_names.setdefault(row_uuid, set()).add(ulow)
                        name_to_uuid[ulow] = row_uuid
                    if ulow:
                        stats[ulow] = entry
                try:
                    for row in c.execute(
                        "SELECT username, total_graids FROM guild_raid_stats"
                    ).fetchall():
                        ulow = (row[0] or "").strip().lower()
                        uid = name_to_uuid.get(ulow)
                        if uid and uid in stats:
                            stats[uid]["guildRaids"] = row[1] or 0
                            stats[uid]["guildRaidsOffsetApplied"] = False
                        if ulow not in stats:
                            stats[ulow] = {"guildPrefix": "", "uuid": uid, "username": row[0]}
                        stats[ulow]["guildRaids"] = row[1] or 0
                        stats[ulow]["guildRaidsOffsetApplied"] = False
                except Exception:
                    pass
                # Apply guild-raid fault offsets when counters are still in the
                # old inflated range. If a counter has reset below its offset,
                # keep the raw value so new raids are not clamped to zero.
                try:
                    for row in c.execute(
                        "SELECT LOWER(username), offset FROM graid_fault_offsets"
                    ).fetchall():
                        ulow = row[0]
                        uid = name_to_uuid.get(ulow)
                        off = _safe_number(row[1])
                        for key in [uid, ulow]:
                            if not key or key not in stats or "guildRaids" not in stats[key]:
                                continue
                            total = _safe_number(stats[key]["guildRaids"])
                            if off > 0 and total > off:
                                stats[key]["guildRaids"] = max(0, total - off)
                                stats[key]["guildRaidsOffsetApplied"] = True
                            else:
                                stats[key]["guildRaids"] = max(0, total)
                                stats[key]["guildRaidsOffsetApplied"] = False
                except Exception:
                    pass
                c.close()
                return stats
            except Exception:
                return {}

        def _api_snapshot_has_usable_esi(stats):
            if not stats:
                return False
            for entry in stats.values():
                if (entry.get("guildPrefix") or "").upper() != "ESI":
                    continue
                if _is_player_api_off(entry):
                    continue
                return True
            return False

        def select_api_day_snapshot(day_entry):
            day_dt, candidate_paths = day_entry
            if not candidate_paths:
                return None

            newest_path = candidate_paths[0]
            stats = read_api_day(newest_path)
            if _api_snapshot_has_usable_esi(stats):
                return (day_dt, newest_path, stats)

            # Newest file may still be mid-write; retry once.
            sleep(1)
            stats = read_api_day(newest_path)
            if _api_snapshot_has_usable_esi(stats):
                return (day_dt, newest_path, stats)

            # Fall back to older snapshots from the same day.
            for db_path in candidate_paths[1:]:
                stats = read_api_day(db_path)
                if _api_snapshot_has_usable_esi(stats):
                    return (day_dt, db_path, stats)

            return None

        with ThreadPoolExecutor(max_workers=8) as ex:
            selected_days = list(ex.map(select_api_day_snapshot, api_day_candidates))
        selected_days = [entry for entry in selected_days if entry is not None]
        selected_days.sort(key=lambda x: x[0])

        def _snapshot_signature(stats):
            sig = {}
            for ulow, entry in (stats or {}).items():
                if (entry.get("guildPrefix") or "").upper() != "ESI":
                    continue
                sig[ulow] = tuple(
                    int(round(_safe_number(entry.get(mk))))
                    for mk in metric_keys
                )
            return sig

        # Drop stale synthetic tails: if a day appears after a multi-day gap
        # and has identical guild metrics to the last kept day, skip it.
        filtered_selected_days = []
        for day_dt, db_path, stats in selected_days:
            if filtered_selected_days:
                prev_day_dt, _prev_db_path, prev_stats = filtered_selected_days[-1]
                if (day_dt - prev_day_dt) > _td(days=1):
                    if _snapshot_signature(prev_stats) == _snapshot_signature(stats):
                        continue
            filtered_selected_days.append((day_dt, db_path, stats))
        selected_days = filtered_selected_days

        selected_by_day = {
            day_dt.date(): (db_path, stats)
            for day_dt, db_path, stats in selected_days
        }

        timeline_days = []
        if api_day_candidates:
            latest_candidate_day = api_day_candidates[-1][0].date()
            today_day = _dt.now().date()
            end_day = latest_candidate_day if latest_candidate_day > today_day else today_day
            start_day = end_day - _td(days=60)
            for offset in range(61):
                day = start_day + _td(days=offset)
                timeline_days.append(_dt(day.year, day.month, day.day))
        else:
            timeline_days = [day_dt for day_dt, _db_path, _stats in selected_days]

        for day_dt in timeline_days:
            selected = selected_by_day.get(day_dt.date())
            if selected is None:
                api_days.append((day_dt, None))
                api_snapshots.append({})
                continue
            db_path, stats = selected
            api_days.append((day_dt, db_path))
            api_snapshots.append(stats)

        metric_dates = [day_dt.date().isoformat() for day_dt, _ in api_days[1:]]
        metric_idx_by_day = {day: idx for idx, day in enumerate(metric_dates)}
        recovered_guild_graids_by_idx = [0] * len(metric_dates)

        def _load_recovered_graid_allocations(metric_day_list):
            allocations = {}
            recovered_days = set()
            if not metric_day_list:
                return allocations, recovered_days

            baseline_db = os.path.join(_ESI_BOT_DIR, "databases", "points_baseline.db")
            if not os.path.exists(baseline_db):
                return allocations, recovered_days

            rows = []
            try:
                conn = _sqlite3.connect(baseline_db, check_same_thread=False)
                c = conn.cursor()
                c.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name='recovered_graid_allocations'"
                )
                if c.fetchone():
                    rows = c.execute(
                        "SELECT username, start_day, end_day, span_days, total_graids "
                        "FROM recovered_graid_allocations"
                    ).fetchall()
                conn.close()
            except Exception:
                return allocations, recovered_days

            metric_day_set = set(metric_day_list)
            for row in rows:
                username = str(row[0] or "").strip().lower()
                if not username:
                    continue

                total_graids = max(0, int(round(_safe_number(row[4]))))
                if total_graids <= 0:
                    continue

                start_raw = str(row[1] or "").strip()
                end_raw = str(row[2] or "").strip()
                span_days = max(1, int(round(_safe_number(row[3]))))
                try:
                    start_day = _dt.strptime(start_raw, "%Y-%m-%d").date()
                    end_day = _dt.strptime(end_raw, "%Y-%m-%d").date()
                except ValueError:
                    continue
                if end_day < start_day:
                    start_day, end_day = end_day, start_day

                day_count = (end_day - start_day).days + 1
                if day_count <= 0:
                    day_count = span_days
                if day_count <= 0:
                    continue

                per_day = total_graids // day_count
                remainder = total_graids % day_count
                for i in range(day_count):
                    day = (start_day + _td(days=i)).isoformat()
                    if day not in metric_day_set:
                        continue
                    add_val = per_day + (1 if i < remainder else 0)
                    if add_val <= 0:
                        continue
                    per_user = allocations.setdefault(username, {})
                    per_user[day] = int(_safe_number(per_user.get(day, 0))) + add_val
                    recovered_days.add(day)

            return allocations, recovered_days
        def _load_gap_recovered_graid_allocations(metric_day_list, snapshots):
            allocations = {}
            recovered_days = set()
            if not metric_day_list or len(snapshots or []) < 2:
                return allocations, recovered_days

            users = set()
            for snap in (snapshots or []):
                users.update((snap or {}).keys())

            for ulow in users:
                known_points = []
                for snap_idx, snap in enumerate(snapshots):
                    entry = (snap or {}).get(ulow)
                    if not isinstance(entry, dict):
                        continue
                    if (entry.get("guildPrefix") or "").upper() != "ESI":
                        continue
                    if entry.get("guildRaids") is None:
                        continue
                    known_points.append(
                        (
                            snap_idx,
                            int(round(_safe_number(entry.get("guildRaids")))),
                            bool(entry.get("guildRaidsOffsetApplied")),
                        )
                    )
                if len(known_points) < 2:
                    continue

                for pidx in range(1, len(known_points)):
                    prev_idx, prev_total, prev_offset_mode = known_points[pidx - 1]
                    cur_idx, cur_total, cur_offset_mode = known_points[pidx]
                    if cur_idx - prev_idx <= 1:
                        continue
                    if prev_offset_mode != cur_offset_mode:
                        continue

                    delta = int(round(_safe_number(cur_total - prev_total)))
                    if delta <= 0:
                        continue

                    span_days = cur_idx - prev_idx
                    if span_days <= 0:
                        continue
                    per_day = delta // span_days
                    remainder = delta % span_days

                    for span_idx in range(span_days):
                        metric_idx = prev_idx + span_idx
                        if metric_idx < 0 or metric_idx >= len(metric_day_list):
                            continue
                        add_val = per_day + (1 if span_idx < remainder else 0)
                        if add_val <= 0:
                            continue
                        day = metric_day_list[metric_idx]
                        per_user = allocations.setdefault(ulow, {})
                        per_user[day] = int(_safe_number(per_user.get(day, 0))) + add_val
                        recovered_days.add(day)

            return allocations, recovered_days

        recovered_alloc_by_user, recovered_graid_days = _load_recovered_graid_allocations(metric_dates)
        gap_recovered_alloc_by_user, _ = _load_gap_recovered_graid_allocations(
            metric_dates,
            api_snapshots,
        )
        if gap_recovered_alloc_by_user:
            for _ulow, _day_map in gap_recovered_alloc_by_user.items():
                _merged = recovered_alloc_by_user.setdefault(_ulow, {})
                for _day, _add_val in (_day_map or {}).items():
                    _add_int = max(0, int(round(_safe_number(_add_val))))
                    if _add_int <= 0:
                        continue
                    if int(round(_safe_number(_merged.get(_day, 0)))) > 0:
                        continue
                    _merged[_day] = _add_int
                    recovered_graid_days.add(_day)

        def read_queue_total(db_path):
            if not db_path:
                return 0
            try:
                c = _sqlite3.connect(db_path, check_same_thread=False)
                row = c.execute(
                    "SELECT total_count FROM queue_stats ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
                c.close()
                if not row:
                    return 0
                return max(0, int(round(_safe_number(row[0]))))
            except Exception:
                return 0

        def read_pending_total(db_path):
            if not db_path:
                return 0
            try:
                c = _sqlite3.connect(db_path, check_same_thread=False)
                row = c.execute(
                    "SELECT COUNT(*) FROM pending_invites"
                ).fetchone()
                c.close()
                if not row:
                    return 0
                return max(0, int(round(_safe_number(row[0]))))
            except Exception:
                return 0

        with ThreadPoolExecutor(max_workers=8) as ex:
            queue_totals_by_day = list(ex.map(read_queue_total, [d[1] for d in api_days]))

        with ThreadPoolExecutor(max_workers=8) as ex:
            pending_totals_by_day = list(ex.map(read_pending_total, [d[1] for d in api_days]))

        for i in range(1, len(api_days)):
            prev_dt, cur_dt = api_days[i - 1][0], api_days[i][0]
            if (cur_dt - prev_dt) > _td(days=1):
                invalid_transitions.add(i)

        # detect intervals where a stat went from 0/None to >0 for every
        # guild member simultaneously. that pattern indicates the column was
        # just added/started being tracked rather than real activity, so the
        # corresponding deltas are skipped further down.
        _init_intervals = {mk: set() for mk in metric_keys}
        for i in range(1, len(api_snapshots)):
            prev_snap = api_snapshots[i - 1]
            cur_snap = api_snapshots[i]
            common = [
                u for u in (set(prev_snap.keys()) & set(cur_snap.keys()))
                if (cur_snap.get(u, {}).get("guildPrefix") or "").upper() == "ESI"
                and (prev_snap.get(u, {}).get("guildPrefix") or "").upper() == "ESI"
            ]
            if not common:
                continue
            for mk in metric_keys:
                all_prev_zero = True
                any_curr_positive = False
                for u in common:
                    prev_v = prev_snap[u].get(mk)
                    curr_v = cur_snap[u].get(mk)
                    prev_n = 0 if prev_v is None else _safe_number(prev_v)
                    curr_n = 0 if curr_v is None else _safe_number(curr_v)
                    if prev_n != 0:
                        all_prev_zero = False
                        break
                    if curr_n > 0:
                        any_curr_positive = True
                if all_prev_zero and any_curr_positive:
                    _init_intervals[mk].add(i)

        debug_guild_intervals = [
            {
                "timestamp": api_days[i][0].isoformat(),
                "db": os.path.basename(api_days[i][1]) if api_days[i][1] else None,
                "day": api_days[i][0].date().isoformat(),
                "guildRaidsRawDelta": 0, "guildRaidsAppliedDelta": 0,
                "warsRawDelta": 0, "warsAppliedDelta": 0,
                "skippedMissing": 0, "skippedApiGap": 0,
                "skippedApiOff": 0, "skippedOffsetSwitch": 0, "skippedReactivation": 0,
                "reactivationUsers": [],
            }
            for i in range(1, len(api_days))
        ]

        # per-member daily deltas
        for ulow in members:
            user_debug_intervals = []
            seen_non_zero = {}
            muid = members[ulow].get("uuid")
            first_user = {}
            if api_snapshots:
                first_user = (api_snapshots[0].get(muid) if muid else None) or api_snapshots[0].get(ulow, {})
            for mk in metric_keys:
                first_val = first_user.get(mk)
                seen_non_zero[mk] = first_val is not None and _safe_number(first_val) > 0

            for mk in metric_keys:
                deltas = []
                metric_seen_non_zero = seen_non_zero.get(mk, False)

                for i in range(1, len(api_snapshots)):
                    prev_snap = api_snapshots[i - 1]
                    cur_snap = api_snapshots[i]
                    prev_user = (prev_snap.get(muid) if muid else None) or prev_snap.get(ulow)
                    curr_user = (cur_snap.get(muid) if muid else None) or cur_snap.get(ulow)
                    prev_value = prev_user.get(mk) if prev_user else None
                    curr_value = curr_user.get(mk) if curr_user else None

                    raw_delta = None
                    if prev_value is not None and curr_value is not None:
                        raw_delta = _safe_number(curr_value) - _safe_number(prev_value)

                    applied = 0
                    reason = None
                    if i in invalid_transitions:
                        reason = "api_gap"
                    elif not prev_user or not curr_user or prev_value is None or curr_value is None:
                        reason = "missing_snapshot"
                    elif _is_player_api_off(prev_user) or _is_player_api_off(curr_user):
                        reason = "api_off_interval"
                    elif (
                        mk == "guildRaids"
                        and bool(prev_user.get("guildRaidsOffsetApplied"))
                        != bool(curr_user.get("guildRaidsOffsetApplied"))
                    ):
                        reason = "offset_mode_switch"
                    elif i in _init_intervals.get(mk, ()):
                        reason = "column_init"
                    elif _is_reactivation_spike(
                        prev_value, curr_value, metric_seen_non_zero,
                        metric_key=mk, prev_snapshot=prev_user, curr_snapshot=curr_user,
                    ):
                        reason = "reactivation_spike"
                    else:
                        applied = raw_delta if raw_delta is not None and raw_delta > 0 else 0
                        if applied <= 0:
                            reason = "non_positive_or_unavailable"

                    if curr_value is not None and _safe_number(curr_value) > 0:
                        metric_seen_non_zero = True

                    if mk in ("wars", "guildRaids") and i - 1 < len(debug_guild_intervals):
                        gdbg = debug_guild_intervals[i - 1]
                        if mk == "wars":
                            if raw_delta is not None and raw_delta > 0:
                                gdbg["warsRawDelta"] += int(round(raw_delta))
                            if applied > 0:
                                gdbg["warsAppliedDelta"] += int(round(applied))
                        else:
                            if raw_delta is not None and raw_delta > 0:
                                gdbg["guildRaidsRawDelta"] += int(round(raw_delta))
                            if applied > 0:
                                gdbg["guildRaidsAppliedDelta"] += int(round(applied))
                            if reason == "missing_snapshot":
                                gdbg["skippedMissing"] += 1
                            elif reason == "api_gap":
                                gdbg["skippedApiGap"] += 1
                            elif reason == "api_off_interval":
                                gdbg["skippedApiOff"] += 1
                            elif reason == "offset_mode_switch":
                                gdbg["skippedOffsetSwitch"] += 1
                            elif reason == "reactivation_spike":
                                gdbg["skippedReactivation"] += 1
                                if raw_delta is not None and raw_delta > 0 and len(gdbg["reactivationUsers"]) < 20:
                                    gdbg["reactivationUsers"].append({
                                        "username": members[ulow]["username"],
                                        "rawDelta": int(round(raw_delta)),
                                        "prev": int(round(_safe_number(prev_value))),
                                        "curr": int(round(_safe_number(curr_value))),
                                    })

                    if mk == "guildRaids":
                        if (
                            raw_delta not in (None, 0)
                            or reason in ("missing_snapshot", "api_gap", "api_off_interval", "reactivation_spike")
                        ):
                            user_debug_intervals.append({
                                "timestamp": api_days[i][0].isoformat() if i < len(api_days) else None,
                                "db": os.path.basename(api_days[i][1]) if i < len(api_days) and api_days[i][1] else None,
                                "day": api_days[i][0].date().isoformat() if i < len(api_days) else None,
                                "metric": "guildRaids",
                                "prev": None if prev_value is None else int(round(_safe_number(prev_value))),
                                "curr": None if curr_value is None else int(round(_safe_number(curr_value))),
                                "rawDelta": None if raw_delta is None else int(round(raw_delta)),
                                "appliedDelta": int(round(applied)),
                                "reason": reason or "applied",
                            })

                    deltas.append(int(round(applied)) if applied > 0 else 0)

                seen_non_zero[mk] = metric_seen_non_zero
                members[ulow][mk] = deltas

            members[ulow]["metricDates"] = metric_dates
            if user_debug_intervals:
                debug_members[ulow] = {
                    "username": members[ulow]["username"],
                    "guildRaids": user_debug_intervals[-300:],
                }
        for rec_ulow, day_map in recovered_alloc_by_user.items():
            member = members.get(rec_ulow)
            if not isinstance(member, dict):
                continue
            member_graids = member.get("guildRaids")
            if not isinstance(member_graids, list):
                continue

            recovered_days_for_member = set(member.get("guildRaidRecoveredDays") or [])
            for day, add_val in (day_map or {}).items():
                idx = metric_idx_by_day.get(day)
                if idx is None or idx >= len(member_graids):
                    continue
                add_int = max(0, int(round(_safe_number(add_val))))
                if add_int <= 0:
                    continue
                member_graids[idx] = int(round(_safe_number(member_graids[idx]))) + add_int
                if idx < len(recovered_guild_graids_by_idx):
                    recovered_guild_graids_by_idx[idx] += add_int
                recovered_days_for_member.add(day)

            if recovered_days_for_member:
                member["guildRaidRecoveredDays"] = sorted(recovered_days_for_member)
        recovered_graid_days = {
            day for day, idx in metric_idx_by_day.items()
            if idx < len(recovered_guild_graids_by_idx)
            and recovered_guild_graids_by_idx[idx] > 0
        }

    # guild-wide totals
    num_pt_days = len(dates)
    sample_mk = next((m.get("wars", []) for m in members.values() if m.get("wars")), [])
    num_mk_days = len(sample_mk)

    player_count = [0] * num_pt_days
    for m in members.values():
        for i, v in enumerate(m.get("data", [])):
            if v > 0 and i < num_pt_days:
                player_count[i] += 1

    guild_wars = [0] * num_mk_days
    guild_raids = [0] * num_mk_days
    tracked_guild_prefix = "ESI"
    debug_guild_intervals = []
    debug_guild_interval_by_day_idx = {}
    invalid_graid_day_indexes = set()
    invalid_graid_users_by_idx = {}
    daily_graid_raw_deltas_by_idx = {}
    daily_graid_applied_deltas_by_idx = {}
    if api_snapshots and num_mk_days:
        guild_seen_non_zero = {}
        first_snap = api_snapshots[0]
        for ulow, snap in first_snap.items():
            if (snap.get("guildPrefix") or "").upper() != tracked_guild_prefix:
                continue
            guild_seen_non_zero[ulow] = {
                "wars": _safe_number(snap.get("wars")) > 0,
                "guildRaids": snap.get("guildRaids") is not None and _safe_number(snap.get("guildRaids")) > 0,
            }

        for i in range(1, len(api_snapshots)):
            day_idx = i - 1
            if day_idx >= num_mk_days:
                break
            prev_snap = api_snapshots[i - 1]
            cur_snap = api_snapshots[i]
            day_ts = api_days[i][0] if i < len(api_days) else None
            day_db = api_days[i][1] if i < len(api_days) else None
            wars_init = i in _init_intervals.get("wars", ())
            graids_init = i in _init_intervals.get("guildRaids", ())

            interval_debug = {
                "timestamp": day_ts.isoformat() if day_ts else None,
                "db": os.path.basename(day_db) if day_db else None,
                "day": day_ts.date().isoformat() if day_ts else None,
                "guildRaidsRawDelta": 0, "guildRaidsAppliedDelta": 0,
                "warsRawDelta": 0, "warsAppliedDelta": 0,
                "skippedMissing": 0, "skippedApiGap": 0,
                "skippedApiOff": 0, "skippedOffsetSwitch": 0, "skippedReactivation": 0,
                "graidExtremeUsers": 0,
                "graidExtremeRawDelta": 0,
                "invalidatedOutageSpike": False,
                "invalidatedRollbackSpike": False,
                "reactivationUsers": [],
            }
            graid_raw_by_user = {}
            graid_applied_by_user = {}
            graid_extreme_users = set()
            seen_users = set()

            if i in invalid_transitions:
                interval_debug["skippedApiGap"] = len(set(prev_snap.keys()) & set(cur_snap.keys()))
                debug_guild_intervals.append(interval_debug)
                debug_guild_interval_by_day_idx[day_idx] = interval_debug
                continue

            for ulow in (set(prev_snap.keys()) & set(cur_snap.keys())):
                prev_user = prev_snap.get(ulow) or {}
                cur_user = cur_snap.get(ulow) or {}

                if (prev_user.get("guildPrefix") or "").upper() != tracked_guild_prefix:
                    continue
                if (cur_user.get("guildPrefix") or "").upper() != tracked_guild_prefix:
                    continue

                identity = cur_user.get("uuid") or prev_user.get("uuid") or ulow
                if identity in seen_users:
                    continue
                seen_users.add(identity)

                state = guild_seen_non_zero.setdefault(identity, {
                    "wars": _safe_number(prev_user.get("wars")) > 0,
                    "guildRaids": prev_user.get("guildRaids") is not None and _safe_number(prev_user.get("guildRaids")) > 0,
                })

                if _is_player_api_off(prev_user) or _is_player_api_off(cur_user):
                    interval_debug["skippedApiOff"] += 1
                    if _safe_number(cur_user.get("wars")) > 0:
                        state["wars"] = True
                    if cur_user.get("guildRaids") is not None and _safe_number(cur_user.get("guildRaids")) > 0:
                        state["guildRaids"] = True
                    continue

                if not wars_init:
                    prev_wars = prev_user.get("wars")
                    curr_wars = cur_user.get("wars")
                    raw_wars = None if prev_wars is None or curr_wars is None else _safe_number(curr_wars) - _safe_number(prev_wars)
                    if raw_wars is None:
                        interval_debug["skippedMissing"] += 1
                    else:
                        if raw_wars > 0:
                            interval_debug["warsRawDelta"] += int(round(raw_wars))
                        if _is_reactivation_spike(
                            prev_wars, curr_wars, state.get("wars", False),
                            metric_key="wars", prev_snapshot=prev_user, curr_snapshot=cur_user,
                        ):
                            interval_debug["skippedReactivation"] += 1
                        else:
                            applied_wars = raw_wars if raw_wars > 0 else 0
                            if applied_wars > 0:
                                guild_wars[day_idx] += int(round(applied_wars))
                                interval_debug["warsAppliedDelta"] += int(round(applied_wars))

                if not graids_init:
                    prev_graids = prev_user.get("guildRaids")
                    curr_graids = cur_user.get("guildRaids")
                    raw_graids = None if prev_graids is None or curr_graids is None else _safe_number(curr_graids) - _safe_number(prev_graids)
                    offset_mode_switched = (
                        bool(prev_user.get("guildRaidsOffsetApplied"))
                        != bool(cur_user.get("guildRaidsOffsetApplied"))
                    )
                    if raw_graids is None:
                        interval_debug["skippedMissing"] += 1
                    elif offset_mode_switched:
                        interval_debug["skippedOffsetSwitch"] += 1
                    else:
                        if _is_reactivation_spike(
                            prev_graids, curr_graids, state.get("guildRaids", False),
                            metric_key="guildRaids", prev_snapshot=prev_user, curr_snapshot=cur_user,
                        ):
                            interval_debug["skippedReactivation"] += 1
                            if raw_graids > 0 and len(interval_debug["reactivationUsers"]) < 20:
                                interval_debug["reactivationUsers"].append({
                                    "username": cur_user.get("username") or ulow,
                                    "rawDelta": int(round(raw_graids)),
                                    "prev": int(round(_safe_number(prev_graids))),
                                    "curr": int(round(_safe_number(curr_graids))),
                                })
                        else:
                            graid_raw_by_user[identity] = int(round(raw_graids))
                            if raw_graids > 0:
                                _raw_graids_i = int(round(raw_graids))
                                interval_debug["guildRaidsRawDelta"] += _raw_graids_i
                                if _raw_graids_i >= _GRAID_EXTREME_DELTA_THRESHOLD:
                                    interval_debug["graidExtremeUsers"] += 1
                                    interval_debug["graidExtremeRawDelta"] += _raw_graids_i
                                    graid_extreme_users.add(identity)
                            applied_graids = raw_graids if raw_graids > 0 else 0
                            if applied_graids > 0:
                                graid_applied_by_user[identity] = int(round(applied_graids))
                                guild_raids[day_idx] += int(round(applied_graids))
                                interval_debug["guildRaidsAppliedDelta"] += int(round(applied_graids))

                if _safe_number(cur_user.get("wars")) > 0:
                    state["wars"] = True
                if cur_user.get("guildRaids") is not None and _safe_number(cur_user.get("guildRaids")) > 0:
                    state["guildRaids"] = True
            is_recovered_day = (
                day_idx < len(metric_dates)
                and metric_dates[day_idx] in recovered_graid_days
            )
            if (
                not is_recovered_day
                and interval_debug.get("graidExtremeUsers", 0) >= _GRAID_INVALID_DAY_MIN_EXTREME_USERS
                and interval_debug.get("guildRaidsRawDelta", 0) >= _GRAID_EXTREME_DELTA_THRESHOLD
            ):
                interval_debug["invalidatedOutageSpike"] = True
                interval_debug["guildRaidsAppliedDeltaBeforeInvalidation"] = int(
                    interval_debug.get("guildRaidsAppliedDelta", 0) or 0
                )
                interval_debug["guildRaidsAppliedDelta"] = 0
                invalid_graid_day_indexes.add(day_idx)
                invalid_graid_users_by_idx[day_idx] = graid_extreme_users

            debug_guild_intervals.append(interval_debug)
            debug_guild_interval_by_day_idx[day_idx] = interval_debug
            daily_graid_raw_deltas_by_idx[day_idx] = graid_raw_by_user
            daily_graid_applied_deltas_by_idx[day_idx] = graid_applied_by_user
    if daily_graid_raw_deltas_by_idx:
        for day_idx in sorted(daily_graid_raw_deltas_by_idx.keys()):
            if day_idx in invalid_graid_day_indexes:
                continue
            if day_idx + 1 not in daily_graid_raw_deltas_by_idx:
                continue
            is_recovered_day = (
                day_idx < len(metric_dates)
                and metric_dates[day_idx] in recovered_graid_days
            )
            if is_recovered_day:
                continue
            curr_deltas = daily_graid_raw_deltas_by_idx.get(day_idx) or {}
            next_deltas = daily_graid_raw_deltas_by_idx.get(day_idx + 1) or {}
            rollback_users = 0
            rollback_user_ids = set()
            rollback_spike_sum = 0
            rollback_drop_sum = 0
            for ulow, curr_raw in curr_deltas.items():
                if curr_raw <= 0:
                    continue
                next_raw = int(_safe_number(next_deltas.get(ulow, 0)))
                if next_raw >= 0:
                    continue
                min_required_drop = int(round(curr_raw * (_GRAID_ROLLBACK_MATCH_PERCENT / 100.0)))
                if abs(next_raw) < max(1, min_required_drop):
                    continue
                rollback_users += 1
                rollback_user_ids.add(ulow)
                rollback_spike_sum += curr_raw
                rollback_drop_sum += abs(next_raw)
            min_total_drop = int(round(rollback_spike_sum * (_GRAID_ROLLBACK_MATCH_PERCENT / 100.0)))
            if (
                rollback_users >= _GRAID_ROLLBACK_MIN_USERS
                and rollback_spike_sum >= _GRAID_EXTREME_DELTA_THRESHOLD
                and rollback_drop_sum >= max(1, min_total_drop)
            ):
                invalid_graid_day_indexes.add(day_idx)
                invalid_graid_users_by_idx[day_idx] = rollback_user_ids
                dbg = debug_guild_interval_by_day_idx.get(day_idx)
                if isinstance(dbg, dict):
                    dbg["invalidatedRollbackSpike"] = True
                    dbg["rollbackUsers"] = int(rollback_users)
                    dbg["rollbackSpikeRawDelta"] = int(rollback_spike_sum)
                    dbg["rollbackDropRawDelta"] = int(rollback_drop_sum)
    if recovered_guild_graids_by_idx and guild_raids:
        for idx, add_val in enumerate(recovered_guild_graids_by_idx):
            if idx >= len(guild_raids):
                break
            add_int = max(0, int(round(_safe_number(add_val))))
            if add_int > 0:
                guild_raids[idx] += add_int

    if recovered_graid_days and invalid_graid_day_indexes:
        recovered_graid_day_indexes = {
            idx for idx, day in enumerate(metric_dates)
            if day in recovered_graid_days
        }
        if recovered_graid_day_indexes:
            invalid_graid_day_indexes = {
                idx for idx in invalid_graid_day_indexes
                if idx not in recovered_graid_day_indexes
            }
    invalid_graid_days = []
    graid_dynamic_offsets = {}
    invalid_graid_user_days = {}
    removed_graids_by_idx = {}
    if invalid_graid_day_indexes:
        for _idx in sorted(invalid_graid_day_indexes):
            _invalid_users = invalid_graid_users_by_idx.get(_idx, set())
            if _idx < len(metric_dates):
                _day = metric_dates[_idx]
                invalid_graid_days.append(_day)
                for _identity in _invalid_users:
                    invalid_graid_user_days.setdefault(_identity, set()).add(_day)
            if _idx < len(guild_raids):
                _applied = daily_graid_applied_deltas_by_idx.get(_idx, {})
                guild_raids[_idx] = max(0, guild_raids[_idx] - sum(
                    _applied.get(_identity, 0) for _identity in _invalid_users
                ))
                _dbg = debug_guild_interval_by_day_idx.get(_idx)
                if isinstance(_dbg, dict):
                    _dbg["guildRaidsAppliedDelta"] = guild_raids[_idx]
            for _ulow, _member in members.items():
                if (_member.get("uuid") or _ulow) not in _invalid_users:
                    continue
                _vals = _member.get("guildRaids")
                if not isinstance(_vals, list) or _idx >= len(_vals):
                    continue
                _removed = max(0, int(_safe_number(_vals[_idx])))
                if _removed <= 0:
                    continue
                _identity = _member.get("uuid") or _ulow
                removed_graids_by_idx.setdefault(_idx, {})[_identity] = _removed
                _vals[_idx] = 0
        _offsets_by_identity = {}
        for _idx in sorted(daily_graid_raw_deltas_by_idx):
            for _identity, _delta in daily_graid_raw_deltas_by_idx[_idx].items():
                if _delta < 0 and _identity in _offsets_by_identity:
                    _offsets_by_identity[_identity] = max(0, _offsets_by_identity[_identity] + _delta)
            for _identity, _removed in removed_graids_by_idx.get(_idx, {}).items():
                _offsets_by_identity[_identity] = _offsets_by_identity.get(_identity, 0) + _removed
        for _ulow, _member in members.items():
            _offset = _offsets_by_identity.get(_member.get("uuid") or _ulow, 0)
            if _offset > 0:
                graid_dynamic_offsets[_ulow] = _offset
        if invalid_graid_user_days:
            for _ulow, _entry in debug_members.items():
                _member = members.get(_ulow) or {}
                _invalid_days = invalid_graid_user_days.get(_member.get("uuid") or _ulow, set())
                _events = (_entry or {}).get("guildRaids", [])
                if not isinstance(_events, list):
                    continue
                for _ev in _events:
                    if not isinstance(_ev, dict):
                        continue
                    if _ev.get("day") in _invalid_days and int(_safe_number(_ev.get("appliedDelta", 0))) > 0:
                        _ev["appliedDelta"] = 0
                        _ev["reason"] = "invalid_day_spike"

    for _ulow, _member in members.items():
        _member["guildRaidDynamicOffset"] = int(graid_dynamic_offsets.get(_ulow, 0))

    # Guild raid counters are typically aggregated per participant
    guild_raids_pre_norm = list(guild_raids)
    normalized_guild_raids = []
    for v in guild_raids:
        raw_val = max(0, int(v))
        if raw_val == 0:
            normalized_guild_raids.append(0)
            continue
        normalized_guild_raids.append((raw_val + 3) // 4)
    guild_raids = normalized_guild_raids

    for _m in members.values():
        _mr = _m.get("guildRaids", [])
        _recovered_days = set(_m.get("guildRaidRecoveredDays") or [])
        for _di in range(min(len(_mr), len(guild_raids))):
            if _di < len(metric_dates) and metric_dates[_di] in _recovered_days:
                continue
            if _mr[_di] > guild_raids_pre_norm[_di]:
                _mr[_di] = 0

    total_members = [0] * num_mk_days
    overflow_members = [0] * num_mk_days
    if api_snapshots and num_mk_days:
        for i in range(1, len(api_snapshots)):
            day_idx = i - 1
            if day_idx >= num_mk_days:
                break
            seen_esi_members = set()
            for snap in api_snapshots[i].values():
                if (snap.get("guildPrefix") or "").upper() != "ESI":
                    continue
                pid = snap.get("uuid") or (snap.get("username") or "").lower()
                if pid:
                    seen_esi_members.add(pid)
            guild_total = len(seen_esi_members)
            queue_total = queue_totals_by_day[i] if i < len(queue_totals_by_day) else 0
            pending_total = pending_totals_by_day[i] if i < len(pending_totals_by_day) else 0
            pending_total = max(0, int(round(_safe_number(pending_total))))
            total_members[day_idx] = guild_total + pending_total
            overflow_members[day_idx] = guild_total + max(0, int(round(_safe_number(queue_total))))
    if total_members:
        for i in range(1, len(total_members)):
            if total_members[i] <= 0 and total_members[i - 1] > 0:
                total_members[i] = total_members[i - 1]

    new_members = [0] * num_mk_days
    if os.path.isdir(os.path.join(_ESI_BOT_DIR, "databases", "api_tracking")):
        try:
            for idx in range(1, len(api_snapshots)):
                if idx - 1 >= num_mk_days:
                    break
                prev_snap = api_snapshots[idx - 1] or {}
                cur_snap = api_snapshots[idx] or {}
                if not prev_snap or not cur_snap:
                    new_members[idx - 1] = 0
                    continue
                prev_users = {
                    (snap.get("uuid") or (snap.get("username") or "").lower())
                    for snap in prev_snap.values()
                    if (snap.get("guildPrefix") or "").upper() == "ESI"
                    and (snap.get("uuid") or snap.get("username"))
                }
                cur_users = {
                    (snap.get("uuid") or (snap.get("username") or "").lower())
                    for snap in cur_snap.values()
                    if (snap.get("guildPrefix") or "").upper() == "ESI"
                    and (snap.get("uuid") or snap.get("username"))
                }
                new_members[idx - 1] = len(cur_users - prev_users)
        except Exception:
            pass

    guild_data = {
        "dates":        dates,
        "metricDates":  metric_dates,
        "playerCount":  player_count,
        "wars":         guild_wars,
        "guildRaids":   guild_raids,
        "invalidGuildRaidDays": invalid_graid_days,
        "recoveredGuildRaidDays": sorted(recovered_graid_days),
        "newMembers":   new_members,
        "totalMembers": total_members,
        "overflowMembers": overflow_members,
    }

    debug = {
        "rules": {
            "resetSpikeThresholds": RESET_SPIKE_MIN_BY_METRIC,
            "graidInvalidDayRule": {
                "maxGraidsPerDay": _MAX_GRAIDS_PER_DAY,
                "extremeDeltaThreshold": _GRAID_EXTREME_DELTA_THRESHOLD,
                "minExtremeUsersForInvalidDay": _GRAID_INVALID_DAY_MIN_EXTREME_USERS,
            },
        },
        "members": debug_members,
        "guild": {
            "invalidGuildRaidDays": list(invalid_graid_days),
            "intervals": [
                row for row in debug_guild_intervals
                if (
                    row.get("guildRaidsRawDelta", 0) > 0
                    or row.get("guildRaidsAppliedDelta", 0) > 0
                    or row.get("skippedMissing", 0) > 0
                    or row.get("skippedApiGap", 0) > 0
                    or row.get("skippedApiOff", 0) > 0
                    or row.get("skippedOffsetSwitch", 0) > 0
                    or row.get("skippedReactivation", 0) > 0
                )
            ],
            "dailyGuildRaids": [
                {"date": metric_dates[i], "value": int(guild_raids[i])}
                for i in range(min(len(metric_dates), len(guild_raids)))
            ],
        },
    }
    _publish_bulk_playtime({"members": members, "guild": guild_data}, debug)


# background threads

def _bulk_playtime_loop():
    """Re-crunches bulk playtime every BULK_PLAYTIME_REFRESH seconds."""
    _warm_cache()
    while True:
        threading.Event().wait(BULK_PLAYTIME_REFRESH)
        started = time()
        try:
            _compute_bulk_playtime()
            # The duration matters: a pass longer than the refresh interval
            # means the service never idles.
            print(
                f"Bulk playtime cache refreshed in {time() - started:.1f}s",
                flush=True,
            )
        except Exception as e:
            print(
                f"Bulk playtime refresh failed after {time() - started:.1f}s: {e}",
                flush=True,
            )


_UPLOAD_MAX_AGE = 3600
_QUEST_PROOF_RETENTION = 2 * 24 * 60 * 60


def _cleanup_orphaned_uploads():
    """Remove old uploads that are no longer needed by quest claims."""
    now = time()
    try:
        db_uri = Path(_QUESTS_DB).resolve().as_uri() + "?mode=rw"
        with closing(_sqlite3.connect(db_uri, uri=True, timeout=15)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            claims = conn.execute(
                """
                SELECT c.proof_url, c.proof_files, c.status, c.reviewed_at,
                       EXISTS (SELECT 1 FROM le_tickets t
                               WHERE t.claim_id = c.id AND t.status != 'paid')
                FROM claims c WHERE c.proof_url IS NOT NULL OR c.proof_files IS NOT NULL
                """
            ).fetchall()
            protected = set()
            for proof_url, proof_files, status, reviewed_at, has_unpaid_ticket in claims:
                try:
                    reviewed = datetime.fromisoformat((reviewed_at or "").replace("Z", "+00:00"))
                    if reviewed.tzinfo is None:
                        reviewed = reviewed.replace(tzinfo=timezone.utc)
                    retained = now - reviewed.timestamp() < _QUEST_PROOF_RETENTION
                except (ValueError, OverflowError, OSError):
                    retained = True
                if status != "rewarded" or has_unpaid_ticket or retained:
                    files = json.loads(proof_files or "[]")
                    if not isinstance(files, list):
                        raise ValueError("Invalid quest proof files")
                    for url in [proof_url] + files:
                        if not isinstance(url, str):
                            continue
                        try:
                            path = unquote(urlsplit(url).path)
                        except ValueError:
                            continue
                        if path.startswith("/uploads/"):
                            protected.add(path[len("/uploads/"):])
            for name in os.listdir(_UPLOAD_DIR):
                path = os.path.join(_UPLOAD_DIR, name)
                if name in protected:
                    continue
                try:
                    if os.path.isfile(path) and now - os.path.getmtime(path) > _UPLOAD_MAX_AGE:
                        os.unlink(path)
                except OSError:
                    pass
    except (OSError, ValueError, _sqlite3.Error) as exc:
        print(f"Upload cleanup skipped: {exc}", flush=True)


def _upload_cleanup_loop():
    """Purge orphaned uploads every 10 minutes."""
    while True:
        threading.Event().wait(600)
        _cleanup_orphaned_uploads()


# HTTP endpoints (consumed by routes.py)

@app.route("/cache/status")
def cache_status():
    with _bulk_playtime_lock:
        ts = _bulk_playtime_cache["ts"]
    return jsonify({
        "ok": True,
        "cache_age": time() - ts if ts else None,
        "cache_ts": ts,
    })


@app.route("/cache/activity")
def cache_activity():
    with _bulk_playtime_lock:
        payload = _bulk_playtime_cache["json"]
    if payload is not None:
        return app.response_class(payload, mimetype="application/json")
    return jsonify({"members": {}, "guild": {}})


@app.route("/cache/activity/debug")
def cache_activity_debug():
    with _bulk_playtime_lock:
        debug = _bulk_playtime_cache["debug"]
    if debug:
        return jsonify(debug)
    return jsonify({})


def _playtime_lookup_query(ulow):
    # Prefix ranges let SQLite use the existing case-sensitive username index.
    prefixes = [""]
    for char in ulow[:3]:
        variants = (char, char.upper()) if "a" <= char <= "z" else (char,)
        prefixes = [prefix + variant for prefix in prefixes for variant in variants]
    ranges = " OR ".join("(username >= ? AND username < ?)" for _ in prefixes)
    params = [ulow]
    for prefix in prefixes:
        params.extend((prefix, prefix + "\U0010ffff"))
    return (
        f"SELECT playtime_seconds FROM playtime WHERE LOWER(username) = ? AND ({ranges}) ORDER BY rowid LIMIT 1",
        params,
    )


def _read_nonguild_playtime(ulow):
    with _nonguild_pt_lock:
        cached = _nonguild_pt_cache.get(ulow)
        if cached and time() - cached[0] < _NONGUILD_PT_TTL:
            return cached[1]

    if not _nonguild_pt_slots.acquire(blocking=False):
        raise _PlaytimeCacheBusy
    try:
        return _scan_nonguild_playtime(ulow)
    finally:
        _nonguild_pt_slots.release()


def _scan_nonguild_playtime(ulow):
    """Read playtime history for a non-guild player from the raw playtime databases."""
    from datetime import datetime as _dt
    from concurrent.futures import ThreadPoolExecutor

    tracking_folder = os.path.join(_ESI_BOT_DIR, "databases", "playtime_tracking")
    if not os.path.isdir(tracking_folder):
        return None

    day_entries = []
    for name in os.listdir(tracking_folder):
        if not name.startswith("playtime_"):
            continue
        path = os.path.join(tracking_folder, name)
        if not os.path.isdir(path):
            continue
        date_str = name.replace("playtime_", "")
        try:
            day_dt = _dt.strptime(date_str, "%d-%m-%Y")
        except ValueError:
            continue
        files = sorted(f for f in os.listdir(path) if f.endswith(".db"))
        if files:
            day_entries.append((day_dt, os.path.join(path, files[-1])))

    if not day_entries:
        return None

    day_entries.sort(key=lambda x: x[0])
    day_entries = day_entries[-60:]
    query, params = _playtime_lookup_query(ulow)

    def read_single(db_path):
        try:
            with closing(_sqlite3.connect(db_path, check_same_thread=False)) as c:
                row = c.execute(query, params).fetchone()
            return round(row[0] / 3600, 1) if row else 0.0
        except Exception:
            return 0.0

    with ThreadPoolExecutor(max_workers=4) as ex:
        data = list(ex.map(read_single, [db for _, db in day_entries]))

    dates = [d.date().isoformat() for d, _ in day_entries]
    has_data = any(v > 0 for v in data)
    result = {"username": ulow, "data": data, "dates": dates} if has_data else None

    with _nonguild_pt_lock:
        now = time()
        _nonguild_pt_cache[ulow] = (now, result)
        if len(_nonguild_pt_cache) > 500:
            cutoff = now - _NONGUILD_PT_TTL * 2
            stale = [k for k, v in _nonguild_pt_cache.items() if v[0] < cutoff]
            for k in stale:
                del _nonguild_pt_cache[k]

    return result


@app.route("/cache/activity/member/<username>")
def cache_activity_member(username):
    ulow = (username or "").strip().lower()
    with _bulk_playtime_lock:
        bulk = _bulk_playtime_cache.get("data") or {}
    members = bulk.get("members") or {}
    if ulow in members:
        return jsonify(members[ulow])
    
    # Check if requested by UUID
    for m in members.values():
        if (m.get("uuid") or "").lower() == ulow:
            return jsonify(m)
            
    # Check if requested by an old username alias
    points_db = os.path.join(_ESI_BOT_DIR, "databases", "esi_points.db")
    if os.path.exists(points_db):
        try:
            conn = _sqlite3.connect(points_db)
            row = conn.execute("SELECT uuid FROM esi_points WHERE LOWER(username) = ? LIMIT 1", (ulow,)).fetchone()
            conn.close()
            if row and row[0]:
                target_uuid = str(row[0]).strip().lower()
                for m in members.values():
                    if (m.get("uuid") or "").lower() == target_uuid:
                        return jsonify(m)
        except Exception:
            pass

    # Fallback: read playtime from raw databases for non-guild players
    try:
        result = _read_nonguild_playtime(ulow)
    except _PlaytimeCacheBusy:
        response = jsonify({"error": "Activity data is busy. Please try again."})
        response.status_code = 503
        response.headers["Retry-After"] = "5"
        response.headers["Cache-Control"] = "no-store"
        return response
    if result:
        return jsonify(result)
    return jsonify(None)


@app.route("/cache/activity/guild")
def cache_activity_guild():
    with _bulk_playtime_lock:
        bulk = _bulk_playtime_cache.get("data") or {}
    guild = bulk.get("guild") or {}
    return jsonify(guild)


# startup

def _warm_cache():
    """Crunch the first pass in the background so the service can listen.

    Computing before app.run() kept the activity endpoints refusing
    connections for minutes after every restart.
    """
    print("  Computing initial activity cache\u2026", end="", flush=True)
    try:
        diag_db = _get_latest_api_db()
        if not diag_db:
            print(f" skipped \u2014 no api_tracking snapshots found in {_API_TRACKING_DIR}")
            return
        _compute_bulk_playtime()
        data = _bulk_playtime_cache.get("data") or {}
        members = len(data.get("members") or {})
        days = len((data.get("guild") or {}).get("dates") or [])
        if members == 0:
            print(f" done \u2014 0 members (player_stats empty in {os.path.basename(diag_db)})")
        else:
            print(f" done ({members} members, {days} playtime days)")
    except Exception as exc:
        print(f" failed: {exc}")
    print(flush=True)


if __name__ == "__main__":
    print()
    print("  ESI Cache Service")
    print("  \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
    threading.Thread(target=_bulk_playtime_loop, daemon=True).start()
    threading.Thread(target=_upload_cleanup_loop, daemon=True).start()

    print(f"  Listening on 127.0.0.1:{CACHE_PORT}")
    print("  Press Ctrl+C to stop")
    print()
    app.run(host="127.0.0.1", port=CACHE_PORT, debug=False, threaded=True)
