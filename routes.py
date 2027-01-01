"""
routes.py - API and auth routes service.
Runs on port 5001. Handles all /api/* and /auth/* endpoints.

    python routes.py
"""

import re as _re
import base64 as _base64
import hashlib as _hashlib
import importlib
import os
import json
import secrets
import subprocess
import tempfile
import threading as _threading
import collections as _collections
import functools as _functools
import sqlite3 as _sqlite3
import requests
from contextlib import closing as _closing
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from time import time
from datetime import timedelta, datetime as _dt, timezone as _tz
from urllib.parse import urlparse as _urlparse
from flask import Flask, jsonify, abort, send_from_directory, redirect, request, session, g, Response as _Response
from werkzeug.middleware.proxy_fix import ProxyFix

from config import (
    _BASE_DIR, _ESI_BOT_DIR, _DATA_FOLDER, _API_TRACKING_DIR,
    _ASPECTS_JSON, _INACTIVITY_JSON, _USERNAME_MATCHES_JSON,
    _TRACKED_GUILD_JSON, _GUILD_LEVELS_JSON, _GUILD_TERRITORIES_JSON,
    _EVENTS_JSON, _FRONTEND_METRIC_MASKS_JSON, _MEDALS_JSON,
    _POINTS_DB, _SNIPES_DB, _SHOP_DB,
    _USER_DB_PATH, _UPLOAD_DIR,
    WYNN_BASE, DISCORD_API, DISCORD_TOKEN, DISCORD_CLIENT_ID,
    DISCORD_CLIENT_SECRET, DISCORD_GUILD_ID, DISCORD_REDIRECT_URI,
    GITHUB_TOKEN, GITHUB_REPO, HEADERS as API_HEADERS,
    CACHE_TTL, PLAYTIME_CACHE_TTL, BULK_PLAYTIME_REFRESH,
    CACHE_URL, ROUTES_PORT, _GATEWAY_SECRET,
    _ROLE_VALAENDOR, _ROLE_PARLIAMENT, _ROLE_CONGRESS, _ROLE_JUROR, _ROLE_CITIZEN,
    _ROLE_GRAND_DUKE, _ROLE_ARCHDUKE, _ROLE_EMPEROR,
    _PARLIAMENT_PLUS, _JUROR_PLUS, _CHIEF_PLUS, _CITIZEN_PLUS,
    _EVENTS_ACCESS, _EVENTS_MANAGE_ANY, _QUEST_MANAGE_ACCESS, _QUEST_HR_ACCESS,
    _GUILD_INFO_SERVER_ID, _GUILD_INFO_FORUM_CHANNEL_ID,
    _CLIENT_CONFIG,
    _TICKET_GUILD_ID, _STAFF_ROLE_DEFS,
    PLAYER_BULK_METRIC_KEYS, GUILD_BULK_METRIC_KEYS,
    BOT_SCREEN_SESSION, TRACKER_SCREEN_SESSION, TRACKER_SCREEN_SPECS,
    TERRITORY_POLL_SECONDS,
    DEV_MODE,
    _safe_number, _parse_bool, _load_json_file, _save_json_file,
    _mc_username, _get_secret_key, _get_latest_api_db,
    _medals_for_client, _build_badge_catalog,
    _APPLICATION_FORMS, _APPLICATIONS_JSON, _user_has_min_rank,
    _APPLICATION_DISCORD, _PARLI_SERVER_ID, _PARLI_PARLI_ROLE, _DEV_SERVER_ID,
)
from shop.state import (
    get_shop_state as _shop_get_state,
    get_shop_enabled as _shop_get_enabled,
    get_shop_disabled_message as _shop_get_disabled_message,
    get_shop_maintenance_settings as _shop_get_maintenance_settings,
    get_shop_admin_maintenance_settings as _shop_get_admin_maintenance_settings,
    set_shop_maintenance_settings as _shop_set_maintenance_settings,
    set_shop_admin_maintenance_settings as _shop_set_admin_maintenance_settings,
    claim_due_maintenance_eta_notification as _shop_claim_due_maintenance_eta_notification,
)
from shop import api_keys as _shop_api_keys
from guild_info import admin as _gi_admin
from quests import (
    ensure_quests_db as _ensure_quests_db,
    list_public_quests as _list_public_quests,
    get_player_board as _get_player_quest_board,
    list_player_claims as _list_player_quest_claims,
    submit_claim as _submit_quest_claim,
    admin_list_quests as _admin_list_quests,
    admin_reorder_quests as _admin_reorder_quests,
    admin_upsert_quest as _admin_upsert_quest,
    admin_set_quest_active as _admin_set_quest_active,
    admin_delete_quest as _admin_delete_quest,
    admin_list_queue as _admin_quest_queue,
    admin_review_claim as _admin_review_quest_claim,
    admin_mark_le_paid as _admin_mark_quest_le_paid,
    admin_override_grant as _admin_quest_override_grant,
    admin_query_logs as _admin_query_quest_logs,
    admin_list_players as _admin_quest_players,
    get_metric_options as _quest_metric_options,
)
from quests.service import QuestError as _QuestError
from quests.announcement import start_weekly_quest_announcement_worker
from quests import access as _quest_access
import ipaddress

from events import apply_leaderboard_row_hooks
from shop.effective_points import (
    effective_is_dirty as _effective_points_is_dirty,
    hr_rank_status as _points_hr_rank_status,
    is_dirty_reason as _points_is_dirty_reason,
)

try:
    import analytics as _analytics
except ImportError:
    _analytics = None


def _track_server(kind, props=None, name=None, user_id=None):
    """Record an event this service observed directly.

    Server-side hooks cannot be forged by a client, so they skip the beacon's
    token and rate limits. They still go through the same property validator,
    so the stored shape is identical. Never raises.
    """
    if _analytics is None:
        return False
    try:
        raw_path = _track_page_path()
        return _analytics.record_server_event(
            kind,
            props=props,
            name=name,
            path=_analytics.normalise_route(raw_path) if raw_path else None,
            session_cookie=request.cookies.get(_analytics.SESSION_COOKIE),
            user_id=user_id,
            ip=_real_ip(),
            source=_track_source(),
        )
    except Exception:
        return False

# Flask app

app = Flask(__name__)
# trust X-Forwarded-For from the gateway / nginx
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = _get_secret_key()
app.permanent_session_lifetime = timedelta(days=7)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# Always Secure in production; only allow insecure cookies in dev mode
app.config["SESSION_COOKIE_SECURE"] = not DEV_MODE

_SESSION_IDLE_TIMEOUT = 3 * 3600  # 3 hours of inactivity -> re-auth

os.makedirs(_UPLOAD_DIR, exist_ok=True)

# Security headers

@app.after_request
def _set_security_headers(response):
    response.headers["X-Frame-Options"] = "SAMEORIGIN" if g.get("quest_pdf_preview") else "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if g.get("shop_key_request"):
        response.headers["Cache-Control"] = "no-store"
        response.headers.add("Vary", "Authorization")
    return response

try:
    from wynnpiece.routes import bp as _wp_bp
    app.register_blueprint(_wp_bp)
except ImportError:
    pass


# Event modules may expose a Flask blueprint at ``events/<name>/routes.py``.
# Anything missing or broken is skipped, so deleting an event module never
# stops this service from starting.


def _register_event_blueprints():
    try:
        from events import list_event_modules
    except Exception:
        return
    for name in list_event_modules():
        try:
            module = importlib.import_module(f"events.{name}.routes")
        except Exception:
            continue
        blueprint = getattr(module, "bp", None)
        if blueprint is None:
            continue
        try:
            app.register_blueprint(blueprint)
        except Exception:
            continue


_register_event_blueprints()
_ensure_quests_db()


# Bot permission audit - runs once in a background thread at startup.
# Warns if the Discord bot has dangerous permissions it doesn't need.

# Discord permission bit flags
_PERM_ADMINISTRATOR      = 1 << 3
_PERM_MANAGE_GUILD       = 1 << 5
_PERM_BAN_MEMBERS        = 1 << 2
_PERM_KICK_MEMBERS       = 1 << 1
_PERM_MANAGE_ROLES       = 1 << 28
_PERM_MANAGE_CHANNELS    = 1 << 4
_PERM_MANAGE_WEBHOOKS    = 1 << 29
_PERM_MENTION_EVERYONE   = 1 << 17

_DANGEROUS_PERMS = [
    (_PERM_ADMINISTRATOR,    "Administrator"),
    (_PERM_MANAGE_GUILD,     "Manage Guild"),
    (_PERM_BAN_MEMBERS,      "Ban Members"),
    (_PERM_KICK_MEMBERS,     "Kick Members"),
    (_PERM_MANAGE_WEBHOOKS,  "Manage Webhooks"),
    (_PERM_MENTION_EVERYONE, "Mention Everyone"),
]

def _audit_bot_permissions():
    """Check if the bot has more permissions than it needs.

    Required permissions:
      - View Channels
      - Manage Channels
      - Manage Roles
      - Create Invite
      - Manage nicknames
      - Time out members
      - Send Messages and Create Posts
      - Send Messages in Threads and Posts
      - Create Public Threads
      - Create Private Threads
      - Embed Links
      - Attach Files
      - Add Reactions
      - Use External Emojis
      - Manage Messages
      - Manage Threads and Posts
      - Read Message History
      - Connect
      - Move Members
    The bot also needs the Server Members Intent in the developer portal.
    """
    import sys as _sys
    if not DISCORD_TOKEN or not DISCORD_GUILD_ID:
        return
    try:
        # Fetch the bot's own member record
        me_resp = requests.get(
            f"{DISCORD_API}/users/@me",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        if not me_resp.ok:
            return
        bot_id = me_resp.json().get("id")
        if not bot_id:
            return

        member_resp = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members/{bot_id}",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        if not member_resp.ok:
            return
        bot_roles = set(member_resp.json().get("roles", []))

        # Fetch all guild roles to compute effective permissions
        roles_resp = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/roles",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        if not roles_resp.ok:
            return

        perms = 0
        for role in roles_resp.json():
            # @everyone role applies to all members
            if role["id"] == DISCORD_GUILD_ID or role["id"] in bot_roles:
                perms |= int(role.get("permissions", "0"))

        # Check for dangerous permissions
        found = []
        for bit, name in _DANGEROUS_PERMS:
            if perms & bit:
                found.append(name)

        if found:
            print(
                f"\n  \033[93m[SECURITY] Bot has unnecessary permissions: "
                f"{', '.join(found)}\033[0m\n"
                f"  The bot only needs: View Channels, Send Messages, "
                f"Create Threads, Read Message History.\n"
                f"  Remove excess permissions in Discord Server Settings "
                f"\u2192 Roles \u2192 ESI Bot role.\n",
                file=_sys.stderr,
            )
        else:
            print("  [SECURITY] Bot permissions look good \u2713", file=_sys.stderr)
    except Exception as exc:
        print(f"  [SECURITY] Could not audit bot permissions: {exc}", file=_sys.stderr)

_threading.Thread(target=_audit_bot_permissions, daemon=True).start()


# cache service helpers

class _ActivityCacheBusy(Exception):
    pass


@app.errorhandler(_ActivityCacheBusy)
def _activity_cache_busy(_exc):
    response = jsonify({"error": "Activity data is busy. Please try again."})
    response.status_code = 503
    response.headers["Retry-After"] = "5"
    response.headers["Cache-Control"] = "no-store"
    return response


def _fetch_cache(path, timeout=5):
    """Fetch JSON from the cache service. Returns dict/list or None on failure."""
    try:
        resp = requests.get(f"{CACHE_URL}{path}", timeout=timeout)
        if resp.status_code == 503:
            raise _ActivityCacheBusy
        if resp.ok:
            return resp.json()
    except (requests.RequestException, ValueError):
        pass
    return None


def _fetch_cache_raw(path, timeout=5):
    """Fetch raw bytes from the cache service. Returns bytes or None."""
    try:
        resp = requests.get(f"{CACHE_URL}{path}", timeout=timeout)
        if resp.ok:
            return resp.content
    except requests.RequestException:
        pass
    return None


# rate limiting

_RATE_LIMIT_STORE: dict = {}
_rate_limit_lock = _threading.Lock()
_RATE_LIMIT_MAX_KEYS = 10000
_rate_limit_last_cleanup = 0
_RATE_LIMIT_CLEANUP_INTERVAL = 300


def _rate_limit_cleanup(now):
    global _rate_limit_last_cleanup
    if now - _rate_limit_last_cleanup < _RATE_LIMIT_CLEANUP_INTERVAL \
            and len(_RATE_LIMIT_STORE) < _RATE_LIMIT_MAX_KEYS:
        return
    _rate_limit_last_cleanup = now
    stale = [k for k, v in _RATE_LIMIT_STORE.items() if not v or now - v[-1] >= 120]
    for k in stale:
        del _RATE_LIMIT_STORE[k]


def _real_ip():
    """Return the real client IP as resolved by the Gateway.

    The Gateway sets X-Real-Client-IP from CF-Connecting-IP (or falls
    back to the TCP peer).  This is more accurate than remote_addr
    which, after ProxyFix, is the Cloudflare edge IP.
    """
    return (request.headers.get("X-Real-Client-IP") or "").strip() or request.remote_addr or "unknown"


def rate_limit(calls: int, period: float = 60.0):
    """Decorator: allow at most *calls* requests per *period* seconds per IP."""
    def decorator(fn):
        @_functools.wraps(fn)
        def wrapper(*args, **kwargs):
            ip  = _real_ip()
            key = (ip, request.endpoint or request.path)
            now = time()
            with _rate_limit_lock:
                _rate_limit_cleanup(now)
                bucket = _RATE_LIMIT_STORE.setdefault(key, _collections.deque())
                while bucket and now - bucket[0] >= period:
                    bucket.popleft()
                if len(bucket) >= calls:
                    retry_after = int(period - (now - bucket[0])) + 1
                    resp = jsonify({
                        "error": "Rate limit exceeded",
                        "message": f"Too many requests. Please wait {retry_after} second{'s' if retry_after != 1 else ''} and try again.",
                        "retry_after": retry_after,
                    })
                    resp.status_code = 429
                    resp.headers["Retry-After"] = str(retry_after)
                    return resp
                bucket.append(now)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# activity rate response cache

_ACTIVITY_RATE: dict = {}
_ACTIVITY_RATE_INTERVAL = 30.0
_activity_rate_lock = _threading.Lock()


def _activity_rate_response(data_fn):
    """Only actually call data_fn() if this IP hasn't hit this path in the last 30s."""
    ip  = _real_ip()
    key = (ip, request.path)
    now = time()
    with _activity_rate_lock:
        entry = _ACTIVITY_RATE.get(key)
    if entry and now - entry[0] < _ACTIVITY_RATE_INTERVAL:
        return app.response_class(entry[1], status=200, mimetype="application/json")
    resp = data_fn()
    with _activity_rate_lock:
        _ACTIVITY_RATE[key] = (now, resp.get_data())
        if len(_ACTIVITY_RATE) > 10000:
            cutoff = now - 120
            stale = [k for k, v in _ACTIVITY_RATE.items() if v[0] < cutoff]
            for k in stale:
                del _ACTIVITY_RATE[k]
    return resp


# Wynncraft API response cache

_cache: dict = {}
_cache_lock = _threading.Lock()

_WYNN_REQUEST_TIMEOUT = 25
_WYNN_RETRY_STATUS_CODES = {500, 502, 503, 504}


def _create_wynn_session() -> requests.Session:
    session = requests.Session()
    retries = Retry(
        total=3,
        connect=3,
        read=1,
        status_forcelist=list(_WYNN_RETRY_STATUS_CODES),
        allowed_methods=["GET", "HEAD"],
        backoff_factor=1.0,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(
        max_retries=retries,
        pool_connections=10,
        pool_maxsize=20,
    )
    session.mount("https://api.wynncraft.com/", adapter)
    session.headers.update(API_HEADERS)
    return session


_wynn_session = _create_wynn_session()


def _mark_cache(status):
    """Tag this request's response with whether the in-process cache served it.

    The gateway forwards the header and records it in the request log, which is
    what gives the panel a real cache hit rate.
    """
    try:
        g._cache_status = status
    except RuntimeError:
        pass


def cached_get(url: str, timeout: int = _WYNN_REQUEST_TIMEOUT) -> dict:
    import sys as _sys
    now = time()
    with _cache_lock:
        entry = _cache.get(url)
    if entry:
        data, ts = entry
        if now - ts < CACHE_TTL:
            _mark_cache("HIT")
            return data
    _mark_cache("MISS")
    t0 = time()
    try:
        resp = _wynn_session.get(url, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
    except requests.Timeout as e:
        elapsed = time() - t0
        print(
            f"[WYNN] Timeout fetching {url} after {elapsed:.1f}s: {e}",
            file=_sys.stderr,
            flush=True,
        )
        raise
    except requests.RequestException as e:
        elapsed = time() - t0
        status = e.response.status_code if getattr(e, "response", None) is not None else None
        print(
            f"[WYNN] Error fetching {url} after {elapsed:.1f}s (status={status}): {e}",
            file=_sys.stderr,
            flush=True,
        )
        raise

    elapsed = time() - t0
    if elapsed > 5:
        print(
            f"[WYNN] Slow fetch completed {url} in {elapsed:.1f}s",
            file=_sys.stderr,
            flush=True,
        )
    with _cache_lock:
        _cache[url] = (data, now)
    return data


# user data database (settings + remember-me tokens)

_db_local = _threading.local()


def _get_db():
    conn = getattr(_db_local, "conn", None)
    if conn is None:
        conn = _sqlite3.connect(_USER_DB_PATH, timeout=10, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        _db_local.conn = conn
    return conn


def _init_user_db():
    conn = _sqlite3.connect(_USER_DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_settings (
            discord_id TEXT PRIMARY KEY,
            settings   TEXT NOT NULL DEFAULT '{}',
            updated_at REAL NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS remember_tokens (
            token      TEXT PRIMARY KEY,
            discord_id TEXT NOT NULL,
            user_data  TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_remember_discord ON remember_tokens(discord_id)")
    conn.commit()
    conn.close()


_init_user_db()

_REMEMBER_COOKIE  = "esi_remember"
_REMEMBER_MAX_AGE = 30 * 24 * 3600
_REMEMBER_MAX_PER_USER = 10


def _remember_create(user_data):
    """Mint a new 'remember me' token for the device that just logged in.

    Multiple devices may stay signed in to the same account at once, so every
    login gets its own row and does NOT delete the user's other tokens. Expired
    rows are pruned and the per-user count is capped (keeping the newest) so an
    account cannot accumulate rows without bound.
    """
    token = secrets.token_urlsafe(64)
    now = time()
    conn = _get_db()
    conn.execute(
        "INSERT INTO remember_tokens (token, discord_id, user_data, created_at, expires_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (token, user_data["id"], json.dumps(user_data), now, now + _REMEMBER_MAX_AGE),
    )
    # Drop tokens that have already expired, for everyone.
    conn.execute("DELETE FROM remember_tokens WHERE expires_at < ?", (now,))
    # Keep only the most recent tokens for this account.
    conn.execute(
        "DELETE FROM remember_tokens WHERE discord_id = ? AND token NOT IN ("
        "    SELECT token FROM remember_tokens WHERE discord_id = ?"
        "    ORDER BY created_at DESC LIMIT ?"
        ")",
        (user_data["id"], user_data["id"], _REMEMBER_MAX_PER_USER),
    )
    conn.commit()
    return token


def _remember_restore(token):
    if not token:
        return None
    now = time()
    conn = _get_db()
    row = conn.execute(
        "SELECT user_data, expires_at FROM remember_tokens WHERE token = ?", (token,)
    ).fetchone()
    if not row or now > row[1]:
        conn.execute("DELETE FROM remember_tokens WHERE token = ?", (token,))
        conn.commit()
        return None
    conn.execute(
        "UPDATE remember_tokens SET expires_at = ? WHERE token = ?",
        (now + _REMEMBER_MAX_AGE, token),
    )
    conn.commit()
    try:
        return json.loads(row[0])
    except (json.JSONDecodeError, TypeError):
        return None


def _remember_update(discord_id, user_data):
    conn = _get_db()
    conn.execute(
        "UPDATE remember_tokens SET user_data = ? WHERE discord_id = ?",
        (json.dumps(user_data), discord_id),
    )
    conn.commit()


def _remember_delete(token=None, discord_id=None):
    conn = _get_db()
    if token:
        conn.execute("DELETE FROM remember_tokens WHERE token = ?", (token,))
    if discord_id:
        conn.execute("DELETE FROM remember_tokens WHERE discord_id = ?", (discord_id,))
    conn.commit()


def _set_remember_cookie(response, token):
    response.set_cookie(
        _REMEMBER_COOKIE, token,
        max_age=_REMEMBER_MAX_AGE,
        httponly=True,
        samesite="Lax",
        secure=DISCORD_REDIRECT_URI.startswith("https://"),
    )
    return response


def _clear_remember_cookie(response):
    response.delete_cookie(_REMEMBER_COOKIE, samesite="Lax")
    return response


# auth helpers

def _require_login():
    user = session.get("user")
    if not user:
        return None, (jsonify({"error": "Authentication required"}), 401)
    return user, None


def _require_role(allowed_roles: set):
    user, err = _require_login()
    if err:
        return None, err
    user_roles = set(user.get("roles") or [])
    if not (user_roles & allowed_roles):
        return None, (jsonify({"error": "Insufficient permissions"}), 403)
    return user, None


def _safe_next_path(value):
    """A same-origin relative path we are willing to redirect to after login.

    Only a path on this site (".../foo") is accepted - never an absolute URL,
    a protocol-relative "//host", or anything containing a backslash - so the
    `next` parameter (used by the control panel to come back to /panel/) can
    never be turned into an open redirect.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return None
    return value


def _is_internal_bulk_request() -> bool:
    expected = (os.environ.get("ESI_INTERNAL_BULK_TOKEN") or "").strip()
    provided = (request.headers.get("X-ESI-Internal-Token") or "").strip()
    if not expected:
        return False
    try:
        return secrets.compare_digest(provided, expected)
    except Exception:
        return False


# request hooks

@app.before_request
def _verify_gateway_secret():
    """Reject requests that did not come through the Gateway.

    Every request proxied by main.py carries an X-Gateway-Secret header.
    If it is missing or wrong the request was sent directly to :5001,
    which should never happen in production.
    """
    provided = (request.headers.get("X-Gateway-Secret") or "").strip()
    if not provided or not secrets.compare_digest(provided, _GATEWAY_SECRET):
        # allow loopback without the header only in dev mode so
        # curl / test scripts still work locally
        if DEV_MODE:
            pass
        else:
            abort(403)

@app.before_request
def _before():
    if _shop_api_keys.is_key_request(request.path, request.headers.get("Authorization")):
        return
    session.permanent = True
    # idle timeout: if the session hasn't been touched in _SESSION_IDLE_TIMEOUT,
    # invalidate it so the user has to log in again.
    last = session.get("_last_active")
    now = time()
    if last and now - last > _SESSION_IDLE_TIMEOUT and session.get("user"):
        session.clear()
    session["_last_active"] = now


@app.before_request
def _authenticate_shop_api_key():
    authorization = request.headers.get("Authorization") or ""
    if not _shop_api_keys.is_key_request(request.path, authorization):
        return None
    g.shop_key_request = True
    if (request.method, request.path) not in _shop_api_keys.SHOP_KEY_ROUTES:
        return jsonify({"error": "API key not permitted for this operation"}), 403
    request.max_content_length = 16384
    if request.content_length is not None and request.content_length > 16384:
        return jsonify({"error": "Request body too large"}), 413
    token = authorization.partition(" ")[2].strip()
    try:
        discord_id, retry = _shop_api_keys.authenticate(token)
    except _sqlite3.Error:
        return jsonify({"error": "API key service unavailable"}), 503
    if retry:
        response = jsonify({"error": "Rate limit exceeded", "retry_after": retry})
        response.status_code = 429
        response.headers["Retry-After"] = str(retry)
        return response
    if not discord_id:
        return jsonify({"error": "Invalid or unavailable API key"}), 401
    if not DISCORD_TOKEN or not DISCORD_GUILD_ID:
        return jsonify({"error": "Unable to verify Discord membership"}), 503
    try:
        response = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members/{discord_id}",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=5,
        )
        if response.status_code == 404:
            return jsonify({"error": "Shop is only available to guild members"}), 403
        if not response.ok:
            return jsonify({"error": "Unable to verify Discord membership"}), 503
        member = response.json()
        roles = member.get("roles")
        identity = member.get("user") or {}
        if (
            not isinstance(roles, list)
            or any(not isinstance(role, str) for role in roles)
            or not isinstance(identity, dict)
            or (identity.get("id") and identity["id"] != discord_id)
        ):
            return jsonify({"error": "Unable to verify Discord membership"}), 503
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        return jsonify({"error": "Unable to verify Discord membership"}), 503
    if not is_guild_member(roles):
        return jsonify({"error": "Shop is only available to guild members"}), 403
    g.shop_api_user = {
        "id": discord_id,
        "username": identity.get("username") or "",
        "nick": member.get("nick"),
        "roles": roles,
    }
    return None


# compute inline-script hashes from index.html so CSP survives frontend rebuilds
_INLINE_SCRIPT_RE = _re.compile(
    rb"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>",
    _re.DOTALL | _re.IGNORECASE,
)


def _compute_inline_script_hashes():
    path = os.path.join(_BASE_DIR, "index.html")
    try:
        with open(path, "rb") as fh:
            html = fh.read()
    except OSError:
        return ""
    parts = []
    for match in _INLINE_SCRIPT_RE.finditer(html):
        content = match.group(1).replace(b"\r\n", b"\n")
        digest = _hashlib.sha256(content).digest()
        b64 = _base64.b64encode(digest).decode("ascii")
        parts.append(f"'sha256-{b64}'")
    return " ".join(parts)


_INLINE_SCRIPT_HASHES = _compute_inline_script_hashes()
_inline_script_cache = {"hashes": _INLINE_SCRIPT_HASHES, "mtime": 0}

def _get_inline_script_hashes():
    """Return CSP hashes, recomputing if index.html changed on disk."""
    path = os.path.join(_BASE_DIR, "index.html")
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return _inline_script_cache["hashes"]
    if mt != _inline_script_cache["mtime"]:
        _inline_script_cache["hashes"] = _compute_inline_script_hashes()
        _inline_script_cache["mtime"] = mt
    return _inline_script_cache["hashes"]


@app.after_request
def _after(response):
    if not g.get("quest_proof_preview"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            f"script-src 'self' {_get_inline_script_hashes()}; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com data:; "
            "img-src 'self' https://cdn.discordapp.com https://visage.surgeplay.com https://crafatar.com https://mc-heads.net data:; "
            "connect-src 'self';"
        )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    cache_status = g.get("_cache_status")
    if cache_status:
        response.headers["X-Cache"] = cache_status
    return response


# staff roles (fetched from ticket server)

_staff_roles_cache = {"data": None, "ts": 0}
_STAFF_ROLES_TTL = 300


def _fetch_staff_roles():
    now = time()
    cached = _staff_roles_cache
    if cached["data"] is not None and now - cached["ts"] < _STAFF_ROLES_TTL:
        return cached["data"]
    try:
        members = []
        after = "0"
        while True:
            resp = requests.get(
                f"{DISCORD_API}/guilds/{_TICKET_GUILD_ID}/members",
                params={"limit": 1000, "after": after},
                headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
                timeout=10,
            )
            if not resp.ok:
                break
            batch = resp.json()
            if not batch:
                break
            members.extend(batch)
            if len(batch) < 1000:
                break
            after = batch[-1]["user"]["id"]
        result = []
        for rd in _STAFF_ROLE_DEFS:
            role_members = [
                m["user"]["id"] for m in members
                if rd["role_id"] in m.get("roles", [])
            ]
            result.append({
                "name": rd["name"],
                "color": rd["color"],
                "members": role_members,
            })
        cached["data"] = result
        cached["ts"] = now
        return result
    except Exception as exc:
        import sys
        print(f"[STAFF] Failed to fetch staff roles: {exc}", file=sys.stderr)
        return cached["data"] or []

_APPEARANCE_CACHE = {"data": None, "ts": 0}
_APPEARANCE_CACHE_TTL = 60
_THEME_SELECTOR_RE = _re.compile(r"(?:html\s*)?\[\s*data-theme\s*=\s*[\"']([^\"']+)[\"']\s*\]", _re.IGNORECASE)
_FONT_SELECTOR_RE = _re.compile(r"(?:html\s*)?\[\s*data-font\s*=\s*[\"']([^\"']+)[\"']\s*\]", _re.IGNORECASE)


def _slug_to_label(slug):
    text = str(slug or "").strip().replace("_", " ").replace("-", " ")
    if not text:
        return ""
    return " ".join(part[:1].upper() + part[1:] for part in text.split())


def _extract_selector_value(css_path, selector_re):
    try:
        with open(css_path, "r", encoding="utf-8", errors="ignore") as fh:
            css = fh.read()
    except OSError:
        return ""
    match = selector_re.search(css)
    if not match:
        return ""
    return str(match.group(1) or "").strip()


def _build_catalog_from_directory(directory_path, url_prefix, selector_re):
    items = []
    seen_values = set()
    if not os.path.isdir(directory_path):
        return items

    for filename in sorted(os.listdir(directory_path)):
        if not filename.lower().endswith(".css"):
            continue
        file_path = os.path.join(directory_path, filename)
        if not os.path.isfile(file_path):
            continue

        selector_value = _extract_selector_value(file_path, selector_re)
        value = selector_value or os.path.splitext(filename)[0]
        value = str(value or "").strip()
        if not value or value.lower() == "custom":
            continue
        if value in seen_values:
            continue

        label = _slug_to_label(value) or value
        items.append({
            "value": value,
            "label": label,
            "stylesheet": f"{url_prefix}/{filename}",
        })
        seen_values.add(value)
    return items


def _build_appearance_catalog():
    themes = _build_catalog_from_directory(
        os.path.join(_BASE_DIR, "css", "themes"),
        "/css/themes",
        _THEME_SELECTOR_RE,
    )
    fonts = _build_catalog_from_directory(
        os.path.join(_BASE_DIR, "css", "fonts"),
        "/css/fonts",
        _FONT_SELECTOR_RE,
    )
    return {
        "themes": themes,
        "fonts": fonts,
        "themeDefaultOptionLabel": "Default",
        "fontDefaultOptionLabel": "Cinzel & Crimson Pro",
    }


def _get_appearance_catalog():
    now = time()
    cached = _APPEARANCE_CACHE
    if cached["data"] is not None and now - cached["ts"] < _APPEARANCE_CACHE_TTL:
        return cached["data"]
    data = _build_appearance_catalog()
    cached["data"] = data
    cached["ts"] = now
    return data


@app.route("/api/appearance-catalog")
def appearance_catalog():
    return jsonify(_get_appearance_catalog())


# public config endpoint

@app.route("/api/config")
def client_config():
    cfg = dict(_CLIENT_CONFIG)
    cfg["staffRoles"] = _fetch_staff_roles()
    return jsonify(cfg)


# OAuth2 auth routes

@app.route("/auth/login")
@rate_limit(30)
def auth_login():
    from urllib.parse import urlencode as _urlencode
    state = secrets.token_urlsafe(16)
    session["oauth_state"] = state
    next_path = _safe_next_path(request.args.get("next"))
    if next_path:
        session["oauth_next"] = next_path
    params = _urlencode({
        "client_id":     DISCORD_CLIENT_ID,
        "redirect_uri":  DISCORD_REDIRECT_URI,
        "response_type": "code",
        "scope":         "identify guilds.members.read",
        "state":         state,
    })
    return redirect(f"https://discord.com/oauth2/authorize?{params}")


@app.route("/auth/callback")
def auth_callback():
    import sys
    error = request.args.get("error")
    if error:
        print(f"[AUTH] Discord returned error: {error}", file=sys.stderr)
        return redirect("/?auth=error")
    code  = request.args.get("code")
    state = request.args.get("state")
    saved_state = session.pop("oauth_state", None)
    if state != saved_state:
        print(f"[AUTH] State mismatch - url_state={state!r}, session_state={saved_state!r}", file=sys.stderr)
        print(f"[AUTH]   session keys: {list(session.keys())}", file=sys.stderr)
        print(f"[AUTH]   cookies present: {list(request.cookies.keys())}", file=sys.stderr)
        return redirect("/?auth=error")
    next_path = _safe_next_path(session.pop("oauth_next", None))
    try:
        token_resp = requests.post(
            f"{DISCORD_API}/oauth2/token",
            data={
                "client_id":     DISCORD_CLIENT_ID,
                "client_secret": DISCORD_CLIENT_SECRET,
                "grant_type":    "authorization_code",
                "code":          code,
                "redirect_uri":  DISCORD_REDIRECT_URI,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )
        if not token_resp.ok:
            print(f"[AUTH] Token exchange failed: {token_resp.status_code} {token_resp.text[:200]}", file=sys.stderr)
        token_resp.raise_for_status()
        tokens = token_resp.json()
        access_token = tokens["access_token"]
        user_resp = requests.get(
            f"{DISCORD_API}/users/@me",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        if not user_resp.ok:
            print(f"[AUTH] User fetch failed: {user_resp.status_code} {user_resp.text[:200]}", file=sys.stderr)
        user_resp.raise_for_status()
        user = user_resp.json()
    except Exception as exc:
        print(f"[AUTH] OAuth callback error: {exc}", file=sys.stderr)
        return redirect("/?auth=error")
    member_resp = requests.get(
        f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members/{user['id']}",
        headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
        timeout=10,
    )
    roles = []
    nick = None
    if member_resp.ok:
        member_data = member_resp.json()
        roles = member_data.get("roles", [])
        nick = member_data.get("nick")
    roles_resp = requests.get(
        f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/roles",
        headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
        timeout=10,
    )
    role_objects = []
    if roles_resp.ok:
        all_roles = roles_resp.json()
        role_lookup = {r["id"]: r["name"] for r in all_roles}
        role_objects = [
            {"id": rid, "name": role_lookup.get(rid, "Unknown")}
            for rid in roles
        ]
    # Rotate session to prevent fixation
    session.clear()
    session.permanent = True
    user_data = {
        "id":            user["id"],
        "username":      user["username"],
        "nick":          nick,
        "discriminator": user.get("discriminator", "0"),
        "avatar":        user.get("avatar"),
        "roles":         roles,
        "role_objects":  role_objects,
    }
    session["user"] = user_data
    session["_last_active"] = time()
    token = _remember_create(user_data)
    _track_server("feature", {"action": "run", "name": "site-login"}, user_id=user["id"])
    resp = redirect(next_path or "/?auth=success")
    _set_remember_cookie(resp, token)
    return resp


@app.route("/auth/session")
def auth_session():
    user = session.get("user")
    if user:
        user_out = dict(user)
        user_out["is_creator"] = _is_creator(user.get("id", ""))
        return jsonify({"loggedIn": True, "user": user_out})
    token = request.cookies.get(_REMEMBER_COOKIE)
    cached_user = _remember_restore(token)
    if cached_user:
        session.permanent = True
        session["user"] = cached_user
        user_out = dict(cached_user)
        user_out["is_creator"] = _is_creator(cached_user.get("id", ""))
        resp = jsonify({"loggedIn": True, "user": user_out})
        _set_remember_cookie(resp, token)
        return resp
    return jsonify({"loggedIn": False})


@app.route("/auth/refresh")
@rate_limit(60)
def auth_refresh():
    user = session.get("user")
    if not user:
        token = request.cookies.get(_REMEMBER_COOKIE)
        user = _remember_restore(token)
        if user:
            session.permanent = True
            session["user"] = user
        else:
            return jsonify({"loggedIn": False})
    user_id = user.get("id", "")
    if not user_id or not DISCORD_TOKEN or not DISCORD_GUILD_ID:
        return jsonify({"loggedIn": True, "user": user})
    try:
        member_resp = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members/{user_id}",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        if member_resp.status_code == 404:
            roles = []
            nick = None
            username = user.get("username")
            avatar = user.get("avatar")
            discriminator = user.get("discriminator", "0")
            updated = {
                "id":            user_id,
                "username":      username,
                "nick":          nick,
                "discriminator": discriminator,
                "avatar":        avatar,
                "roles":         roles,
                "role_objects":  [],
            }
            session["user"] = updated
            _remember_update(user_id, updated)
            updated_out = dict(updated)
            updated_out["is_creator"] = _is_creator(user_id)
            return jsonify({"loggedIn": True, "user": updated_out})
        if not member_resp.ok:
            return jsonify({"loggedIn": True, "user": user})
        member_data = member_resp.json()
        roles = member_data.get("roles", [])
        nick = member_data.get("nick")
        user_obj = member_data.get("user", {})
        username = user_obj.get("username", user.get("username"))
        avatar = user_obj.get("avatar", user.get("avatar"))
        discriminator = user_obj.get("discriminator", user.get("discriminator", "0"))
        roles_resp = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/roles",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        role_objects = user.get("role_objects", [])
        if roles_resp.ok:
            role_lookup = {r["id"]: r["name"] for r in roles_resp.json()}
            role_objects = [
                {"id": rid, "name": role_lookup.get(rid, "Unknown")}
                for rid in roles
            ]
        updated = {
            "id":            user_id,
            "username":      username,
            "nick":          nick,
            "discriminator": discriminator,
            "avatar":        avatar,
            "roles":         roles,
            "role_objects":  role_objects,
        }
        session["user"] = updated
        _remember_update(user_id, updated)
        updated_out = dict(updated)
        updated_out["is_creator"] = _is_creator(user_id)
        return jsonify({"loggedIn": True, "user": updated_out})
    except Exception:
        return jsonify({"loggedIn": True, "user": user})


@app.route("/auth/logout")
def auth_logout():
    session.pop("user", None)
    token = request.cookies.get(_REMEMBER_COOKIE)
    _remember_delete(token=token)
    resp = jsonify({"loggedIn": False})
    _clear_remember_cookie(resp)
    return resp


# dev-mode bypass: impersonate any Discord user without going through OAuth.
# Guarded by DEV_MODE (auto-enabled when DISCORD_REDIRECT_URI points at
# localhost via .env.local) AND a loopback-origin check as a safety net, so it
# cannot fire even if DEV_MODE is ever accidentally left enabled in prod.

def _is_loopback_request() -> bool:
    ip = (request.remote_addr or "").strip()
    if not ip:
        return False
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return ip in {"localhost"}


@app.route("/auth/dev-login", methods=["GET", "POST"])
@rate_limit(30)
def auth_dev_login():
    if not DEV_MODE or not _is_loopback_request():
        abort(404)
    user_id = (request.values.get("user_id") or "").strip()
    if not user_id or not user_id.isdigit():
        return jsonify({
            "error": "user_id query parameter is required (numeric Discord ID)",
        }), 400
    override_username = (request.values.get("username") or "").strip() or None

    # Try to fetch the real guild member so role-gated UI matches production.
    roles = []
    nick = None
    real_username = None
    avatar = None
    discriminator = "0"
    if DISCORD_TOKEN and DISCORD_GUILD_ID:
        try:
            member_resp = requests.get(
                f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members/{user_id}",
                headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
                timeout=10,
            )
            if member_resp.ok:
                member_data = member_resp.json()
                roles = member_data.get("roles", []) or []
                nick = member_data.get("nick")
                user_obj = member_data.get("user") or {}
                real_username = user_obj.get("username")
                avatar = user_obj.get("avatar")
                discriminator = user_obj.get("discriminator", "0")
        except requests.RequestException:
            pass

    role_objects = []
    if roles and DISCORD_TOKEN and DISCORD_GUILD_ID:
        try:
            roles_resp = requests.get(
                f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/roles",
                headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
                timeout=10,
            )
            if roles_resp.ok:
                role_lookup = {r["id"]: r["name"] for r in roles_resp.json()}
                role_objects = [
                    {"id": rid, "name": role_lookup.get(rid, "Unknown")}
                    for rid in roles
                ]
        except requests.RequestException:
            pass

    session.permanent = True
    user_data = {
        "id":            user_id,
        "username":      override_username or real_username or f"dev-user-{user_id}",
        "nick":          nick,
        "discriminator": discriminator,
        "avatar":        avatar,
        "roles":         roles,
        "role_objects":  role_objects,
    }
    session["user"] = user_data
    token = _remember_create(user_data)
    _track_server("feature", {"action": "run", "name": "dev-login"}, user_id=user_id)
    # Honour a `redirect=0` flag so callers (curl/JSON clients) can get the
    # resulting session payload instead of being bounced back to `/`.
    if request.values.get("redirect") == "0":
        resp = jsonify({"loggedIn": True, "user": user_data})
    else:
        resp = redirect("/?auth=success")
    _set_remember_cookie(resp, token)
    return resp


# player / guild API routes

# player decorations

_DECORATIONS_CACHE: dict = {}
_DECORATIONS_CACHE_LOCK = _threading.Lock()
_DECORATIONS_CACHE_TTL = 120.0


def _resolve_discord_id(username: str):
    """Reverse-lookup a Minecraft username -> Discord ID via username_matches.json."""
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    ulow = (username or "").strip().lower()
    if not ulow:
        return None
    for did, entry in matches.items():
        mc = entry.get("username") if isinstance(entry, dict) else entry
        if isinstance(mc, str) and mc.lower() == ulow:
            return did
    return None


def _fetch_discord_member_roles(discord_id: str):
    """Fetch a guild member's role IDs from Discord. Returns [] on any failure."""
    if not discord_id or not DISCORD_TOKEN or not DISCORD_GUILD_ID:
        return []
    try:
        resp = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members/{discord_id}",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        if not resp.ok:
            return []
        return resp.json().get("roles", []) or []
    except requests.RequestException:
        return []


def _pick_decorations(role_ids):
    """Given a list of Discord role IDs, return the owned medals and the
    highest-tier badge per category, in display order."""
    role_set = set(role_ids or [])
    medals = [
        m for m in _medals_for_client()
        if m["role_id"] in role_set
    ][:8]
    badges = []
    for cat in _build_badge_catalog():
        for tier in cat["tiers"]:
            if tier["role_id"] in role_set:
                badges.append(tier)
                break
    badges = badges[:4]
    return medals, badges


@app.route("/api/player/<username>/decorations")
@rate_limit(30)
def player_decorations(username: str):
    key = (username or "").strip().lower()
    if not key:
        return jsonify({"discord_id": None, "medals": [], "badges": []})
    now = time()
    with _DECORATIONS_CACHE_LOCK:
        cached = _DECORATIONS_CACHE.get(key)
    if cached and now - cached[0] < _DECORATIONS_CACHE_TTL:
        return jsonify(cached[1])
    discord_id = _resolve_discord_id(username)
    if not discord_id:
        payload = {"discord_id": None, "medals": [], "badges": []}
    else:
        roles = _fetch_discord_member_roles(discord_id)
        medals, badges = _pick_decorations(roles)
        payload = {
            "discord_id": discord_id,
            "medals":     medals,
            "badges":     badges,
        }
    with _DECORATIONS_CACHE_LOCK:
        _DECORATIONS_CACHE[key] = (now, payload)
        if len(_DECORATIONS_CACHE) > 2000:
            # drop any entries older than 2x TTL
            cutoff = now - 2 * _DECORATIONS_CACHE_TTL
            stale = [k for k, v in _DECORATIONS_CACHE.items() if v[0] < cutoff]
            for k in stale:
                del _DECORATIONS_CACHE[k]
    return jsonify(payload)


_MEDALS_FILE_CACHE = {"mtime": None, "by_uuid": {}}
_MEDALS_FILE_LOCK = _threading.Lock()


def _normalize_mc_uuid(value: str) -> str:
    return _re.sub(r"[^0-9a-f]", "", (value or "").lower())


def _medal_catalog_by_name():
    return {m["name"]: m for m in _medals_for_client()}


def _load_medals_by_uuid():
    """Load medals.json into a uuid-indexed map (cached by file mtime)."""
    path = _MEDALS_JSON
    try:
        mtime = os.path.getmtime(path) if os.path.exists(path) else None
    except OSError:
        mtime = None

    with _MEDALS_FILE_LOCK:
        if mtime is not None and _MEDALS_FILE_CACHE["mtime"] == mtime:
            return _MEDALS_FILE_CACHE["by_uuid"]

        raw = _load_json_file(path)
        entries = raw if isinstance(raw, list) else []
        by_uuid = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            uuid_key = _normalize_mc_uuid(entry.get("uuid") or "")
            if not uuid_key:
                continue
            medals = entry.get("medals") if isinstance(entry.get("medals"), list) else []
            by_uuid[uuid_key] = medals

        _MEDALS_FILE_CACHE["mtime"] = mtime
        _MEDALS_FILE_CACHE["by_uuid"] = by_uuid
        return by_uuid


def _current_guild_member_uuids():
    """Normalized UUIDs of players currently in the tracked guild."""
    try:
        _ranks, _members, guild_uuids = _points_guild_ranks_and_members()
    except Exception:
        guild_uuids = {}
    uuid_set = {
        _normalize_mc_uuid(u)
        for u in (guild_uuids or {}).values()
        if u
    }
    uuid_set.discard("")
    if uuid_set:
        return uuid_set

    # Fallback: last known roster from tracked_guild.json
    tracked = _load_json_file(_TRACKED_GUILD_JSON)
    members = {}
    if isinstance(tracked, dict):
        prev = tracked.get("previous_data") or {}
        if isinstance(prev, dict):
            members = prev.get("members") or {}
    if not isinstance(members, dict):
        return set()

    for rank_members in members.values():
        if isinstance(rank_members, list):
            iterable = rank_members
        elif isinstance(rank_members, dict):
            iterable = rank_members.values()
        else:
            continue
        for entry in iterable:
            if not isinstance(entry, dict):
                continue
            key = _normalize_mc_uuid(entry.get("uuid") or "")
            if key:
                uuid_set.add(key)
    return uuid_set


def _medal_holder_stats_among_guild(by_uuid):
    """Count medal holders only among players currently in the guild.

    Returns (holder_counts, guild_member_total).
    Percentage denominator is the current guild roster size.
    """
    guild_uuids = _current_guild_member_uuids()
    total_players = len(guild_uuids)
    holder_counts = {}
    if not guild_uuids:
        return holder_counts, 0

    for uuid_key, medals in (by_uuid or {}).items():
        if uuid_key not in guild_uuids:
            continue
        if not isinstance(medals, list):
            continue
        seen_names = set()
        for medal in medals:
            if not isinstance(medal, dict):
                continue
            name = (medal.get("name") or "").strip()
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            holder_counts[name] = holder_counts.get(name, 0) + 1
    return holder_counts, total_players


def _build_player_medal_details(username: str, uuid: str, owned_role_medals=None):
    """Merge medals.json awards with catalog icons / Discord-owned medals."""
    by_uuid = _load_medals_by_uuid()
    holder_counts, total_players = _medal_holder_stats_among_guild(by_uuid)
    catalog = _medal_catalog_by_name()
    catalog_order = {m["name"]: idx for idx, m in enumerate(_medals_for_client())}

    uuid_key = _normalize_mc_uuid(uuid)
    stored = by_uuid.get(uuid_key) if uuid_key else None
    stored_by_name = {}
    if isinstance(stored, list):
        for medal in stored:
            if isinstance(medal, dict) and medal.get("name"):
                stored_by_name[medal["name"]] = medal

    owned_role_medals = owned_role_medals or []
    names = set(stored_by_name.keys())
    for medal in owned_role_medals:
        if isinstance(medal, dict) and medal.get("name"):
            names.add(medal["name"])

    result = []
    for name in sorted(names, key=lambda n: catalog_order.get(n, 999)):
        meta = catalog.get(name) or {}
        stored_medal = stored_by_name.get(name) or {}
        awards_raw = stored_medal.get("awards") if isinstance(stored_medal.get("awards"), list) else []
        awards = []
        for award in awards_raw:
            if not isinstance(award, dict):
                continue
            date = award.get("date")
            reason = award.get("reason")
            item = {}
            if date:
                item["date"] = date
            # only include reason when it is a non-empty string
            if isinstance(reason, str) and reason.strip():
                item["reason"] = reason.strip()
            if item:
                awards.append(item)

        count = stored_medal.get("count")
        if count is None:
            count = len(awards) if awards else None
        try:
            count = int(count) if count is not None else None
        except (TypeError, ValueError):
            count = len(awards) if awards else None

        holders = int(holder_counts.get(name, 0))
        holder_pct = round((holders / total_players) * 100, 1) if total_players else None

        result.append({
            "name": name,
            "abbr": meta.get("abbr") or stored_medal.get("abbr") or "",
            "icon": meta.get("icon") or stored_medal.get("icon") or "",
            "count": count,
            "holders": holders,
            "holder_pct": holder_pct,
            "awards": awards,
            "has_details": bool(awards) or count is not None,
        })

    return {
        "username": username or "",
        "uuid": uuid or "",
        "found": bool(stored_by_name) or bool(result),
        "total_players": total_players,
        "medals": result,
    }


@app.route("/api/player/<username>/medals")
@rate_limit(30)
def player_medals(username: str):
    """Award history + rarity for a player's medals."""
    uname = (username or "").strip()
    uuid = (request.args.get("uuid") or "").strip()
    if not uname and not uuid:
        return jsonify({
            "username": "",
            "uuid": "",
            "found": False,
            "total_players": 0,
            "medals": [],
        })

    # Reuse decorations cache when possible
    owned = []
    if uname:
        key = uname.lower()
        now = time()
        with _DECORATIONS_CACHE_LOCK:
            cached = _DECORATIONS_CACHE.get(key)
        if cached and now - cached[0] < _DECORATIONS_CACHE_TTL:
            owned = list((cached[1] or {}).get("medals") or [])
        else:
            discord_id = _resolve_discord_id(uname)
            if discord_id:
                roles = _fetch_discord_member_roles(discord_id)
                owned, badges = _pick_decorations(roles)
                payload_dec = {
                    "discord_id": discord_id,
                    "medals": owned,
                    "badges": badges,
                }
                with _DECORATIONS_CACHE_LOCK:
                    _DECORATIONS_CACHE[key] = (now, payload_dec)

    payload = _build_player_medal_details(uname, uuid, owned_role_medals=owned)
    return jsonify(payload)


# Minecraft avatar proxy: serves crafatar images from the same origin to
# avoid cross-origin issues (ORB, third-party cookies) in Firefox.
_AVATAR_UUID_RE = _re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    _re.IGNORECASE,
)
_AVATAR_PROXY_CACHE: dict = {}
_avatar_proxy_lock = _threading.Lock()
_AVATAR_PROXY_TTL = 300  # 5 min
_AVATAR_PROXY_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; ESI-Dashboard-Avatar-Proxy/1.0)",
    "Accept": "image/webp,image/png,image/*,*/*;q=0.8",
}


@app.route("/api/proxy/avatar/<uuid>")
@rate_limit(120)
def proxy_avatar(uuid: str):
    """Proxy a Minecraft player skin from crafatar.com.

    Caches responses server-side for 5 minutes so repeated lookups of the
    same player don't hammer crafatar.
    """
    if not _AVATAR_UUID_RE.match(uuid):
        abort(400)
    size = request.args.get("size", "80")
    try:
        size = str(max(8, min(512, int(size))))
    except (ValueError, TypeError):
        size = "80"
    has_overlay = "overlay" in request.args

    cache_key = f"{uuid}:{size}:{'1' if has_overlay else '0'}"
    now = time()
    with _avatar_proxy_lock:
        entry = _AVATAR_PROXY_CACHE.get(cache_key)
    if entry and now - entry[0] < _AVATAR_PROXY_TTL:
        return _Response(entry[1], status=200, headers={
            "Content-Type": entry[2],
            "Cache-Control": f"public, max-age={int(_AVATAR_PROXY_TTL)}",
        })

    url = f"https://crafatar.com/avatars/{uuid}?size={size}"
    if has_overlay:
        url += "&overlay"
    body = None
    ct = "image/png"
    try:
        r = requests.get(url, timeout=8, headers=_AVATAR_PROXY_HEADERS)
        if r.ok:
            _ct = r.headers.get("Content-Type", "image/png")
            if _ct.startswith("image/"):
                body, ct = r.content, _ct
    except requests.RequestException:
        pass
    if body is None:
        # Fallback: mc-heads.net (no overlay, but still a valid avatar)
        try:
            fb = requests.get(
                f"https://mc-heads.net/avatar/{uuid}/{size}",
                timeout=8,
                headers=_AVATAR_PROXY_HEADERS,
            )
            if fb.ok:
                _ct = fb.headers.get("Content-Type", "image/png")
                if _ct.startswith("image/"):
                    body, ct = fb.content, _ct
        except requests.RequestException:
            pass
    if body is None:
        abort(502)
    with _avatar_proxy_lock:
        _AVATAR_PROXY_CACHE[cache_key] = (now, body, ct)
        # evict stale entries if the cache grows large
        if len(_AVATAR_PROXY_CACHE) > 500:
            cutoff = now - _AVATAR_PROXY_TTL * 2
            stale = [k for k, v in _AVATAR_PROXY_CACHE.items() if v[0] < cutoff]
            for k in stale:
                del _AVATAR_PROXY_CACHE[k]
    return _Response(body, status=200, headers={
        "Content-Type": ct,
        "Cache-Control": f"public, max-age={int(_AVATAR_PROXY_TTL)}",
    })


@app.route("/api/me/badge-progress")
@rate_limit(30)
def me_badge_progress():
    """Return the logged-in user's counts relevant to badge progression."""
    user, err = _require_login()
    if err:
        return err
    discord_id = user.get("id", "")
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    mc_username = _mc_username(discord_id, matches)
    if not mc_username:
        return jsonify({"linked": False, "counts": {}})
    latest_db = _get_latest_api_db()
    if not latest_db:
        return jsonify({"linked": True, "username": mc_username, "counts": {}})
    counts = {"wars": 0, "guild_raids": 0, "quests": 0, "recruited": 0, "events": 0}
    static_graid_offsets = _get_graid_fault_offsets()
    dynamic_graid_offsets, _ = _get_dynamic_graid_offsets_from_activity()
    try:
        conn = _sqlite3.connect(latest_db, check_same_thread=False)
        ulow = mc_username.lower()
        # wars + uuid from player_stats
        row = conn.execute(
            "SELECT wars, uuid FROM player_stats WHERE LOWER(username) = ? AND UPPER(guild_prefix) = 'ESI'",
            (ulow,),
        ).fetchone()
        uuid = None
        if row:
            counts["wars"] = int(row[0] or 0)
            uuid = row[1] or None
        # guild raids
        try:
            gr = None
            if uuid:
                gr = conn.execute("SELECT total_graids FROM guild_raid_stats WHERE uuid = ?", (uuid,)).fetchone()
            if not gr:
                gr = conn.execute("SELECT total_graids FROM guild_raid_stats WHERE LOWER(username) = ?", (ulow,)).fetchone()
            if gr:
                counts["guild_raids"] = _effective_graid_total(
                    int(gr[0] or 0),
                    ulow,
                    static_graid_offsets,
                    dynamic_graid_offsets,
                )
        except _sqlite3.OperationalError:
            pass
        # recruited
        if uuid:
            try:
                rec = conn.execute("SELECT COUNT(*) FROM recruited WHERE recruiter = ?", (uuid,)).fetchone()
                if rec:
                    counts["recruited"] = int(rec[0] or 0)
            except _sqlite3.OperationalError:
                pass
        # events
        try:
            ev = conn.execute("SELECT points FROM event_progress WHERE LOWER(player) = ?", (ulow,)).fetchone()
            if ev:
                counts["events"] = int(ev[0] or 0)
        except _sqlite3.OperationalError:
            pass
        # quests
        try:
            q = conn.execute("SELECT points FROM quest_progress WHERE LOWER(player) = ?", (ulow,)).fetchone()
            if q:
                counts["quests"] = int(q[0] or 0)
        except _sqlite3.OperationalError:
            pass
        conn.close()
    except Exception:
        pass
    return jsonify({"linked": True, "username": mc_username, "counts": counts})


import uuid as _uuid_mod
from shop.ep_balance import resolve_uuid_for_user, fetch_ep_balance, resolve_spend, InsufficientFunds
from shop.bin import list_bin_items, execute_bin_purchase, execute_cart_checkout, PurchaseError, is_guild_member
from shop.cart import get_cart, save_cart
from shop.auction import list_auctions, place_bid, start_auction_close_worker, _dm_in_background
from shop.donate import submit_donation, get_donation_history
from shop.orders import get_order_history
from shop.death_tax import (
    list_cemetery as _list_cemetery,
    list_pending as _list_death_tax_pending,
    get_cemetery_record as _get_cemetery_record,
    process_death_tax as _process_death_tax,
)
from shop.admin import (
    admin_list_all_items_unfiltered, admin_set_override,
    admin_cancel_purchase, admin_cancel_auction, admin_extend_auction,
    admin_get_logs, admin_get_reservations, admin_release_reservation,
    admin_get_queue, admin_fulfill, admin_reject, admin_get_raw_config,
    admin_write_item, admin_delete_item, admin_reorder_items,
    admin_start_auction, admin_auction_detail, admin_remove_bid,
    admin_get_changes_log, admin_get_users, admin_set_shop_enabled,
    admin_ban_user, admin_unban_user, is_shop_banned,
    is_admin_banned, admin_ban_admin, admin_unban_admin, _get_admin_banned_ids,
    admin_adjust_ep,
    get_user_notes, add_user_note, delete_user_note,
    set_user_limits,
    admin_refund_purchase, admin_reject_refund,
    get_approved_privilege_level, get_approved_privilege_levels,
    ensure_privilege_approval, get_pending_privilege_approval_for_user,
    get_pending_privilege_approvals, approve_privilege, reject_privilege,
    get_shop_admin_permission_override, get_shop_admin_permission_overrides,
    set_shop_admin_permission_override, reset_shop_admin_permission_override,
)
from shop.creator import (
    is_creator as _is_creator,
    submit_application as _creator_submit_application,
    get_application_status as _creator_get_application_status,
    list_applications as _creator_list_applications,
    approve_application as _creator_approve_application,
    reject_application as _creator_reject_application,
    get_creator_items as _creator_get_items,
    owns_auction as _creator_owns_auction,
    submit_item_request as _creator_submit_item_request,
    list_item_requests as _creator_list_item_requests,
    approve_item_request as _creator_approve_item_request,
    reject_item_request as _creator_reject_item_request,
    update_own_item_stock as _creator_update_stock,
    update_own_item_active as _creator_update_active,
    get_creator_orders as _creator_get_orders,
    fulfill_own_order as _creator_fulfill_order,
    reject_own_order as _creator_reject_order,
    get_all_creator_ids as _get_all_creator_ids,
    grant_creator_flag_standalone as _creator_grant_flag,
    revoke_creator_flag as _creator_revoke_flag,
    list_creators_with_usernames as _list_creators_with_usernames,
)


# Guild-member gate for all shop endpoints
def _shop_disabled_response():
    message = _shop_get_disabled_message()
    return (
        jsonify({
            "shop_enabled": False,
            "coming_soon": message == "Coming soon",
            "message": message,
        }),
        503,
    )

_SHOP_MAINTENANCE_BOOL_FIELDS = (
    "shop_visible",
    "show_items",
    "show_balance_bar",
    "show_orders",
)
_SHOP_MAINTENANCE_AUDIENCE_TYPES = {"normal_users", "chief_admins", "parliament_admins"}
_ADMIN_MAINTENANCE_BOOL_FIELDS = (
    "admin_visible",
    "show_items_tab",
    "allow_item_edit",
    "show_queue_tab",
    "allow_queue_actions",
    "show_logs_tab",
    "show_users_tab",
    "allow_user_edit",
)
_ADMIN_MAINTENANCE_AUDIENCE_TYPES = {"creators", "chief_admins", "parliament_admins"}
_ADMIN_MAINTENANCE_SCOPE_FLAGS = {
    "items": "show_items_tab",
    "queue": "show_queue_tab",
    "logs": "show_logs_tab",
    "users": "show_users_tab",
}
_ADMIN_MAINTENANCE_ACTION_FLAGS = {
    "items_edit": "allow_item_edit",
    "queue_actions": "allow_queue_actions",
    "users_edit": "allow_user_edit",
}

def _parse_maintenance_audience(raw_tokens, allowed_tokens) -> tuple[set, set]:
    includes: set = set()
    excludes: set = set()
    if not isinstance(raw_tokens, list):
        return includes, excludes
    for entry in raw_tokens:
        text = str(entry or "").strip().lower()
        if not text:
            continue
        is_exclude = text.startswith("!")
        token = text[1:] if is_exclude else text
        if token not in allowed_tokens:
            continue
        if is_exclude:
            excludes.add(token)
        else:
            includes.add(token)
    return includes, excludes

def _audience_applies_to_user(raw_tokens, user_type: str | None, allowed_tokens: set) -> bool:
    if user_type is None:
        return False
    includes, excludes = _parse_maintenance_audience(raw_tokens, allowed_tokens)
    if user_type in excludes:
        return False
    if includes and user_type not in includes:
        return False
    return True

def _maintenance_user_type(user: dict | None) -> str | None:
    if _is_owner_user(user):
        return None
    roles = set((user or {}).get("roles") or [])
    if roles & _PARLIAMENT_PLUS:
        return "parliament_admins"
    if roles & _CHIEF_PLUS:
        return "chief_admins"
    return "normal_users"

def _admin_maintenance_user_type(user: dict | None) -> str | None:
    if _is_owner_user(user):
        return None
    roles = set((user or {}).get("roles") or [])
    if roles & _PARLIAMENT_PLUS:
        return "parliament_admins"
    if roles & _CHIEF_PLUS:
        return "chief_admins"
    discord_id = str((user or {}).get("id") or "").strip()
    if discord_id and _is_creator(discord_id):
        return "creators"
    return None

def _maintenance_applies_to_user(settings: dict | None, user: dict | None) -> bool:
    user_type = _maintenance_user_type(user)
    if user_type is None:
        return False
    if not isinstance(settings, dict):
        return True
    raw = settings.get("affected_user_types")
    if not isinstance(raw, list) or not raw:
        return True
    return _audience_applies_to_user(raw, user_type, _SHOP_MAINTENANCE_AUDIENCE_TYPES)

def _admin_maintenance_applies_to_user(settings: dict | None, user: dict | None) -> bool:
    user_type = _admin_maintenance_user_type(user)
    if user_type is None:
        return False
    if not isinstance(settings, dict):
        return True
    raw = settings.get("affected_user_types")
    if not isinstance(raw, list) or not raw:
        return True
    return _audience_applies_to_user(raw, user_type, _ADMIN_MAINTENANCE_AUDIENCE_TYPES)

def _maintenance_settings_for_user(settings: dict | None, user: dict | None) -> dict:
    effective = dict(settings or {})
    if _maintenance_applies_to_user(effective, user):
        return effective
    for field in _SHOP_MAINTENANCE_BOOL_FIELDS:
        effective[field] = True
    return effective

def _admin_maintenance_settings_for_user(
    settings: dict | None,
    user: dict | None,
    shop_enabled: bool | None = None,
) -> dict:
    raw = settings if isinstance(settings, dict) else {}
    effective = {}
    for field in _ADMIN_MAINTENANCE_BOOL_FIELDS:
        effective[field] = _maintenance_flag(raw, field, True)
    effective["affected_user_types"] = raw.get("affected_user_types")
    if shop_enabled is None:
        shop_enabled = _is_shop_enabled()
    if bool(shop_enabled) or not _admin_maintenance_applies_to_user(raw, user):
        for field in _ADMIN_MAINTENANCE_BOOL_FIELDS:
            effective[field] = True
        return effective
    if not effective["show_items_tab"]:
        effective["allow_item_edit"] = False
    if not effective["show_queue_tab"]:
        effective["allow_queue_actions"] = False
    if not effective["show_users_tab"]:
        effective["allow_user_edit"] = False
    has_any_tab = bool(
        effective["show_items_tab"]
        or effective["show_queue_tab"]
        or effective["show_logs_tab"]
        or effective["show_users_tab"]
    )
    if not has_any_tab:
        effective["admin_visible"] = False
    if not effective["admin_visible"]:
        effective["show_items_tab"] = False
        effective["allow_item_edit"] = False
        effective["show_queue_tab"] = False
        effective["allow_queue_actions"] = False
        effective["show_logs_tab"] = False
        effective["show_users_tab"] = False
        effective["allow_user_edit"] = False
    return effective

def _admin_maintenance_denied_response(
    message: str,
    effective_settings: dict | None = None,
    user: dict | None = None,
):
    payload = {
        "error": message,
        "maintenance_restricted": True,
    }
    if isinstance(effective_settings, dict):
        payload["admin_maintenance_settings"] = effective_settings
    effective_shop_settings = _maintenance_settings_for_user(_shop_get_maintenance_settings() or {}, user)
    if isinstance(effective_shop_settings, dict):
        payload["maintenance_settings"] = effective_shop_settings
    return jsonify(payload), 403

def _admin_maintenance_guard(user: dict | None, maintenance_scope: str | None = None, maintenance_action: str | None = None):
    effective_settings = _admin_maintenance_settings_for_user(_shop_get_admin_maintenance_settings() or {}, user)
    if not _maintenance_flag(effective_settings, "admin_visible", True):
        return _admin_maintenance_denied_response(
            "Admin Shop + Creator Studio is unavailable during maintenance.",
            effective_settings,
            user=user,
        )
    scope_key = _ADMIN_MAINTENANCE_SCOPE_FLAGS.get(str(maintenance_scope or "").strip().lower())
    if scope_key and not _maintenance_flag(effective_settings, scope_key, True):
        return _admin_maintenance_denied_response(
            "This section is unavailable during maintenance.",
            effective_settings,
            user=user,
        )
    action_key = _ADMIN_MAINTENANCE_ACTION_FLAGS.get(str(maintenance_action or "").strip().lower())
    if action_key and not _maintenance_flag(effective_settings, action_key, True):
        return _admin_maintenance_denied_response(
            "This action is unavailable during maintenance.",
            effective_settings,
            user=user,
        )
    return None

def _shop_disabled_payload(extra: dict | None = None, user: dict | None = None, maintenance_settings: dict | None = None) -> dict:
    message = _shop_get_disabled_message()
    raw_settings = maintenance_settings if isinstance(maintenance_settings, dict) else (_shop_get_maintenance_settings() or {})
    effective_settings = _maintenance_settings_for_user(raw_settings, user)
    maintenance_view_only = bool(effective_settings.get("shop_visible", True))
    payload = {
        "shop_enabled": False,
        "coming_soon": message == "Coming soon",
        "message": message,
        "maintenance_view_only": maintenance_view_only,
        "maintenance_settings": effective_settings,
    }
    if isinstance(extra, dict):
        payload.update(extra)
    return payload
def _maintenance_flag(settings: dict | None, key: str, default: bool = True) -> bool:
    if not isinstance(settings, dict):
        return bool(default)
    value = settings.get(key, default)
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}

def _is_shop_enabled() -> bool:
    return bool(_shop_get_enabled(default=False))

def _owner_discord_id() -> str | None:
    owner = str(os.environ.get("OWNER") or "").strip()
    if not owner:
        return None
    if owner.startswith("<@") and owner.endswith(">"):
        owner = owner.strip("<@!>").strip()
    return owner if owner.isdigit() else None

def _maybe_notify_owner_maintenance_eta_elapsed() -> None:
    owner_id = _owner_discord_id()
    if not owner_id:
        return
    claim = _shop_claim_due_maintenance_eta_notification(actor="system:maintenance-eta")
    if not claim:
        return
    eta_iso = str(claim.get("eta_iso") or "").strip()
    eta_label = eta_iso
    try:
        eta_dt = _dt.fromisoformat(eta_iso.replace("Z", "+00:00"))
        if eta_dt.tzinfo is None:
            eta_dt = eta_dt.replace(tzinfo=_tz.utc)
        eta_label = eta_dt.astimezone(_tz.utc).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        pass
    _dm_in_background(
        owner_id,
        f"Shop maintenance ETA reached ({eta_label}). The shop is still OFF and was not turned back on automatically.",
        low_urgency=False,
    )

def _is_owner_user(user: dict | None) -> bool:
    owner = str(os.environ.get("OWNER") or "").strip()
    if not owner or not isinstance(user, dict):
        return False
    user_id = str(user.get("id") or "").strip()
    owner_id = owner
    if owner.startswith("<@") and owner.endswith(">"):
        owner_id = owner.strip("<@!>").strip()
    if owner_id and owner_id == user_id:
        return True
    owner_l = owner.lower()
    username = str(user.get("username") or "").strip().lower()
    nick = str(user.get("nick") or "").strip().lower()
    discriminator = str(user.get("discriminator") or "").strip()
    tag = (f"{username}#{discriminator}".lower()) if username and discriminator else ""
    return owner_l in {username, nick, tag}

def _shop_user_is_banned(mc_uuid):
    if g.get("shop_api_user"):
        return is_shop_banned(mc_uuid, fail_closed=True)
    return is_shop_banned(mc_uuid)


def _require_guild_member(require_shop_enabled: bool = True):
    user = g.get("shop_api_user")
    err = None
    if user is None:
        user, err = _require_login()
    if err:
        return None, err
    if not is_guild_member(user.get("roles") or []):
        return None, (jsonify({"error": "Shop is only available to guild members"}), 403)
    # Check shop ban (admins bypass)
    user_roles = set(user.get("roles") or [])
    if g.get("shop_api_user") or (not (user_roles & _SHOP_ADMIN) and not _is_owner_user(user)):
        mc_uuid, _ = resolve_uuid_for_user(user.get("id", ""))
        if mc_uuid and _shop_user_is_banned(mc_uuid):
            return None, (jsonify({"error": "You have been banned from the shop"}), 403)
    if require_shop_enabled and not _is_shop_enabled():
        return None, _shop_disabled_response()
    return user, None


def _shop_viewer_context():
    """Return public-browse context for catalogue endpoints.

    Shop catalogue is visible to everyone. Interaction (cart, orders, buy,
    bid, donate) still requires a logged-in guild member who is not banned.
    """
    user = g.get("shop_api_user") or session.get("user")
    logged_in = bool(user)
    roles = (user or {}).get("roles") or []
    member = bool(user and is_guild_member(roles))
    banned = False
    admin_banned_flag = False
    if user and (g.get("shop_api_user") or not _is_owner_user(user)):
        role_set = set(roles)
        if member and (g.get("shop_api_user") or not (role_set & _SHOP_ADMIN)):
            mc_uuid, _ = resolve_uuid_for_user(user.get("id", ""))
            if mc_uuid and _shop_user_is_banned(mc_uuid):
                banned = True
        if (role_set & _SHOP_ADMIN) and is_admin_banned(user.get("id")):
            admin_banned_flag = True
    can_interact = bool(member and not banned)
    return {
        "user": user,
        "logged_in": logged_in,
        "is_guild_member": member,
        "can_interact": can_interact,
        "shop_banned": banned,
        "admin_banned": admin_banned_flag,
        "roles": roles if member else [],
        "discord_id": (user or {}).get("id", "") if logged_in else "",
        "is_shop_admin": bool(
            not g.get("shop_api_user") and member and (
                (set(roles) & _SHOP_ADMIN) or _is_owner_user(user)
            )
        ),
    }


# EP balance endpoint (shop system)
@app.route("/api/shop/state")
@rate_limit(60)
def shop_state():
    """Public shop state. Catalogue is browseable by everyone."""
    ctx = _shop_viewer_context()
    user = ctx["user"]
    _maybe_notify_owner_maintenance_eta_elapsed()
    state = _shop_get_state() or {}
    raw_maintenance_settings = state.get("maintenance_settings") or _shop_get_maintenance_settings() or {}
    maintenance_settings = _maintenance_settings_for_user(raw_maintenance_settings, user)
    enabled = bool(state.get("shop_enabled"))
    if not enabled:
        _track_server("shop", {"action": "disabled_view"}, user_id=ctx["discord_id"])
    message = None if enabled else (state.get("message") or _shop_get_disabled_message())
    maintenance_view_only = bool((not enabled) and maintenance_settings.get("shop_visible", True))
    return jsonify({
        **state,
        "shop_enabled": enabled,
        "coming_soon": False if enabled else bool(state.get("coming_soon", message == "Coming soon")),
        "message": message,
        "maintenance_view_only": maintenance_view_only,
        "maintenance_settings": maintenance_settings,
        "logged_in": ctx["logged_in"],
        "is_guild_member": ctx["is_guild_member"],
        "can_interact": ctx["can_interact"],
        "shop_banned": ctx["shop_banned"],
        "admin_banned": ctx["admin_banned"],
    })

@app.route("/api/me/ep-balance")
@rate_limit(60)
def me_ep_balance():
    """Return the logged-in user's EP balance breakdown."""
    user, err = _require_guild_member(require_shop_enabled=False)
    if err:
        return err
    if not _is_shop_enabled():
        return jsonify(_shop_disabled_payload({"linked": False}, user=user)), 200
    discord_id = user.get("id", "")
    mc_uuid, mc_username = resolve_uuid_for_user(discord_id)
    if not mc_uuid:
        return jsonify({
            "linked": False,
            "error": "No linked Minecraft account found",
        }), 200

    balance = fetch_ep_balance(mc_uuid)
    _track_server("shop", {"action": "balance"}, user_id=discord_id)

    current_cycle = _points_get_cycle_id()
    _, cycle_end = _points_get_cycle_bounds(current_cycle)

    return jsonify({
        "linked":          True,
        "uuid":            mc_uuid,
        "username":        mc_username,
        **balance,
        "current_cycle_id": current_cycle,
        "cycle_ends_at":   cycle_end.isoformat(),
    })


# Shop stats (account modal)
@app.route("/api/me/shop-stats")
@rate_limit(30)
def me_shop_stats():
    """Return the calling user's shop activity summary for the account modal."""
    user, err = _require_guild_member(require_shop_enabled=False)
    if err:
        return err
    discord_id = user.get("id", "")
    mc_uuid, mc_username = resolve_uuid_for_user(discord_id)
    if not mc_uuid:
        return jsonify({"linked": False})
    balance = fetch_ep_balance(mc_uuid)
    total_orders = 0
    total_bids = 0
    auctions_won = 0
    recent = []
    if os.path.isfile(_SHOP_DB):
        try:
            conn = _sqlite3.connect(_SHOP_DB, timeout=5)
            conn.row_factory = _sqlite3.Row
            # counts
            row = conn.execute(
                "SELECT COUNT(*) FROM bin_purchases WHERE uuid = ?", (mc_uuid,)
            ).fetchone()
            if row:
                total_orders = int(row[0])
            row = conn.execute(
                "SELECT COUNT(*) FROM bids WHERE uuid = ?", (mc_uuid,)
            ).fetchone()
            if row:
                total_bids = int(row[0])
            row = conn.execute(
                "SELECT COUNT(*) FROM bids WHERE uuid = ? AND is_winning = 1", (mc_uuid,)
            ).fetchone()
            if row:
                auctions_won = int(row[0])
            # recent activity: last 10 purchases + bids merged by date
            purchases = conn.execute(
                "SELECT purchase_id AS id, item_id, 'purchase' AS type, "
                "       ep_spent, purchased_at AS ts "
                "FROM bin_purchases WHERE uuid = ? "
                "ORDER BY purchased_at DESC LIMIT 10",
                (mc_uuid,),
            ).fetchall()
            bids_rows = conn.execute(
                "SELECT b.bid_id AS id, a.item_id, 'bid' AS type, "
                "       b.amount AS ep_spent, b.placed_at AS ts "
                "FROM bids b LEFT JOIN auctions a ON a.auction_id = b.auction_id "
                "WHERE b.uuid = ? "
                "ORDER BY b.placed_at DESC LIMIT 10",
                (mc_uuid,),
            ).fetchall()
            conn.close()
            merged = [dict(r) for r in purchases] + [dict(r) for r in bids_rows]
            merged.sort(key=lambda x: x.get("ts") or "", reverse=True)
            # resolve item names
            from shop.items import get_item_unfiltered as _get_item
            for entry in merged[:10]:
                item = _get_item(entry.get("item_id") or "")
                entry["item_name"] = item.get("name", entry.get("item_id", "")) if item else entry.get("item_id", "")
            recent = merged[:10]
        except _sqlite3.Error:
            pass
    return jsonify({
        "linked": True,
        "uuid": mc_uuid,
        "username": mc_username,
        "total_ep": balance.get("total_ep", 0),
        "clean_ep": balance.get("clean_ep", 0),
        "dirty_ep": balance.get("dirty_ep", 0),
        "reserved_ep": balance.get("reserved_clean", 0) + balance.get("reserved_dirty", 0),
        "total_orders": total_orders,
        "total_bids": total_bids,
        "auctions_won": auctions_won,
        "recent": recent,
    })

# Shop bin endpoints
@app.route("/api/shop/bin")
@rate_limit(60)
def shop_bin_list():
    """Return visible bin items. Public browse; interaction flags included."""
    ctx = _shop_viewer_context()
    user = ctx["user"]
    user_roles = ctx["roles"]
    _is_admin = ctx["is_shop_admin"]
    access_meta = {
        "logged_in": ctx["logged_in"],
        "is_guild_member": ctx["is_guild_member"],
        "can_interact": ctx["can_interact"],
    }
    if not _is_shop_enabled():
        maintenance_settings = _maintenance_settings_for_user(_shop_get_maintenance_settings() or {}, user)
        show_items = _maintenance_flag(maintenance_settings, "show_items", True)
        can_view_items = show_items
        result = list_bin_items(
            user_roles=user_roles,
            discord_id=ctx["discord_id"],
            is_shop_admin=_is_admin,
        )
        ro_items = []
        if can_view_items:
            for item in result.get("items") or []:
                if not isinstance(item, dict):
                    continue
                ro_item = dict(item)
                ro_item["active"] = False
                ro_items.append(ro_item)
        payload = {
            **result,
            "items": ro_items,
            "item_order": (result.get("item_order") or []) if can_view_items else [],
            "read_only": True,
            **access_meta,
        }
        payload.update(_shop_disabled_payload(user=user, maintenance_settings=maintenance_settings))
        return jsonify(payload), 200
    result = list_bin_items(
        user_roles=user_roles,
        discord_id=ctx["discord_id"],
        is_shop_admin=_is_admin,
    )
    result.update(access_meta)
    _track_server("shop", {"action": "view"}, user_id=ctx["discord_id"])
    return jsonify(result)


@app.route("/api/shop/bin/cart/checkout", methods=["POST"])
@rate_limit(3, 60)
def shop_bin_cart_checkout():
    """Atomic multi-item cart checkout."""
    user, err = _require_guild_member()
    if err:
        return err
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    items_raw = body.get("items")
    if not isinstance(items_raw, list) or not items_raw:
        return jsonify({"error": "items must be a non-empty array"}), 400
    if len(items_raw) > 20:
        return jsonify({"error": "Cart cannot contain more than 20 distinct items"}), 400
    cart = []
    for entry in items_raw:
        if not isinstance(entry, dict):
            return jsonify({"error": "Each cart entry must be an object"}), 400
        raw_item_id = entry.get("item_id")
        item_id = raw_item_id.strip() if isinstance(raw_item_id, str) else ""
        if not item_id:
            return jsonify({"error": "Each cart entry must have item_id"}), 400
        try:
            qty = int(entry.get("quantity", 1))
        except (TypeError, ValueError, OverflowError):
            return jsonify({"error": f"quantity must be an integer for item {item_id!r}"}), 400
        if qty < 1:
            return jsonify({"error": f"quantity must be >= 1 for item {item_id!r}"}), 400
        ack = entry.get("acknowledged_spend") or {}
        if not isinstance(ack, dict):
            return jsonify({"error": "acknowledged_spend must be an object"}), 400
        try:
            if ack:
                ack = {"clean_ep": int(ack.get("clean_ep", 0)), "dirty_ep": int(ack.get("dirty_ep", 0))}
        except (TypeError, ValueError, OverflowError):
            return jsonify({"error": "acknowledged_spend values must be integers"}), 400
        vi_raw = entry.get("variant_index")
        try:
            vi = int(vi_raw) if vi_raw is not None else None
        except (TypeError, ValueError, OverflowError):
            return jsonify({"error": f"variant_index must be an integer for item {item_id!r}"}), 400
        cart.append({
            "item_id": item_id,
            "quantity": qty,
            "variant_index": vi,
            "acknowledged_spend": ack,
        })
    try:
        results = execute_cart_checkout(
            discord_id=user.get("id", ""),
            user_roles=user.get("roles") or [],
            cart_items=cart,
        )
        _track_server("shop", {"action": "checkout_done", "step": len(cart)},
                      user_id=user.get("id", ""))
        return jsonify({"ok": True, "items": results})
    except PurchaseError as exc:
        return jsonify({"error": exc.message}), exc.status
    except InsufficientFunds as exc:
        return jsonify({
            "error": str(exc),
            "needed": exc.needed,
            "available": exc.available,
        }), 402


@app.route("/api/shop/bin/purchase", methods=["POST"])
@rate_limit(5, 60)
def shop_bin_purchase():
    """Execute a bin purchase."""
    user, err = _require_guild_member()
    if err:
        return err
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    raw_item_id = body.get("item_id")
    item_id = raw_item_id.strip() if isinstance(raw_item_id, str) else ""
    if not item_id:
        return jsonify({"error": "item_id is required"}), 400
    ack = body.get("acknowledged_spend") or {}
    if not isinstance(ack, dict):
        return jsonify({"error": "acknowledged_spend must be an object"}), 400
    try:
        ack_clean = int(ack.get("clean_ep", 0)) if isinstance(ack, dict) and ack else None
        ack_dirty = int(ack.get("dirty_ep", 0)) if isinstance(ack, dict) and ack else None
    except (TypeError, ValueError, OverflowError):
        return jsonify({"error": "acknowledged_spend values must be integers"}), 400
    try:
        result = execute_bin_purchase(
            discord_id=user.get("id", ""),
            user_roles=user.get("roles") or [],
            item_id=item_id,
            acknowledged_clean=ack_clean,
            acknowledged_dirty=ack_dirty,
        )
        _track_server("shop", {"action": "checkout_done", "item": item_id},
                      user_id=user.get("id", ""))
        return jsonify({"ok": True, **result})
    except PurchaseError as exc:
        return jsonify({"error": exc.message}), exc.status
    except InsufficientFunds as exc:
        return jsonify({
            "error": str(exc),
            "needed": exc.needed,
            "available": exc.available,
        }), 402


def _track_cart_change(discord_id, before, after):
    """Record what a cart save actually changed.

    The endpoint receives the whole cart, so an add or a remove only means
    something when compared against what was stored before it. Done here rather
    than in the browser because this is the side that knows both states.
    """
    for item_id, qty in after.items():
        if item_id not in before:
            _track_server("shop", {"action": "cart_add", "item": item_id, "step": qty},
                          user_id=discord_id)
        elif before[item_id] != qty:
            _track_server("shop", {"action": "qty_change", "item": item_id, "step": qty},
                          user_id=discord_id)
    for item_id in before:
        if item_id not in after:
            _track_server("shop", {"action": "cart_remove", "item": item_id},
                          user_id=discord_id)


# Shop cart persistence endpoints
@app.route("/api/shop/cart")
@rate_limit(60)
def shop_cart_get():
    """Return the logged-in user's persisted cart as [{item_id, quantity}]."""
    user, err = _require_guild_member(require_shop_enabled=False)
    if err:
        return err
    if not _is_shop_enabled():
        maintenance_settings = _maintenance_settings_for_user(_shop_get_maintenance_settings() or {}, user)
        show_items = _maintenance_flag(maintenance_settings, "show_items", True)
        can_view_items = show_items
        if not can_view_items:
            return jsonify(_shop_disabled_payload({
                "maintenance_settings": maintenance_settings,
                "ok": True,
                "items": [],
                "read_only": True,
            }, user=user, maintenance_settings=maintenance_settings)), 200
        items = get_cart(user.get("id", ""))
        return jsonify(_shop_disabled_payload({
            "maintenance_settings": maintenance_settings,
            "ok": True,
            "items": items,
            "read_only": True,
        }, user=user, maintenance_settings=maintenance_settings)), 200
    items = get_cart(user.get("id", ""))
    return jsonify({"ok": True, "items": items})


@app.route("/api/shop/cart", methods=["PUT"])
@rate_limit(30, 60)
def shop_cart_save():
    """Atomically replace the logged-in user's persisted cart."""
    user, err = _require_guild_member()
    if err:
        return err
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    items_raw = body.get("items")
    if not isinstance(items_raw, list):
        return jsonify({"error": "items must be an array"}), 400
    items = []
    for entry in items_raw:
        if not isinstance(entry, dict):
            continue
        item_id = (entry.get("item_id") or "").strip()
        try:
            qty = int(entry.get("quantity", 1))
        except (TypeError, ValueError):
            continue
        vi_raw = entry.get("variant_index")
        vi = int(vi_raw) if vi_raw is not None else None
        if item_id and qty >= 1:
            items.append({"item_id": item_id, "quantity": qty, "variant_index": vi})
    stored = {}
    for entry in (get_cart(user.get("id", "")) or []):
        if isinstance(entry, dict) and entry.get("item_id"):
            stored[entry["item_id"]] = int(entry.get("quantity") or 1)
    ok = save_cart(user.get("id", ""), items)
    _track_cart_change(user.get("id", ""), stored,
                       {entry["item_id"]: entry["quantity"] for entry in items})
    return jsonify({"ok": ok})


# Shop auction endpoints

@app.route("/api/shop/auctions")
@rate_limit(60)
def shop_auction_list():
    """Return active + recently-closed auctions. Public browse."""
    ctx = _shop_viewer_context()
    user = ctx["user"]
    user_roles = ctx["roles"]
    _is_admin = ctx["is_shop_admin"]
    access_meta = {
        "logged_in": ctx["logged_in"],
        "is_guild_member": ctx["is_guild_member"],
        "can_interact": ctx["can_interact"],
    }
    if not _is_shop_enabled():
        maintenance_settings = _maintenance_settings_for_user(_shop_get_maintenance_settings() or {}, user)
        show_items = _maintenance_flag(maintenance_settings, "show_items", True)
        can_view_items = show_items
        result = list_auctions(discord_id=ctx["discord_id"],
                               user_roles=user_roles,
                               is_shop_admin=_is_admin)
        ro_auctions = []
        if can_view_items:
            for auction in result.get("auctions") or []:
                if not isinstance(auction, dict):
                    continue
                ro_auction = dict(auction)
                ro_auction["active"] = False
                ro_auctions.append(ro_auction)
        payload = {
            **result,
            "auctions": ro_auctions,
            "read_only": True,
            **access_meta,
        }
        payload.update(_shop_disabled_payload(user=user, maintenance_settings=maintenance_settings))
        return jsonify(payload), 200
    result = list_auctions(discord_id=ctx["discord_id"],
                           user_roles=user_roles,
                           is_shop_admin=_is_admin)
    result.update(access_meta)
    return jsonify(result)


@app.route("/api/shop/auctions/bid", methods=["POST"])
@rate_limit(10, 60)
def shop_auction_bid():
    """Place a bid on an active auction."""
    user, err = _require_guild_member()
    if err:
        return err
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    auction_id = (body.get("auction_id") or "").strip()
    if not auction_id:
        return jsonify({"error": "auction_id is required"}), 400
    try:
        amount = int(body.get("amount", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be an integer"}), 400
    if amount <= 0:
        return jsonify({"error": "amount must be positive"}), 400
    if amount > 999999:
        return jsonify({"error": "amount cannot exceed 999,999"}), 400
    try:
        result = place_bid(
            discord_id=user.get("id", ""),
            user_roles=user.get("roles") or [],
            auction_id=auction_id,
            amount=amount,
        )
        return jsonify({"ok": True, **result})
    except PurchaseError as exc:
        return jsonify({"error": exc.message}), exc.status
    except InsufficientFunds as exc:
        return jsonify({
            "error": str(exc),
            "needed": exc.needed,
            "available": exc.available,
        }), 402


# Shop donation endpoints

@app.route("/api/shop/donate", methods=["POST"])
@rate_limit(10, 60)
def shop_donate():
    """Submit an LE donation ticket."""
    user, err = _require_guild_member()
    if err:
        return err
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    try:
        le_amount = int(body.get("le_amount", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "le_amount must be an integer"}), 400
    if le_amount <= 0:
        return jsonify({"error": "le_amount must be positive"}), 400
    if le_amount > 6400:
        return jsonify({"error": "le_amount cannot exceed 6,400 LE"}), 400
    try:
        result = submit_donation(
            discord_id=user.get("id", ""),
            le_amount=le_amount,
        )
        return jsonify({"ok": True, **result})
    except PurchaseError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/shop/donations")
@rate_limit(30)
def shop_donation_history():
    """Return the logged-in user's donation history."""
    user, err = _require_guild_member(require_shop_enabled=False)
    if err:
        return err
    if not _is_shop_enabled():
        return jsonify(_shop_disabled_payload({
            "linked": False,
            "tickets": [],
        }, user=user)), 200
    return jsonify(get_donation_history(discord_id=user.get("id", "")))


@app.route("/api/shop/orders")
@rate_limit(30)
def shop_orders():
    """Return the logged-in user's full order history."""
    user, err = _require_guild_member(require_shop_enabled=False)
    if err:
        return err
    if not _is_shop_enabled():
        maintenance_settings = _maintenance_settings_for_user(_shop_get_maintenance_settings() or {}, user)
        show_orders = _maintenance_flag(maintenance_settings, "show_orders", True)
        can_view_orders = show_orders
        if can_view_orders:
            result = get_order_history(discord_id=user.get("id", ""))
            result["read_only"] = True
            result.update(_shop_disabled_payload(user=user, maintenance_settings=maintenance_settings))
            return jsonify(result), 200
        return jsonify(_shop_disabled_payload({
            "maintenance_settings": maintenance_settings,
            "linked": False,
            "purchases": [],
            "bids": [],
            "donations": [],
        }, user=user, maintenance_settings=maintenance_settings)), 200
    return jsonify(get_order_history(discord_id=user.get("id", "")))


@app.route("/api/shop/orders/refund", methods=["POST"])
@rate_limit(3, 600)
def shop_request_refund():
    """Request a refund for a fulfilled purchase (one at a time)."""
    user, err = _require_guild_member()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    purchase_id = (body.get("purchase_id") or "").strip()
    reason = (body.get("reason") or "").strip()[:100]
    if not purchase_id:
        return jsonify({"error": "purchase_id is required"}), 400
    if not reason:
        return jsonify({"error": "Reason is required"}), 400
    from shop.orders import request_refund
    result = request_refund(user.get("id", ""), purchase_id, reason)
    return jsonify(result), 200 if result.get("ok") else 400


# Quest board endpoints
_QUEST_ADMIN = set(_QUEST_MANAGE_ACCESS)

def _quest_role_level(roles):
    roles = set(roles or [])
    if roles & _PARLIAMENT_PLUS:
        return 2
    return 1 if roles & _QUEST_ADMIN else 0


def _quest_user_level(user, *, create_request=True):
    if _is_owner_user(user):
        return 3, False
    return _quest_access.effective_level(
        str(user.get("id") or ""), _quest_actor(user), _quest_role_level(user.get("roles")),
        create_request=create_request,
    )


def _quest_hr_access(user, level, access=None):
    if level > 0 or not (set(user.get("roles") or []) & _QUEST_HR_ACCESS):
        return False
    access = access if access is not None else _quest_access.get_access(user.get("id", ""))
    return access["override_level"] is None


def _quest_effective_maintenance(settings, user, section):
    effective = dict(settings[section])
    fields = _quest_access.BOARD_FIELDS if section == "board" else _quest_access.ADMIN_FIELDS
    level, _ = _quest_user_level(user, create_request=False) if user else (0, False)
    user_type = "parliament_admins" if level >= 2 else "quest_managers" if level == 1 else "normal_users"
    applies = not _is_owner_user(user) and _audience_applies_to_user(
        effective.get("affected_user_types"), user_type, set(_quest_access.AUDIENCES),
    )
    if settings["enabled"] or not applies:
        effective.update(dict.fromkeys(fields, True))
    if section == "admin" and user and _quest_hr_access(user, level):
        effective.update(dict.fromkeys(
            ("allow_quest_edit", "show_logs_tab", "show_users_tab", "allow_user_edit"), False,
        ))
    return effective


def _require_quest_member(*, action=False):
    user, err = _require_login()
    if err:
        return None, err
    if not _is_owner_user(user) and not is_guild_member(user.get("roles") or []):
        return None, (jsonify({"error": "Quests are only available to guild members"}), 403)
    if not _is_owner_user(user) and _quest_access.get_access(user.get("id", ""))["board_banned"]:
        return None, (jsonify({"error": "You have been banned from the quest board"}), 403)
    settings = _quest_access.get_settings()
    effective = _quest_effective_maintenance(settings, user, "board")
    if not effective["board_visible"]:
        return None, (jsonify({"error": "Quest board is unavailable during maintenance"}), 503)
    if action and not settings["enabled"] and not _is_owner_user(user):
        return None, (jsonify({"error": "Quest board is under maintenance"}), 503)
    return user, None


def _require_quest_admin(scope=None, action=None):
    user, err = _require_login()
    if err:
        return None, err
    access = _quest_access.get_access(user.get("id", ""))
    if not _is_owner_user(user) and access["admin_banned"]:
        return None, (jsonify({"error": "You have been banned from manage quests"}), 403)
    level, pending = _quest_user_level(user)
    hr_access = _quest_hr_access(user, level, access)
    if level <= 0 and not hr_access:
        message = "Your quest management privileges are pending owner approval" if pending else "Insufficient permissions"
        return None, (jsonify({"error": message}), 403)
    if hr_access and (scope not in ("quests", "queue") or action not in (None, "le")):
        return None, (jsonify({"error": "Insufficient permissions"}), 403)
    settings = _quest_effective_maintenance(_quest_access.get_settings(), user, "admin")
    scope_flag = {"quests": "show_quests_tab", "queue": "show_queue_tab",
                  "logs": "show_logs_tab", "users": "show_users_tab"}.get(scope)
    action_flag = {"quests": "allow_quest_edit", "queue": "allow_queue_actions", "le": "allow_queue_actions",
                   "users": "allow_user_edit"}.get(action)
    if not settings["admin_visible"] or (scope_flag and not settings[scope_flag]) or (
        action_flag and not settings[action_flag]
    ):
        return None, (jsonify({"error": "This section is unavailable during maintenance"}), 403)
    return user, None


def _quest_actor(user: dict) -> str:
    return str(user.get("nick") or user.get("username") or user.get("id") or "Unknown")[:80]


def _maybe_notify_quest_maintenance_eta():
    owner_id = _owner_discord_id()
    eta = _quest_access.claim_due_eta() if owner_id and not _quest_access.get_settings()["enabled"] else None
    if eta:
        _dm_in_background(owner_id, f"Quest board maintenance ETA reached ({eta}). The board is still off.", low_urgency=False)


@app.route("/api/quests")
@rate_limit(60)
def quests_list():
    _maybe_notify_quest_maintenance_eta()
    viewer = session.get("user")
    if viewer and not _is_owner_user(viewer) and _quest_access.get_access(viewer.get("id", ""))["board_banned"]:
        return jsonify({"error": "You have been banned from the quest board"}), 403
    settings = _quest_effective_maintenance(_quest_access.get_settings(), viewer, "board")
    viewer = viewer or {}
    return jsonify({"quests": _list_public_quests(
                        viewer.get("id", ""), viewer.get("roles") or [], _load_current_guild_join_dates,
                    ) if settings["board_visible"] and settings["show_quests"] else [],
                    "metrics": _quest_metric_options()})


@app.route("/api/quests/me")
@rate_limit(60)
def quests_me():
    _maybe_notify_quest_maintenance_eta()
    user, err = _require_quest_member()
    if err:
        return err
    settings = _quest_access.get_settings()
    effective = _quest_effective_maintenance(settings, user, "board")
    board = _get_player_quest_board(
        user.get("id", ""), user.get("roles") or [], _load_current_guild_join_dates,
    )
    if not effective["show_quests"]:
        board["quests"] = []
    if not effective["show_claims"]:
        board["claims"] = []
        for quest in board["quests"]:
            quest["active_claim"] = None
            quest["completed"] = False
    if not effective["show_summary"]:
        board.update({"quest_points": None, "badge": None})
    board["maintenance_settings"] = effective
    board["quest_enabled"] = settings["enabled"]
    board["read_only"] = not settings["enabled"] and not _is_owner_user(user)
    if board["read_only"]:
        for quest in board["quests"]:
            quest["can_claim"] = False
            quest["block_reason"] = "Quest board is under maintenance."
    return jsonify(board)


@app.route("/api/quests/claims")
@rate_limit(30)
def quest_claims():
    user, err = _require_quest_member()
    if err:
        return err
    effective = _quest_effective_maintenance(_quest_access.get_settings(), user, "board")
    if not effective["show_claims"]:
        return jsonify({"error": "Claim history is unavailable during maintenance"}), 503
    return jsonify({"claims": _list_player_quest_claims(user.get("id", ""))})


@app.route("/api/quests/<quest_id>/claim", methods=["POST"])
@rate_limit(5, 60)
def quest_claim_submit(quest_id: str):
    user, err = _require_quest_member(action=True)
    if err:
        return err
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    try:
        result = _submit_quest_claim(
            user.get("id", ""),
            quest_id,
            body.get("reward_choice"),
            body.get("proof_url"),
            body.get("proof_note"),
            proof_files=body.get("proof_files"),
            user_roles=user.get("roles") or [],
            join_dates_loader=_load_current_guild_join_dates,
        )
        _track_server("quest", {"action": "claim", "quest": quest_id}, user_id=user.get("id", ""))
        return jsonify(result)
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/state")
@rate_limit(60)
def admin_quests_state():
    user, err = _require_login()
    if err:
        return err
    access = _quest_access.get_access(user.get("id", ""))
    owner = _is_owner_user(user)
    level, pending = _quest_user_level(user, create_request=owner or not access["admin_banned"])
    hr_access = _quest_hr_access(user, level, access)
    settings = _quest_access.get_settings()
    _maybe_notify_quest_maintenance_eta()
    return jsonify({
        "ok": True,
        "can_manage": bool((level or hr_access) and (owner or not access["admin_banned"])),
        "level": level,
        "le_only": hr_access,
        "privilege_pending": pending,
        "admin_banned": bool(access["admin_banned"]) and not owner,
        "board_banned": bool(access["board_banned"]) and not owner,
        "can_toggle": owner,
        "settings": settings,
        "effective_admin_settings": _quest_effective_maintenance(settings, user, "admin"),
        "actor": _quest_actor(user),
        "metrics": _quest_metric_options(),
    })


@app.route("/api/admin/quests/state", methods=["POST"])
@rate_limit(10)
def admin_quests_update_state():
    user, err = _require_login()
    if err:
        return err
    if not _is_owner_user(user):
        return jsonify({"error": "Only the owner can change quest maintenance settings"}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    return jsonify({"ok": True, "settings": _quest_access.update_settings(body, _quest_actor(user))})


@app.route("/api/admin/quests")
@rate_limit(60)
def admin_quests_list():
    _, err = _require_quest_admin("quests")
    if err:
        return err
    return jsonify({"quests": _admin_list_quests(), "metrics": _quest_metric_options()})


@app.route("/api/admin/quests", methods=["POST"])
@rate_limit(20, 60)
def admin_quests_create():
    user, err = _require_quest_admin("quests", "quests")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    try:
        return jsonify(_admin_upsert_quest(body, _quest_actor(user)))
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/<quest_id>", methods=["PUT"])
@rate_limit(20, 60)
def admin_quests_update(quest_id: str):
    user, err = _require_quest_admin("quests", "quests")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    try:
        return jsonify(_admin_upsert_quest(body, _quest_actor(user), quest_id))
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/reorder", methods=["POST"])
@rate_limit(20, 60)
def admin_quests_reorder():
    user, err = _require_quest_admin("quests", "quests")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    try:
        return jsonify(_admin_reorder_quests(body.get("ordered_ids"), _quest_actor(user)))
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/<quest_id>", methods=["DELETE"])
@rate_limit(10, 60)
def admin_quests_delete(quest_id: str):
    user, err = _require_quest_admin("quests", "quests")
    if err:
        return err
    try:
        return jsonify(_admin_delete_quest(quest_id, _quest_actor(user)))
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/<quest_id>/status", methods=["POST"])
@rate_limit(20, 60)
def admin_quests_status(quest_id: str):
    user, err = _require_quest_admin("quests", "quests")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(_admin_set_quest_active(quest_id, body.get("status"), _quest_actor(user)))
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/queue")
@rate_limit(60)
def admin_quests_queue():
    user, err = _require_quest_admin("queue")
    if err:
        return err
    result = _admin_quest_queue()
    if _is_owner_user(user):
        result["privilege_approvals"] = _quest_access.pending_approvals()
    elif _quest_hr_access(user, _quest_user_level(user, create_request=False)[0]):
        result["pending_claims"] = []
    return jsonify(result)


def _queued_quest_claim(claim_id, *, include_pending=True):
    queue = _admin_quest_queue()
    claim = next((item for item in queue["pending_claims"] if item["id"] == claim_id), None) if include_pending else None
    return claim or next((item for item in queue["le_tickets"] if item["claim_id"] == claim_id), None)


@app.route("/api/admin/quests/claims/<claim_id>/proof")
@rate_limit(60)
def admin_quests_claim_proof(claim_id):
    user, err = _require_quest_admin("queue")
    if err:
        return err
    hr_access = _quest_hr_access(user, _quest_user_level(user, create_request=False)[0])
    claim = _queued_quest_claim(claim_id, include_pending=not hr_access)
    if not claim or claim.get("progress_delta") is None:
        return jsonify({"error": "Queued automatic proof not found"}), 404
    fields = ("username", "quest_title", "progress_metric_key", "progress_metric_label", "progress_metric_inferred",
              "progress_target", "progress_start", "progress_end", "progress_delta", "progress_started_at")
    response = jsonify({field: claim.get(field) for field in fields})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/admin/quests/claims/<claim_id>/proof-file")
@rate_limit(120)
def admin_quests_claim_proof_file(claim_id):
    user, err = _require_quest_admin("queue")
    if err:
        return err
    hr_access = _quest_hr_access(user, _quest_user_level(user, create_request=False)[0])
    claim = _queued_quest_claim(claim_id, include_pending=not hr_access)
    proof_url = (claim or {}).get("proof_url") or ""
    if "index" in request.args:
        try:
            index = int(request.args["index"])
            files = (claim or {}).get("proof_files") or []
            proof_url = files[index] if 0 <= index < len(files) else ""
        except (TypeError, ValueError):
            proof_url = ""
    match = _re.fullmatch(r"/uploads/([a-f0-9]{16}_[\w.-]+)", proof_url, _re.I)
    if not match:
        return jsonify({"error": "Queued proof file not found"}), 404
    filename = match.group(1)
    content_types = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".avif": "image/avif",
        ".pdf": "application/pdf",
    }
    content_type = content_types.get(os.path.splitext(filename)[1].lower())
    if not content_type:
        return jsonify({"error": "Proof file cannot be previewed"}), 404
    response = send_from_directory(_UPLOAD_DIR, filename, mimetype=content_type, as_attachment=False)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; frame-ancestors 'self'"
    g.quest_proof_preview = True
    if content_type == "application/pdf":
        g.quest_pdf_preview = True
    return response


@app.route("/api/admin/quests/claims/<claim_id>/review", methods=["POST"])
@rate_limit(20, 60)
def admin_quests_review_claim(claim_id: str):
    user, err = _require_quest_admin("queue", "queue")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(_admin_review_quest_claim(
            claim_id,
            body.get("action"),
            _quest_actor(user),
            body.get("reason"),
        ))
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/le-tickets/<ticket_id>/paid", methods=["POST"])
@rate_limit(20, 60)
def admin_quests_le_paid(ticket_id: str):
    user, err = _require_quest_admin("queue", "le")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(_admin_mark_quest_le_paid(ticket_id, _quest_actor(user), body.get("note")))
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/override", methods=["POST"])
@rate_limit(20, 60)
def admin_quests_override():
    user, err = _require_quest_admin("quests", "quests")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    try:
        return jsonify(_admin_quest_override_grant(
            str(body.get("discord_id") or "").strip(),
            str(body.get("quest_id") or "").strip(),
            body.get("reward_choice"),
            _quest_actor(user),
            body.get("note"),
        ))
    except _QuestError as exc:
        return jsonify({"error": exc.message}), exc.status


@app.route("/api/admin/quests/logs")
@rate_limit(60)
def admin_quests_logs():
    _, err = _require_quest_admin("logs")
    if err:
        return err
    return jsonify(_admin_query_quest_logs(request.args))


@app.route("/api/admin/quests/players")
@rate_limit(60)
def admin_quests_players():
    _, err = _require_quest_admin("users")
    if err:
        return err
    return jsonify({"players": _admin_quest_players()})


def _quest_target_role_level(discord_id, identity=None):
    if _is_owner_user({"id": discord_id}):
        return 3
    try:
        response = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members/{discord_id}",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"}, timeout=10,
        )
        if response.ok:
            member = response.json()
            member_identity = dict(member.get("user") or {}, id=discord_id, nick=member.get("nick"))
            if identity is not None:
                identity["username"] = (member.get("nick") or member_identity.get("global_name")
                                        or member_identity.get("username"))
                identity["hr_role"] = bool(set(member.get("roles") or []) & _QUEST_HR_ACCESS)
            return 3 if _is_owner_user(member_identity) else _quest_role_level(member.get("roles") or [])
    except (requests.RequestException, ValueError):
        pass
    return None


def _quest_target_snapshot(discord_id, role_level, access=None, *, hr_role=False):
    access = access if access is not None else _quest_access.get_access(discord_id)
    if role_level >= 3:
        level = 3
    elif access["override_level"] is not None:
        level = int(access["override_level"])
    else:
        level = min(role_level, int(access["approved_level"]))
    return {
        "default_rank_level": role_level,
        "rank_level": level,
        "permission_override_level": access["override_level"],
        "hr_role": hr_role,
        "hr_access": bool(hr_role and level == 0 and access["override_level"] is None),
        "board_banned": bool(access["board_banned"]),
        "admin_banned": bool(access["admin_banned"]),
    }


@app.route("/api/admin/quests/users")
@rate_limit(10)
def admin_quests_users():
    user, err = _require_quest_admin("users")
    if err:
        return err
    users = _admin_quest_players(include_all=True)
    role_map = {}
    hr_roles = set()
    known_ids = {str(player.get("discord_id") or "") for player in users}
    try:
        after = "0"
        while DISCORD_TOKEN and DISCORD_GUILD_ID:
            response = requests.get(
                f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members",
                params={"limit": 1000, "after": after},
                headers={"Authorization": f"Bot {DISCORD_TOKEN}"}, timeout=10,
            )
            if not response.ok:
                break
            members = response.json()
            for member in members:
                discord_user = member.get("user") or {}
                did = str(discord_user.get("id") or "")
                if did:
                    identity = dict(discord_user, nick=member.get("nick"))
                    role_map[did] = 3 if _is_owner_user(identity) else _quest_role_level(member.get("roles"))
                    if set(member.get("roles") or []) & _QUEST_HR_ACCESS:
                        hr_roles.add(did)
                    if did not in known_ids and (is_guild_member(member.get("roles") or []) or role_map[did]):
                        users.append({
                            "uuid": "discord:" + did, "discord_id": did,
                            "username": member.get("nick") or discord_user.get("global_name") or discord_user.get("username") or did,
                            "quest_points": 0, "badge": "No Badge", "claims": 0,
                            "completed": 0, "pending": 0, "history": [],
                        })
                        known_ids.add(did)
            if len(members) < 1000:
                break
            after = members[-1]["user"]["id"]
    except (requests.RequestException, ValueError, KeyError):
        pass
    access_map = _quest_access.get_all_access()
    for player in users:
        did = str(player.get("discord_id") or "")
        if did:
            verified = did in role_map
            role_level = role_map.get(did, 3 if _is_owner_user({"id": did}) else 0)
            player.update(_quest_target_snapshot(did, role_level, access_map.get(did) or {
                "approved_level": 0, "override_level": None, "board_banned": 0, "admin_banned": 0,
            }, hr_role=did in hr_roles))
            player["roles_verified"] = verified
    level, _ = _quest_user_level(user)
    return jsonify({"users": users, "actor_rank_level": level, "can_manage_permissions": level >= 2})


def _quest_user_management_target(discord_id):
    user, err = _require_quest_admin("users", "users")
    if err:
        return None, None, err
    actor_level, _ = _quest_user_level(user)
    if actor_level < 2:
        return None, None, (jsonify({"error": "Parliament rank required"}), 403)
    if str(user.get("id") or "") == discord_id or _is_owner_user({"id": discord_id}):
        return None, None, (jsonify({"error": "Cannot change your own or the owner's access"}), 403)
    identity = {}
    role_level = _quest_target_role_level(discord_id, identity)
    if role_level is None:
        return None, None, (jsonify({"error": "Unable to verify the user's Discord roles"}), 503)
    target = _quest_target_snapshot(discord_id, role_level, hr_role=identity.get("hr_role", False))
    target.update(identity)
    if max(role_level, target["rank_level"]) >= actor_level:
        return None, None, (jsonify({"error": "Cannot manage a user at your rank or above"}), 403)
    return user, target, None


@app.route("/api/admin/quests/users/<discord_id>/permissions", methods=["POST"])
@rate_limit(10)
def admin_quests_set_permissions(discord_id):
    user, target, err = _quest_user_management_target(discord_id)
    if err:
        return err
    body = request.get_json(silent=True) or {}
    level = None
    if not body.get("reset"):
        try:
            level = int(body.get("level"))
        except (TypeError, ValueError):
            return jsonify({"error": "Permission level is required"}), 400
        actor_level, _ = _quest_user_level(user)
        if level < 0 or level > 2 or level >= actor_level:
            return jsonify({"error": "You can only assign a level below your own"}), 403
    _quest_access.set_permission(discord_id, level, _quest_actor(user), target.get("username"))
    return jsonify({"ok": True, **_quest_target_snapshot(
        discord_id, target["default_rank_level"], hr_role=target.get("hr_role", False),
    )})


@app.route("/api/admin/quests/users/<discord_id>/ban", methods=["POST"])
@rate_limit(10)
def admin_quests_set_ban(discord_id):
    user, target, err = _quest_user_management_target(discord_id)
    if err:
        return err
    body = request.get_json(silent=True) or {}
    scope = body.get("scope")
    banned = body.get("banned")
    reason = str(body.get("reason") or "").strip()[:200]
    if scope not in ("board", "admin") or not isinstance(banned, bool):
        return jsonify({"error": "A valid ban scope and status are required"}), 400
    if banned and not reason:
        return jsonify({"error": "Reason is required"}), 400
    _quest_access.set_ban(discord_id, scope, banned, reason, _quest_actor(user), target.get("username"))
    label = "quest board" if scope == "board" else "manage quests"
    message = f"Your {label} access has been {'removed' if banned else 'restored'} by {_quest_actor(user)}."
    if reason:
        message += f" Reason: {reason}"
    _dm_in_background(discord_id, message)
    return jsonify({"ok": True})


@app.route("/api/admin/quests/privilege-approvals/<approval_id>/<decision>", methods=["POST"])
@rate_limit(10)
def admin_quests_resolve_privilege(approval_id, decision):
    user, err = _require_login()
    if err:
        return err
    if not _is_owner_user(user):
        return jsonify({"error": "Only the owner can review permission requests"}), 403
    if decision not in ("approve", "reject"):
        return jsonify({"error": "Invalid decision"}), 400
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    reason = str(body.get("reason") or "").strip()[:300]
    if decision == "reject" and not reason:
        return jsonify({"error": "Reason is required"}), 400
    if decision == "approve":
        approval = next((entry for entry in _quest_access.pending_approvals() if entry["id"] == approval_id), None)
        if approval:
            role_level = _quest_target_role_level(approval["discord_id"])
            if role_level is None:
                return jsonify({"error": "Unable to verify the user's Discord roles"}), 503
            if role_level < approval["requested_level"]:
                return jsonify({"error": "The user's Discord roles no longer match this request"}), 409
    result = _quest_access.resolve_approval(approval_id, decision == "approve", _quest_actor(user), reason)
    if result.get("ok") and decision == "reject":
        _dm_in_background(result["discord_id"], f"Your Manage Quests permission request was denied. Reason: {reason}")
    return jsonify(result), 200 if result.get("ok") else 400


# Shop admin endpoints
_SHOP_ADMIN = _CHIEF_PLUS | _PARLIAMENT_PLUS  # read access
_SHOP_PERM_LEVEL_NAMES = {0: "None", 1: "Chief", 2: "Parliament", 3: "Owner"}

def _shop_permission_level_name(level: int) -> str:
    try:
        lvl = int(level)
    except (TypeError, ValueError):
        lvl = 0
    return _SHOP_PERM_LEVEL_NAMES.get(lvl, f"Level {lvl}")

def _clamp_shop_admin_level(level, lo: int = 0, hi: int = 2) -> int:
    try:
        n = int(level)
    except (TypeError, ValueError):
        n = 0
    return max(lo, min(hi, n))

def _effective_shop_admin_level_from_parts(
    role_level: int,
    *,
    override_level=None,
    approved_level: int = 0,
) -> tuple[int, int | None]:
    """Compute effective shop-admin level without side effects.

    Priority:
      1. explicit override (including 0 = None)
      2. min(role_level, owner-approved_level)
    """
    role_level = _clamp_shop_admin_level(role_level)
    if override_level is not None:
        ov = _clamp_shop_admin_level(override_level)
        return ov, ov
    approved = _clamp_shop_admin_level(approved_level)
    return min(role_level, approved), None

def _default_shop_admin_level_from_roles(roles) -> int:
    role_set = set(roles or [])
    if role_set & _PARLIAMENT_PLUS:
        return 2
    if role_set & _CHIEF_PLUS:
        return 1
    return 0

def _resolve_effective_shop_admin_level(
    discord_id: str,
    username: str,
    actual_level: int,
    *,
    allow_override: bool = True,
) -> tuple[int, bool, int | None]:
    """Resolve effective shop-admin level and whether an escalation is pending.

    Returns (effective_level, privilege_pending, override_level_or_none).
    Explicit overrides always win over role-based defaults / owner approvals.
    """
    override_level = get_shop_admin_permission_override(discord_id) if allow_override else None
    if override_level is not None:
        effective_level, ov = _effective_shop_admin_level_from_parts(
            actual_level, override_level=override_level, approved_level=0
        )
        return effective_level, False, ov

    approved_level = get_approved_privilege_level(discord_id)
    privilege_pending = actual_level > approved_level
    if privilege_pending:
        ensure_privilege_approval(discord_id, username, actual_level, approved_level)
        pending = get_pending_privilege_approval_for_user(discord_id)
        if pending:
            try:
                pending_previous_level = int(pending.get("previous_level") or 0)
            except (TypeError, ValueError):
                pending_previous_level = 0
            approved_level = max(approved_level, pending_previous_level)
    effective_level, _ = _effective_shop_admin_level_from_parts(
        actual_level, approved_level=approved_level
    )
    return effective_level, privilege_pending, None

def _require_shop_admin(
    require_shop_enabled: bool = True,
    maintenance_scope: str | None = None,
    maintenance_action: str | None = None,
):
    """Returns (user, is_parliament, err).

    is_parliament=True  -> Parliament+ : full write (create/edit/delete items,
                            cancel/extend auctions, remove bids).
    is_parliament=False -> Chief+ only : limited write (stock, toggle, start
                            auction, open manage modal, queue fulfill/reject).

    Privilege escalations (nothing→chief, chief→parliament) require owner
    approval before taking effect.  Until approved, the user's effective
    privilege remains capped at their previously effective level. Explicit
    permission overrides set by OWNER/Parliament take precedence.
    """
    user, err = _require_login()
    if err:
        return None, False, err
    if _is_owner_user(user):
        # OWNER always has full shop-admin capabilities, including while disabled.
        return user, True, None
    user_roles = set(user.get("roles") or [])
    discord_id = user.get("id", "")
    username = user.get("nick") or user.get("username", "")
    # Admin-panel ban check
    if is_admin_banned(discord_id):
        return None, False, (jsonify({"error": "You have been banned from the manage shop"}), 403)

    # Determine the user's actual role-based level
    actual_level = _default_shop_admin_level_from_roles(user_roles)
    effective_level, privilege_pending, _override = _resolve_effective_shop_admin_level(
        discord_id, username, actual_level
    )

    if effective_level <= 0:
        if privilege_pending:
            return None, False, (jsonify({"error": "Your shop admin privileges are pending owner approval"}), 403)
        return None, False, (jsonify({"error": "Insufficient permissions"}), 403)

    is_parliament = effective_level >= 2
    maintenance_err = _admin_maintenance_guard(
        user,
        maintenance_scope=maintenance_scope,
        maintenance_action=maintenance_action,
    )
    if maintenance_err:
        return None, False, maintenance_err
    if require_shop_enabled and not _is_shop_enabled():
        return None, False, _shop_disabled_response()
    return user, is_parliament, None

@app.route("/api/admin/shop/state")
@rate_limit(30)
def admin_shop_state():
    # Use _require_login instead of _require_shop_admin
    user, err = _require_login()
    if err:
        return err
    is_owner = _is_owner_user(user)
    user_roles = set(user.get("roles") or [])
    if not is_owner and is_admin_banned(user.get("id")):
        return jsonify({"error": "You have been banned from the manage shop"}), 403

    # Compute effective privilege level (override > owner approval > roles)
    discord_id = user.get("id", "")
    if is_owner:
        effective_level = 3
        effective_parliament = True
        privilege_pending = False
    else:
        actual_level = _default_shop_admin_level_from_roles(user_roles)
        username = user.get("nick") or user.get("username", "")
        effective_level, privilege_pending, _override = _resolve_effective_shop_admin_level(
            discord_id, username, actual_level
        )
        effective_parliament = effective_level >= 2
    # Access requires either Discord shop-admin roles, OWNER, or an explicit override.
    has_admin_roles = bool(user_roles & _SHOP_ADMIN) or is_owner
    if not is_owner and effective_level <= 0 and not has_admin_roles:
        return jsonify({"error": "Insufficient permissions"}), 403
    if not is_owner and effective_level <= 0 and has_admin_roles and not privilege_pending:
        return jsonify({"error": "Insufficient permissions"}), 403
    _maybe_notify_owner_maintenance_eta_elapsed()

    state = _shop_get_state() or {}
    maintenance_settings_raw = state.get("maintenance_settings") or _shop_get_maintenance_settings() or {}
    admin_maintenance_settings_raw = state.get("admin_maintenance_settings") or _shop_get_admin_maintenance_settings() or {}
    enabled = bool(state.get("shop_enabled"))
    maintenance_settings_effective = _maintenance_settings_for_user(maintenance_settings_raw, user)
    admin_maintenance_settings_effective = _admin_maintenance_settings_for_user(
        admin_maintenance_settings_raw,
        user,
        shop_enabled=enabled,
    )
    message = None if enabled else (state.get("message") or _shop_get_disabled_message())
    maintenance_view_only = bool((not enabled) and maintenance_settings_effective.get("shop_visible", True))
    admin_maintenance_restricted = not _maintenance_flag(admin_maintenance_settings_effective, "admin_visible", True)
    # privilege_blocked: user has admin roles but zero approved access
    privilege_blocked = privilege_pending and effective_level <= 0

    return jsonify({
        **state,
        "shop_enabled": enabled,
        "coming_soon": False if enabled else bool(state.get("coming_soon", message == "Coming soon")),
        "message": message,
        "maintenance_view_only": maintenance_view_only,
        "maintenance_settings": maintenance_settings_raw,
        "effective_maintenance_settings": maintenance_settings_effective,
        "admin_maintenance_settings": admin_maintenance_settings_raw,
        "effective_admin_maintenance_settings": admin_maintenance_settings_effective,
        "admin_maintenance_restricted": admin_maintenance_restricted,
        "can_toggle": is_owner,
        "is_parliament": effective_parliament,
        "privilege_pending": privilege_pending,
        "privilege_blocked": privilege_blocked,
    })

@app.route("/api/admin/shop/state", methods=["POST"])
@rate_limit(10)
def admin_shop_state_update():
    user, err = _require_login()
    if err:
        return err
    if not _is_owner_user(user):
        return jsonify({"error": "Only OWNER can change shop state"}), 403
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict) or "shop_enabled" not in body:
        return jsonify({"error": "shop_enabled is required"}), 400
    enabled = _parse_bool(body.get("shop_enabled"))
    actor = user.get("nick") or user.get("username", "")
    result = admin_set_shop_enabled(enabled, actor=actor)
    return jsonify(result), 200 if result.get("ok") else 400

@app.route("/api/admin/shop/maintenance-settings", methods=["POST"])
@rate_limit(10)
def admin_shop_maintenance_settings_update():
    user, err = _require_login()
    if err:
        return err
    if not _is_owner_user(user):
        return jsonify({"error": "Only OWNER can change maintenance settings"}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    incoming_shop = body.get("maintenance_settings") if isinstance(body.get("maintenance_settings"), dict) else None
    incoming_admin = body.get("admin_maintenance_settings") if isinstance(body.get("admin_maintenance_settings"), dict) else None
    if incoming_shop is None and incoming_admin is None:
        incoming_shop = body
    actor = user.get("nick") or user.get("username", "")
    shop_result = None
    admin_result = None
    if incoming_shop is not None:
        shop_result = _shop_set_maintenance_settings(incoming_shop, actor=actor)
        if isinstance(shop_result, dict) and shop_result.get("error"):
            return jsonify(shop_result), 400
    if incoming_admin is not None:
        admin_result = _shop_set_admin_maintenance_settings(incoming_admin, actor=actor)
        if isinstance(admin_result, dict) and admin_result.get("error"):
            return jsonify(admin_result), 400
    shop_settings = (
        shop_result.get("maintenance_settings")
        if isinstance(shop_result, dict)
        else None
    ) or _shop_get_maintenance_settings() or {}
    admin_settings = (
        admin_result.get("admin_maintenance_settings")
        if isinstance(admin_result, dict)
        else None
    ) or _shop_get_admin_maintenance_settings() or {}
    state = _shop_get_state() or {}
    enabled = bool(state.get("shop_enabled"))
    effective_admin_settings = _admin_maintenance_settings_for_user(
        admin_settings,
        user,
        shop_enabled=enabled,
    )
    return jsonify({
        "ok": True,
        "maintenance_settings": shop_settings,
        "admin_maintenance_settings": admin_settings,
        "effective_admin_maintenance_settings": effective_admin_settings,
    }), 200

@app.route("/api/admin/shop/items")
@rate_limit(30)
def admin_shop_items():
    user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="items")
    if err:
        return err
    return jsonify(admin_list_all_items_unfiltered())


@app.route("/api/admin/shop/items/upload-image", methods=["POST"])
@rate_limit(10)
def admin_shop_upload_image():
    """Upload an image for a shop item. Returns the served URL."""
    user, is_admin, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_admin:
        return jsonify({"error": "Admin access required"}), 403
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    f = request.files["file"]
    if not f or not f.filename:
        return jsonify({"error": "No file selected"}), 400
    _ALLOWED_EXT  = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
    _ALLOWED_FMT  = {"PNG", "JPEG", "GIF", "WEBP"}
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in _ALLOWED_EXT:
        return jsonify({"error": "Unsupported type. Use PNG, JPG, GIF or WebP."}), 400
    f.seek(0, 2); size = f.tell(); f.seek(0)
    if size > 2 * 1024 * 1024:
        return jsonify({"error": "Image must be smaller than 2 MB"}), 400
    # Validate actual file content via Pillow magic-byte check
    try:
        from PIL import Image as _PIL_Image
        img = _PIL_Image.open(f)
        img.verify()          # raises if the header is corrupt or not a real image
        if img.format not in _ALLOWED_FMT:
            return jsonify({"error": f"File content is {img.format}, not a supported image type."}), 400
    except Exception:
        return jsonify({"error": "File does not appear to be a valid image."}), 400
    finally:
        f.seek(0)             # reset after Pillow reads the stream
    import uuid as _uid_local
    filename = _uid_local.uuid4().hex + ext
    save_dir = os.path.join(_BASE_DIR, "images", "shop")
    os.makedirs(save_dir, exist_ok=True)
    f.save(os.path.join(save_dir, filename))
    return jsonify({"ok": True, "url": "/images/shop/" + filename})


@app.route("/api/admin/shop/items", methods=["POST"])
@rate_limit(20)
def admin_shop_create_item():
    """Create a new item in the JSON catalogue."""
    user, is_admin, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_admin:
        return jsonify({"error": "Admin access required"}), 403
    fields = request.get_json(silent=True)
    if not isinstance(fields, dict):
        return jsonify({"error": "Invalid request body"}), 400
    chief_name = user.get("nick") or user.get("username", "")
    result = admin_write_item(None, fields, is_new=True, actor=chief_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/items/<item_id>", methods=["PUT"])
@rate_limit(20)
def admin_shop_update_item(item_id):
    """Fully update an existing item in the JSON catalogue."""
    user, is_admin, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_admin:
        return jsonify({"error": "Admin access required"}), 403
    fields = request.get_json(silent=True)
    if not isinstance(fields, dict):
        return jsonify({"error": "Invalid request body"}), 400
    chief_name = user.get("nick") or user.get("username", "")
    result = admin_write_item(item_id, fields, is_new=False, actor=chief_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/items/reorder", methods=["POST"])
@rate_limit(10)
def admin_shop_reorder_items():
    """Reorder items in the JSON catalogue."""
    user, is_admin, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_admin:
        return jsonify({"error": "Admin access required"}), 403
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    ordered_ids = body.get("ordered_ids")
    if not isinstance(ordered_ids, list) or not ordered_ids:
        return jsonify({"error": "ordered_ids must be a non-empty array"}), 400
    moved_id = (body.get("moved_id") or "").strip() or None
    from_pos = body.get("from_pos")
    to_pos = body.get("to_pos")
    if from_pos is not None:
        try: from_pos = int(from_pos)
        except (TypeError, ValueError): from_pos = None
    if to_pos is not None:
        try: to_pos = int(to_pos)
        except (TypeError, ValueError): to_pos = None
    chief_name = user.get("nick") or user.get("username", "")
    result = admin_reorder_items(ordered_ids, actor=chief_name,
                                 moved_id=moved_id, from_pos=from_pos,
                                 to_pos=to_pos)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/items/<item_id>", methods=["DELETE"])
@rate_limit(10)
def admin_shop_delete_item_route(item_id):
    """Remove an item from the JSON catalogue."""
    user, is_admin, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_admin:
        return jsonify({"error": "Admin access required"}), 403
    chief_name = user.get("nick") or user.get("username", "")
    result = admin_delete_item(item_id, actor=chief_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/items/<item_id>/override", methods=["POST"])
@rate_limit(20)
def admin_shop_item_override(item_id):
    user, _, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    body = request.get_json(silent=True) or {}
    active = body.get("active")
    stock = body.get("stock")
    # Distinguish "stock not sent" from "stock explicitly set to null (unlimited)"
    clear_stock = "stock" in body and stock is None
    if active is not None:
        active = bool(active)
    if stock is not None:
        try:
            stock = int(stock)
        except (TypeError, ValueError):
            return jsonify({"error": "stock must be an integer"}), 400
        if stock < 0:
            return jsonify({"error": "stock cannot be negative"}), 400
        if stock > 99999:
            return jsonify({"error": "stock cannot exceed 99,999"}), 400
    chief_name = user.get("nick") or user.get("username", "")
    return jsonify(admin_set_override(item_id, active, stock, chief_name,
                                      clear_stock=clear_stock))


@app.route("/api/admin/shop/purchases/<purchase_id>/cancel", methods=["POST"])
@rate_limit(10)
def admin_shop_cancel_purchase(purchase_id):
    user, is_parliament, err = _require_shop_admin(
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()
    if not reason:
        return jsonify({"error": "Reason is required"}), 400
    chief_name = user.get("nick") or user.get("username", "")
    result = admin_cancel_purchase(purchase_id, reason, chief_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/auctions/start", methods=["POST"])
@rate_limit(10)
def admin_shop_start_auction_route():
    """Start a new auction instance for an auction-type item."""
    user, is_parliament, err = _require_shop_admin(
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    item_id = (body.get("item_id") or "").strip()
    if not item_id:
        return jsonify({"error": "item_id is required"}), 400
    starter_name = user.get("nick") or user.get("username", "")
    result = admin_start_auction(item_id, starter_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/auctions/<auction_id>/detail")
@rate_limit(30)
def admin_shop_auction_detail(auction_id):
    user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="items")
    if err:
        return err
    result = admin_auction_detail(auction_id)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/bids/<bid_id>/remove", methods=["POST"])
@rate_limit(10)
def admin_shop_remove_bid(bid_id):
    user, is_parliament, err = _require_shop_admin(
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    chief_name = user.get("nick") or user.get("username", "")
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()[:50] or None
    result = admin_remove_bid(bid_id, chief_name, reason)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/auctions/<auction_id>/close", methods=["POST"])
@rate_limit(10)
def admin_shop_close_auction(auction_id):
    user, is_parliament, err = _require_shop_admin(
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    chief_name = user.get("nick") or user.get("username", "")
    result = admin_cancel_auction(auction_id, chief_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/auctions/<auction_id>/extend", methods=["POST"])
@rate_limit(10)
def admin_shop_extend_auction(auction_id):
    user, is_parliament, err = _require_shop_admin(
        maintenance_scope="items",
        maintenance_action="items_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    try:
        hours = int(body.get("hours", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "hours must be an integer"}), 400
    if hours == 0:
        return jsonify({"error": "hours must be non-zero"}), 400
    actor = user.get("nick") or user.get("username", "")
    result = admin_extend_auction(auction_id, hours, actor=actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/logs")
@rate_limit(30)
def admin_shop_logs():
    user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="logs")
    if err:
        return err
    page = max(1, int(request.args.get("page", 1)))
    per_page = min(200, max(1, int(request.args.get("per_page", 50))))
    return jsonify(admin_get_logs(
        page=page, per_page=per_page,
        username=request.args.get("username"),
        item_id=request.args.get("item_id"),
        status=request.args.get("status"),
        entry_type=request.args.get("type"),
        date_from=request.args.get("date_from"),
        date_to=request.args.get("date_to"),
    ))


@app.route("/api/admin/shop/reservations")
@rate_limit(30)
def admin_shop_reservations():
    user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="queue")
    if err:
        return err
    return jsonify(admin_get_reservations())


@app.route("/api/admin/shop/reservations/<reservation_id>/release", methods=["POST"])
@rate_limit(10)
def admin_shop_release_reservation(reservation_id):
    user, is_parliament, err = _require_shop_admin(
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    chief_name = user.get("nick") or user.get("username", "")
    result = admin_release_reservation(reservation_id, chief_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/queue")
@rate_limit(30)
def admin_shop_queue():
    user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="queue")
    if err:
        return err
    result = admin_get_queue()
    # Include privilege approvals only for the owner
    if _is_owner_user(user):
        result["privilege_approvals"] = get_pending_privilege_approvals()
    return jsonify(result)


@app.route("/api/admin/shop/queue/fulfill", methods=["POST"])
@rate_limit(20)
def admin_shop_fulfill():
    user, _, err = _require_shop_admin(
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    body = request.get_json(silent=True) or {}
    ticket_type = (body.get("type") or "").strip()
    ticket_id = (body.get("ticket_id") or "").strip()
    if not ticket_type or not ticket_id:
        return jsonify({"error": "type and ticket_id are required"}), 400
    chief_name = user.get("nick") or user.get("username", "")
    note = (body.get("note") or "").strip()[:50] or None
    result = admin_fulfill(ticket_type, ticket_id, note, chief_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/queue/reject", methods=["POST"])
@rate_limit(20)
def admin_shop_reject():
    user, _, err = _require_shop_admin(
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    body = request.get_json(silent=True) or {}
    ticket_type = (body.get("type") or "").strip()
    ticket_id = (body.get("ticket_id") or "").strip()
    reason = (body.get("reason") or "").strip()[:50]
    if not ticket_type or not ticket_id:
        return jsonify({"error": "type and ticket_id are required"}), 400
    if not reason:
        return jsonify({"error": "Reason is required"}), 400
    chief_name = user.get("nick") or user.get("username", "")
    result = admin_reject(ticket_type, ticket_id, reason, chief_name)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/changes")
@rate_limit(30)
def admin_shop_changes():
    """Paginated admin action log."""
    user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="logs")
    if err:
        return err
    page = max(1, int(request.args.get("page", 1)))
    per_page = min(200, max(1, int(request.args.get("per_page", 50))))
    return jsonify(admin_get_changes_log(
        page=page, per_page=per_page,
        actor=request.args.get("actor"),
        action=request.args.get("action"),
        target_id=request.args.get("target_id"),
        date_from=request.args.get("date_from"),
        date_to=request.args.get("date_to"),
    ))


# Cached map of shop admin discord_ids -> rank_level
_shop_admin_map_cache = {"data": {}, "ts": 0.0, "refreshing": False}
_shop_admin_map_lock = _threading.Lock()
_SHOP_ADMIN_MAP_TTL = 300

def _owner_shop_admin_map() -> dict:
    """Return a map containing only the OWNER rank if configured."""
    result = {}
    owner_id = str(os.environ.get("OWNER") or "").strip()
    if owner_id.startswith("<@") and owner_id.endswith(">"):
        owner_id = owner_id.strip("<@!>").strip()
    if owner_id.isdigit():
        result[owner_id] = 3
    return result

def _fetch_shop_admin_map() -> dict:
    """Fetch {discord_id: rank_level} for all known shop admins from Discord."""
    result = _owner_shop_admin_map()
    try:
        after = "0"
        while True:
            resp = requests.get(
                f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members",
                params={"limit": 1000, "after": after},
                headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
                timeout=10,
            )
            if not resp.ok:
                break
            batch = resp.json()
            if not batch:
                break
            for m in batch:
                did = m.get("user", {}).get("id")
                if not did or did in result:
                    continue
                roles = set(m.get("roles", []))
                lvl = _rank_level(roles)
                if lvl > 0:
                    result[did] = lvl
            if len(batch) < 1000:
                break
            after = batch[-1]["user"]["id"]
    except Exception:
        pass
    return result

def _set_shop_admin_map_cache(data: dict) -> None:
    with _shop_admin_map_lock:
        _shop_admin_map_cache["data"] = data or _owner_shop_admin_map()
        _shop_admin_map_cache["ts"] = time()

def _start_shop_admin_map_refresh() -> None:
    with _shop_admin_map_lock:
        if _shop_admin_map_cache["refreshing"]:
            return
        _shop_admin_map_cache["refreshing"] = True

    def _worker():
        try:
            _set_shop_admin_map_cache(_fetch_shop_admin_map())
        finally:
            with _shop_admin_map_lock:
                _shop_admin_map_cache["refreshing"] = False

    _threading.Thread(target=_worker, daemon=True).start()

def _get_shop_admin_map(blocking: bool = False) -> dict:
    """Return {discord_id: rank_level} with cache-first, optional blocking refresh.

    If the cache is empty, always do a blocking fetch so callers never see a
    map that only contains OWNER (which would make every other admin look like
    rank 0 / None).
    """
    now = time()
    with _shop_admin_map_lock:
        cached = _shop_admin_map_cache["data"]
        cached_ts = _shop_admin_map_cache["ts"]
    cache_fresh = bool(cached) and (now - cached_ts) < _SHOP_ADMIN_MAP_TTL
    if cache_fresh:
        return cached
    if blocking or not cached:
        fresh = _fetch_shop_admin_map()
        _set_shop_admin_map_cache(fresh)
        return fresh
    _start_shop_admin_map_refresh()
    return cached

@app.route("/api/admin/shop/cemetery")
@rate_limit(20)
def admin_shop_cemetery():
    """List players whose EP was wiped by the death tax."""
    _user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="users")
    if err:
        return err
    try:
        limit = int(request.args.get("limit", 200))
    except (TypeError, ValueError):
        limit = 200
    try:
        offset = int(request.args.get("offset", 0))
    except (TypeError, ValueError):
        offset = 0
    return jsonify(_list_cemetery(limit=limit, offset=offset))


@app.route("/api/admin/shop/cemetery/<uuid>")
@rate_limit(20)
def admin_shop_cemetery_entry(uuid):
    """Return one cemetery record by Minecraft UUID."""
    _user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="users")
    if err:
        return err
    rec = _get_cemetery_record(uuid)
    if not rec:
        return jsonify({"error": "Not found"}), 404
    return jsonify(rec)


@app.route("/api/admin/shop/death-tax/pending")
@rate_limit(20)
def admin_shop_death_tax_pending():
    """List leavers queued for death tax (14-day grace)."""
    _user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="users")
    if err:
        return err
    try:
        limit = int(request.args.get("limit", 200))
    except (TypeError, ValueError):
        limit = 200
    return jsonify({"pending": _list_death_tax_pending(limit=limit)})


@app.route("/api/admin/shop/death-tax/process", methods=["POST"])
@rate_limit(5)
def admin_shop_death_tax_process():
    """Manually run a death-tax scan (Parliament+)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament and not _is_owner_user(user):
        return jsonify({"error": "Parliament rank required"}), 403
    result = _process_death_tax()
    return jsonify(result), 200 if result.get("ok") else 500


@app.route("/api/admin/shop/users")
@rate_limit(10)
def admin_shop_users():
    """Aggregated per-user shop activity (60-second cache; pass ?refresh=true to bypass)."""
    user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="users")
    if err:
        return err
    if request.args.get("refresh") == "true":
        from shop.admin import _invalidate_users_cache
        _invalidate_users_cache()
    users = admin_get_users()
    admin_map = _get_shop_admin_map(blocking=True)
    override_map = get_shop_admin_permission_overrides()
    approved_map = get_approved_privilege_levels()
    admin_banned_ids = _get_admin_banned_ids()
    creator_ids = _get_all_creator_ids()
    for u in users:
        did = str(u.get("discord_id") or "")
        role_level = int(admin_map.get(did, 0) or 0) if did else 0
        if did and _is_owner_user({"id": did}):
            role_level = 3
        override_level = override_map.get(did) if did else None
        if override_level is not None:
            override_level = _clamp_shop_admin_level(override_level)
        approved_level = int(approved_map.get(did, 0) or 0) if did else 0
        if role_level >= 3:
            effective_level = 3
            override_level = None
            default_level = 3
        else:
            default_level = role_level
            effective_level, override_level = _effective_shop_admin_level_from_parts(
                role_level,
                override_level=override_level,
                approved_level=approved_level,
            )
        u["default_rank_level"] = default_level
        u["permission_override_level"] = override_level
        u["permission_is_default"] = override_level is None
        u["rank_level"] = effective_level
        u["permission_level_name"] = _shop_permission_level_name(effective_level)
        u["admin_banned"] = bool(did and did in admin_banned_ids)
        u["is_creator"] = bool(did and did in creator_ids)
    is_owner = _is_owner_user(user)
    actor_discord_id = str(user.get("id") or "")
    actor_roles = set(user.get("roles") or [])
    if is_owner:
        actor_level = 3
    else:
        actor_default = _default_shop_admin_level_from_roles(actor_roles)
        actor_username = user.get("nick") or user.get("username", "")
        actor_level, _, _ = _resolve_effective_shop_admin_level(
            actor_discord_id, actor_username, actor_default
        )
    return jsonify({
        "users": users,
        "actor_rank_level": actor_level,
        "can_manage_permissions": actor_level >= 2,
        "max_assignable_level": max(0, actor_level - 1),
    })


def _rank_level(roles: set) -> int:
    """Return a numeric rank level for hierarchy comparison.

    3 = OWNER (checked separately), 2 = Parliament+, 1 = Chief+, 0 = regular.
    """
    return _default_shop_admin_level_from_roles(roles)


def _actor_effective_shop_level(user) -> int:
    """Effective shop-admin level for the acting user (OWNER = 3)."""
    if _is_owner_user(user):
        return 3
    discord_id = str(user.get("id") or "")
    username = user.get("nick") or user.get("username", "")
    default_level = _default_shop_admin_level_from_roles(set(user.get("roles") or []))
    effective_level, _, _ = _resolve_effective_shop_admin_level(
        discord_id, username, default_level
    )
    return int(effective_level or 0)


def _target_permission_snapshot(discord_id: str) -> dict:
    """Return default/override/effective permission levels for a Discord user."""
    did = str(discord_id or "")
    default_level = 0
    if did:
        if _is_owner_user({"id": did}):
            default_level = 3
        else:
            admin_map = _get_shop_admin_map(blocking=True)
            default_level = int(admin_map.get(did, 0) or 0)
    if default_level >= 3:
        return {
            "discord_id": did,
            "default_rank_level": 3,
            "permission_override_level": None,
            "permission_is_default": True,
            "rank_level": 3,
            "permission_level_name": _shop_permission_level_name(3),
        }
    override_level = get_shop_admin_permission_override(did) if did else None
    if override_level is not None:
        override_level = _clamp_shop_admin_level(override_level)
    approved_level = get_approved_privilege_level(did) if did else 0
    effective_level, override_level = _effective_shop_admin_level_from_parts(
        default_level,
        override_level=override_level,
        approved_level=approved_level,
    )
    return {
        "discord_id": did,
        "default_rank_level": default_level,
        "permission_override_level": override_level,
        "permission_is_default": override_level is None,
        "rank_level": effective_level,
        "permission_level_name": _shop_permission_level_name(effective_level),
    }

def _fetch_target_roles(target_uuid: str) -> set | None:
    """Resolve a MC UUID to a set of Discord role IDs, or None if unresolvable."""
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    if not isinstance(matches, dict):
        return None
    target_discord_id = None
    for did, entry in matches.items():
        if isinstance(entry, dict) and entry.get("uuid") == target_uuid:
            target_discord_id = did
            break
    if not target_discord_id:
        return None
    try:
        resp = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/members/{target_discord_id}",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        if resp.ok:
            return set(resp.json().get("roles", []))
    except Exception:
        pass
    return None

@app.route("/api/admin/shop/users/<discord_id>/creator", methods=["POST"])
@rate_limit(10)
def admin_shop_toggle_creator(discord_id):
    """Grant or revoke creator status for a user (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    is_owner = _is_owner_user(user)
    actor_level = 3 if is_owner else _rank_level(set(user.get("roles") or []))
    actor_discord_id = str(user.get("id") or "")
    target_discord_id = str(discord_id or "")
    is_self_target = bool(actor_discord_id and target_discord_id and actor_discord_id == target_discord_id)
    admin_map = _get_shop_admin_map(blocking=True)
    target_level = admin_map.get(target_discord_id, 0)
    if not is_self_target and target_level >= actor_level:
        return jsonify({"error": "Cannot modify creator status for a user at your rank or above"}), 403
    body = request.get_json(silent=True) or {}
    grant = body.get("grant")
    if grant is None:
        return jsonify({"error": "'grant' (true/false) is required"}), 400
    actor = user.get("nick") or user.get("username", "")
    target_username = (body.get("username") or "").strip()
    if grant:
        result = _creator_grant_flag(discord_id, actor, target_username)
    else:
        result = _creator_revoke_flag(discord_id, actor, target_username)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<uuid>/ban", methods=["POST"])
@rate_limit(10)
def admin_shop_ban_user(uuid):
    """Ban a user from the shop (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    # Hierarchy check: cannot ban someone at same or higher rank
    is_owner = _is_owner_user(user)
    actor_level = 3 if is_owner else _rank_level(set(user.get("roles") or []))
    target_roles = _fetch_target_roles(uuid)
    if target_roles is not None:
        target_level = _rank_level(target_roles)
        if target_level >= actor_level:
            return jsonify({"error": "Cannot ban a user at your rank or above"}), 403
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()[:200]
    if not reason:
        return jsonify({"error": "Reason is required"}), 400
    actor = user.get("nick") or user.get("username", "")
    result = admin_ban_user(uuid, reason, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<uuid>/unban", methods=["POST"])
@rate_limit(10)
def admin_shop_unban_user(uuid):
    """Unban a user from the shop (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    actor = user.get("nick") or user.get("username", "")
    result = admin_unban_user(uuid, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<discord_id>/admin-ban", methods=["POST"])
@rate_limit(10)
def admin_shop_admin_ban(discord_id):
    """Ban a shop admin from the manage shop panel (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    # Target must be a shop admin
    admin_map = _get_shop_admin_map(blocking=True)
    target_level = admin_map.get(discord_id, 0)
    if target_level == 0:
        return jsonify({"error": "Target is not a shop admin"}), 400
    # Hierarchy check
    is_owner = _is_owner_user(user)
    actor_level = 3 if is_owner else _rank_level(set(user.get("roles") or []))
    if target_level >= actor_level:
        return jsonify({"error": "Cannot ban a user at your rank or above"}), 403
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()[:200]
    if not reason:
        return jsonify({"error": "Reason is required"}), 400
    # Resolve username from users data
    users = admin_get_users()
    target_username = discord_id
    for u in users:
        if u.get("discord_id") == discord_id:
            target_username = u.get("username") or discord_id
            break
    actor = user.get("nick") or user.get("username", "")
    result = admin_ban_admin(discord_id, target_username, reason, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<discord_id>/admin-unban", methods=["POST"])
@rate_limit(10)
def admin_shop_admin_unban(discord_id):
    """Unban a shop admin from the manage shop panel (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    actor = user.get("nick") or user.get("username", "")
    result = admin_unban_admin(discord_id, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<uuid>/notes")
@rate_limit(30)
def admin_shop_user_notes(uuid):
    """Get all notes for a user (Chief+ can view)."""
    user, _, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="users")
    if err:
        return err
    return jsonify({"notes": get_user_notes(uuid)})


@app.route("/api/admin/shop/users/<uuid>/notes", methods=["POST"])
@rate_limit(20)
def admin_shop_add_note(uuid):
    """Add a note to a user (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    note = (body.get("note") or "").strip()[:200]
    if not note:
        return jsonify({"error": "Note cannot be empty"}), 400
    actor = user.get("nick") or user.get("username", "")
    result = add_user_note(uuid, note, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<uuid>/notes/<note_id>", methods=["DELETE"])
@rate_limit(20)
def admin_shop_delete_note(uuid, note_id):
    """Delete a note (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    result = delete_user_note(note_id)
    return jsonify(result), 200 if result.get("ok") else 404


@app.route("/api/admin/shop/queue/refund", methods=["POST"])
@rate_limit(10)
def admin_shop_refund():
    """Approve a refund request (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    purchase_id = (body.get("purchase_id") or "").strip()
    if not purchase_id:
        return jsonify({"error": "purchase_id is required"}), 400
    reason = (body.get("reason") or "").strip()[:50]
    actor = user.get("nick") or user.get("username", "")
    result = admin_refund_purchase(purchase_id, reason, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/queue/refund/reject", methods=["POST"])
@rate_limit(10)
def admin_shop_reject_refund():
    """Reject a refund request (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    purchase_id = (body.get("purchase_id") or "").strip()
    if not purchase_id:
        return jsonify({"error": "purchase_id is required"}), 400
    actor = user.get("nick") or user.get("username", "")
    result = admin_reject_refund(purchase_id, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<uuid>/limits", methods=["POST"])
@rate_limit(20)
def admin_shop_set_limits(uuid):
    """Set purchase limits for a user (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    max_ep = body.get("max_ep_per_cycle")
    max_p  = body.get("max_purchases_per_cycle")
    # Convert to int or None
    try:
        max_ep = int(max_ep) if max_ep not in (None, "", "null") else None
    except (TypeError, ValueError):
        max_ep = None
    try:
        max_p = int(max_p) if max_p not in (None, "", "null") else None
    except (TypeError, ValueError):
        max_p = None
    actor = user.get("nick") or user.get("username", "")
    result = set_user_limits(uuid, max_ep, max_p, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<uuid>/ep-adjust", methods=["POST"])
@rate_limit(10)
def admin_shop_ep_adjust(uuid):
    """Manually adjust a user's EP balance (Parliament+ only)."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    try:
        amount = int(body.get("amount", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be an integer"}), 400
    if amount == 0:
        return jsonify({"error": "Amount must be non-zero"}), 400
    ep_type = (body.get("ep_type") or "").strip().lower()
    if ep_type not in ("clean", "dirty"):
        return jsonify({"error": "ep_type must be 'clean' or 'dirty'"}), 400
    reason = (body.get("reason") or "").strip()[:200]
    if not reason:
        return jsonify({"error": "Reason is required"}), 400
    actor = user.get("nick") or user.get("username", "")
    result = admin_adjust_ep(uuid, amount, ep_type, reason, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/users/<discord_id>/permissions", methods=["POST"])
@rate_limit(10)
def admin_shop_set_user_permissions(discord_id):
    """Set or reset a user's shop-admin permission level (OWNER / Parliament only).

    Body:
      reset: true  -> clear override and restore the default Discord-derived level
      level: 0|1|2 -> set an explicit override (None/Chief/Parliament)

    Managers may only assign levels strictly below their own effective level.
    """
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="users",
        maintenance_action="users_edit",
    )
    if err:
        return err
    if not is_parliament and not _is_owner_user(user):
        return jsonify({"error": "Only OWNER and Parliament can manage permissions"}), 403

    target_discord_id = str(discord_id or "").strip()
    if not target_discord_id:
        return jsonify({"error": "Discord ID is required"}), 400

    actor_discord_id = str(user.get("id") or "")
    if actor_discord_id and actor_discord_id == target_discord_id:
        return jsonify({"error": "You cannot change your own permission level"}), 403

    actor_level = _actor_effective_shop_level(user)
    if actor_level < 2:
        return jsonify({"error": "Only OWNER and Parliament can manage permissions"}), 403

    target_snap = _target_permission_snapshot(target_discord_id)
    target_default = int(target_snap.get("default_rank_level") or 0)
    target_effective = int(target_snap.get("rank_level") or 0)
    if target_default >= 3 or target_effective >= 3:
        return jsonify({"error": "Cannot change OWNER permissions"}), 403
    if target_effective >= actor_level:
        return jsonify({"error": "Cannot modify permissions for a user at your rank or above"}), 403

    body = request.get_json(silent=True) or {}
    do_reset = bool(body.get("reset"))
    actor = user.get("nick") or user.get("username", "")
    target_username = (body.get("username") or "").strip()
    if not target_username:
        for u in admin_get_users():
            if str(u.get("discord_id") or "") == target_discord_id:
                target_username = u.get("username") or target_discord_id
                break
        if not target_username:
            target_username = target_discord_id

    max_assignable = max(0, actor_level - 1)

    if do_reset:
        # Resetting restores the Discord default; still require that default is assignable
        # so managers cannot "reset" someone into a higher tier than they can grant.
        if target_default > max_assignable:
            return jsonify({
                "error": f"Cannot reset to default level ({_shop_permission_level_name(target_default)}) "
                         f"because it exceeds the highest level you can assign "
                         f"({_shop_permission_level_name(max_assignable)})"
            }), 403
        result = reset_shop_admin_permission_override(target_discord_id, target_username, actor)
        if not result.get("ok"):
            return jsonify(result), 400
        snap = _target_permission_snapshot(target_discord_id)
        return jsonify({"ok": True, "reset": True, **snap})

    if "level" not in body:
        return jsonify({"error": "level or reset is required"}), 400
    try:
        requested_level = int(body.get("level"))
    except (TypeError, ValueError):
        return jsonify({"error": "level must be an integer"}), 400
    if requested_level < 0 or requested_level > 2:
        return jsonify({"error": "level must be 0 (None), 1 (Chief), or 2 (Parliament)"}), 400
    if requested_level > max_assignable:
        return jsonify({
            "error": f"You can only assign up to {_shop_permission_level_name(max_assignable)} "
                     f"(your level minus one)"
        }), 403

    # Setting the level equal to the user's default is treated as a reset.
    if requested_level == target_default:
        result = reset_shop_admin_permission_override(target_discord_id, target_username, actor)
        if not result.get("ok"):
            return jsonify(result), 400
        snap = _target_permission_snapshot(target_discord_id)
        return jsonify({"ok": True, "reset": True, **snap})

    result = set_shop_admin_permission_override(
        target_discord_id, target_username, requested_level, actor
    )
    if not result.get("ok"):
        return jsonify(result), 400
    snap = _target_permission_snapshot(target_discord_id)
    return jsonify({"ok": True, "reset": False, **snap})


@app.route("/api/admin/shop/config")
@rate_limit(10)
def admin_shop_config():
    user, _, err = _require_shop_admin(require_shop_enabled=False)
    if err:
        return err
    return jsonify(admin_get_raw_config())


@app.route("/api/admin/shop/privilege-approvals/<approval_id>/approve", methods=["POST"])
@rate_limit(10)
def admin_shop_approve_privilege(approval_id):
    """Approve a privilege escalation request (OWNER only)."""
    user, err = _require_login()
    if err:
        return err
    if not _is_owner_user(user):
        return jsonify({"error": "Only the owner can approve privilege escalations"}), 403
    actor = user.get("nick") or user.get("username", "")
    result = approve_privilege(approval_id, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/privilege-approvals/<approval_id>/reject", methods=["POST"])
@rate_limit(10)
def admin_shop_reject_privilege(approval_id):
    """Reject a privilege escalation request (OWNER only)."""
    user, err = _require_login()
    if err:
        return err
    if not _is_owner_user(user):
        return jsonify({"error": "Only the owner can reject privilege escalations"}), 403
    actor = user.get("nick") or user.get("username", "")
    result = reject_privilege(approval_id, actor)
    return jsonify(result), 200 if result.get("ok") else 400


# Creator system endpoints
def _require_creator(
    maintenance_scope: str | None = None,
    maintenance_action: str | None = None,
):
    """Middleware: checks user is logged in, has creator flag, is a guild member, and is not shop-banned.

    Returns (user, err) like _require_guild_member.
    """
    user, err = _require_login()
    if err:
        return None, err
    discord_id = user.get("id", "")
    roles = user.get("roles") or []
    if not is_guild_member(roles):
        try:
            _creator_revoke_flag(discord_id, "system:not_in_guild", user.get("username") or discord_id, notify=False)
        except Exception:
            pass
        return None, (jsonify({"error": "Creator status is only available to guild members"}), 403)
    mc_uuid, _ = resolve_uuid_for_user(discord_id)
    if mc_uuid and is_shop_banned(mc_uuid):
        try:
            _creator_revoke_flag(discord_id, "system:shop_banned", user.get("username") or discord_id, notify=False)
        except Exception:
            pass
        return None, (jsonify({"error": "You have been banned from the shop"}), 403)
    if not _is_creator(discord_id):
        return None, (jsonify({"error": "Creator status required"}), 403)
    maintenance_err = _admin_maintenance_guard(
        user,
        maintenance_scope=maintenance_scope,
        maintenance_action=maintenance_action,
    )
    if maintenance_err:
        return None, maintenance_err
    return user, None


@app.route("/api/shop/creator-apply", methods=["POST"])
@rate_limit(3, 600)
def shop_creator_apply():
    """Submit a creator application."""
    user, err = _require_guild_member(require_shop_enabled=False)
    if err:
        return err
    body = request.get_json(silent=True) or {}
    answers_raw = body.get("answers")
    answers = None
    if isinstance(answers_raw, list):
        answers = [str(a or "").strip()[:500] for a in answers_raw[:10]]
    result = _creator_submit_application(
        user.get("id", ""), user.get("roles") or [], answers=answers,
    )
    status = 200 if result.get("ok") else 400
    if result.get("error") == "You already have a pending application":
        status = 409
    return jsonify(result), status


@app.route("/api/shop/creator-apply/status")
@rate_limit(30)
def shop_creator_apply_status():
    """Return the user's own application status + cooldown."""
    user, err = _require_login()
    if err:
        return err
    return jsonify(_creator_get_application_status(user.get("id", "")))


@app.route("/api/shop/creator/my-items")
@rate_limit(30)
def shop_creator_my_items():
    """Return the calling creator's own items and pending requests."""
    user, err = _require_creator(maintenance_scope="items")
    if err:
        return err
    data = _creator_get_items(user.get("id", ""))
    data["admin_maintenance_settings"] = _admin_maintenance_settings_for_user(
        _shop_get_admin_maintenance_settings() or {}, user,
    )
    data["maintenance_settings"] = _maintenance_settings_for_user(
        _shop_get_maintenance_settings() or {}, user,
    )
    return jsonify(data)


@app.route("/api/shop/creator/auctions/start", methods=["POST"])
@rate_limit(10)
def shop_creator_start_auction():
    user, err = _require_creator(maintenance_scope="items", maintenance_action="items_edit")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    item_id = (body.get("item_id") or "").strip()
    from shop.items import get_item_unfiltered, _is_item_creator
    item = get_item_unfiltered(item_id)
    if not item or not _is_item_creator(item, user.get("id", "")):
        return jsonify({"error": "Item not found"}), 404
    actor = user.get("nick") or user.get("username", "")
    result = admin_start_auction(item_id, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/auctions/<auction_id>/detail")
@rate_limit(30)
def shop_creator_auction_detail(auction_id):
    user, err = _require_creator(maintenance_scope="items")
    if err:
        return err
    if not _creator_owns_auction(user.get("id", ""), auction_id):
        return jsonify({"error": "Auction not found"}), 404
    result = admin_auction_detail(auction_id)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/auctions/<auction_id>/bids/<bid_id>/remove", methods=["POST"])
@rate_limit(10)
def shop_creator_remove_bid(auction_id, bid_id):
    user, err = _require_creator(maintenance_scope="items", maintenance_action="items_edit")
    if err:
        return err
    if not _creator_owns_auction(user.get("id", ""), auction_id, bid_id):
        return jsonify({"error": "Bid not found"}), 404
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()[:50] or None
    actor = user.get("nick") or user.get("username", "")
    result = admin_remove_bid(bid_id, actor, reason)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/auctions/<auction_id>/close", methods=["POST"])
@rate_limit(10)
def shop_creator_close_auction(auction_id):
    user, err = _require_creator(maintenance_scope="items", maintenance_action="items_edit")
    if err:
        return err
    if not _creator_owns_auction(user.get("id", ""), auction_id):
        return jsonify({"error": "Auction not found"}), 404
    actor = user.get("nick") or user.get("username", "")
    result = admin_cancel_auction(auction_id, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/auctions/<auction_id>/extend", methods=["POST"])
@rate_limit(10)
def shop_creator_extend_auction(auction_id):
    user, err = _require_creator(maintenance_scope="items", maintenance_action="items_edit")
    if err:
        return err
    if not _creator_owns_auction(user.get("id", ""), auction_id):
        return jsonify({"error": "Auction not found"}), 404
    body = request.get_json(silent=True) or {}
    try:
        hours = int(body.get("hours", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "hours must be an integer"}), 400
    if hours == 0:
        return jsonify({"error": "hours must be non-zero"}), 400
    actor = user.get("nick") or user.get("username", "")
    result = admin_extend_auction(auction_id, hours, actor=actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/my-requests")
@rate_limit(30)
def shop_creator_my_requests():
    """Return the calling creator's own item requests (read-only history)."""
    user, err = _require_creator(maintenance_scope="logs")
    if err:
        return err
    data = _creator_get_items(user.get("id", ""))
    return jsonify({"requests": data.get("requests", [])})


@app.route("/api/shop/creator/my-orders")
@rate_limit(30)
def shop_creator_my_orders():
    """Return purchases made on the creator's items."""
    user, err = _require_creator(maintenance_scope="queue")
    if err:
        return err
    return jsonify(_creator_get_orders(user.get("id", "")))


@app.route("/api/shop/creator/orders/<purchase_id>/fulfill", methods=["POST"])
@rate_limit(20)
def shop_creator_fulfill_order(purchase_id):
    """Creator marks a purchase on their own item as fulfilled."""
    user, err = _require_creator(maintenance_scope="queue", maintenance_action="queue_actions")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    note = (body.get("note") or "").strip()[:50] or None
    actor = user.get("nick") or user.get("username", "")
    result = _creator_fulfill_order(user.get("id", ""), purchase_id, note, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/orders/<purchase_id>/reject", methods=["POST"])
@rate_limit(20)
def shop_creator_reject_order(purchase_id):
    """Creator rejects a purchase on their own item (refunds EP, restores stock)."""
    user, err = _require_creator(maintenance_scope="queue", maintenance_action="queue_actions")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()[:50]
    if not reason:
        return jsonify({"error": "Reason is required"}), 400
    actor = user.get("nick") or user.get("username", "")
    result = _creator_reject_order(user.get("id", ""), purchase_id, reason, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/upload-image", methods=["POST"])
@rate_limit(10)
def shop_creator_upload_image():
    """Upload an image for a creator item request. Returns the served URL."""
    user, err = _require_creator(maintenance_scope="items", maintenance_action="items_edit")
    if err:
        return err
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    f = request.files["file"]
    if not f or not f.filename:
        return jsonify({"error": "No file selected"}), 400
    _ALLOWED_EXT  = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
    _ALLOWED_FMT  = {"PNG", "JPEG", "GIF", "WEBP"}
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in _ALLOWED_EXT:
        return jsonify({"error": "Unsupported type. Use PNG, JPG, GIF or WebP."}), 400
    f.seek(0, 2); size = f.tell(); f.seek(0)
    if size > 2 * 1024 * 1024:
        return jsonify({"error": "Image must be smaller than 2 MB"}), 400
    try:
        from PIL import Image as _PIL_Image
        img = _PIL_Image.open(f)
        img.verify()
        if img.format not in _ALLOWED_FMT:
            return jsonify({"error": f"File content is {img.format}, not a supported image type."}), 400
    except Exception:
        return jsonify({"error": "File does not appear to be a valid image."}), 400
    finally:
        f.seek(0)
    import uuid as _uid_local
    filename = _uid_local.uuid4().hex + ext
    save_dir = os.path.join(_BASE_DIR, "images", "shop")
    os.makedirs(save_dir, exist_ok=True)
    f.save(os.path.join(save_dir, filename))
    return jsonify({"ok": True, "url": "/images/shop/" + filename})


@app.route("/api/shop/creator/request-item", methods=["POST"])
@rate_limit(5, 60)
def shop_creator_request_item():
    """Submit a new-item or edit-item request."""
    user, err = _require_creator(maintenance_scope="items", maintenance_action="items_edit")
    if err:
        return err
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict):
        return jsonify({"error": "Invalid request body"}), 400
    item_id = (body.get("item_id") or "").strip() or None
    changes = body.get("changes")
    if not isinstance(changes, dict) or not changes:
        return jsonify({"error": "changes must be a non-empty object"}), 400
    note = (body.get("note") or "").strip()[:200] or None
    actor = user.get("nick") or user.get("username", "")
    result = _creator_submit_item_request(user.get("id", ""), item_id, changes, note=note, actor_name=actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/items/<item_id>/stock", methods=["PATCH"])
@rate_limit(20)
def shop_creator_update_stock(item_id):
    """Directly update stock on the creator's own item."""
    user, err = _require_creator(maintenance_scope="items", maintenance_action="items_edit")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    stock_raw = body.get("stock")
    if stock_raw is not None:
        try:
            stock = int(stock_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "stock must be an integer or null"}), 400
    else:
        stock = None
    actor = user.get("nick") or user.get("username", "")
    result = _creator_update_stock(user.get("id", ""), item_id, stock, actor)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/shop/creator/items/<item_id>/active", methods=["PATCH"])
@rate_limit(20)
def shop_creator_update_active(item_id):
    """Directly toggle active state on the creator's own item."""
    user, err = _require_creator(maintenance_scope="items", maintenance_action="items_edit")
    if err:
        return err
    body = request.get_json(silent=True) or {}
    active = body.get("active")
    if active is None:
        return jsonify({"error": "active is required"}), 400
    actor = user.get("nick") or user.get("username", "")
    result = _creator_update_active(user.get("id", ""), item_id, bool(active), actor)
    return jsonify(result), 200 if result.get("ok") else 400


# Creator admin endpoints (Parliament only)
@app.route("/api/admin/shop/creators")
@rate_limit(30)
def admin_creators_list():
    """Return all creators with usernames (for assignment dropdown)."""
    user, is_parliament, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="items")
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    return jsonify({"creators": _list_creators_with_usernames()})


@app.route("/api/admin/shop/creator-applications")
@rate_limit(30)
def admin_creator_applications():
    """List all creator applications, filterable by status."""
    user, is_parliament, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="queue")
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    status_filter = request.args.get("status")
    return jsonify({"applications": _creator_list_applications(status_filter)})


@app.route("/api/admin/shop/creator-applications/<app_id>/approve", methods=["POST"])
@rate_limit(10)
def admin_creator_application_approve(app_id):
    """Approve a creator application."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    reviewer = user.get("nick") or user.get("username", "")
    result = _creator_approve_application(app_id, reviewer)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/creator-applications/<app_id>/reject", methods=["POST"])
@rate_limit(10)
def admin_creator_application_reject(app_id):
    """Reject a creator application with optional reason."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()[:200] or None
    reviewer = user.get("nick") or user.get("username", "")
    result = _creator_reject_application(app_id, reviewer, reason)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/creator-requests")
@rate_limit(30)
def admin_creator_requests():
    """List all creator item requests, filterable by status."""
    user, is_parliament, err = _require_shop_admin(require_shop_enabled=False, maintenance_scope="queue")
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    status_filter = request.args.get("status")
    return jsonify({"requests": _creator_list_item_requests(status_filter)})


@app.route("/api/admin/shop/creator-requests/<req_id>/approve", methods=["POST"])
@rate_limit(10)
def admin_creator_request_approve(req_id):
    """Approve a creator item request: applies changes to the catalogue."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    reviewer = user.get("nick") or user.get("username", "")
    result = _creator_approve_item_request(req_id, reviewer)
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/shop/creator-requests/<req_id>/reject", methods=["POST"])
@rate_limit(10)
def admin_creator_request_reject(req_id):
    """Reject a creator item request with optional reason."""
    user, is_parliament, err = _require_shop_admin(
        require_shop_enabled=False,
        maintenance_scope="queue",
        maintenance_action="queue_actions",
    )
    if err:
        return err
    if not is_parliament:
        return jsonify({"error": "Parliament rank required"}), 403
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()[:200] or None
    reviewer = user.get("nick") or user.get("username", "")
    result = _creator_reject_item_request(req_id, reviewer, reason)
    return jsonify(result), 200 if result.get("ok") else 400


_APPLICATIONS_LOCK = _threading.Lock()


def _load_applications():
    try:
        if os.path.getsize(_APPLICATIONS_JSON) > 10 * 1024 * 1024:
            raise ValueError("Applications file is too large")
        with open(_APPLICATIONS_JSON, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"applications": []}
    if (not isinstance(data, dict)
            or not isinstance(data.get("applications"), list)
            or any(not isinstance(entry, dict) for entry in data["applications"])):
        raise ValueError("Invalid applications file")
    return data


def _update_application(application_id, **changes):
    with _APPLICATIONS_LOCK:
        data = _load_applications()
        for entry in data["applications"]:
            if entry.get("id") == application_id and entry.get("status") == "pending":
                entry.update(changes)
                _save_json_file(_APPLICATIONS_JSON, data)
                return True
    return False


def _application_store_error(exc):
    app.logger.error("Application store unavailable: %s", exc)
    return jsonify({"error": "Applications are temporarily unavailable."}), 503


def _require_application_bot():
    expected = (os.environ.get("ESI_APPLICATION_BOT_TOKEN") or "").strip()
    provided = (request.headers.get("X-ESI-Application-Token") or "").strip()
    if not expected:
        return jsonify({"error": "Application monitoring is not configured."}), 503
    try:
        valid = secrets.compare_digest(provided, expected)
    except TypeError:
        valid = False
    if not valid:
        return jsonify({"error": "Forbidden"}), 403
    return None


@app.route("/api/applications", methods=["GET"])
@rate_limit(60)
def my_applications():
    user, err = _require_login()
    if err:
        return err
    try:
        with _APPLICATIONS_LOCK:
            data = _load_applications()
            entries = [
                {
                    "id": entry.get("id"),
                    "type": entry.get("type"),
                    "title": entry.get("title"),
                    "questions": entry.get("questions", []),
                    "answers": entry.get("answers", []),
                    "submitted_at": entry.get("submitted_at"),
                    "status": entry.get("status"),
                    "poll_expires_at": entry.get("poll_expires_at"),
                    "delivery_status": entry.get("delivery_status") or (
                        "posted" if entry.get("poll_message_id") else "needs_review"
                    ),
                }
                for entry in data["applications"]
                if entry.get("discord_id") == user.get("id") and entry.get("status") == "pending"
            ]
    except (OSError, ValueError) as exc:
        return _application_store_error(exc)
    response = jsonify({"applications": entries})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/internal/application-polls", methods=["GET"])
def application_polls_for_bot():
    err = _require_application_bot()
    if err:
        return err
    try:
        with _APPLICATIONS_LOCK:
            data = _load_applications()
            entries = [
                {
                    "id": entry["id"],
                    "poll_message_id": entry["poll_message_id"],
                    "poll_channel_id": entry["poll_channel_id"],
                    "poll_expires_at": entry.get("poll_expires_at"),
                }
                for entry in data["applications"]
                if entry.get("status") == "pending" and entry.get("id")
                and entry.get("poll_message_id") and entry.get("poll_channel_id")
            ]
    except (OSError, ValueError) as exc:
        return _application_store_error(exc)
    response = jsonify({"applications": entries})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/internal/application-polls/<application_id>/complete", methods=["POST"])
def complete_application_poll(application_id):
    err = _require_application_bot()
    if err:
        return err
    body = request.get_json(silent=True)
    message_id = body.get("poll_message_id") if isinstance(body, dict) else None
    if not isinstance(message_id, str) or not message_id:
        return jsonify({"error": "Poll message ID is required."}), 400
    try:
        with _APPLICATIONS_LOCK:
            data = _load_applications()
            original = data["applications"]
            remaining = [
                entry for entry in original
                if not (entry.get("id") == application_id
                        and entry.get("status") == "pending"
                        and entry.get("poll_message_id") == message_id)
            ]
            removed = len(remaining) != len(original)
            if removed:
                data["applications"] = remaining
                _save_json_file(_APPLICATIONS_JSON, data)
    except (OSError, ValueError) as exc:
        return _application_store_error(exc)
    return jsonify({"ok": True, "removed": removed})


def _attach_application_poll(application_id, channel_id, message, manual=False):
    poll_id = str(message.get("id") or "")
    poll = message.get("poll")
    if not poll_id or not isinstance(poll, dict):
        raise ValueError("Discord message is not a poll")
    with _APPLICATIONS_LOCK:
        data = _load_applications()
        target = None
        for entry in data["applications"]:
            if entry.get("status") != "pending":
                continue
            if entry.get("id") == application_id:
                target = entry
            elif (str(entry.get("poll_channel_id") or "") == str(channel_id)
                  and str(entry.get("poll_message_id") or "") == poll_id):
                raise ValueError("Poll is already linked to another application")
        if target is None:
            return False
        if manual and target.get("delivery_status") in ("posting", "poll_posting"):
            raise ValueError("Application delivery is still in progress")
        if target.get("poll_message_id") and str(target["poll_message_id"]) != poll_id:
            raise ValueError("Application already has a different poll")
        target.update({
            "poll_channel_id": str(channel_id),
            "poll_message_id": poll_id,
            "poll_expires_at": poll.get("expiry"),
            "delivery_status": "posted",
        })
        _save_json_file(_APPLICATIONS_JSON, data)
        return True


@app.route("/api/internal/application-polls/<application_id>/link", methods=["POST"])
def link_application_poll(application_id):
    err = _require_application_bot()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    channel_id = body.get("channel_id") if isinstance(body, dict) else None
    message_id = body.get("poll_message_id") if isinstance(body, dict) else None
    if not all(isinstance(value, str) and value.isdigit() for value in (channel_id, message_id)):
        return jsonify({"error": "Valid channel and poll message IDs are required."}), 400
    if not DISCORD_TOKEN:
        return jsonify({"error": "Discord is not configured."}), 503
    try:
        response = requests.get(
            f"{DISCORD_API}/channels/{channel_id}/messages/{message_id}",
            headers=_discord_headers(), timeout=10,
        )
        if not response.ok:
            return jsonify({"error": "Could not retrieve the Discord poll."}), 502
        message = response.json()
        if not isinstance(message, dict) or str(message.get("id")) != message_id:
            return jsonify({"error": "Invalid Discord poll response."}), 502
        linked = _attach_application_poll(application_id, channel_id, message, manual=True)
    except requests.RequestException:
        return jsonify({"error": "Could not retrieve the Discord poll."}), 502
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    except OSError as exc:
        return _application_store_error(exc)
    return jsonify({"ok": True, "linked": linked})


@app.route("/api/internal/application-polls/unlinked", methods=["GET"])
def unlinked_application_polls():
    err = _require_application_bot()
    if err:
        return err
    try:
        with _APPLICATIONS_LOCK:
            data = _load_applications()
            entries = [
                {key: entry.get(key) for key in (
                    "id", "type", "title", "discord_id", "username", "submitted_at", "delivery_status",
                )}
                for entry in data["applications"]
                if entry.get("status") == "pending" and not entry.get("poll_message_id")
            ]
    except (OSError, ValueError) as exc:
        return _application_store_error(exc)
    response = jsonify({"applications": entries})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/internal/application-polls/<application_id>/clear-unlinked", methods=["POST"])
def clear_unlinked_application(application_id):
    err = _require_application_bot()
    if err:
        return err
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get("confirm") is not True:
        return jsonify({"error": "Explicit confirmation is required."}), 400
    try:
        with _APPLICATIONS_LOCK:
            data = _load_applications()
            original = data["applications"]
            remaining = [
                entry for entry in original
                if not (entry.get("id") == application_id
                        and entry.get("status") == "pending"
                        and entry.get("delivery_status") not in ("posting", "poll_posting")
                        and not entry.get("poll_message_id"))
            ]
            removed = len(remaining) != len(original)
            if removed:
                data["applications"] = remaining
                _save_json_file(_APPLICATIONS_JSON, data)
    except (OSError, ValueError) as exc:
        return _application_store_error(exc)
    return jsonify({"ok": True, "removed": removed})


@app.route("/api/applications", methods=["POST"])
@rate_limit(10, 600)
def submit_application():
    """Submit a guild application (rank, echelon role)."""
    user, err = _require_login()
    if err:
        return err
    body = request.get_json(silent=True)
    if not body or not isinstance(body, dict):
        return jsonify({"error": "Invalid request"}), 400
    form_type = (body.get("type") or "").strip()
    if form_type not in _APPLICATION_FORMS:
        return jsonify({"error": "Unknown application type"}), 400
    form = _APPLICATION_FORMS[form_type]
    # rank check
    user_roles = set(user.get("roles") or [])
    if not _user_has_min_rank(list(user_roles), form["requireRank"]):
        return jsonify({"error": "You do not meet the rank requirement for this application."}), 403
    if form.get("requireCitizen") and _ROLE_CITIZEN not in user_roles:
        return jsonify({"error": "You must have the Sindrian Citizen role for this application."}), 403
    # validate answers
    answers = body.get("answers")
    if not isinstance(answers, list) or len(answers) != len(form["questions"]):
        return jsonify({"error": "Please answer all questions."}), 400
    for a in answers:
        if not isinstance(a, str) or not a.strip():
            return jsonify({"error": "Please answer all questions."}), 400
    answers = [a.strip()[:2000] for a in answers]  # cap length
    discord_id = user.get("id", "")
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    mc_username = _mc_username(discord_id, matches)
    now_iso = _points_datetime.now(_points_timezone.utc).isoformat()
    try:
        with _APPLICATIONS_LOCK:
            data = _load_applications()
            for existing in data["applications"]:
                if (existing.get("discord_id") == discord_id
                        and existing.get("type") == form_type
                        and existing.get("status") == "pending"):
                    return jsonify({"error": "You already have a pending application for this."}), 409
            entry = {
                "id": str(_uuid_mod.uuid4()),
                "type": form_type,
                "title": form["title"],
                "discord_id": discord_id,
                "username": user.get("nick") or user.get("username", ""),
                "mc_username": mc_username,
                "questions": form["questions"],
                "answers": answers,
                "submitted_at": now_iso,
                "status": "pending",
                "delivery_status": "posting",
            }
            data["applications"].append(entry)
            _save_json_file(_APPLICATIONS_JSON, data)
    except (OSError, ValueError) as exc:
        return _application_store_error(exc)
    # post to Discord in the background so the response is fast
    _post_application_discord(entry)
    return jsonify({"ok": True, "id": entry["id"]})


# Discord application posting
_DISCORD_MSG_LIMIT = 2000



def _format_application_messages(entry, limit=_DISCORD_MSG_LIMIT):
    """Format an application into a list of Discord messages (bold Q, quoted A).

    Each question+answer pair is kept whole within a single message and is
    never split across two messages. When packing pairs would exceed the
    Discord character limit, the pairs continue in a new message instead.
    If a single pair would exceed the limit by itself, that pair is truncated
    to fit in one message rather than being split across messages.
    """
    discord_id = entry.get("discord_id", "")
    mc = entry.get("mc_username") or "Not linked"
    title = entry.get("title", entry.get("type", ""))
    questions = entry.get("questions", [])
    answers = entry.get("answers", [])

    header = f"# {title}\nSubmitted by `{mc}` (<@{discord_id}>)"
    blocks = []
    for i, (q, a) in enumerate(zip(questions, answers)):
        lines = [f"**{i + 1}. {q}**"]
        for al in a.split("\n"):
            lines.append(f"> {al}")
        blocks.append("\n".join(lines))

    messages = []
    current = header
    for block in blocks:
        # +2 accounts for the blank line separator between blocks
        if current and len(current) + 2 + len(block) <= limit:
            current = f"{current}\n\n{block}"
            continue
        if current:
            messages.append(current)
            current = ""
        if len(block) <= limit:
            current = block
        else:
            # single Q+A too large for one message: keep it whole by truncating
            current = block[:limit]
    if current:
        messages.append(current)
    return messages


def _post_messages(url, headers, messages, first_json_extra=None):
    """Post a list of message contents to a Discord messages endpoint.

    Returns the response of the first message, or None if there were none.
    Stops early if any message fails.
    """
    first_resp = None
    for idx, content in enumerate(messages):
        payload = {"content": content}
        if idx == 0 and first_json_extra:
            payload.update(first_json_extra)
        resp = requests.post(url, json=payload, headers=headers, timeout=15)
        if idx == 0:
            first_resp = resp
        if not resp.ok:
            return resp
    return first_resp


def _discord_poll_object(question_text, hours, multiselect=False):
    return {
        "question": {"text": question_text[:300]},
        "answers": [
            {"poll_media": {"text": "Yes"}},
            {"poll_media": {"text": "No"}},
        ],
        "duration": hours,
        "allow_multiselect": multiselect,
    }


def _discord_headers():
    return {"Authorization": f"Bot {DISCORD_TOKEN}", "Content-Type": "application/json"}


class _ApplicationDeliveryError(Exception):
    def __init__(self, message, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


def _check_application_response(response, action):
    if response is None or not response.ok:
        status = response.status_code if response is not None else "unknown"
        raise _ApplicationDeliveryError(f"{action} failed (HTTP {status})")


def _post_application_poll(entry, channel, headers, poll_q, poll_hours):
    application_id = entry["id"]
    marker = f"Application ID: {application_id}"
    if not _update_application(
        application_id, delivery_status="poll_posting",
        poll_channel_id=str(channel), poll_marker=marker,
        poll_requested_at=_dt.now(_tz.utc).isoformat(),
    ):
        raise _ApplicationDeliveryError("Application is no longer pending")
    try:
        response = requests.post(
            f"{DISCORD_API}/channels/{channel}/messages",
            json={
                "content": marker,
                "allowed_mentions": {"parse": []},
                "poll": _discord_poll_object(poll_q, poll_hours),
            },
            headers=headers, timeout=15,
        )
    except requests.RequestException as exc:
        raise _ApplicationDeliveryError("Poll creation could not be confirmed", uncertain=True) from exc
    if not response.ok:
        raise _ApplicationDeliveryError(
            f"Poll creation failed (HTTP {response.status_code})",
            uncertain=response.status_code >= 500,
        )
    try:
        message = response.json()
        message_id = str(message["id"] or "")
        poll = message.get("poll")
        if not message_id or not isinstance(poll, dict):
            raise ValueError("Missing poll details")
        expiry = poll.get("expiry")
        _update_application(
            application_id, delivery_status="posted",
            poll_message_id=message_id, poll_expires_at=expiry,
        )
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
        raise _ApplicationDeliveryError("Poll creation could not be recorded", uncertain=True) from exc


def _post_application_discord(entry):
    """Fire-and-forget: post the application to Discord in a background thread."""
    def _worker():
        try:
            _do_post_application_discord(entry)
        except Exception as exc:
            try:
                with _APPLICATIONS_LOCK:
                    data = _load_applications()
                    for stored in data["applications"]:
                        if stored.get("id") != entry["id"] or stored.get("status") != "pending":
                            continue
                        if not stored.get("poll_message_id"):
                            uncertain = (exc.uncertain if isinstance(exc, _ApplicationDeliveryError)
                                         else stored.get("delivery_status") == "poll_posting")
                            stored["delivery_status"] = "needs_review" if uncertain else "failed"
                            _save_json_file(_APPLICATIONS_JSON, data)
                        break
            except (OSError, ValueError):
                app.logger.exception("Could not record application delivery failure for %s", entry.get("id"))
            app.logger.error("Application delivery failed for %s: %s", entry.get("id"), exc)
    _threading.Thread(target=_worker, daemon=True).start()


def _do_post_application_discord(entry):
    form_type = entry["type"]
    dc = _APPLICATION_DISCORD.get(form_type)
    if not dc or not DISCORD_TOKEN:
        raise _ApplicationDeliveryError("Discord application posting is not configured")

    channel = dc["dev_channel"] if DEV_MODE else dc["channel"]
    headers = _discord_headers()
    messages = _format_application_messages(entry)
    username = entry.get("username", "Unknown")
    mc_username = entry.get("mc_username", "Unknown")
    title = entry.get("title", form_type)
    poll_q = f"{mc_username} {title.replace(' Application', '')}"
    poll_hours = dc.get("poll_hours", 24)
    ping_role = dc.get("ping_role")
    use_thread = dc.get("use_thread", False)

    if use_thread:
        _post_grand_duke(entry, dc, channel, headers, messages, poll_q, poll_hours)
        return

    # Standard flow: message + poll
    first_extra = {"allowed_mentions": {"roles": [ping_role]}} if ping_role else None
    if messages and ping_role:
        messages = [f"<@&{ping_role}>\n\n{messages[0]}", *messages[1:]]
    resp = _post_messages(
        f"{DISCORD_API}/channels/{channel}/messages",
        headers,
        messages,
        first_json_extra=first_extra,
    )
    _check_application_response(resp, "Application message")

    # poll as a follow-up message
    _post_application_poll(entry, channel, headers, poll_q, poll_hours)


def _post_grand_duke(entry, dc, channel, headers, messages, poll_q, poll_hours):
    discord_id = entry.get("discord_id", "")
    username = entry.get("username", "Unknown")

    # check if applicant has Parliament role in the parli server
    check_server = _DEV_SERVER_ID if DEV_MODE else _PARLI_SERVER_ID
    has_parli = False
    try:
        r = requests.get(
            f"{DISCORD_API}/guilds/{check_server}/members/{discord_id}",
            headers=headers, timeout=10,
        )
        if r.ok:
            has_parli = _PARLI_PARLI_ROLE in (r.json().get("roles") or [])
    except requests.RequestException:
        pass

    if has_parli:
        # private thread → post app inside → poll → ping individuals
        tr = requests.post(
            f"{DISCORD_API}/channels/{channel}/threads",
            json={"name": f"Grand Duke Application - {username}"[:100],
                  "type": 12, "auto_archive_duration": 1440},
            headers=headers, timeout=15,
        )
    else:
        # post app in channel → public thread from it
        if not messages:
            raise _ApplicationDeliveryError("Application message is empty")
        mr = requests.post(
            f"{DISCORD_API}/channels/{channel}/messages",
            json={"content": messages[0]},
            headers=headers, timeout=15,
        )
        _check_application_response(mr, "Application message")
        msg_id = mr.json().get("id")
        tr = requests.post(
            f"{DISCORD_API}/channels/{channel}/messages/{msg_id}/threads",
            json={"name": f"Grand Duke Application - {username}"[:100],
                  "auto_archive_duration": 1440},
            headers=headers, timeout=15,
        )

    _check_application_response(tr, "Application thread")
    thread_id = tr.json().get("id")
    if not thread_id:
        raise _ApplicationDeliveryError("Application thread has no ID")
    _update_application(entry["id"], poll_channel_id=str(thread_id))

    # if private thread, the app text goes inside (all message chunks)
    if has_parli:
        response = _post_messages(f"{DISCORD_API}/channels/{thread_id}/messages", headers, messages)
        _check_application_response(response, "Application message")
    else:
        # for public-thread path, first chunk was posted in channel already
        if messages[1:]:
            response = _post_messages(f"{DISCORD_API}/channels/{thread_id}/messages", headers, messages[1:])
            _check_application_response(response, "Application message")

    # poll inside the thread
    _post_application_poll(entry, thread_id, headers, poll_q, poll_hours)

    # pings
    if has_parli:
        # ping every Parliament member individually (except the applicant)
        try:
            members = []
            after = "0"
            while True:
                r = requests.get(
                    f"{DISCORD_API}/guilds/{check_server}/members",
                    params={"limit": 1000, "after": after},
                    headers=headers, timeout=10,
                )
                if not r.ok:
                    break
                batch = r.json()
                if not batch:
                    break
                members.extend(batch)
                if len(batch) < 1000:
                    break
                after = batch[-1]["user"]["id"]
            parli_ids = [
                m["user"]["id"] for m in members
                if _PARLI_PARLI_ROLE in m.get("roles", []) and m["user"]["id"] != discord_id
            ]
            if parli_ids:
                ping = " ".join(f"<@{uid}>" for uid in parli_ids)
                # split into 2000-char chunks without breaking mentions
                while ping:
                    chunk = ping[:2000]
                    if len(ping) > 2000:
                        cut = chunk.rfind(" ")
                        if cut > 0:
                            chunk = chunk[:cut]
                    requests.post(
                        f"{DISCORD_API}/channels/{thread_id}/messages",
                        json={"content": chunk,
                              "allowed_mentions": {"users": [uid for uid in parli_ids[:100]]}},
                        headers=headers, timeout=15,
                    )
                    ping = ping[len(chunk):].strip()
        except requests.RequestException:
            pass
    else:
        # ping Parliament role
        requests.post(
            f"{DISCORD_API}/channels/{thread_id}/messages",
            json={"content": f"<@&{_PARLI_PARLI_ROLE}>",
                  "allowed_mentions": {"roles": [_PARLI_PARLI_ROLE]}},
            headers=headers, timeout=15,
        )


_APPLICATION_LEGACY_CHECKS = {}


def _application_timestamp(value):
    try:
        parsed = _dt.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=_tz.utc)
    except (TypeError, ValueError):
        return None


def _application_message_history(channel_id, params):
    response = requests.get(
        f"{DISCORD_API}/channels/{channel_id}/messages",
        params=params, headers=_discord_headers(), timeout=10,
    )
    if not response.ok:
        raise _ApplicationDeliveryError(f"Poll lookup failed (HTTP {response.status_code})")
    messages = response.json()
    if not isinstance(messages, list):
        raise _ApplicationDeliveryError("Poll lookup returned invalid messages")
    return [message for message in messages if isinstance(message, dict)]


def _recover_marked_application_poll(entry, bot_id):
    channel_id = entry.get("poll_channel_id")
    marker = entry.get("poll_marker")
    if not channel_id or not marker:
        return False
    requested = _application_timestamp(entry.get("poll_requested_at"))
    if requested and (_dt.now(_tz.utc) - requested).total_seconds() < 30:
        return False
    before = None
    for _ in range(10):
        params = {"limit": 100}
        if before:
            params["before"] = before
        messages = _application_message_history(channel_id, params)
        if not messages:
            break
        matches = [
            message for message in messages
            if message.get("content") == marker and isinstance(message.get("poll"), dict)
            and (message.get("author") or {}).get("id") == bot_id
        ]
        if len(matches) == 1:
            return _attach_application_poll(entry["id"], channel_id, matches[0])
        if len(matches) > 1:
            return False
        oldest = messages[-1]
        oldest_at = _application_timestamp(oldest.get("timestamp"))
        if requested and oldest_at and oldest_at < requested - timedelta(minutes=1):
            break
        before = oldest.get("id")
        if len(messages) < 100 or not before:
            break
    return False


def _recover_legacy_application_poll(entry, bot_id):
    dc = _APPLICATION_DISCORD.get(entry.get("type"))
    submitted = _application_timestamp(entry.get("submitted_at"))
    if not dc or dc.get("use_thread") or not submitted:
        return False
    channel_id = dc["dev_channel"] if DEV_MODE else dc["channel"]
    after_ms = int((submitted - timedelta(minutes=5)).timestamp() * 1000)
    after_id = str(max(0, (after_ms - 1420070400000) << 22))
    messages = _application_message_history(channel_id, {"limit": 100, "after": after_id})
    messages = [
        message for message in messages
        if (stamp := _application_timestamp(message.get("timestamp")))
        and submitted - timedelta(minutes=5) <= stamp <= submitted + timedelta(minutes=30)
    ]
    title = entry.get("title") or entry.get("type") or ""
    mention = f"<@{entry.get('discord_id', '')}>"
    headers = [
        message for message in messages
        if f"# {title}\nSubmitted by " in (message.get("content") or "")
        and mention in (message.get("content") or "")
        and (message.get("author") or {}).get("id") == bot_id
    ]
    if len(headers) != 1:
        return False
    author_id = (headers[0].get("author") or {}).get("id")
    header_time = _application_timestamp(headers[0].get("timestamp"))
    question = f"{entry.get('mc_username', 'Unknown')} {title.replace(' Application', '')}"[:300]
    polls = [
        message for message in messages
        if author_id and (message.get("author") or {}).get("id") == author_id
        and (_application_timestamp(message.get("timestamp")) or submitted) >= header_time
        and isinstance(message.get("poll"), dict)
        and (message["poll"].get("question") or {}).get("text") == question
    ]
    return len(polls) == 1 and _attach_application_poll(entry["id"], channel_id, polls[0])


def _mark_interrupted_application_deliveries():
    try:
        with _APPLICATIONS_LOCK:
            data = _load_applications()
            changed = False
            for entry in data["applications"]:
                if (entry.get("status") == "pending"
                        and entry.get("delivery_status") in ("posting", "poll_posting")):
                    entry["delivery_status"] = "needs_review"
                    changed = True
            if changed:
                _save_json_file(_APPLICATIONS_JSON, data)
    except (OSError, ValueError) as exc:
        app.logger.error("Could not mark interrupted application deliveries: %s", exc)


def _reconcile_application_deliveries():
    try:
        with _APPLICATIONS_LOCK:
            data = _load_applications()
            pending = [
                dict(entry) for entry in data["applications"]
                if entry.get("status") == "pending" and entry.get("id") and not entry.get("poll_message_id")
            ]
    except (OSError, ValueError) as exc:
        app.logger.error("Could not reconcile application deliveries: %s", exc)
        return
    if not pending or not DISCORD_TOKEN:
        return
    try:
        response = requests.get(f"{DISCORD_API}/users/@me", headers=_discord_headers(), timeout=10)
        if not response.ok:
            return
        bot_id = str(response.json().get("id") or "")
    except (requests.RequestException, ValueError, AttributeError):
        return
    if not bot_id:
        return
    now = time()
    for entry in pending:
        try:
            if entry.get("poll_marker"):
                _recover_marked_application_poll(entry, bot_id)
            elif not entry.get("delivery_status") and now - _APPLICATION_LEGACY_CHECKS.get(entry["id"], 0) >= 300:
                _APPLICATION_LEGACY_CHECKS[entry["id"]] = now
                _recover_legacy_application_poll(entry, bot_id)
        except (OSError, ValueError, requests.RequestException, _ApplicationDeliveryError) as exc:
            app.logger.warning("Could not reconcile application %s: %s", entry["id"], exc)


def _application_delivery_worker():
    while True:
        try:
            _reconcile_application_deliveries()
        except Exception:
            app.logger.exception("Application delivery reconciliation failed")
        _threading.Event().wait(60)


@app.route("/api/player/<username>/rank-history")
@rate_limit(10)
def player_rank_history(username: str):
    data = _load_json_file(_TRACKED_GUILD_JSON)
    member_history = data.get("member_history", {})
    ulow = (username or "").strip().lower()
    
    # Try direct UUID lookup first if username is UUID or can be resolved
    target_entry = None
    if ulow in member_history:
        target_entry = member_history[ulow]
    else:
        # Check by username or aliases
        for uid_key, entry in member_history.items():
            if (entry.get("username") or "").lower() == ulow or uid_key.lower() == ulow:
                target_entry = entry
                break
        if not target_entry and os.path.exists(_POINTS_DB):
            try:
                conn = _sqlite3.connect(_POINTS_DB)
                row = conn.execute("SELECT uuid FROM esi_points WHERE LOWER(username) = ? LIMIT 1", (ulow,)).fetchone()
                conn.close()
                if row and row[0] and row[0].lower() in member_history:
                    target_entry = member_history[row[0].lower()]
            except Exception:
                pass

    if target_entry:
        changes = target_entry.get("rank_changes") or []
        if changes:
            return jsonify({
                "username": target_entry.get("username") or username,
                "rank_changes": changes,
                "joined": target_entry.get("joined"),
                "left": target_entry.get("left"),
            })
    return jsonify({"username": username, "rank_changes": []})


def _get_graid_fault_offsets():
    """Load guild-raid fault offsets from API tracking snapshots.

    Returns a dict mapping lowercase username -> offset value, preferring
    newer snapshot values when duplicates exist.
    """
    offsets = {}
    if not os.path.isdir(_API_TRACKING_DIR):
        return offsets
    try:
        db_files = []
        for name in os.listdir(_API_TRACKING_DIR):
            if not name.startswith("api_"):
                continue
            day_path = os.path.join(_API_TRACKING_DIR, name)
            if not os.path.isdir(day_path):
                continue
            for fname in os.listdir(day_path):
                if fname.endswith(".db"):
                    db_files.append(os.path.join(day_path, fname))
        if not db_files:
            return offsets
        # newest first
        db_files.sort(key=lambda f: os.path.getmtime(f), reverse=True)
        for db_file in db_files:
            try:
                conn = _sqlite3.connect(db_file)
                c = conn.cursor()
                c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='graid_fault_offsets'"
                )
                if c.fetchone():
                    c.execute("SELECT username, offset FROM graid_fault_offsets")
                    for row in c.fetchall():
                        uname = (row[0] or "").strip().lower()
                        off = int(_safe_number(row[1]))
                        if not uname or off <= 0:
                            continue
                        if uname not in offsets:
                            offsets[uname] = off
                conn.close()
            except Exception:
                continue
    except Exception:
        pass
    return offsets

_GRAID_ACTIVITY_OFFSETS_TTL = 120
_graid_activity_offsets_cache = {
    "ts": 0,
    "offsets": {},
    "invalid_days": [],
}

def _get_dynamic_graid_offsets_from_activity():
    now = time()
    if now - float(_graid_activity_offsets_cache.get("ts") or 0) < _GRAID_ACTIVITY_OFFSETS_TTL:
        return (
            dict(_graid_activity_offsets_cache.get("offsets") or {}),
            list(_graid_activity_offsets_cache.get("invalid_days") or []),
        )

    offsets = {}
    invalid_days = []
    activity = _fetch_cache("/cache/activity")
    if isinstance(activity, dict):
        guild_blob = activity.get("guild") or {}
        if isinstance(guild_blob, dict):
            raw_days = guild_blob.get("invalidGuildRaidDays") or []
            if isinstance(raw_days, list):
                invalid_days = [str(d).strip() for d in raw_days if str(d).strip()]
        members_blob = activity.get("members") or {}
        if isinstance(members_blob, dict):
            for key, entry in members_blob.items():
                if not isinstance(entry, dict):
                    continue
                ulow = (entry.get("username") or key or "").strip().lower()
                if not ulow:
                    continue
                off = int(_safe_number(entry.get("guildRaidDynamicOffset", 0)))
                if off > 0:
                    offsets[ulow] = max(offsets.get(ulow, 0), off)

    _graid_activity_offsets_cache["ts"] = now
    _graid_activity_offsets_cache["offsets"] = dict(offsets)
    _graid_activity_offsets_cache["invalid_days"] = list(invalid_days)
    return dict(offsets), list(invalid_days)

def _apply_static_graid_offset(total_graids, offset):
    total = max(0, int(_safe_number(total_graids)))
    off = max(0, int(_safe_number(offset)))
    if off > 0 and total > off:
        return total - off
    return total

def _effective_graid_total(raw_total, username_lower, static_offsets, dynamic_offsets):
    ulow = (username_lower or "").strip().lower()
    total = _apply_static_graid_offset(raw_total, static_offsets.get(ulow, 0))
    dyn_off = max(0, int(_safe_number(dynamic_offsets.get(ulow, 0))))
    return max(0, total - dyn_off)


_GRAID_DYNAMIC_OFFSETS_TTL = 300
_graid_dynamic_offsets_cache = {
    "ts": 0,
    "cycle_id": None,
    "offsets": {},
}


def _points_dynamic_graid_fault_offsets():
    """Infer current-cycle guild-raid offsets from graph-vs-points excess.

    This is used as a fallback only when a player has no static
    `graid_fault_offsets` entry yet.
    """
    now = time()
    current_cycle = _points_get_cycle_id()
    if (
        _graid_dynamic_offsets_cache.get("cycle_id") == current_cycle
        and now - float(_graid_dynamic_offsets_cache.get("ts") or 0) < _GRAID_DYNAMIC_OFFSETS_TTL
    ):
        return dict(_graid_dynamic_offsets_cache.get("offsets") or {})

    offsets = {}
    if not os.path.exists(_POINTS_DB):
        _graid_dynamic_offsets_cache["ts"] = now
        _graid_dynamic_offsets_cache["cycle_id"] = current_cycle
        _graid_dynamic_offsets_cache["offsets"] = offsets
        return offsets

    graph_by_user = _points_graph_graid_ep_by_username(current_cycle)

    try:
        conn = _sqlite3.connect(_POINTS_DB)
        c = conn.cursor()
        c.execute(
            "SELECT uuid, username FROM esi_points WHERE cycle_id = ? GROUP BY uuid",
            (current_cycle,),
        )
        players = c.fetchall()
        conn.close()
    except _sqlite3.OperationalError:
        players = []

    cycle_graid_ep_by_user = {current_cycle: graph_by_user}
    for uuid, username in players:
        if not uuid or not username:
            continue
        history = _points_fetch_player_history(uuid)
        cycle_history = [h for h in history if h.get("cycle_id") == current_cycle]
        _, removed_by_cycle = _points_trim_excess_graid_history(
            username,
            [current_cycle],
            cycle_history,
            cycle_graid_ep_by_user,
        )
        removed_ep = int(_safe_number(removed_by_cycle.get(current_cycle, 0)))
        if removed_ep >= 10:
            uname = (username or "").strip().lower()
            offsets[uname] = max(offsets.get(uname, 0), removed_ep // 10)

    _graid_dynamic_offsets_cache["ts"] = now
    _graid_dynamic_offsets_cache["cycle_id"] = current_cycle
    _graid_dynamic_offsets_cache["offsets"] = offsets
    return dict(offsets)


@app.route("/api/guild/aspects")
@rate_limit(60)
def aspects_get():
    data = _load_json_file(_ASPECTS_JSON)
    if not data:
        return jsonify({"total_aspects": 0, "members": {}})

    # Correct owed values by subtracting aspects generated from inflated
    offsets = _get_graid_fault_offsets()
    dynamic_offsets = _points_dynamic_graid_fault_offsets()
    if offsets or dynamic_offsets:
        members = data.get("members", {})
        for uuid, member in members.items():
            name_lower = (member.get("name") or "").lower()
            offset = int(_safe_number(offsets.get(name_lower, 0)))
            if offset <= 0:
                # Fallback to graph-vs-points inferred excess when no static offset exists for this player yet
                offset = int(_safe_number(dynamic_offsets.get(name_lower, 0)))
            if offset > 0:
                bogus_aspects = offset // 2
                member["owed"] = max(0, member.get("owed", 0) - bogus_aspects)
        # Recalculate total
        data["total_aspects"] = sum(
            m.get("owed", 0) for m in members.values()
        )

    return jsonify(data)


# ESI points (cycle-based leaderboard from the bot's esi_points.db)

from datetime import datetime as _points_datetime, timezone as _points_timezone, timedelta as _points_timedelta

# Anchor + duration mirror utils.esi_points in the bot repo
_POINTS_CYCLE_ANCHOR = _points_datetime(2026, 4, 21, 16, 0, 0, tzinfo=_points_timezone.utc)
_POINTS_CYCLE_DURATION = _points_timedelta(weeks=2)
_POINTS_LE_DIVISOR = 10

_FRONTEND_MASK_METRIC_KEYS = [
    "caves", "chestsFound", "contentDone", "dungeons", "guildRaids",
    "mobsKilled", "playtime", "questsDone", "raids", "totalLevel",
    "wars", "worldEvents",
]


def _points_get_cycle_id(dt=None):
    if dt is None:
        dt = _points_datetime.now(_points_timezone.utc)
    return int((dt - _POINTS_CYCLE_ANCHOR) / _POINTS_CYCLE_DURATION) + 1


def _points_get_cycle_bounds(cycle_id):
    start = _POINTS_CYCLE_ANCHOR + _POINTS_CYCLE_DURATION * (cycle_id - 1)
    end = start + _POINTS_CYCLE_DURATION
    return start, end


def _points_cycle_meta(cycle_id):
    start, end = _points_get_cycle_bounds(cycle_id)
    return {
        "cycle_id": cycle_id,
        "label": f"Cycle {cycle_id} ({start.strftime('%d %b')} \u2013 {end.strftime('%d %b %Y')})",
        "short_label": f"Cycle {cycle_id}",
        "start": start.isoformat(),
        "end": end.isoformat(),
    }


import re as _re_mod
_UUID_RE = _re_mod.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', _re_mod.IGNORECASE)

def _points_player_table(uuid):
    """Build a safe table name from a player UUID.

    Validates the UUID format to prevent SQL injection via table-name
    interpolation.  Raises ValueError if the UUID doesn't match the
    expected hex-and-dashes pattern.
    """
    if not uuid or not _UUID_RE.match(uuid):
        raise ValueError(f"Invalid UUID for table name: {uuid!r}")
    return "player_" + uuid.replace("-", "_")


def _points_guild_ranks_and_members():
    """Return guild ranks and identities from the snapshot and tracked roster."""
    ranks = {}
    members = set()
    uuids = {}
    db = _get_latest_api_db()
    if db:
        try:
            with _closing(_sqlite3.connect(db)) as conn:
                rows = conn.execute("SELECT username, guild_rank, uuid FROM player_stats").fetchall()
            for username, rank, uuid in rows:
                ulow = (username or "").strip().lower()
                if not ulow:
                    continue
                rank = (rank or "").strip().lower()
                members.add(ulow)
                ranks[ulow] = rank if _points_hr_rank_status(rank) is not None else ""
                if uuid:
                    uuids[ulow] = uuid
        except _sqlite3.Error:
            pass

    tracked = _load_json_file(_TRACKED_GUILD_JSON)
    previous = tracked.get("previous_data") if isinstance(tracked, dict) else None
    groups = previous.get("members") if isinstance(previous, dict) else None
    if not isinstance(groups, dict):
        return ranks, members, uuids

    snapshot_members = bool(members)
    names_by_uuid = {uuid.strip().lower(): name for name, uuid in uuids.items()}
    for rank, entries in groups.items():
        rank = str(rank or "").strip().lower()
        if _points_hr_rank_status(rank) is None:
            continue
        if isinstance(entries, dict):
            entries = entries.values()
        elif not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            ulow = (entry.get("username") or "").strip().lower()
            uuid = (entry.get("uuid") or "").strip()
            if not ulow:
                continue
            if snapshot_members:
                name = names_by_uuid.get(uuid.lower()) if uuid else None
                if not name and ulow in members and not (uuid and uuids.get(ulow)):
                    name = ulow
                if name and not ranks.get(name):
                    ranks[name] = rank
            else:
                members.add(ulow)
                ranks[ulow] = rank
                if uuid:
                    uuids[ulow] = uuid
    return ranks, members, uuids


def _points_metric_from_reason(reason):
    r = (reason or "").strip().lower()
    if not r:
        return None
    if r.startswith("guild raid"):
        return "guildRaids"
    if r == "war" or r.startswith("war "):
        return "wars"
    if r.startswith("raid"):
        return "raids"
    if r.startswith("dungeon"):
        return "dungeons"
    if r.startswith("quest"):
        return "questsDone"
    if r.startswith("world event"):
        return "worldEvents"
    if r.startswith("cave"):
        return "caves"
    if r.startswith("chest"):
        return "chestsFound"
    if r.startswith("mob"):
        return "mobsKilled"
    if r.startswith("playtime"):
        return "playtime"
    if r.startswith("content"):
        return "contentDone"
    if r.startswith("total level") or r.startswith("level"):
        return "totalLevel"
    return None

def _points_metric_points_from_history(rows):
    out = {k: 0 for k in _FRONTEND_MASK_METRIC_KEYS}
    for row in (rows or []):
        if not isinstance(row, dict):
            continue
        key = _points_metric_from_reason(row.get("reason"))
        if key not in out:
            continue
        out[key] += int(_safe_number(row.get("points_gained", 0)))
    return out

def _points_effective_is_dirty(row, is_hr):
    """Return the effective dirty flag for one history row based on player rank."""
    row = row or {}
    stored_dirty = int(_safe_number(row.get("is_dirty", 0))) == 1
    return int(_effective_points_is_dirty(row.get("reason"), stored_dirty, is_hr))
def _points_expand_grouped_reason_rows(history_rows):
    """Split grouped reason rows into per-event chunks."""
    chunk_by_reason = {
        "guild raid": 10,
    }

    expanded = []
    for row in (history_rows or []):
        if not isinstance(row, dict):
            continue
        reason = (row.get("reason") or "").strip().lower()
        points = int(_safe_number(row.get("points_gained", 0)))
        chunk = None
        for prefix, unit in chunk_by_reason.items():
            if reason.startswith(prefix):
                chunk = unit
                break
        if chunk is None or points <= chunk:
            expanded.append(row)
            continue

        full_chunks = points // chunk
        remainder = points % chunk
        for i in range(full_chunks):
            part = dict(row)
            part["points_gained"] = chunk
            if i > 0:
                part["record_id"] = None
            expanded.append(part)
        if remainder > 0:
            tail = dict(row)
            tail["points_gained"] = remainder
            tail["record_id"] = None
            expanded.append(tail)
    return expanded


def _points_normalize_history_for_rank(history_rows, is_hr):
    """Return a copy of history rows with rank-aware is_dirty normalization."""
    out = []
    for row in _points_expand_grouped_reason_rows(history_rows):
        if not isinstance(row, dict):
            continue
        normalized = dict(row)
        normalized["is_dirty"] = _points_effective_is_dirty(normalized, is_hr)
        out.append(normalized)
    return out


def _points_graph_graid_ep_by_username(cycle_id):
    """Infer per-player guild-raid EP + per-day breakdown from cached graph metrics."""
    if cycle_id <= 0:
        return {}
    activity = _fetch_cache("/cache/activity")
    if not isinstance(activity, dict):
        return {}
    members = activity.get("members") or {}
    if not isinstance(members, dict):
        return {}

    start, end = _points_get_cycle_bounds(cycle_id)
    start_day = start.date().isoformat()
    # The next day's delta may begin before the 16:00 cycle boundary.
    day_after_start = (start + _points_timedelta(days=1)).date().isoformat()
    end_day = end.date().isoformat()
    inferred = {}

    for key, entry in members.items():
        if not isinstance(entry, dict):
            continue
        username = (entry.get("username") or key or "").strip()
        ulow = username.lower()
        if not ulow:
            continue
        dates = entry.get("metricDates")
        graids = entry.get("guildRaids")
        recovered_days_raw = entry.get("guildRaidRecoveredDays")
        recovered_days = set()
        if isinstance(recovered_days_raw, list):
            for _d in recovered_days_raw:
                _day = str(_d or "").strip()
                if _day:
                    recovered_days.add(_day)
        if not isinstance(dates, list) or not isinstance(graids, list):
            continue
        daily_ep = {}
        recovered_days_in_cycle = set()
        saw_cycle_day = False
        for i, day in enumerate(dates):
            if i >= len(graids):
                break
            if not isinstance(day, str):
                continue
            if day <= day_after_start or day >= end_day:
                continue
            saw_cycle_day = True
            if day in recovered_days:
                recovered_days_in_cycle.add(day)
            val = int(round(_safe_number(graids[i])))
            if val > 0:
                daily_ep[day] = daily_ep.get(day, 0) + (val * 10)
        if saw_cycle_day:
            ordered_days = sorted(daily_ep.keys())
            inferred[ulow] = {
                "total_ep": sum(daily_ep.values()),
                "daily_ep": [
                    {"day": day, "ep": int(daily_ep[day])}
                    for day in ordered_days
                ],
                "recovered_days": sorted(recovered_days_in_cycle),
                "boundary_days": [start_day, day_after_start, end_day],
            }

    return inferred


def _points_graph_entry_total_and_daily(per_user, username_lower):
    """Read one graph-fallback entry into (total_ep, daily_ep_rows, recovered_days)."""
    entry = per_user.get(username_lower, 0)
    if isinstance(entry, dict):
        total_ep = int(_safe_number(entry.get("total_ep", 0)))
        daily_ep = entry.get("daily_ep")
        if not isinstance(daily_ep, list):
            daily_ep = []
        recovered_days = entry.get("recovered_days")
        if not isinstance(recovered_days, list):
            recovered_days = []
        recovered_days = {
            str(day or "").strip()
            for day in recovered_days
            if str(day or "").strip()
        }
        return total_ep, daily_ep, recovered_days
    return int(_safe_number(entry)), [], set()

def _points_recorded_graid_ep(history_rows, cycle_id):
    """Return Guild Raid EP already recorded in history for one cycle."""
    return sum(
        int(h.get("points_gained") or 0)
        for h in (history_rows or [])
        if h.get("cycle_id") == cycle_id
        and (h.get("reason") or "").strip().lower().startswith("guild raid")
    )
    
def _points_recorded_graid_ep_by_day(history_rows, cycle_id):
    """Return {YYYY-MM-DD: ep} of recorded Guild Raid EP for one cycle."""
    daily = {}
    for h in (history_rows or []):
        if h.get("cycle_id") != cycle_id:
            continue
        if not (h.get("reason") or "").strip().lower().startswith("guild raid"):
            continue
        ts = (h.get("timestamp") or "").strip()
        if not ts:
            continue
        day = ts.split("T", 1)[0]
        if not day:
            continue
        daily[day] = daily.get(day, 0) + int(h.get("points_gained") or 0)
    return daily
def _points_daily_ep_map_from_rows(daily_rows):
    """Convert graph daily rows into {YYYY-MM-DD: ep} map."""
    out = {}
    for row in (daily_rows or []):
        day = str((row or {}).get("day") or "").strip()
        if not day:
            continue
        ep = max(0, int(_safe_number((row or {}).get("ep", 0))))
        if ep <= 0:
            continue
        out[day] = out.get(day, 0) + ep
    return out

def _points_normalized_expected_graid_ep(username_lower, cycle_id, cycle_history, cycle_graid_ep_by_user):
    """Return (expected_total_ep, expected_daily_ep_map, has_graph_source).

    Boundary days use recorded cycle history because graph deltas span the
    cycle change. Other days use graph-observed guild-raid deltas.
    """
    per_user = cycle_graid_ep_by_user.get(cycle_id) or {}
    has_graph_source = isinstance(per_user, dict) and username_lower in per_user
    expected_total = 0
    expected_daily = {}
    if has_graph_source:
        expected_total, expected_daily_rows, _recovered_days = _points_graph_entry_total_and_daily(
            per_user, username_lower
        )
        expected_total = max(0, int(_safe_number(expected_total)))
        expected_daily = _points_daily_ep_map_from_rows(expected_daily_rows)
        if expected_daily:
            expected_total = max(expected_total, sum(expected_daily.values()))
        entry = per_user.get(username_lower)
        if isinstance(entry, dict) and isinstance(entry.get("boundary_days"), list):
            recorded_daily = _points_recorded_graid_ep_by_day(cycle_history, cycle_id)
            for day in entry["boundary_days"]:
                recorded = max(0, int(_safe_number(recorded_daily.get(day, 0))))
                if recorded:
                    expected_daily[day] = recorded
                    expected_total += recorded

    return expected_total, expected_daily, has_graph_source


def _points_trim_excess_graid_history(username, cycle_ids, cycle_history, cycle_graid_ep_by_user):
    """Trim recorded guild-raid EP that exceeds graph-observed expectations.

    Returns (adjusted_history_rows, removed_ep_by_cycle).
    Only runs when graph data exists for the player. Real high-volume graid days
    are kept in full when the graph agrees; excess above the graph (fake/inflated
    history) is removed day-by-day so one day's leftover budget cannot wipe
    another day's valid raids.
    """
    ulow = (username or "").strip().lower()
    if not ulow or not cycle_ids or not cycle_history or not isinstance(cycle_graid_ep_by_user, dict):
        return list(cycle_history or []), {}

    trim_state = {}
    for cid in cycle_ids:

        recorded_daily = _points_recorded_graid_ep_by_day(cycle_history, cid)
        recorded_total = sum(int(_safe_number(v)) for v in recorded_daily.values())
        expected_total, expected_daily, has_graph_source = _points_normalized_expected_graid_ep(
            ulow,
            cid,
            cycle_history,
            cycle_graid_ep_by_user,
        )
        if not has_graph_source and expected_total <= 0:
            continue
        excess_total = max(0, recorded_total - expected_total)
        if excess_total <= 0:
            continue

        day_scoped = bool(expected_daily)
        excess_by_day = {}
        if day_scoped:
            for day, rec_ep in recorded_daily.items():
                day_excess = max(
                    0,
                    int(_safe_number(rec_ep)) - int(_safe_number(expected_daily.get(day, 0))),
                )
                if day_excess > 0:
                    excess_by_day[day] = day_excess
            # Keep global budget in sync with day budgets
            excess_total = min(excess_total, sum(excess_by_day.values())) if excess_by_day else excess_total

        trim_state[cid] = {
            "remaining_total": excess_total,
            "remaining_day": excess_by_day,
            "day_scoped": day_scoped,
        }

    if not trim_state:
        return list(cycle_history or []), {}

    adjusted = []
    removed_by_cycle = {}
    for row in (cycle_history or []):
        if not isinstance(row, dict):
            continue
        cid = row.get("cycle_id")
        state = trim_state.get(cid)
        if not state:
            adjusted.append(dict(row))
            continue

        remaining_total = int(_safe_number(state.get("remaining_total", 0)))
        remaining_day_left = any(
            int(_safe_number(v)) > 0 for v in (state.get("remaining_day") or {}).values()
        )
        if remaining_total <= 0 and not remaining_day_left:
            adjusted.append(dict(row))
            continue

        reason = (row.get("reason") or "").strip().lower()
        points = int(_safe_number(row.get("points_gained", 0)))
        if points <= 0 or not reason.startswith("guild raid"):
            adjusted.append(dict(row))
            continue

        removed = 0
        ts = (row.get("timestamp") or "").strip()
        day = ts.split("T", 1)[0] if ts else ""
        day_scoped = bool(state.get("day_scoped"))

        if day_scoped and day:
            # Only remove this day's own excess
            day_budget = int(_safe_number(state["remaining_day"].get(day, 0)))
            if day_budget > 0:
                take = min(points, day_budget)
                if take > 0:
                    removed += take
                    points -= take
                    state["remaining_day"][day] = day_budget - take
                    state["remaining_total"] = max(
                        0, int(_safe_number(state["remaining_total"])) - take
                    )
        else:
            remaining_total = int(_safe_number(state.get("remaining_total", 0)))
            if points > 0 and remaining_total > 0:
                take = min(points, remaining_total)
                if take > 0:
                    removed += take
                    points -= take
                    state["remaining_total"] = remaining_total - take

        if removed > 0:
            removed_by_cycle[cid] = removed_by_cycle.get(cid, 0) + removed

        if points > 0:
            kept = dict(row)
            kept["points_gained"] = points
            adjusted.append(kept)

    return adjusted, removed_by_cycle

def _points_apply_graph_graid_fallback(
    username,
    cycle_ids,
    cycle_history,
    cycle_graid_ep_by_user,
    mark_dirty=True,
):
    """Return (missing_ep, synthetic_rows) from graph-inferred guild-raid EP."""
    ulow = (username or "").strip().lower()
    if not ulow or not isinstance(cycle_graid_ep_by_user, dict):
        return 0, []

    missing_total = 0
    synthetic_rows = []
    for cid in cycle_ids:
        expected, expected_daily, _ = _points_normalized_expected_graid_ep(
            ulow,
            cid,
            cycle_history,
            cycle_graid_ep_by_user,
        )
        if expected <= 0:
            continue
        recorded = _points_recorded_graid_ep(cycle_history, cid)
        missing = max(0, expected - recorded)
        if missing <= 0:
            continue
        recorded_daily = _points_recorded_graid_ep_by_day(cycle_history, cid)
        allocated = 0
        for day, day_ep in sorted(expected_daily.items(), key=lambda kv: kv[0], reverse=True):
            if day_ep <= 0:
                continue
            recorded_day_ep = int(recorded_daily.get(day, 0))
            chunk = max(0, day_ep - recorded_day_ep)
            if chunk <= 0:
                continue
            synthetic_rows.append({
                "record_id": None,
                "username": username,
                "points_gained": chunk,
                "cycle_id": cid,
                "reason": "Guild Raid",
                "timestamp": f"{day}T23:59:59+00:00",
                "is_dirty": 1 if mark_dirty else 0,
            })
            allocated += chunk
        remaining = max(0, missing - allocated)
        if remaining > 0:
            cycle_start, _ = _points_get_cycle_bounds(cid)
            synthetic_rows.append({
                "record_id": None,
                "username": username,
                "points_gained": remaining,
                "cycle_id": cid,
                "reason": "Guild Raid",
                "timestamp": cycle_start.isoformat(),
                "is_dirty": 1 if mark_dirty else 0,
            })
            allocated += remaining
        missing_total += allocated

    return missing_total, synthetic_rows


def _points_fetch_player_history(uuid):
    """Return full history records for a single player UUID (newest first)."""
    table = _points_player_table(uuid)
    try:
        conn = _sqlite3.connect(_POINTS_DB)
        c = conn.cursor()
        try:
            c.execute(
                f'SELECT record_id, username, points_gained, cycle_id, reason, timestamp, '
                f'COALESCE(is_dirty, 0) '
                f'FROM "{table}" ORDER BY timestamp DESC'
            )
            rows = c.fetchall()
        except _sqlite3.OperationalError:
            rows = []
        conn.close()
    except _sqlite3.OperationalError:
        rows = []
    return [
        {
            "record_id": r[0],
            "username": r[1],
            "points_gained": r[2],
            "cycle_id": r[3],
            "reason": r[4],
            "timestamp": r[5],
            "is_dirty": r[6],
        }
        for r in rows
    ]


def _points_quest_reward_history(cycle_ids):
    if not cycle_ids or not os.path.isfile(_SHOP_DB):
        return {}
    start = _points_get_cycle_bounds(min(cycle_ids))[0].isoformat()
    end = _points_get_cycle_bounds(max(cycle_ids))[1].isoformat()
    try:
        with _closing(_sqlite3.connect(_SHOP_DB)) as conn:
            rows = conn.execute(
                "SELECT uuid, amount, ep_type, reason, created_at FROM ep_adjustments "
                "WHERE id LIKE 'quest-%' AND (id LIKE '%-base' OR id LIKE '%-converted') "
                "AND amount > 0 AND julianday(created_at) >= julianday(?, '-1 second') "
                "AND julianday(created_at) < julianday(?, '+1 second')",
                (start, end),
            ).fetchall()
    except _sqlite3.Error:
        return {}

    rewards = {}
    for uuid, amount, ep_type, reason, timestamp in rows:
        uid = (uuid or "").strip().lower()
        if not _UUID_RE.match(uid):
            continue
        try:
            awarded_at = _points_datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError):
            continue
        if awarded_at.tzinfo is None:
            awarded_at = awarded_at.replace(tzinfo=_points_timezone.utc)
        cycle_id = next(
            (cid for cid in cycle_ids if _points_get_cycle_bounds(cid)[0] <= awarded_at < _points_get_cycle_bounds(cid)[1]),
            None,
        )
        if cycle_id is None:
            continue
        rewards.setdefault(uid, []).append({
            "record_id": None,
            "points_gained": int(amount),
            "cycle_id": cycle_id,
            "reason": reason,
            "timestamp": timestamp,
            "is_dirty": int(ep_type == "dirty"),
            "source": "quest_reward",
        })
    return rewards


def _points_calc_le(username, total_points, history, guild_ranks):
    """Mirror utils.esi_points LE logic: HR players exclude guild raids and wars from LE."""
    rank = guild_ranks.get((username or "").lower(), "")
    is_hr = _points_hr_rank_status(rank)
    if is_hr is None:
        return sum(
            int(r.get("points_gained") or 0) for r in (history or [])
            if int(_safe_number(r.get("is_dirty", 0))) != 1
        ) / _POINTS_LE_DIVISOR
    if is_hr:
        le_points = sum(
            r["points_gained"] for r in (history or [])
            if not _points_is_dirty_reason(r.get("reason"))
        )
        return le_points / _POINTS_LE_DIVISOR
    return (total_points or 0) / _POINTS_LE_DIVISOR


def _points_rows_for_cycles(cycle_ids, guild_ranks, guild_members, guild_uuids=None, cycle_graid_ep_by_user=None, history_cache=None):
    """Return list of {uuid, username, points, clean_ep, dirty_ep} including graph-fallback guild-raid EP."""
    if not cycle_ids:
        return []
    cycle_ids = list(cycle_ids)
    guild_uuids = guild_uuids or {}
    cycle_graid_ep_by_user = cycle_graid_ep_by_user or {}
    history_cache = history_cache if history_cache is not None else {}

    rows = []
    try:
        conn = _sqlite3.connect(_POINTS_DB)
        c = conn.cursor()
        placeholders = ",".join("?" * len(cycle_ids))
        c.execute(
            f"SELECT uuid, username, SUM(points), SUM(clean_ep), SUM(dirty_ep) "
            f"FROM esi_points WHERE cycle_id IN ({placeholders}) GROUP BY uuid",
            cycle_ids,
        )
        rows = c.fetchall()
        conn.close()
    except _sqlite3.OperationalError:
        rows = []

    out = []
    seen_users = set()
    uuid_to_current_name = {uid.strip().lower(): name for name, uid in (guild_uuids or {}).items() if uid}

    for uuid, username, pts, clean, dirty in rows:
        uuid_lower = (uuid or "").strip().lower()
        current_name = uuid_to_current_name.get(uuid_lower) or username
        ulow = (current_name or "").lower()
        if guild_members and (uuid_lower not in uuid_to_current_name and ulow not in guild_members):
            continue
        total = int(pts or 0)

        if uuid not in history_cache:
            history_cache[uuid] = _points_fetch_player_history(uuid)
        history = history_cache[uuid]
        cycle_history = [h for h in history if h.get("cycle_id") in cycle_ids]
        trimmed_history, removed_by_cycle = _points_trim_excess_graid_history(
            current_name,
            cycle_ids,
            cycle_history,
            cycle_graid_ep_by_user,
        )
        removed_ep_total = sum(int(_safe_number(v)) for v in (removed_by_cycle or {}).values())
        rank = guild_ranks.get(ulow, "")
        is_hr = _points_hr_rank_status(rank)
        graid_dirty = is_hr is not False
        fallback_ep, _ = _points_apply_graph_graid_fallback(
            current_name,
            cycle_ids,
            trimmed_history,
            cycle_graid_ep_by_user,
            mark_dirty=graid_dirty,
        )
        clean_total = int(clean or 0)
        dirty_total = int(dirty or 0)
        if removed_ep_total > 0:
            total = max(0, total - removed_ep_total)
            if graid_dirty:
                dirty_total = max(0, dirty_total - removed_ep_total)
            else:
                clean_total = max(0, clean_total - removed_ep_total)
        if fallback_ep > 0:
            total += fallback_ep
            if graid_dirty:
                dirty_total += fallback_ep
            else:
                clean_total += fallback_ep
        if total <= 0:
            continue

        out.append({
            "uuid": uuid,
            "username": current_name,
            "points": total,
            "clean_ep": clean_total,
            "dirty_ep": dirty_total,
            "fallback_ep": int(fallback_ep or 0),
        })
        seen_users.add(ulow)
        if uuid_lower:
            seen_users.add(uuid_lower)

    fallback_users = set()
    for cid in cycle_ids:
        per_user = cycle_graid_ep_by_user.get(cid) or {}
        if isinstance(per_user, dict):
            fallback_users.update(per_user.keys())

    for ulow in sorted(fallback_users):
        if ulow in seen_users:
            continue
        if guild_members and ulow not in guild_members:
            continue

        username = ulow
        rank = guild_ranks.get(ulow, "")
        is_hr = _points_hr_rank_status(rank)
        graid_dirty = is_hr is not False
        uuid = guild_uuids.get(ulow)
        if uuid and uuid not in history_cache:
            history_cache[uuid] = _points_fetch_player_history(uuid)
        cycle_history = []
        if uuid:
            cycle_history = [h for h in (history_cache.get(uuid) or []) if h.get("cycle_id") in cycle_ids]
        trimmed_history, _ = _points_trim_excess_graid_history(
            username,
            cycle_ids,
            cycle_history,
            cycle_graid_ep_by_user,
        )

        fallback_ep, _ = _points_apply_graph_graid_fallback(
            username,
            cycle_ids,
            trimmed_history,
            cycle_graid_ep_by_user,
            mark_dirty=graid_dirty,
        )
        if fallback_ep <= 0:
            continue

        out.append({
            "uuid": uuid,
            "username": username,
            "points": int(fallback_ep),
            "clean_ep": int(fallback_ep) if not graid_dirty else 0,
            "dirty_ep": int(fallback_ep) if graid_dirty else 0,
            "fallback_ep": int(fallback_ep),
        })

    return out


def _points_build_leaderboard(cycle_ids, guild_ranks, guild_members, history_cache, guild_uuids=None, cycle_graid_ep_by_user=None, quest_rewards=None):
    """Build a ranked leaderboard for a set of cycles with graph-fallback guild-raid EP."""
    rows = _points_rows_for_cycles(
        cycle_ids,
        guild_ranks,
        guild_members,
        guild_uuids=guild_uuids,
        cycle_graid_ep_by_user=cycle_graid_ep_by_user,
        history_cache=history_cache,
    )
    quest_rewards = quest_rewards or {}
    if quest_rewards:
        uuid_to_name = {uid.strip().lower(): name for name, uid in (guild_uuids or {}).items() if uid}
        matches = _load_json_file(_USERNAME_MATCHES_JSON) or {}
        for entry in matches.values():
            if isinstance(entry, dict) and entry.get("uuid") and entry.get("username"):
                uuid_to_name.setdefault(entry["uuid"].strip().lower(), entry["username"])
        name_to_uuid = {name.lower(): uid for uid, name in uuid_to_name.items()}
        for row in rows:
            if not row.get("uuid"):
                uid = name_to_uuid.get((row.get("username") or "").lower())
                if uid in quest_rewards:
                    row["uuid"] = uid
        seen_uuids = {(row.get("uuid") or "").strip().lower() for row in rows}
        for uuid, rewards in quest_rewards.items():
            if uuid in seen_uuids or not any(row["cycle_id"] in cycle_ids for row in rewards):
                continue
            username = uuid_to_name.get(uuid)
            if not username or (guild_members and username.lower() not in guild_members):
                continue
            rows.append({"uuid": uuid, "username": username})

    enriched = []
    for r in rows:
        rank = guild_ranks.get((r["username"] or "").lower(), "")
        is_hr = _points_hr_rank_status(rank)
        uuid = r.get("uuid")
        base_history = []
        if uuid:
            if uuid not in history_cache:
                history_cache[uuid] = _points_fetch_player_history(uuid)
            base_history = history_cache.get(uuid) or []
        cycle_history = [h for h in base_history if h.get("cycle_id") in cycle_ids]
        trimmed_history, _ = _points_trim_excess_graid_history(
            r["username"],
            cycle_ids,
            cycle_history,
            cycle_graid_ep_by_user or {},
        )

        _, synthetic_rows = _points_apply_graph_graid_fallback(
            r["username"],
            cycle_ids,
            trimmed_history,
            cycle_graid_ep_by_user or {},
            mark_dirty=is_hr is not False,
        )
        cycle_history = _points_normalize_history_for_rank(trimmed_history + synthetic_rows, is_hr)
        quest_history = [
            h for h in quest_rewards.get((uuid or "").strip().lower(), [])
            if h["cycle_id"] in cycle_ids
        ]
        effective_history = cycle_history + quest_history
        effective_points = sum(int(h.get("points_gained") or 0) for h in effective_history)
        if effective_points <= 0:
            continue

        cycle_points = sum(int(h.get("points_gained") or 0) for h in cycle_history)
        le = _points_calc_le(r["username"], cycle_points, cycle_history, guild_ranks)
        dirty = sum(
            int(h.get("points_gained") or 0)
            for h in effective_history
            if int(_safe_number(h.get("is_dirty", 0))) == 1
        )
        clean = effective_points - dirty

        row = {
            "uuid": uuid,
            "username": r["username"],
            "points": effective_points,
            "clean_ep": clean,
            "dirty_ep": dirty,
            "le": le,
            "rank": (rank or None),
            "metric_points": _points_metric_points_from_history(cycle_history),
        }
        apply_leaderboard_row_hooks(row)
        enriched.append(row)

    enriched.sort(key=lambda x: (x["points"], x["le"]), reverse=True)
    for i, p in enumerate(enriched, 1):
        p["position"] = i
    total_points = sum(p["points"] for p in enriched)
    total_le = sum(p["le"] for p in enriched)
    return {
        "players": enriched,
        "total_players": len(enriched),
        "total_points": total_points,
        "total_le": total_le,
    }


@app.route("/api/guild/points")
@rate_limit(60)
def guild_points():
    if not os.path.exists(_POINTS_DB):
        return jsonify({"available": False})

    current_cycle = _points_get_cycle_id()
    previous_cycle = current_cycle - 1
    guild_ranks, guild_members, guild_uuids = _points_guild_ranks_and_members()
    cycle_graid_ep_by_user = {
        previous_cycle: _points_graph_graid_ep_by_username(previous_cycle),
        current_cycle: _points_graph_graid_ep_by_username(current_cycle),
    }
    quest_rewards = _points_quest_reward_history([previous_cycle, current_cycle])
    history_cache = {}

    current_board = _points_build_leaderboard(
        [current_cycle],
        guild_ranks,
        guild_members,
        history_cache,
        guild_uuids=guild_uuids,
        cycle_graid_ep_by_user=cycle_graid_ep_by_user,
        quest_rewards=quest_rewards,
    )
    previous_board = _points_build_leaderboard(
        [previous_cycle],
        guild_ranks,
        guild_members,
        history_cache,
        guild_uuids=guild_uuids,
        cycle_graid_ep_by_user=cycle_graid_ep_by_user,
        quest_rewards=quest_rewards,
    )
    both_board = _points_build_leaderboard(
        [previous_cycle, current_cycle],
        guild_ranks,
        guild_members,
        history_cache,
        guild_uuids=guild_uuids,
        cycle_graid_ep_by_user=cycle_graid_ep_by_user,
        quest_rewards=quest_rewards,
    )

    current_meta = _points_cycle_meta(current_cycle)
    previous_meta = _points_cycle_meta(previous_cycle)

    return jsonify({
        "available": True,
        "current_cycle": {**current_meta, **current_board},
        "previous_cycle": {**previous_meta, **previous_board},
        "both": {
            "cycle_ids": [previous_cycle, current_cycle],
            "label": f"{previous_meta['short_label']} + {current_meta['short_label']}",
            "short_label": "Both Cycles",
            **both_board,
        },
    })


@app.route("/api/player/<username>/points")
@rate_limit(30)
def player_points(username: str):
    if not os.path.exists(_POINTS_DB):
        return jsonify({"available": False, "username": username})
    current_cycle = _points_get_cycle_id()
    previous_cycle = current_cycle - 1
    guild_ranks, guild_members, guild_uuids = _points_guild_ranks_and_members()
    cycle_graid_ep_by_user = {
        previous_cycle: _points_graph_graid_ep_by_username(previous_cycle),
        current_cycle: _points_graph_graid_ep_by_username(current_cycle),
    }
    quest_rewards = _points_quest_reward_history([previous_cycle, current_cycle])

    # resolve uuid (by UUID, guild_uuids, points DB, or latest api db)
    uuid = None
    resolved_name = username
    if _UUID_RE.match(username):
        uuid = username
    if not uuid:
        uuid = guild_uuids.get((username or "").lower())
    if not uuid:
        try:
            conn = _sqlite3.connect(_POINTS_DB)
            c = conn.cursor()
            c.execute(
                "SELECT uuid, username FROM esi_points WHERE LOWER(username) = LOWER(?) "
                "ORDER BY cycle_id DESC LIMIT 1",
                (username,),
            )
            row = c.fetchone()
            conn.close()
            if row:
                uuid = row[0]
                resolved_name = row[1]
        except _sqlite3.OperationalError:
            pass

    if not uuid:
        latest_db = _get_latest_api_db()
        if latest_db:
            try:
                conn = _sqlite3.connect(latest_db)
                row = conn.execute("SELECT uuid, username FROM player_stats WHERE LOWER(username) = LOWER(?) LIMIT 1", (username,)).fetchone()
                conn.close()
                if row and row[0]:
                    uuid = row[0]
                    resolved_name = row[1]
            except Exception:
                pass

    if not uuid and quest_rewards:
        matches = _load_json_file(_USERNAME_MATCHES_JSON) or {}
        for entry in matches.values():
            if not isinstance(entry, dict):
                continue
            uid = (entry.get("uuid") or "").strip().lower()
            if uid in quest_rewards and (entry.get("username") or "").lower() == username.lower():
                uuid = uid
                resolved_name = entry["username"]
                break

    uuid_to_current_name = {uid.strip().lower(): name for name, uid in (guild_uuids or {}).items() if uid}
    if uuid and uuid.strip().lower() in uuid_to_current_name:
        resolved_name = uuid_to_current_name[uuid.strip().lower()]

    if not uuid:
        return jsonify({"available": True, "username": username, "found": False})

    # points per cycle for this player
    try:
        conn = _sqlite3.connect(_POINTS_DB)
        c = conn.cursor()
        c.execute(
            "SELECT cycle_id, points, clean_ep, dirty_ep FROM esi_points WHERE uuid = ? AND cycle_id IN (?, ?)",
            (uuid, current_cycle, previous_cycle),
        )
        cycle_rows = {r[0]: {"points": int(r[1] or 0), "clean_ep": int(r[2] or 0), "dirty_ep": int(r[3] or 0)} for r in c.fetchall()}
        conn.close()
    except _sqlite3.OperationalError:
        cycle_rows = {}

    history = _points_fetch_player_history(uuid)

    # build the three leaderboards so we can stamp per-section ranks
    history_cache = {uuid: history}
    boards = {
        "current": _points_build_leaderboard(
            [current_cycle],
            guild_ranks,
            guild_members,
            history_cache,
            guild_uuids=guild_uuids,
            cycle_graid_ep_by_user=cycle_graid_ep_by_user,
            quest_rewards=quest_rewards,
        ),
        "previous": _points_build_leaderboard(
            [previous_cycle],
            guild_ranks,
            guild_members,
            history_cache,
            guild_uuids=guild_uuids,
            cycle_graid_ep_by_user=cycle_graid_ep_by_user,
            quest_rewards=quest_rewards,
        ),
        "both": _points_build_leaderboard(
            [previous_cycle, current_cycle],
            guild_ranks,
            guild_members,
            history_cache,
            guild_uuids=guild_uuids,
            cycle_graid_ep_by_user=cycle_graid_ep_by_user,
            quest_rewards=quest_rewards,
        ),
    }

    def _section(cycle_ids, meta, board_key):
        pts = sum(cycle_rows.get(cid, {}).get("points", 0) for cid in cycle_ids)
        rank = guild_ranks.get((resolved_name or "").lower(), "")
        is_hr = _points_hr_rank_status(rank)
        cycle_history = [h for h in history if h["cycle_id"] in cycle_ids]
        trimmed_history, removed_by_cycle = _points_trim_excess_graid_history(
            resolved_name,
            cycle_ids,
            cycle_history,
            cycle_graid_ep_by_user,
        )
        removed_ep_total = sum(int(_safe_number(v)) for v in (removed_by_cycle or {}).values())
        if removed_ep_total > 0:
            pts = max(0, pts - removed_ep_total)
        _, synthetic_rows = _points_apply_graph_graid_fallback(
            resolved_name,
            cycle_ids,
            trimmed_history,
            cycle_graid_ep_by_user,
            mark_dirty=is_hr is not False,
        )
        cycle_history = _points_normalize_history_for_rank(trimmed_history + synthetic_rows, is_hr)
        quest_history = [
            h for h in quest_rewards.get(uuid.strip().lower(), [])
            if h["cycle_id"] in cycle_ids
        ]
        effective_history = cycle_history + quest_history
        pts = sum(int(h.get("points_gained") or 0) for h in effective_history)
        effective_history.sort(key=lambda h: h.get("timestamp") or "", reverse=True)
        dirty = sum(
            int(h.get("points_gained") or 0)
            for h in effective_history
            if int(_safe_number(h.get("is_dirty", 0))) == 1
        )
        clean = int(pts or 0) - dirty

        cycle_points = sum(int(h.get("points_gained") or 0) for h in cycle_history)
        le = _points_calc_le(resolved_name, cycle_points, cycle_history, guild_ranks)
        board = boards[board_key]
        entry = next((p for p in board["players"] if (p["uuid"] or "").lower() == uuid.lower()), None)
        return {
            **meta,
            "points": pts,
            "clean_ep": clean,
            "dirty_ep": dirty,
            "le": le,
            "history": effective_history,
            "metric_points": _points_metric_points_from_history(cycle_history),
            "leaderboard_position": entry["position"] if entry else None,
            "leaderboard_size": board["total_players"],
        }

    current_meta = _points_cycle_meta(current_cycle)
    previous_meta = _points_cycle_meta(previous_cycle)
    both_meta = {
        "cycle_ids": [previous_cycle, current_cycle],
        "label": f"{previous_meta['short_label']} + {current_meta['short_label']}",
        "short_label": "Both Cycles",
    }

    both_section = _section([previous_cycle, current_cycle], both_meta, "both")

    return jsonify({
        "available": True,
        "found": True,
        "username": resolved_name,
        "uuid": uuid,
        "guild_rank": guild_ranks.get((resolved_name or "").lower(), "") or None,
        "in_guild": (resolved_name or "").lower() in guild_members if guild_members else None,
        "current_cycle": _section([current_cycle], current_meta, "current"),
        "previous_cycle": _section([previous_cycle], previous_meta, "previous"),
        "both": both_section,
        # kept for backwards-compat with any older clients
        "leaderboard_position": both_section["leaderboard_position"],
        "leaderboard_size": both_section["leaderboard_size"],
    })


@app.route("/api/guild/aspects/clear", methods=["POST"])
def aspects_clear():
    user, err = _require_role(_CHIEF_PLUS)
    if err:
        return err
    body = request.get_json(silent=True) or {}
    uuid = (body.get("uuid") or "").strip()
    if not uuid:
        return jsonify({"error": "Missing uuid"}), 400
    data = _load_json_file(_ASPECTS_JSON)
    if uuid not in data.get("members", {}):
        return jsonify({"error": "Member not found"}), 404
    data["members"][uuid]["owed"] = 0
    data["total_aspects"] = sum(m.get("owed", 0) for m in data["members"].values())
    _save_json_file(_ASPECTS_JSON, data)
    return jsonify({"ok": True, "total_aspects": data["total_aspects"]})


# playtime / metrics (via cache service)

@app.route("/api/player/<username>/playtime-history")
@rate_limit(10)
def player_playtime_history(username: str):
    ulow = username.lower()
    member = _fetch_cache(f"/cache/activity/member/{ulow}")
    if member:
        return jsonify({
            "username": member.get("username", username),
            "data":     list(member.get("data", [])),
            "dates":    list(member.get("dates", [])),
        })
    return jsonify({"username": username, "data": [], "dates": []})


@app.route("/api/guild/activity")
@rate_limit(60)
def guild_activity_bulk():
    def _make():
        raw = _fetch_cache_raw("/cache/activity")
        if raw:
            return app.response_class(raw, status=200, mimetype="application/json")
        return jsonify({"members": {}, "ready": False})
    return _activity_rate_response(_make)


# Canonical player metrics available on the activity cache (plus common aliases).
_METRIC_SINCE_JOIN_KEYS = list(PLAYER_BULK_METRIC_KEYS)
_METRIC_SINCE_JOIN_ALIASES = {
    "guild_raids": "guildRaids",
    "guild-raids": "guildRaids",
    "guildraid": "guildRaids",
    "guildraids": "guildRaids",
    "mobs_killed": "mobsKilled",
    "mobs-killed": "mobsKilled",
    "mobskilled": "mobsKilled",
    "chests_found": "chestsFound",
    "chests-found": "chestsFound",
    "chestsfound": "chestsFound",
    "quests_done": "questsDone",
    "quests-done": "questsDone",
    "questsdone": "questsDone",
    "quests": "questsDone",
    "total_level": "totalLevel",
    "total-level": "totalLevel",
    "totallevel": "totalLevel",
    "level": "totalLevel",
    "content_done": "contentDone",
    "content-done": "contentDone",
    "contentdone": "contentDone",
    "world_events": "worldEvents",
    "world-events": "worldEvents",
    "worldevents": "worldEvents",
    "play_time": "playtime",
    "play-time": "playtime",
}


def _normalize_metric_since_join_key(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text in _METRIC_SINCE_JOIN_KEYS:
        return text
    # camelCase exact (case-sensitive first), then case-insensitive
    lower_map = {k.lower(): k for k in _METRIC_SINCE_JOIN_KEYS}
    hit = lower_map.get(text.lower())
    if hit:
        return hit
    alias = _METRIC_SINCE_JOIN_ALIASES.get(text.lower().replace(" ", ""))
    if alias:
        return alias
    # snake_case / kebab-case -> camelCase guess
    cleaned = text.replace("-", "_").replace(" ", "_")
    parts = [p for p in cleaned.split("_") if p]
    if parts:
        camel = parts[0].lower() + "".join(p[:1].upper() + p[1:].lower() for p in parts[1:])
        if camel in _METRIC_SINCE_JOIN_KEYS:
            return camel
        hit = lower_map.get(camel.lower())
        if hit:
            return hit
    return None


def _parse_iso_datetime(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        # Support bare dates and Z-suffixed timestamps
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            text = text + "T00:00:00+00:00"
        dt = _dt.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_tz.utc)
        return dt.astimezone(_tz.utc)
    except (TypeError, ValueError):
        return None


def _metric_day_start_utc(value) -> _dt | None:
    """Normalize a date/timestamp string to a UTC midnight boundary."""
    dt = _parse_iso_datetime(value)
    if dt is None:
        # metricDates are plain YYYY-MM-DD
        text = str(value or "").strip()
        if len(text) >= 10 and text[4] == "-" and text[7] == "-":
            try:
                return _dt.fromisoformat(text[:10] + "T00:00:00+00:00")
            except ValueError:
                return None
        return None
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _load_current_guild_join_dates() -> dict[str, str]:
    """Return {username_lower: joined_iso} for current ESI members.

    Prefers the live Wynn guild roster join times, then falls back to
    tracked_guild history (same sources used by guild statistics).
    """
    joined_by_user: dict[str, str] = {}

    try:
        guild = cached_get(f"{WYNN_BASE}/guild/prefix/ESI")
        members_blob = (guild or {}).get("members") if isinstance(guild, dict) else None
        if isinstance(members_blob, dict):
            for _rank, group in members_blob.items():
                if not isinstance(group, dict):
                    continue
                # Skip non-member metadata keys if present
                if _rank in ("total", "totalMembers"):
                    continue
                for uname, info in group.items():
                    if not isinstance(info, dict):
                        continue
                    joined = info.get("joined")
                    ulow = str(uname or "").strip().lower()
                    if ulow and joined:
                        joined_by_user[ulow] = str(joined)
    except Exception:
        pass

    tracked = _load_json_file(_TRACKED_GUILD_JSON) or {}
    prev_members = ((tracked.get("previous_data") or {}).get("members") or {})
    if isinstance(prev_members, dict):
        for rank_list in prev_members.values():
            if not isinstance(rank_list, list):
                continue
            for entry in rank_list:
                if not isinstance(entry, dict):
                    continue
                joined = entry.get("joined")
                uname = str(entry.get("username") or "").strip().lower()
                if uname and joined and uname not in joined_by_user:
                    joined_by_user[uname] = str(joined)

    member_history = tracked.get("member_history") or {}
    if isinstance(member_history, dict):
        for entry in member_history.values():
            if not isinstance(entry, dict):
                continue
            if entry.get("left"):
                continue
            joined = entry.get("joined")
            uname = str(entry.get("username") or "").strip().lower()
            if uname and joined and uname not in joined_by_user:
                joined_by_user[uname] = str(joined)

    return joined_by_user


# player_stats / guild_raid_stats column mapping for absolute counters
_METRIC_SINCE_JOIN_SQL = {
    "wars": "wars",
    "mobsKilled": "mobs_killed",
    "chestsFound": "chests_found",
    "totalLevel": "total_level",
    "questsDone": "completed_quests",
    "dungeons": "dungeons_total",
    "raids": "raids_total",
    "worldEvents": "world_events",
    "caves": "caves",
    # guildRaids -> guild_raid_stats.total_graids (special-cased)
    # playtime  -> playtime_tracking playtime.playtime_seconds (special-cased)
}


def _metric_tracking_day_index(folder: str, prefix: str) -> list[tuple]:
    """Return sorted [(date, dir_path)] for api_/playtime_ day folders."""
    from datetime import datetime as _hist_dt

    out = []
    if not os.path.isdir(folder):
        return out
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        if not name.startswith(prefix):
            continue
        path = os.path.join(folder, name)
        if not os.path.isdir(path):
            continue
        try:
            day = _hist_dt.strptime(name[len(prefix):], "%d-%m-%Y").date()
        except ValueError:
            continue
        out.append((day, path))
    out.sort(key=lambda x: x[0])
    return out


def _metric_pick_day_db(day_dir: str) -> str | None:
    try:
        files = sorted(f for f in os.listdir(day_dir) if f.endswith(".db"))
    except OSError:
        return None
    if not files:
        return None
    # Prefer the newest snapshot of that day
    return os.path.join(day_dir, files[-1])


def _metric_find_baseline_db(day_index: list[tuple], join_day) -> tuple | None:
    """Pick the snapshot DB for the join day, else the last day before it.

    Returns (date, db_path) or None if no snapshot exists at/before join_day.
    """
    if not day_index or join_day is None:
        return None
    # day_index is sorted ascending; scan from the end for the latest <= join_day
    chosen = None
    for day, day_dir in day_index:
        if day <= join_day:
            chosen = (day, day_dir)
        else:
            break
    if chosen is None:
        return None
    db_path = _metric_pick_day_db(chosen[1])
    if not db_path:
        return None
    return chosen[0], db_path


def _metric_read_api_values(db_path: str, metric_key: str, usernames_lower: set[str]) -> dict:
    """Read absolute metric values for the requested users from one api db."""
    out = {}
    if not db_path or not usernames_lower:
        return out
    try:
        conn = _sqlite3.connect(db_path, timeout=5, check_same_thread=False)
    except _sqlite3.Error:
        return out
    try:
        if metric_key == "guildRaids":
            try:
                rows = conn.execute(
                    "SELECT username, total_graids FROM guild_raid_stats"
                ).fetchall()
            except _sqlite3.OperationalError:
                rows = []
            for uname, total in rows:
                ulow = (uname or "").strip().lower()
                if ulow in usernames_lower:
                    out[ulow] = int(_safe_number(total))

            try:
                for ulow, off in conn.execute(
                    "SELECT LOWER(username), offset FROM graid_fault_offsets"
                ).fetchall():
                    if ulow not in out:
                        continue
                    off_n = _safe_number(off)
                    total = out[ulow]
                    if off_n > 0 and total > off_n:
                        out[ulow] = max(0, int(total - off_n))
                    else:
                        out[ulow] = max(0, int(total))
            except _sqlite3.OperationalError:
                pass
            return out

        sql_col = _METRIC_SINCE_JOIN_SQL.get(metric_key)
        if not sql_col:
            return out
        try:
            rows = conn.execute(
                f"SELECT username, {sql_col} FROM player_stats "
                f"WHERE UPPER(COALESCE(guild_prefix, '')) = 'ESI'"
            ).fetchall()
        except _sqlite3.OperationalError:
            return out
        for uname, val in rows:
            ulow = (uname or "").strip().lower()
            if ulow in usernames_lower:
                out[ulow] = int(_safe_number(val))
        return out
    finally:
        conn.close()


def _metric_read_playtime_values(db_path: str, usernames_lower: set[str]) -> dict:
    """Read absolute playtime hours for the requested users from one playtime db."""
    out = {}
    if not db_path or not usernames_lower:
        return out
    try:
        conn = _sqlite3.connect(db_path, timeout=5, check_same_thread=False)
    except _sqlite3.Error:
        return out
    try:
        try:
            rows = conn.execute(
                "SELECT username, playtime_seconds FROM playtime"
            ).fetchall()
        except _sqlite3.OperationalError:
            return out
        for uname, seconds in rows:
            ulow = (uname or "").strip().lower()
            if ulow in usernames_lower:
                out[ulow] = round(float(_safe_number(seconds)) / 3600.0, 1)
        return out
    finally:
        conn.close()


def _metric_delta(latest_val, baseline_val, metric_key: str):
    """latest - baseline, floored at 0. None baseline => treat as 0."""
    latest_n = float(_safe_number(latest_val))
    base_n = float(_safe_number(baseline_val)) if baseline_val is not None else 0.0
    gained = max(0.0, latest_n - base_n)
    if metric_key == "playtime":
        return round(gained, 1)
    return int(round(gained))


@app.route("/api/guild/metrics-since-join")
@app.route("/api/guild/metrics-since-join/<metric>")
@rate_limit(5)
def guild_metrics_since_join(metric: str | None = None):
    """Per-member totals for one activity metric earned since guild join.

    Path/query:
      GET /api/guild/metrics-since-join/<metric>
      GET /api/guild/metrics-since-join?metric=guildRaids

    Optional:
      joined_after / since - ISO timestamp or YYYY-MM-DD; only members who
      joined on/after this time are included.

    Metrics: playtime, wars, guildRaids, mobsKilled, chestsFound, questsDone,
    totalLevel, dungeons, raids, worldEvents, caves.
    """
    from datetime import date as _date_cls
    from concurrent.futures import ThreadPoolExecutor

    raw_metric = metric if metric is not None else (
        request.args.get("metric") or request.args.get("m") or ""
    )
    metric_key = _normalize_metric_since_join_key(raw_metric)
    supported = [k for k in _METRIC_SINCE_JOIN_KEYS if k != "contentDone"]
    if not metric_key or metric_key == "contentDone":
        return jsonify({
            "error": "metric is required" if not metric_key
                     else "metric 'contentDone' is not supported for since-join totals",
            "supported_metrics": supported,
            "example": "/api/guild/metrics-since-join/guildRaids",
        }), 400

    joined_after_raw = (
        request.args.get("joined_after")
        or request.args.get("since")
        or request.args.get("joinedSince")
        or request.args.get("after")
        or ""
    ).strip() or None
    joined_after_dt = _parse_iso_datetime(joined_after_raw) if joined_after_raw else None
    if joined_after_raw and joined_after_dt is None:
        return jsonify({
            "error": "joined_after must be an ISO timestamp or YYYY-MM-DD date",
            "received": joined_after_raw,
        }), 400


    join_dates = _load_current_guild_join_dates()

    latest_api_db = _get_latest_api_db()
    roster: dict[str, str] = {}  # ulow -> display username
    if latest_api_db:
        try:
            conn = _sqlite3.connect(latest_api_db, timeout=5, check_same_thread=False)
            try:
                for row in conn.execute(
                    "SELECT username FROM player_stats "
                    "WHERE UPPER(COALESCE(guild_prefix, '')) = 'ESI'"
                ).fetchall():
                    uname = (row[0] or "").strip()
                    if uname:
                        roster[uname.lower()] = uname
            finally:
                conn.close()
        except _sqlite3.Error:
            roster = {}

    # If api roster is empty, fall back to join-date keys only
    if not roster:
        for ulow, joined in (join_dates or {}).items():
            roster[ulow] = ulow

    selected: list[dict] = []
    # each: {ulow, username, joined, join_day}
    for ulow, username in roster.items():
        joined = join_dates.get(ulow)
        if not joined:
            if joined_after_dt is not None:
                continue
            selected.append({
                "ulow": ulow,
                "username": username,
                "joined": None,
                "join_day": None,
            })
            continue

        joined_dt = _parse_iso_datetime(joined)
        if joined_after_dt is not None:
            if joined_dt is None or joined_dt < joined_after_dt:
                continue

        join_day_dt = _metric_day_start_utc(joined)
        join_day = join_day_dt.date() if join_day_dt is not None else None
        selected.append({
            "ulow": ulow,
            "username": username,
            "joined": joined,
            "join_day": join_day,
        })

    if not selected:
        return jsonify({
            "ready": True,
            "metric": metric_key,
            "unit": "hours" if metric_key == "playtime" else "count",
            "joined_after": joined_after_dt.isoformat() if joined_after_dt else None,
            "dbs_loaded": 0,
            "count": 0,
            "members": [],
        })

    usernames_needed = {m["ulow"] for m in selected if m.get("joined")}
    # Members without a join date cannot get a delta; emit null without DB work
    no_join = [m for m in selected if not m.get("joined")]
    with_join = [m for m in selected if m.get("joined")]

    is_playtime = metric_key == "playtime"
    if is_playtime:
        track_folder = os.path.join(_ESI_BOT_DIR, "databases", "playtime_tracking")
        prefix = "playtime_"
    else:
        track_folder = _API_TRACKING_DIR
        prefix = "api_"

    day_index = _metric_tracking_day_index(track_folder, prefix)
    if not day_index:
        return jsonify({
            "ready": False,
            "metric": metric_key,
            "joined_after": joined_after_dt.isoformat() if joined_after_dt else None,
            "error": "No tracking snapshots available",
            "members": [],
            "count": 0,
        })

    # Latest snapshot (always one DB)
    latest_day, latest_dir = day_index[-1]
    latest_db = _metric_pick_day_db(latest_dir)
    if not latest_db:
        return jsonify({
            "ready": False,
            "metric": metric_key,
            "error": "Latest tracking snapshot unreadable",
            "members": [],
            "count": 0,
        })

    # join_day -> [members]; also track members whose join predates history
    baseline_groups: dict = {}  # date -> list[member]
    prehistory: list[dict] = []  # join before first snapshot
    for m in with_join:
        join_day = m.get("join_day")
        if join_day is None:
            prehistory.append(m)
            continue
        found = _metric_find_baseline_db(day_index, join_day)
        if found is None:
            prehistory.append(m)
            continue
        base_day, _base_db = found
        baseline_groups.setdefault(base_day, []).append(m)

    baseline_dbs: dict = {}  # date -> db_path
    for base_day in baseline_groups.keys():
        for day, day_dir in day_index:
            if day == base_day:
                dbp = _metric_pick_day_db(day_dir)
                if dbp:
                    baseline_dbs[base_day] = dbp
                break

    dbs_to_load = []
    dbs_to_load.append(("latest", latest_db))
    for base_day, dbp in baseline_dbs.items():
        if os.path.normcase(os.path.abspath(dbp)) == os.path.normcase(os.path.abspath(latest_db)):
            continue
        dbs_to_load.append((base_day, dbp))

    def _load_one(item):
        key, path = item
        if is_playtime:
            vals = _metric_read_playtime_values(path, usernames_needed)
        else:
            vals = _metric_read_api_values(path, metric_key, usernames_needed)
        return key, vals

    loaded = {}
    if dbs_to_load:
        workers = min(8, max(1, len(dbs_to_load)))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for key, vals in ex.map(_load_one, dbs_to_load):
                loaded[key] = vals

    latest_vals = loaded.get("latest") or {}
    for base_day, dbp in baseline_dbs.items():
        if base_day not in loaded:
            if os.path.normcase(os.path.abspath(dbp)) == os.path.normcase(os.path.abspath(latest_db)):
                loaded[base_day] = latest_vals

    members_out = []

    for m in no_join:
        members_out.append({
            "username": m["username"],
            "joined": None,
            "value": None,
        })

    # Pre-history joins: baseline unknown -> treat baseline as 0 against latest
    for m in prehistory:
        ulow = m["ulow"]
        latest_v = latest_vals.get(ulow)
        if latest_v is None:
            value = 0.0 if is_playtime else 0
        else:
            value = _metric_delta(latest_v, 0, metric_key)
        members_out.append({
            "username": m["username"],
            "joined": m["joined"],
            "value": value,
            "baseline_day": None,
        })

    for base_day, group in baseline_groups.items():
        base_vals = loaded.get(base_day) or {}
        for m in group:
            ulow = m["ulow"]
            latest_v = latest_vals.get(ulow)
            base_v = base_vals.get(ulow)
            if latest_v is None and base_v is None:
                value = 0.0 if is_playtime else 0
            else:
                value = _metric_delta(latest_v, base_v, metric_key)
            members_out.append({
                "username": m["username"],
                "joined": m["joined"],
                "value": value,
                "baseline_day": base_day.isoformat()
                    if isinstance(base_day, _date_cls) else str(base_day),
            })

    def _sort_key(row):
        v = row.get("value")
        if v is None:
            return (-1.0, str(row.get("username") or "").lower())
        return (float(v), str(row.get("username") or "").lower())

    members_out.sort(key=_sort_key, reverse=True)

    return jsonify({
        "metric": metric_key,
        "joined_after": joined_after_dt.isoformat() if joined_after_dt else None,
        "members": members_out,
    })


@app.route("/api/player/<username>/metrics-history")
@rate_limit(10)
def player_metrics_history(username: str):
    def _make():
        member = _fetch_cache(f"/cache/activity/member/{username}")
        metrics = {}
        for key in PLAYER_BULK_METRIC_KEYS:
            if key == "playtime":
                metrics[key] = list(member.get("data", [])) if member else []
            elif key == "contentDone":
                if member and isinstance(member.get("wars"), list):
                    metrics[key] = [0] * len(member.get("wars", []))
                else:
                    metrics[key] = []
            else:
                metrics[key] = list(member.get(key, [])) if member else []
        return jsonify({
            "username":      member.get("username", username) if member else username,
            "dates":         list(member.get("metricDates", [])) if member else [],
            "metricDates":   list(member.get("metricDates", [])) if member else [],
            "playtimeDates": list(member.get("dates", [])) if member else [],
            "metrics":       metrics,
        })
    return _activity_rate_response(_make)

_FRONTEND_MASK_UUID_RE = _re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    _re.IGNORECASE,
)

def _frontend_mask_resolve_username_to_uuid():
    db = _get_latest_api_db()
    if not db:
        return {}
    out = {}
    try:
        conn = _sqlite3.connect(db)
        rows = conn.execute("SELECT username, uuid FROM player_stats").fetchall()
        conn.close()
    except Exception:
        return {}
    for row in rows:
        uname = str((row[0] or "")).strip().lower()
        uid = str((row[1] or "")).strip().lower()
        if not uname or not uid:
            continue
        if not _FRONTEND_MASK_UUID_RE.match(uid):
            continue
        out[uname] = uid
    return out

def _frontend_mask_normalize_flags(raw_flags):
    if not isinstance(raw_flags, dict):
        return {}
    out = {}
    for key in _FRONTEND_MASK_METRIC_KEYS:
        if _parse_bool(raw_flags.get(key)):
            out[key] = True
    return out

@app.route("/api/frontend/metric-masks")
@rate_limit(60)
def frontend_metric_masks():
    raw = _load_json_file(_FRONTEND_METRIC_MASKS_JSON)
    if isinstance(raw, dict) and isinstance(raw.get("users"), dict):
        raw_users = raw.get("users") or {}
    else:
        raw_users = raw if isinstance(raw, dict) else {}

    username_to_uuid = _frontend_mask_resolve_username_to_uuid()
    by_user_id = {}
    by_username = {}

    for identifier, raw_flags in raw_users.items():
        ident = str(identifier or "").strip()
        if not ident:
            continue
        flags = _frontend_mask_normalize_flags(raw_flags)
        if not flags:
            continue
        ident_lower = ident.lower()
        if _FRONTEND_MASK_UUID_RE.match(ident):
            target_uuid = ident_lower
        else:
            target_uuid = username_to_uuid.get(ident_lower)
        if target_uuid:
            merged = dict(by_user_id.get(target_uuid) or {})
            merged.update(flags)
            by_user_id[target_uuid] = merged
        else:
            merged = dict(by_username.get(ident_lower) or {})
            merged.update(flags)
            by_username[ident_lower] = merged

    return jsonify({
        "metric_keys": list(_FRONTEND_MASK_METRIC_KEYS),
        "by_user_id": by_user_id,
        "by_username": by_username,
        "username_to_user_id": username_to_uuid,
    })


@app.route("/api/guild/prefix/<prefix>/metrics-history")
@rate_limit(60)
def guild_metrics_history(prefix: str):
    def _make():
        guild = _fetch_cache("/cache/activity/guild") or {}
        return jsonify({
            "prefix":      prefix.upper(),
            "dates":       list(guild.get("metricDates", [])),
            "metricDates": list(guild.get("metricDates", [])),
            "metrics": {
                key: list(guild.get(key, []))
                for key in GUILD_BULK_METRIC_KEYS
            },
        })
    return _activity_rate_response(_make)


# inactivity exemptions

@app.route("/api/inactivity")
@rate_limit(60)
def inactivity_get():
    user, err = _require_role(_PARLIAMENT_PLUS)
    if err:
        return err
    data    = _load_json_file(_INACTIVITY_JSON)
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    guild_members = set()
    _latest_db = _get_latest_api_db()
    if _latest_db:
        conn = _sqlite3.connect(_latest_db)
        for row in conn.execute("SELECT username FROM player_stats WHERE UPPER(guild_prefix) = 'ESI'").fetchall():
            guild_members.add(row[0].lower())
        conn.close()
    result = []
    for discord_id, entry in data.items():
        if discord_id.startswith("mc_"):
            username = entry.get("username") or discord_id[3:]
        else:
            username = _mc_username(discord_id, matches) or f"User#{discord_id}"
        if guild_members and username.lower() not in guild_members:
            continue
        result.append({
            "discord_id": discord_id,
            "username":   username,
            "weeks":      entry.get("weeks") or [],
            "reason":     entry.get("reason") or "",
        })
    show_all = request.args.get("all") == "1"
    if not show_all:
        result = [r for r in result if r["weeks"]]
    result.sort(key=lambda x: ("permanent" in x["weeks"], x["username"].lower()))
    return jsonify(result)


@app.route("/api/inactivity", methods=["POST"])
@rate_limit(60)
def inactivity_add():
    user, err = _require_role(_PARLIAMENT_PLUS)
    if err:
        return err
    body     = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip()
    reason   = (body.get("reason")   or "").strip()
    weeks    = body.get("weeks") or []
    if not username or not reason or not weeks:
        return jsonify({"error": "Missing required fields"}), 400
    matches    = _load_json_file(_USERNAME_MATCHES_JSON)
    discord_id = None
    for did, entry in matches.items():
        mc = entry.get("username") if isinstance(entry, dict) else entry
        if isinstance(mc, str) and mc.lower() == username.lower():
            discord_id = did
            break
    if not discord_id:
        _latest_db = _get_latest_api_db()
        if _latest_db:
            conn = _sqlite3.connect(_latest_db)
            row = conn.execute(
                "SELECT username FROM player_stats WHERE username = ? COLLATE NOCASE",
                (username,),
            ).fetchone()
            conn.close()
            if row:
                discord_id = "mc_" + row[0].lower()
                username = row[0]
        if not discord_id:
            return jsonify({"error": f"Username '{username}' not found in guild records"}), 404
    data = _load_json_file(_INACTIVITY_JSON)
    existing = data.get(discord_id, {"weeks": [], "reason": reason})
    existing_weeks = existing.get("weeks") or []
    for w in weeks:
        if w not in existing_weeks:
            existing_weeks.append(w)
    entry_data = {"weeks": existing_weeks, "reason": reason}
    if discord_id.startswith("mc_"):
        entry_data["username"] = username
    data[discord_id] = entry_data
    _save_json_file(_INACTIVITY_JSON, data)
    return jsonify({
        "discord_id": discord_id,
        "username":   username,
        "weeks":      existing_weeks,
        "reason":     reason,
    }), 201


@app.route("/api/inactivity/<discord_id>", methods=["PATCH"])
@rate_limit(60)
def inactivity_edit(discord_id):
    user, err = _require_role(_PARLIAMENT_PLUS)
    if err:
        return err
    body   = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()
    weeks  = body.get("weeks") or []
    if not reason or not weeks:
        return jsonify({"error": "Missing required fields"}), 400
    data = _load_json_file(_INACTIVITY_JSON)
    if discord_id not in data:
        return jsonify({"error": "User not found"}), 404
    entry_data = {"weeks": weeks, "reason": reason}
    if discord_id.startswith("mc_"):
        entry_data["username"] = data.get(discord_id, {}).get("username", discord_id[3:])
    data[discord_id] = entry_data
    _save_json_file(_INACTIVITY_JSON, data)
    if discord_id.startswith("mc_"):
        username = entry_data["username"]
    else:
        matches  = _load_json_file(_USERNAME_MATCHES_JSON)
        username = _mc_username(discord_id, matches) or f"User#{discord_id}"
    return jsonify({"discord_id": discord_id, "username": username, "weeks": weeks, "reason": reason})


@app.route("/api/inactivity/players")
@rate_limit(60)
def inactivity_players():
    user, err = _require_role(_JUROR_PLUS)
    if err:
        return err
    _latest_db = _get_latest_api_db()
    if not _latest_db:
        return jsonify([])
    conn = _sqlite3.connect(_latest_db)
    conn.row_factory = _sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT username, uuid, guild_rank FROM player_stats"
            " WHERE UPPER(guild_prefix) = 'ESI' ORDER BY username"
        ).fetchall()
    except _sqlite3.OperationalError:
        rows = conn.execute(
            "SELECT username, NULL as uuid, NULL as guild_rank FROM player_stats"
            " WHERE UPPER(guild_prefix) = 'ESI' ORDER BY username"
        ).fetchall()
    conn.close()
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    mc_to_discord = {}
    for did, entry in matches.items():
        mc = entry.get("username") if isinstance(entry, dict) else entry
        if isinstance(mc, str):
            mc_to_discord[mc.lower()] = did
    return jsonify([{
        "username": r["username"],
        "uuid": r["uuid"],
        "guild_rank": r["guild_rank"],
        "discord_id": mc_to_discord.get(r["username"].lower()),
    } for r in rows])


@app.route("/api/inactivity/<discord_id>", methods=["DELETE"])
@rate_limit(60)
def inactivity_delete(discord_id):
    user, err = _require_role(_PARLIAMENT_PLUS)
    if err:
        return err
    data = _load_json_file(_INACTIVITY_JSON)
    if discord_id in data:
        del data[discord_id]
        _save_json_file(_INACTIVITY_JSON, data)
    return jsonify({"ok": True})


# events

_EVENT_PRIZE_TYPES   = {"esi_points", "item", "other"}
_EVENT_STATUSES      = {"upcoming", "ongoing", "completed", "cancelled"}
_EVENT_AUDIENCES     = {"public", "guild_only"}
_EVENT_DEFAULT_AUDIENCE = "public"
_EVENT_MAX_NAME      = 120
_EVENT_MAX_DESC      = 1000
_EVENT_MAX_PRIZE_VAL = 40
_EVENT_MAX_PRIZE_DSC = 150
_EVENT_MAX_LOCATION  = 30
_EVENT_MAX_PRIZES    = 5
_EVENT_PARTICIPATION_POSITION = 0
_EVENT_MAX_ESI_POINTS_VALUE   = 10000
_EVENT_MAX_PARTICIPANTS = 99


def _user_can_manage_event(user, event):
    """True if the logged-in user can edit/delete this event."""
    if not user or not event:
        return False
    user_roles = set(user.get("roles") or [])
    if user_roles & _EVENTS_MANAGE_ANY:
        return True
    created_by = (event.get("created_by") or {}).get("id")
    return bool(created_by) and str(created_by) == str(user.get("id"))


def _user_can_pin_event(user):
    """True if the user has a role allowed to pin/unpin events."""
    if not user:
        return False
    user_roles = set(user.get("roles") or [])
    return bool(user_roles & _EVENTS_MANAGE_ANY)


def _is_guild_member(user):
    """True if `user` (a session dict) is logged in with the Sindrian Citizen role.

    Returns False for unauthenticated requests, so anonymous visitors can still
    load the public events page without seeing guild-only events.
    """
    if not user:
        return False
    roles = user.get("roles") or []
    return _ROLE_CITIZEN in roles


def _can_view_event_audience(audience, user):
    """Decide whether `user` may see an event with the given audience setting."""
    audience = (audience or _EVENT_DEFAULT_AUDIENCE).strip().lower()
    if audience == "guild_only":
        return _is_guild_member(user)
    return True


def _unpin_all_events(data, except_id=None, audience=None):
    """Mark events in `data` as not pinned, except optionally one.

    If `audience` is given, only events whose `audience` matches are touched.
    This is what enforces the "one pin per audience bucket" invariant: pinning
    a public event clears the previous public pin but leaves the guild-only
    pin alone, and vice versa.
    """
    if not isinstance(data, dict):
        return
    target_audience = (audience or "").strip().lower() or None
    for evid, ev in data.items():
        if not isinstance(ev, dict):
            continue
        if evid == except_id:
            continue
        if target_audience is not None:
            ev_audience = (ev.get("audience") or _EVENT_DEFAULT_AUDIENCE).strip().lower()
            if ev_audience != target_audience:
                continue
        if ev.get("pinned") or ev.get("pinned_at"):
            ev["pinned"]    = False
            ev["pinned_at"] = 0


def _enforce_pin_invariants(ev):
    """Clear `pinned`/`pinned_at` if the event is in a terminal status.

    A completed or cancelled event has no business showing on the pinned
    banner, so we unpin it automatically wherever it might have transitioned.
    Returns True if a change was made.
    """
    if not isinstance(ev, dict):
        return False
    status = (ev.get("status") or "upcoming").strip().lower()
    if status in ("completed", "cancelled") and (ev.get("pinned") or ev.get("pinned_at")):
        ev["pinned"]    = False
        ev["pinned_at"] = 0
        return True
    return False


def _parse_event_datetime(s):
    """Parse a `datetime-local` string from the events form. Returns a naive
    datetime in local time or None on failure.
    """
    if not s or not isinstance(s, str):
        return None
    s = s.strip()
    if not s:
        return None
    try:
        return _points_datetime.fromisoformat(s)
    except ValueError:
        return None


def _derived_event_status(ev, now=None):
    """Return the timestamp-derived status of an event.

    - starts_at unset             -> 'upcoming' (display fallback)
    - starts_at in the future     -> 'upcoming'
    - starts_at in the past, no ends_at or ends_at in the future -> 'ongoing'
    - ends_at in the past         -> 'completed'
    """
    if now is None:
        now = _points_datetime.now()
    starts = _parse_event_datetime(ev.get("starts_at"))
    ends   = _parse_event_datetime(ev.get("ends_at"))
    if ends is not None and now >= ends:
        return "completed"
    if starts is not None and now >= starts:
        return "ongoing"
    return "upcoming"


def _auto_transition_event_status(ev, now=None):
    """Reconcile an event's status with its timestamps.

    If the event's status is forced (status_forced=True) we leave it alone,
    only enforcing pin invariants. Otherwise we recompute the status from
    starts_at / ends_at and persist it.

    Returns True if anything was changed (caller should persist).
    """
    if not isinstance(ev, dict):
        return False
    forced = bool(ev.get("status_forced"))
    status = (ev.get("status") or "upcoming").strip().lower()
    changed = False
    if forced:
        # Forced statuses never auto-transition
        return _enforce_pin_invariants(ev)
    derived = _derived_event_status(ev, now=now)
    if derived != status:
        ev["status"]     = derived
        ev["updated_at"] = time()
        changed = True
    if _enforce_pin_invariants(ev):
        changed = True
    return changed


# Ranking used to detect downgrades on un-timed events
_STATUS_RANK = {"upcoming": 0, "ongoing": 1, "completed": 2, "cancelled": 2}


def _allowed_manual_statuses(ev, user, now=None):
    """Return the set of statuses a user is allowed to manually move `ev` to.

    Implements the per-scenario rules:
        - Scenario 1 (starts_at only):  Completed / Cancelled
        - Scenario 2 (starts + ends):   Cancelled
        - Scenario 3 (no timestamps):   Any non-downgrade transition
    Event Managers / Parliament members are unrestricted (every status).
    """
    if not user:
        return set()
    user_roles = set(user.get("roles") or [])
    if user_roles & _EVENTS_MANAGE_ANY:
        return {"upcoming", "ongoing", "completed", "cancelled"}
    starts = _parse_event_datetime(ev.get("starts_at"))
    ends   = _parse_event_datetime(ev.get("ends_at"))
    current = (ev.get("status") or "upcoming").strip().lower()
    # Terminal states are immutable for non-managers regardless of scenario
    if current in ("completed", "cancelled"):
        return set()
    if starts is not None and ends is not None:
        return {"cancelled"}
    if starts is not None:
        return {"completed", "cancelled"}
    # Scenario 3: no timestamps - allow any forward transition only
    cur_rank = _STATUS_RANK.get(current, 0)
    return {s for s, rank in _STATUS_RANK.items() if rank >= cur_rank and s != current}


def _auto_transition_events(data):
    """Apply `_auto_transition_event_status` to every event in `data`.

    Returns True if any event was changed.
    """
    if not isinstance(data, dict):
        return False
    now = _points_datetime.now()
    changed = False
    for ev in data.values():
        if _auto_transition_event_status(ev, now):
            changed = True
    return changed


def _event_public_view(event):
    """Return a banner-safe subset of an event for the public pinned endpoint."""
    if not isinstance(event, dict):
        return None
    return {
        "id":                  event.get("id", ""),
        "name":                event.get("name", ""),
        "description":         event.get("description", ""),
        "prizes":              event.get("prizes") or [],
        "starts_at":           event.get("starts_at", ""),
        "ends_at":             event.get("ends_at", ""),
        "location":            event.get("location", ""),
        "location_channel_id": event.get("location_channel_id", ""),
        "status":              event.get("status", "upcoming"),
        "pinned_at":           event.get("pinned_at", 0),
        "audience":            (event.get("audience") or _EVENT_DEFAULT_AUDIENCE),
        "passive":             bool(event.get("passive")),
    }


def _clean_prize_entry(raw):
    """Validate one prize dict. Returns (clean_dict, error_str)."""
    if not isinstance(raw, dict):
        return None, "each prize must be an object"

    # position: 0 is the participation prize, 1..N are normal placements
    raw_pos = raw.get("position", 1)
    try:
        position = int(raw_pos)
    except (TypeError, ValueError):
        return None, "prize position must be an integer"
    if position < 0 or position > _EVENT_MAX_PRIZES:
        return None, (
            f"prize position must be between 0 (participation) and "
            f"{_EVENT_MAX_PRIZES}"
        )

    ptype = (raw.get("type") or "other").strip().lower()
    if ptype not in _EVENT_PRIZE_TYPES:
        return None, f"invalid prize type. must be one of {sorted(_EVENT_PRIZE_TYPES)}"

    raw_value = raw.get("value", "")
    if ptype == "esi_points":
        try:
            n = float(raw_value or 0)
        except (TypeError, ValueError):
            return None, "prize value must be a number when type is 'esi_points'"
        if n < 0:
            return None, "prize value cannot be negative"
        if n > _EVENT_MAX_ESI_POINTS_VALUE:
            return None, (
                f"prize value cannot exceed {_EVENT_MAX_ESI_POINTS_VALUE} "
                f"ESI Points"
            )
        value = int(n) if n == int(n) else n
    else:
        v = "" if raw_value is None else str(raw_value).strip()
        if len(v) > _EVENT_MAX_PRIZE_VAL:
            v = v[:_EVENT_MAX_PRIZE_VAL]
        value = v

    raw_desc = raw.get("description", "")
    desc = "" if raw_desc is None else str(raw_desc).strip()
    if len(desc) > _EVENT_MAX_PRIZE_DSC:
        desc = desc[:_EVENT_MAX_PRIZE_DSC]

    return {
        "position":    position,
        "type":        ptype,
        "value":       value,
        "description": desc,
    }, None


def _migrate_legacy_prize(event):
    """If `event` only has the old single-prize fields, populate `prizes`.

    Mutates and returns the event dict. Safe to call repeatedly.
    """
    if not isinstance(event, dict):
        return event
    prizes = event.get("prizes")
    if isinstance(prizes, list):
        return event
    legacy_type = (event.get("prize_type") or "").strip().lower()
    if not legacy_type or legacy_type == "none":
        event["prizes"] = []
        return event
    if legacy_type not in _EVENT_PRIZE_TYPES:
        legacy_type = "other"
    event["prizes"] = [{
        "position":    1,
        "type":        legacy_type,
        "value":       event.get("prize_value", "") or "",
        "description": event.get("prize_description", "") or "",
    }]
    return event


def _clean_event_payload(body, existing=None):
    """Validate + normalise an event payload. Returns (event_dict, error_str).

    `existing` is the previous version of the event on PATCH so untouched fields
    can be kept intact.
    """
    existing = existing or {}
    out = dict(existing)

    def _str(field, max_len, required=False, allow_empty=False):
        val = body.get(field, existing.get(field, ""))
        if val is None:
            val = ""
        if not isinstance(val, str):
            val = str(val)
        val = val.strip()
        if len(val) > max_len:
            val = val[:max_len]
        if required and not val and not allow_empty:
            return None, f"'{field}' is required"
        return val, None

    name, err = _str("name", _EVENT_MAX_NAME, required=True)
    if err:
        return None, err
    out["name"] = name

    description, err = _str("description", _EVENT_MAX_DESC, allow_empty=True)
    if err:
        return None, err
    out["description"] = description

    # Prizes: an array of {position, type, value, description}. Multiple prizes
    # may share a position (e.g. 1st place gets both ESI Points + an item).
    # An empty array means "no prize".
    raw_prizes = body.get("prizes", None)
    if raw_prizes is None:
        # PATCH that doesn't touch prizes: keep whatever's already stored.
        prizes = existing.get("prizes")
        if not isinstance(prizes, list):
            prizes = []
    else:
        if not isinstance(raw_prizes, list):
            return None, "'prizes' must be an array"
        if len(raw_prizes) > _EVENT_MAX_PRIZES:
            return None, f"too many prizes (max {_EVENT_MAX_PRIZES})"
        prizes = []
        for entry in raw_prizes:
            cleaned, err_msg = _clean_prize_entry(entry)
            if err_msg:
                return None, err_msg
            prizes.append(cleaned)
        # Stable sort by position so 1st place is always first in storage.
        prizes.sort(key=lambda p: (p["position"] == 0, p["position"]))
    out["prizes"] = prizes

    # Drop the deprecated single-prize fields so storage doesn't get stale.
    for legacy in ("prize_type", "prize_value", "prize_description"):
        out.pop(legacy, None)

    location, err = _str("location", _EVENT_MAX_LOCATION, allow_empty=True)
    if err:
        return None, err
    out["location"] = location

    # Optional Discord voice-channel id that the location refers to
    raw_cid = body.get("location_channel_id", existing.get("location_channel_id"))
    if raw_cid is None or raw_cid == "":
        out["location_channel_id"] = ""
    else:
        cid = str(raw_cid).strip()
        if not cid.isdigit() or len(cid) > 30:
            return None, "Invalid location_channel_id"
        out["location_channel_id"] = cid

    # Optional datetime strings (free-form ISO 8601, validated loosely)
    for key in ("starts_at", "ends_at"):
        val = body.get(key, existing.get(key, ""))
        val = "" if val is None else str(val).strip()
        if len(val) > 64:
            val = val[:64]
        out[key] = val

    # Optional max_participants (0/empty = unlimited)
    raw_cap = body.get("max_participants", existing.get("max_participants"))
    if raw_cap in (None, "", 0):
        out["max_participants"] = 0
    else:
        try:
            cap = int(raw_cap)
        except (TypeError, ValueError):
            return None, "max_participants must be an integer"
        if cap < 0:
            return None, "max_participants cannot be negative"
        if cap > _EVENT_MAX_PARTICIPANTS:
            return None, f"max_participants cannot exceed {_EVENT_MAX_PARTICIPANTS}"
        out["max_participants"] = cap

    out["status"] = (existing.get("status") or "upcoming").strip().lower()
    out["status_forced"] = bool(existing.get("status_forced"))

    audience = (
        body.get("audience")
        or existing.get("audience")
        or _EVENT_DEFAULT_AUDIENCE
    )
    audience = str(audience).strip().lower()
    if audience not in _EVENT_AUDIENCES:
        return None, f"Invalid audience. Must be one of {sorted(_EVENT_AUDIENCES)}"
    out["audience"] = audience

    # Optional `passive` flag: a passive ongoing event won't trigger the breathing-dot sidebar indicator
    raw_passive = body.get("passive", existing.get("passive", False))
    out["passive"] = bool(raw_passive)

    return out, None


@app.route("/api/events", methods=["GET"])
@rate_limit(60)
def events_list():
    user, err = _require_role(_EVENTS_ACCESS)
    if err:
        return err
    data = _load_json_file(_EVENTS_JSON) or {}
    # Lazy auto-transition
    if _auto_transition_events(data):
        _save_json_file(_EVENTS_JSON, data)
    user_roles = set(user.get("roles") or [])
    can_manage_any = bool(user_roles & _EVENTS_MANAGE_ANY)
    user_id = str(user.get("id") or "")
    out = []
    can_pin = _user_can_pin_event(user)
    for ev in data.values():
        if not isinstance(ev, dict):
            continue
        created_by = (ev.get("created_by") or {}).get("id")
        can_manage = can_manage_any or (bool(created_by) and str(created_by) == user_id)
        # copy so we don't mutate storage
        view = dict(ev)
        _migrate_legacy_prize(view)
        view["can_manage"]    = can_manage
        view["can_pin"]       = can_pin
        view["pinned"]        = bool(ev.get("pinned"))
        view["pinned_at"]     = ev.get("pinned_at") or 0
        view["status_forced"] = bool(ev.get("status_forced"))
        view["allowed_status_transitions"] = sorted(
            _allowed_manual_statuses(ev, user)
        )
        out.append(view)
    def _sort_key(ev):
        status = ev.get("status") or "upcoming"
        active = status in ("upcoming", "ongoing")
        is_pinned = bool(ev.get("pinned"))
        # negate pinned_at so higher timestamps sort first within the pinned group
        pinned_rank = -float(ev.get("pinned_at") or 0)
        ts = str(ev.get("starts_at") or ev.get("created_at") or "")
        created = str(ev.get("created_at") or "")
        return (
            0 if is_pinned else 1,
            pinned_rank,
            0 if active else 1,
            ts if active else "",
            created,
        )
    out.sort(key=_sort_key)
    return jsonify(out)


@app.route("/api/events", methods=["POST"])
@rate_limit(30)
def events_create():
    user, err = _require_role(_EVENTS_ACCESS)
    if err:
        return err
    body = request.get_json(silent=True) or {}
    event, err_msg = _clean_event_payload(body)
    if err_msg:
        return jsonify({"error": err_msg}), 400

    data = _load_json_file(_EVENTS_JSON) or {}
    if not isinstance(data, dict):
        data = {}
    if _auto_transition_events(data):
        _save_json_file(_EVENTS_JSON, data)

    # Sindrian Pride members are limited to one active (upcoming/ongoing) event at once
    user_roles = set(user.get("roles") or [])
    if not (user_roles & _EVENTS_MANAGE_ANY):
        user_id = str(user.get("id") or "")
        active_count = 0
        for ev in data.values():
            if not isinstance(ev, dict):
                continue
            creator = (ev.get("created_by") or {}).get("id")
            if str(creator or "") != user_id:
                continue
            status = (ev.get("status") or "upcoming").lower()
            if status in ("cancelled", "completed"):
                continue
            active_count += 1
        if active_count >= 1:
            return jsonify({
                "error": (
                    "You already have an active event. Cancel or wait for it "
                    "to finish before creating another."
                )
            }), 403

    now = time()
    event_id = secrets.token_urlsafe(10)
    event["id"] = event_id
    event["created_by"] = {
        "id":       str(user.get("id") or ""),
        "username": user.get("nick") or user.get("username") or "",
    }
    event["created_at"]    = now
    event["updated_at"]    = now
    event["status"]        = "upcoming"
    event["status_forced"] = False
    event.setdefault("passive", False)
    _auto_transition_event_status(event)
    data[event_id] = event
    _save_json_file(_EVENTS_JSON, data)
    _track_server("event", {"action": "create", "event": event_id},
                  user_id=user.get("id"))
    out = dict(event)
    out["can_manage"]    = True
    out["status_forced"] = bool(event.get("status_forced"))
    return jsonify(out), 201


@app.route("/api/events/<event_id>", methods=["GET"])
@rate_limit(60)
def events_get(event_id):
    user, err = _require_role(_EVENTS_ACCESS)
    if err:
        return err
    data = _load_json_file(_EVENTS_JSON) or {}
    ev = data.get(event_id)
    if not ev:
        return jsonify({"error": "Event not found"}), 404
    if _auto_transition_event_status(ev):
        data[event_id] = ev
        _save_json_file(_EVENTS_JSON, data)
    out = dict(ev)
    _migrate_legacy_prize(out)
    out["can_manage"] = _user_can_manage_event(user, ev)
    return jsonify(out)


@app.route("/api/events/<event_id>", methods=["PATCH"])
@rate_limit(30)
def events_update(event_id):
    user, err = _require_role(_EVENTS_ACCESS)
    if err:
        return err
    data = _load_json_file(_EVENTS_JSON) or {}
    ev = data.get(event_id)
    if not ev:
        return jsonify({"error": "Event not found"}), 404
    if not _user_can_manage_event(user, ev):
        return jsonify({"error": "You can only edit events you created"}), 403
    user_roles = set(user.get("roles") or [])
    if _auto_transition_event_status(ev):
        data[event_id] = ev
    current_status = (ev.get("status") or "upcoming").strip().lower()
    if current_status in ("completed", "cancelled") and not (user_roles & _EVENTS_MANAGE_ANY):
        return jsonify({
            "error": "This event is closed and can only be edited by an Event Manager or Parliament.",
        }), 403
    body = request.get_json(silent=True) or {}
    existing = _migrate_legacy_prize(dict(ev))
    updated, err_msg = _clean_event_payload(body, existing=existing)
    if err_msg:
        return jsonify({"error": err_msg}), 400
    # preserve immutable fields
    updated["id"]         = ev.get("id", event_id)
    updated["created_by"] = ev.get("created_by") or updated.get("created_by")
    updated["created_at"] = ev.get("created_at") or time()
    updated["updated_at"] = time()
    if not updated.get("status_forced"):
        _auto_transition_event_status(updated)
    _enforce_pin_invariants(updated)
    data[event_id] = updated
    _save_json_file(_EVENTS_JSON, data)
    _track_server("event", {"action": "edit", "event": event_id},
                  user_id=user.get("id"))
    out = dict(updated)
    out["can_manage"]    = True
    out["status_forced"] = bool(updated.get("status_forced"))
    return jsonify(out)


@app.route("/api/events/<event_id>/status", methods=["PATCH"])
@rate_limit(30)
def events_set_status(event_id):
    """Manually move an event into a different lifecycle status.

    Sets `status_forced=True` so the auto-transition pass leaves the new
    value alone. Allowed transitions are gated by `_allowed_manual_statuses`.

    A special target of `"auto"` clears the forced flag and resumes
    auto-derived status from starts_at / ends_at.
    """
    user, err = _require_role(_EVENTS_ACCESS)
    if err:
        return err
    data = _load_json_file(_EVENTS_JSON) or {}
    ev = data.get(event_id)
    if not ev:
        return jsonify({"error": "Event not found"}), 404
    if not _user_can_manage_event(user, ev):
        return jsonify({"error": "You can only edit events you created"}), 403
    if _auto_transition_event_status(ev):
        data[event_id] = ev
    body = request.get_json(silent=True) or {}
    target = (body.get("status") or "").strip().lower()
    user_roles = set(user.get("roles") or [])
    if target == "auto":
        if not ev.get("status_forced"):
            out = dict(ev)
            _migrate_legacy_prize(out)
            out["can_manage"]    = True
            out["status_forced"] = False
            return jsonify(out)
        current = (ev.get("status") or "upcoming").strip().lower()
        if current in ("completed", "cancelled") and not (user_roles & _EVENTS_MANAGE_ANY):
            return jsonify({
                "error": "This event is closed and can only be reopened by an Event Manager or Parliament.",
            }), 403
        ev["status_forced"] = False
        _auto_transition_event_status(ev)
        ev["updated_at"]    = time()
        _enforce_pin_invariants(ev)
        data[event_id] = ev
        _save_json_file(_EVENTS_JSON, data)
        out = dict(ev)
        _migrate_legacy_prize(out)
        out["can_manage"]    = True
        out["status_forced"] = bool(ev.get("status_forced"))
        return jsonify(out)
    if target not in _EVENT_STATUSES:
        return jsonify({"error": f"Invalid status. Must be one of {sorted(_EVENT_STATUSES)}"}), 400
    current = (ev.get("status") or "upcoming").strip().lower()
    if target == current:
        out = dict(ev)
        _migrate_legacy_prize(out)
        out["can_manage"]    = True
        out["status_forced"] = bool(ev.get("status_forced"))
        return jsonify(out)
    allowed = _allowed_manual_statuses(ev, user)
    if target not in allowed:
        return jsonify({
            "error": "That status change isn't allowed for this event.",
        }), 403
    ev["status"]        = target
    ev["status_forced"] = True
    ev["updated_at"]    = time()
    _enforce_pin_invariants(ev)
    data[event_id] = ev
    _save_json_file(_EVENTS_JSON, data)
    _track_server("event", {"action": "status", "event": event_id},
                  user_id=user.get("id"))
    out = dict(ev)
    _migrate_legacy_prize(out)
    out["can_manage"]    = True
    out["status_forced"] = bool(ev.get("status_forced"))
    return jsonify(out)


@app.route("/api/events/<event_id>", methods=["DELETE"])
@rate_limit(30)
def events_delete(event_id):
    user, err = _require_role(_EVENTS_MANAGE_ANY)
    if err:
        return err
    data = _load_json_file(_EVENTS_JSON) or {}
    ev = data.get(event_id)
    if not ev:
        return jsonify({"ok": True})
    del data[event_id]
    _save_json_file(_EVENTS_JSON, data)
    _track_server("event", {"action": "delete", "event": event_id},
                  user_id=user.get("id"))
    return jsonify({"ok": True})


# Pin / unpin event

@app.route("/api/events/<event_id>/pin", methods=["POST"])
@rate_limit(30)
def events_pin(event_id):
    user, err = _require_role(_EVENTS_MANAGE_ANY)
    if err:
        return err
    data = _load_json_file(_EVENTS_JSON) or {}
    ev = data.get(event_id)
    if not ev:
        return jsonify({"error": "Event not found"}), 404
    # Completed / cancelled events cannot be pinned
    current_status = (ev.get("status") or "upcoming").strip().lower()
    if current_status in ("completed", "cancelled"):
        return jsonify({
            "error": "Completed or cancelled events cannot be pinned.",
        }), 400
    # Only clear other pins that share this event's audience bucket
    new_audience = (ev.get("audience") or _EVENT_DEFAULT_AUDIENCE).strip().lower()
    _unpin_all_events(data, except_id=event_id, audience=new_audience)
    ev["pinned"]     = True
    ev["pinned_at"]  = time()
    ev["updated_at"] = time()
    data[event_id] = ev
    _save_json_file(_EVENTS_JSON, data)
    _track_server("event", {"action": "pin", "event": event_id},
                  user_id=user.get("id"))
    out = dict(ev)
    _migrate_legacy_prize(out)
    out["can_manage"] = _user_can_manage_event(user, ev)
    out["can_pin"]    = True
    return jsonify(out)


@app.route("/api/events/<event_id>/pin", methods=["DELETE"])
@rate_limit(30)
def events_unpin(event_id):
    user, err = _require_role(_EVENTS_MANAGE_ANY)
    if err:
        return err
    data = _load_json_file(_EVENTS_JSON) or {}
    ev = data.get(event_id)
    if not ev:
        return jsonify({"error": "Event not found"}), 404
    ev["pinned"]     = False
    ev["pinned_at"]  = 0
    ev["updated_at"] = time()
    data[event_id] = ev
    _save_json_file(_EVENTS_JSON, data)
    _track_server("event", {"action": "unpin", "event": event_id},
                  user_id=user.get("id"))
    out = dict(ev)
    _migrate_legacy_prize(out)
    out["can_manage"] = _user_can_manage_event(user, ev)
    out["can_pin"]    = True
    return jsonify(out)


_LAST_PINNED_IDS = {"value": None}


def _track_pinned_feed(pinned):
    """Record a pinned-list fetch, and whether the answer actually changed.

    The banner polls this endpoint, so the figure worth having is how often the
    pinned set moves rather than how often it is asked for.
    """
    try:
        fingerprint = ",".join(sorted(str(ev.get("id") or "") for ev in pinned))
    except Exception:
        fingerprint = ""
    previous = _LAST_PINNED_IDS["value"]
    count = len(pinned) if isinstance(pinned, list) else 0
    _track_server("feed", {"action": "fetch", "items": count})
    if previous is not None and previous != fingerprint:
        _track_server("feed", {"action": "changed", "items": count})
    _LAST_PINNED_IDS["value"] = fingerprint


def _public_events_response(payload, max_age=60):
    """Wrap a list payload in a JSON response with ETag + Cache-Control.

    The response is marked private because the payload is filtered per-viewer
    (guild-only events are hidden from non-citizens). Browsers and our
    Service-Worker may cache it locally, but shared/CDN caches must not.
    A conditional request with a matching If-None-Match returns 304 with no
    body to short-circuit the bulk of network/serialisation cost.
    """
    resp = jsonify(payload)
    etag = _hashlib.sha1(resp.get_data()).hexdigest()
    inm = request.headers.get("If-None-Match", "")
    # Strip W/ prefix and surrounding quotes from any inbound ETag(s)
    inm_tags = {t.strip().lstrip("W/").strip('"') for t in inm.split(",") if t.strip()}
    if etag in inm_tags:
        resp = app.response_class(status=304)
    resp.headers["ETag"] = f'"{etag}"'
    resp.headers["Cache-Control"] = f"private, max-age={int(max_age)}"
    resp.headers["Vary"] = "Cookie"
    return resp


# Public endpoint: read-only listing of every event
@app.route("/api/events/public", methods=["GET"])
@rate_limit(60)
def events_list_public():
    data = _load_json_file(_EVENTS_JSON) or {}
    if _auto_transition_events(data):
        _save_json_file(_EVENTS_JSON, data)
    viewer = session.get("user")
    out = []
    for ev in (data.values() if isinstance(data, dict) else []):
        if not isinstance(ev, dict):
            continue
        # Hide guild-only events from anyone without the Sindrian Citizen role
        if not _can_view_event_audience(ev.get("audience"), viewer):
            continue
        view = dict(ev)
        _migrate_legacy_prize(view)
        public = _event_public_view(view)
        if not public:
            continue
        # extra fields useful for the general events page
        public["pinned"]   = bool(ev.get("pinned"))
        cb = ev.get("created_by") or {}
        public["created_by"] = {"username": cb.get("username") or ""}
        public["created_at"]      = ev.get("created_at") or 0
        public["max_participants"] = ev.get("max_participants") or 0
        out.append(public)

    def _sort_key(ev):
        status = (ev.get("status") or "upcoming").lower()
        order = {"ongoing": 0, "upcoming": 1, "completed": 2, "cancelled": 3}.get(status, 4)
        active = status in ("upcoming", "ongoing")
        ts = str(ev.get("starts_at") or ev.get("created_at") or "")
        created = str(ev.get("created_at") or "")
        # active events ascending by start; archived descending by creation
        return (order, ts if active else "", created if not active else "")
    out.sort(key=_sort_key)
    out_active = [e for e in out if (e.get("status") or "upcoming").lower() in ("upcoming", "ongoing")]
    out_archived = [e for e in out if (e.get("status") or "upcoming").lower() not in ("upcoming", "ongoing")]
    out_archived.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
    return _public_events_response(out_active + out_archived, max_age=60)


# Public endpoint: returns the single currently-pinned event
@app.route("/api/events/pinned", methods=["GET"])
@rate_limit(60)
def events_pinned_public():
    data = _load_json_file(_EVENTS_JSON) or {}
    # Auto-transition first
    if _auto_transition_events(data):
        _save_json_file(_EVENTS_JSON, data)
    viewer = session.get("user")
    # Bucket pinned events by audience
    pinned_by_audience = {}
    for ev in (data.values() if isinstance(data, dict) else []):
        if not isinstance(ev, dict):
            continue
        if not ev.get("pinned"):
            continue
        # Hide cancelled / already-completed events from the public banner
        if (ev.get("status") or "upcoming") in ("cancelled", "completed"):
            continue
        # Guild-only events stay off the banner for non-citizens / anon users
        if not _can_view_event_audience(ev.get("audience"), viewer):
            continue
        view = dict(ev)
        _migrate_legacy_prize(view)
        public = _event_public_view(view)
        if not public:
            continue
        bucket = (public.get("audience") or _EVENT_DEFAULT_AUDIENCE)
        existing = pinned_by_audience.get(bucket)
        if not existing or float(public.get("pinned_at") or 0) > float(existing.get("pinned_at") or 0):
            pinned_by_audience[bucket] = public
    if _is_guild_member(viewer) and pinned_by_audience.get("guild_only"):
        out = [pinned_by_audience["guild_only"]]
    else:
        out = list(pinned_by_audience.values())
        out.sort(key=lambda e: -float(e.get("pinned_at") or 0))
    _track_pinned_feed(out)
    return _public_events_response(out, max_age=60)


# discord voice-channel list

_DISCORD_VOICE_CACHE = {"ts": 0.0, "data": None}
_DISCORD_VOICE_TTL   = 60.0
_discord_voice_lock  = _threading.Lock()


@app.route("/api/discord/voice-channels")
@rate_limit(30)
def discord_voice_channels():
    user, err = _require_role(_EVENTS_ACCESS)
    if err:
        return err
    if not DISCORD_TOKEN or not DISCORD_GUILD_ID:
        return jsonify([])
    now = time()
    with _discord_voice_lock:
        cached = _DISCORD_VOICE_CACHE.get("data")
        ts     = _DISCORD_VOICE_CACHE.get("ts", 0.0)
    if cached is not None and now - ts < _DISCORD_VOICE_TTL:
        return jsonify(cached)
    try:
        resp = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/channels",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        if not resp.ok:
            return jsonify(cached or []), (200 if cached else 502)
        channels = resp.json()
    except requests.RequestException:
        return jsonify(cached or []), (200 if cached else 502)
    # Discord channel types: 2 = GUILD_VOICE, 4 = GUILD_CATEGORY, 13 = GUILD_STAGE_VOICE
    # `channels` only contains what the bot itself can see
    categories = {c["id"]: c.get("name") or "" for c in channels if c.get("type") == 4}
    voice_category_id = next(
        (cid for cid, cname in categories.items() if cname.strip().lower() == "voice channels"),
        None,
    )
    out = []
    for c in channels:
        ctype = c.get("type")
        if ctype not in (2, 13):
            continue
        if voice_category_id is None or c.get("parent_id") != voice_category_id:
            continue
        out.append({
            "id":       c.get("id"),
            "name":     c.get("name") or "",
            "type":     ctype,
            "category": categories.get(c.get("parent_id") or "", ""),
            "position": c.get("position", 0),
        })
    out.sort(key=lambda x: (
        x.get("position", 0),
        (x.get("name") or "").lower(),
    ))
    with _discord_voice_lock:
        _DISCORD_VOICE_CACHE["ts"]   = now
        _DISCORD_VOICE_CACHE["data"] = out
    return jsonify(out)


_DISCORD_EVENT_URL_RE = _re.compile(
    r"https?://(?:[\w-]+\.)?discord(?:app)?\.com/events/(\d+)/(\d+)",
    _re.IGNORECASE,
)
# Invite links that carry the event id as a query parameter
_DISCORD_INVITE_EVENT_RE = _re.compile(
    r"https?://discord\.gg/[^?#\s]+\?(?:[^#\s]*&)?event=(\d+)",
    _re.IGNORECASE,
)

_DISCORD_CHANNEL_NAME_CACHE: dict = {}
_DISCORD_CHANNEL_NAME_TTL = 300.0
_discord_channel_name_lock = _threading.Lock()


def _parse_discord_event_ref(raw: str):
    """Return (guild_id, event_id) for a Discord event URL or just (None, id)
    for a bare numeric id. Returns (None, None) on failure.
    """
    s = (raw or "").strip()
    if not s:
        return None, None
    if s.isdigit():
        return None, s
    m = _DISCORD_EVENT_URL_RE.search(s)
    if m:
        return m.group(1), m.group(2)
    m = _DISCORD_INVITE_EVENT_RE.search(s)
    if m:
        return None, m.group(1)
    return None, None


def _fetch_discord_channel_name(channel_id: str):
    """Resolve a channel id to its name via the Discord API, with a small TTL
    cache. Returns the name string or '' on failure.
    """
    if not channel_id or not DISCORD_TOKEN:
        return ""
    now = time()
    with _discord_channel_name_lock:
        cached = _DISCORD_CHANNEL_NAME_CACHE.get(channel_id)
    if cached and now - cached[0] < _DISCORD_CHANNEL_NAME_TTL:
        return cached[1]
    try:
        resp = requests.get(
            f"{DISCORD_API}/channels/{channel_id}",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
    except requests.RequestException:
        return cached[1] if cached else ""
    if not resp.ok:
        return cached[1] if cached else ""
    name = (resp.json() or {}).get("name") or ""
    with _discord_channel_name_lock:
        _DISCORD_CHANNEL_NAME_CACHE[channel_id] = (now, name)
    return name


@app.route("/api/discord/scheduled-event", methods=["GET"])
@rate_limit(30)
def discord_scheduled_event():
    """Return the metadata for a Discord scheduled event so the manage-events
    form can prefill its fields. Accepts either a full event URL via ?url=
    or a numeric ID via ?event_id=.
    """
    user, err = _require_role(_EVENTS_ACCESS)
    if err:
        return err
    if not DISCORD_TOKEN or not DISCORD_GUILD_ID:
        return jsonify({"error": "Discord is not configured on this server."}), 503

    raw = (request.args.get("url") or request.args.get("event_id") or "").strip()
    if not raw:
        return jsonify({"error": "Missing url or event_id."}), 400
    parsed_guild, event_id = _parse_discord_event_ref(raw)
    if not event_id:
        return jsonify({"error": "That doesn't look like a Discord event link."}), 400
    # If the URL included a guild id, only accept events that belong to ours.
    # Skip this check when running locally in dev mode
    if not DEV_MODE and parsed_guild and str(parsed_guild) != str(DISCORD_GUILD_ID):
        return jsonify({"error": "This event isn't from the Sindrian Discord."}), 400

    # In dev mode, use the guild id parsed from the URL
    fetch_guild_id = parsed_guild if (DEV_MODE and parsed_guild) else DISCORD_GUILD_ID
    try:
        resp = requests.get(
            f"{DISCORD_API}/guilds/{fetch_guild_id}/scheduled-events/{event_id}",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
    except requests.RequestException:
        return jsonify({"error": "Could not reach Discord. Try again in a moment."}), 502
    if resp.status_code == 404:
        return jsonify({"error": "Discord couldn't find that scheduled event."}), 404
    if not resp.ok:
        return jsonify({"error": "Discord returned an error fetching the event."}), 502

    ev = resp.json() or {}

    # entity_type: 1=STAGE_INSTANCE, 2=VOICE, 3=EXTERNAL
    entity_type = ev.get("entity_type")
    channel_id = ev.get("channel_id") or ""
    channel_name = ""
    location = ""
    if entity_type == 3:
        meta = ev.get("entity_metadata") or {}
        location = (meta.get("location") or "").strip()
    elif channel_id:
        channel_name = _fetch_discord_channel_name(channel_id)
        if channel_name:
            location = "#" + channel_name

    return jsonify({
        "id":           ev.get("id") or event_id,
        "name":         ev.get("name") or "",
        "description":  ev.get("description") or "",
        "starts_at":    ev.get("scheduled_start_time") or "",
        "ends_at":      ev.get("scheduled_end_time") or "",
        "location":     location,
        "channel_id":   channel_id,
        "channel_name": channel_name,
        "entity_type":  entity_type,
    })


# guild stats

def _current_guild_queue():
    path = os.path.join(_DATA_FOLDER, "guild_member_queue.json")
    unavailable = {"total": None, "timestamp": None}
    try:
        with open(path, encoding="utf-8") as handle:
            queue = json.load(handle)
            modified = os.fstat(handle.fileno()).st_mtime
    except (OSError, ValueError):
        return unavailable

    if isinstance(queue, list):
        total = len(queue)
    elif isinstance(queue, dict):
        veteran = queue.get("veteran", [])
        normal = queue.get("normal", [])
        if not isinstance(veteran, list) or not isinstance(normal, list):
            return unavailable
        total = len(veteran) + len(normal)
    else:
        return unavailable
    return {"total": total, "timestamp": _dt.fromtimestamp(modified, _tz.utc).isoformat()}


@app.route("/api/guild/queue")
@rate_limit(60)
def guild_queue():
    resp = jsonify(_current_guild_queue())
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/guild/stats")
@rate_limit(60)
def guild_stats():
    queue_total = _current_guild_queue()["total"]
    latest_db = _get_latest_api_db()
    if not latest_db:
        return jsonify({"queueTotal": queue_total})
    try:
        conn = _sqlite3.connect(latest_db, check_same_thread=False)
        row = conn.execute("""
            SELECT
                SUM(mobs_killed),
                SUM(chests_found),
                SUM(completed_quests),
                SUM(raids_total),
                ROUND(SUM(playtime) / 3600.0)
            FROM player_stats
        """).fetchone()
        conn.close()
        return jsonify({
            "mobsKilled":      int(row[0] or 0),
            "chestsFound":     int(row[1] or 0),
            "questsCompleted": int(row[2] or 0),
            "contentDone":     int(row[3] or 0),
            "totalPlaytime":   int(row[4] or 0),
            "queueTotal":      queue_total,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# Statistics view (per-member rollup + queue/joins/leaves history)

def _statistics_esi_points_by_user():
    """Sum total ESI points per username (lower-cased) across all cycles."""
    if not os.path.exists(_POINTS_DB):
        return {}
    try:
        conn = _sqlite3.connect(_POINTS_DB)
        rows = conn.execute(
            "SELECT username, SUM(points) FROM esi_points GROUP BY uuid"
        ).fetchall()
        conn.close()
    except _sqlite3.OperationalError:
        return {}
    out = {}
    for username, pts in rows:
        if not username:
            continue
        out[username.lower()] = int(pts or 0)
    return out


def _statistics_ep_by_day(uuids):
    """Per-day EP totals from the ledger tables, keyed by uuid.

    The ledger sums match the per-cycle ``esi_points`` totals, so the same
    numbers serve both the lifetime and the date-ranged views.
    """
    if not uuids or not os.path.exists(_POINTS_DB):
        return {}
    try:
        conn = _sqlite3.connect(_POINTS_DB)
        tables = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    except _sqlite3.Error:
        return {}
    out = {}
    for uuid in uuids:
        table = "player_" + uuid.replace("-", "_")
        if table not in tables:
            continue
        try:
            rows = conn.execute(
                f'SELECT timestamp, points_gained FROM "{table}"'
            ).fetchall()
        except _sqlite3.OperationalError:
            continue
        days = {}
        for ts, pts in rows:
            day = str(ts or "")[:10]
            if not day:
                continue
            days[day] = days.get(day, 0) + int(pts or 0)
        if days:
            out[uuid] = days
    conn.close()
    return out


def _statistics_queue_history(days=60):
    """Sample queue_stats from up to *days* most recent api_tracking dbs (last snapshot per day)."""
    from datetime import datetime as _dt
    if not os.path.isdir(_API_TRACKING_DIR):
        return []
    api_days = []
    for name in os.listdir(_API_TRACKING_DIR):
        if not name.startswith("api_"):
            continue
        path = os.path.join(_API_TRACKING_DIR, name)
        if not os.path.isdir(path):
            continue
        try:
            day_dt = _dt.strptime(name[4:], "%d-%m-%Y")
        except ValueError:
            continue
        files = sorted(f for f in os.listdir(path) if f.endswith(".db"))
        if files:
            api_days.append((day_dt, os.path.join(path, files[-1])))
    api_days.sort(key=lambda x: x[0])
    api_days = api_days[-days:]
    history = []
    for day_dt, db_path in api_days:
        try:
            c = _sqlite3.connect(db_path, check_same_thread=False)
            row = c.execute(
                "SELECT total_count, timestamp FROM queue_stats ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            c.close()
        except Exception:
            continue
        if not row:
            continue
        history.append({
            "date":      day_dt.date().isoformat(),
            "total":     int(row[0] or 0),
            "timestamp": row[1],
        })
    return history


def _load_snipes_by_uuid():
    """Aggregate claim_snipes.db rows into per-uuid totals.

    Returns a dict ``{uuid: {"snipe_count": int, "total_points": int,
    "roles": {role: count}, "log": [[day, points, role], ...]}}``. Empty when
    the snipes DB is missing or empty so callers can safely treat it as a
    default.
    """
    if not os.path.exists(_SNIPES_DB):
        return {}
    try:
        conn = _sqlite3.connect(_SNIPES_DB)
        conn.row_factory = _sqlite3.Row
        c = conn.cursor()

        c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='snipes'"
        )
        if not c.fetchone():
            conn.close()
            return {}

        snipe_points_by_id = {}
        snipe_day_by_id = {}
        try:
            snipe_rows = c.execute(
                "SELECT snipe_id, points, timestamp FROM snipes"
            ).fetchall()
        except _sqlite3.OperationalError:
            snipe_rows = c.execute("SELECT snipe_id, points FROM snipes").fetchall()
        for r in snipe_rows:
            snipe_points_by_id[r["snipe_id"]] = int(r["points"] or 0)
            day = str(r["timestamp"] or "")[:10] if "timestamp" in r.keys() else ""
            snipe_day_by_id[r["snipe_id"]] = day

        c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'player_%'"
        )
        tables = [row[0] for row in c.fetchall()]

        result: dict = {}
        for table in tables:
            if not table.startswith("player_"):
                continue
            uuid = table[len("player_"):].replace("_", "-")
            try:
                rows = c.execute(
                    f'SELECT snipe_id, role FROM "{table}"'
                ).fetchall()
            except _sqlite3.OperationalError:
                continue
            entry = result.setdefault(uuid, {
                "snipe_count": 0,
                "total_points": 0,
                "roles": {},
                "log": [],
            })
            for r in rows:
                role = r[1] or "Unknown"
                points = snipe_points_by_id.get(r[0], 0)
                entry["snipe_count"] += 1
                entry["total_points"] += points
                entry["roles"][role] = entry["roles"].get(role, 0) + 1
                entry["log"].append([snipe_day_by_id.get(r[0], ""), points, role])

        conn.close()
        return result
    except _sqlite3.Error:
        return {}


@app.route("/api/guild/statistics")
@rate_limit(20)
def guild_statistics():
    """Aggregated guild statistics for the Statistics view.

    Returns per-member stats (filtered by guild_prefix=ESI), queue history,
    and join/leave events with tenure information.
    """
    latest_db = _get_latest_api_db()
    if not latest_db:
        resp = jsonify({"available": False, "reason": "no api db"})
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return resp

    try:
        conn = _sqlite3.connect(latest_db, check_same_thread=False)

        member_rows = conn.execute("""
            SELECT username, uuid, guild_rank, playtime, wars, total_level,
                   mobs_killed, chests_found, dungeons_total, raids_total,
                   world_events, loot_runs, caves, completed_quests,
                   pvp_kills, pvp_deaths
              FROM player_stats
             WHERE UPPER(guild_prefix) = 'ESI'
        """).fetchall()

        # Guild raid totals - keyed by uuid (and lowercase username as fallback)
        graid_by_uuid = {}
        graid_by_user = {}
        try:
            for row in conn.execute(
                "SELECT username, uuid, total_graids FROM guild_raid_stats"
            ).fetchall():
                if row[1]:
                    graid_by_uuid[row[1]] = int(row[2] or 0)
                if row[0]:
                    graid_by_user[row[0].lower()] = int(row[2] or 0)
        except _sqlite3.OperationalError:
            pass

        # Recruited counts by recruiter UUID
        recruited_counts = {}
        recruited_days = {}
        try:
            for r in conn.execute(
                "SELECT recruiter, COUNT(*) FROM recruited GROUP BY recruiter"
            ).fetchall():
                if r[0]:
                    recruited_counts[r[0]] = int(r[1] or 0)
        except _sqlite3.OperationalError:
            pass

        # Recruits per recruiter per day, so the date range can scope them
        try:
            for r in conn.execute(
                "SELECT recruiter, timestamp FROM recruited"
            ).fetchall():
                if not r[0]:
                    continue
                day = str(r[1] or "")[:10]
                if not day:
                    continue
                days = recruited_days.setdefault(r[0], {})
                days[day] = days.get(day, 0) + 1
        except _sqlite3.OperationalError:
            pass

        event_points = {}
        try:
            for r in conn.execute("SELECT player, points FROM event_progress").fetchall():
                if r[0]:
                    event_points[r[0].lower()] = int(r[1] or 0)
        except _sqlite3.OperationalError:
            pass

        quest_points = {}
        try:
            for r in conn.execute("SELECT player, points FROM quest_progress").fetchall():
                if r[0]:
                    quest_points[r[0].lower()] = int(r[1] or 0)
        except _sqlite3.OperationalError:
            pass

        conn.close()
    except Exception as exc:
        resp = jsonify({"available": False, "error": str(exc)})
        resp.status_code = 500
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return resp

    esi_points_by_user = _statistics_esi_points_by_user()
    ep_by_day = _statistics_ep_by_day([r[1] for r in member_rows if r[1]])
    ep_totals = {u: sum(days.values()) for u, days in ep_by_day.items()}
    static_graid_offsets = _get_graid_fault_offsets()
    dynamic_graid_offsets, invalid_graid_days = _get_dynamic_graid_offsets_from_activity()

    # The current guild member list comes straight from the latest api_tracking
    tracked = _load_json_file(_TRACKED_GUILD_JSON) or {}
    member_history = tracked.get("member_history", {}) or {}
    joined_by_uuid = {}
    joined_by_username = {}

    prev_members = ((tracked.get("previous_data") or {}).get("members") or {})
    if isinstance(prev_members, dict):
        for rank_list in prev_members.values():
            if not isinstance(rank_list, list):
                continue
            for entry in rank_list:
                if not isinstance(entry, dict):
                    continue
                joined = entry.get("joined")
                if not joined:
                    continue
                uuid = entry.get("uuid")
                username = (entry.get("username") or "").lower()
                if uuid:
                    joined_by_uuid[uuid] = joined
                if username:
                    joined_by_username[username] = joined

    # member_history acts as a fallback for anyone missing from the snapshot above
    for entry in member_history.values():
        if not isinstance(entry, dict):
            continue
        if entry.get("left"):
            continue
        joined = entry.get("joined")
        if not joined:
            continue
        uuid = entry.get("uuid")
        username = (entry.get("username") or "").lower()
        if uuid and uuid not in joined_by_uuid:
            joined_by_uuid[uuid] = joined
        if username and username not in joined_by_username:
            joined_by_username[username] = joined

    snipes_by_uuid = _load_snipes_by_uuid()

    members = []
    for r in member_rows:
        username = r[0] or ""
        uuid = r[1] or ""
        ulow = username.lower()
        snipe_entry = snipes_by_uuid.get(uuid) or {}
        raw_graids = int(graid_by_uuid.get(uuid, graid_by_user.get(ulow, 0)) or 0)
        guild_raids_effective = _effective_graid_total(
            raw_graids,
            ulow,
            static_graid_offsets,
            dynamic_graid_offsets,
        )
        esi_points_total = ep_totals.get(uuid)
        if esi_points_total is None:
            esi_points_total = esi_points_by_user.get(ulow, 0)
        members.append({
            "username":         username,
            "uuid":             uuid,
            "rank":             ((r[2] or "").lower() or None),
            "joined":           joined_by_uuid.get(uuid) or joined_by_username.get(ulow),
            "playtime_hours":   round((r[3] or 0) / 3600.0, 1),
            "wars":             int(r[4] or 0),
            "total_level":      int(r[5] or 0),
            "mobs_killed":      int(r[6] or 0),
            "chests_found":     int(r[7] or 0),
            "dungeons_total":   int(r[8] or 0),
            "raids_total":      int(r[9] or 0),
            "world_events":     int(r[10] or 0),
            "loot_runs":        int(r[11] or 0),
            "caves":            int(r[12] or 0),
            "completed_quests": int(r[13] or 0),
            "pvp_kills":        int(r[14] or 0),
            "pvp_deaths":       int(r[15] or 0),
            "guild_raids":      guild_raids_effective,
            "recruited":        int(recruited_counts.get(uuid, 0)),
            "event_points":     int(event_points.get(ulow, 0)),
            "quest_points":     int(quest_points.get(ulow, 0)),
            "esi_points":       int(esi_points_total),
            "snipe_count":      int(snipe_entry.get("snipe_count", 0)),
            "snipe_points":     int(snipe_entry.get("total_points", 0)),
            "snipe_roles":      dict(snipe_entry.get("roles", {})),
            "snipe_log":        snipe_entry.get("log", []),
            "ep_days":          ep_by_day.get(uuid, {}),
            "recruited_days":   recruited_days.get(uuid, {}),
        })

    # joins/leaves history - unbounded by what's stored in event_history
    events = tracked.get("event_history", []) or []
    from datetime import datetime as _dt

    def _parse_iso(value):
        if not value:
            return None
        try:
            return _dt.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None

    joins = []
    leaves = []
    for ev in events:
        etype = ev.get("type")
        if etype == "member_joined":
            joins.append({
                "username":  ev.get("username"),
                "uuid":      ev.get("uuid"),
                "rank":      ev.get("rank"),
                "timestamp": ev.get("timestamp"),
            })
        elif etype == "member_left":
            uuid = ev.get("uuid")
            tenure_seconds = None
            mh = member_history.get(uuid) if uuid else None
            mh_joined = mh.get("joined") if isinstance(mh, dict) else None
            ts_left = _parse_iso(ev.get("timestamp"))
            ts_joined = _parse_iso(mh_joined)
            if ts_left and ts_joined:
                try:
                    tenure_seconds = max(0, int((ts_left - ts_joined).total_seconds()))
                except (TypeError, ValueError):
                    tenure_seconds = None
            leaves.append({
                "username":       ev.get("username"),
                "uuid":           uuid,
                "rank":           ev.get("rank"),
                "timestamp":      ev.get("timestamp"),
                "tenure_seconds": tenure_seconds,
                "contributed":    ev.get("contributed"),
            })

    queue_history = _statistics_queue_history(60)

    payload = {
        "available":     True,
        "members":       members,
        "guild_raid_invalid_days": invalid_graid_days,
        "queue":         {"current": _current_guild_queue(), "history": queue_history},
        "joins":         joins,
        "leaves":        leaves,
        "member_count":  len(members),
    }
    resp = jsonify(payload)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp

def _territory_ingest():
    """Record any held-total changes from the bot's territory file."""
    try:
        from guild_health import territory_history
    except Exception:
        return {"inserted": 0, "total": None, "rows": 0}
    try:
        raw = _load_json_file(_GUILD_TERRITORIES_JSON) or {}
        return territory_history.ingest(raw)
    except Exception:
        return {"inserted": 0, "total": None, "rows": 0}


def _territory_inputs():
    """Held total plus our recorded history, for the health model."""
    summary = _territory_ingest()
    try:
        from guild_health import territory_history
        rows = territory_history.series()
    except Exception:
        rows = []
    return {"held": summary.get("total"), "series": rows}


def _territory_history_loop():
    while True:
        _threading.Event().wait(TERRITORY_POLL_SECONDS)
        try:
            _territory_ingest()
        except Exception:
            pass


def _start_territory_history_worker():
    import sys as _sys
    try:
        from guild_health import territory_history
        territory_history.ensure_schema()
    except Exception as exc:
        print(f"[TERRITORY] history unavailable: {exc}", file=_sys.stderr, flush=True)
        return
    _territory_ingest()
    _threading.Thread(target=_territory_history_loop, daemon=True).start()


_start_territory_history_worker()


# guild health

POINTS_HISTORY_CYCLES = 12


def _gh_median(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return float(vals[mid])
    return (float(vals[mid - 1]) + float(vals[mid])) / 2.0


def _gh_newest_tracking_day(root, prefix):
    """Newest dated folder under a tracker directory that actually holds a db.

    The cache pads days with no snapshot with zeroes, so the series' own last
    date says nothing about whether the tracker is alive. This looks at the
    tracker's own output instead.
    """
    try:
        names = os.listdir(root)
    except OSError:
        return None
    best = None
    for name in names:
        if not name.startswith(prefix):
            continue
        day_dir = os.path.join(root, name)
        if not os.path.isdir(day_dir):
            continue
        try:
            has_db = any(f.endswith(".db") for f in os.listdir(day_dir))
        except OSError:
            has_db = False
        if not has_db:
            continue
        try:
            d = _dt.strptime(name[len(prefix):], "%d-%m-%Y").date()
        except ValueError:
            continue
        if best is None or d > best:
            best = d
    return best


def _guild_health_inputs():
    """Assemble everything the guild-health model needs from existing data."""
    activity = _fetch_cache("/cache/activity") or {}
    guild = activity.get("guild") or {}
    members = activity.get("members") or {}

    tracked = _load_json_file(_TRACKED_GUILD_JSON) or {}
    member_history = tracked.get("member_history") or {}

    # Join dates: the live snapshot first, member_history as the fallback.
    joined_by_uuid = {}
    joined_by_username = {}
    prev_members = ((tracked.get("previous_data") or {}).get("members") or {})
    if isinstance(prev_members, dict):
        for group in prev_members.values():
            if not isinstance(group, list):
                continue
            for entry in group:
                if not isinstance(entry, dict) or not entry.get("joined"):
                    continue
                if entry.get("uuid"):
                    joined_by_uuid[entry["uuid"]] = entry["joined"]
                if entry.get("username"):
                    joined_by_username[entry["username"].lower()] = entry["joined"]
    for entry in member_history.values():
        if not isinstance(entry, dict) or entry.get("left") or not entry.get("joined"):
            continue
        if entry.get("uuid") and entry["uuid"] not in joined_by_uuid:
            joined_by_uuid[entry["uuid"]] = entry["joined"]
        if entry.get("username"):
            joined_by_username.setdefault(entry["username"].lower(), entry["joined"])

    rollups = []
    latest_db = _get_latest_api_db()
    if latest_db:
        try:
            conn = _sqlite3.connect(latest_db, check_same_thread=False)
            rows = conn.execute(
                "SELECT username, uuid, guild_rank FROM player_stats"
                " WHERE UPPER(COALESCE(guild_prefix, '')) = 'ESI'"
            ).fetchall()
            conn.close()
        except _sqlite3.Error:
            rows = []
        for username, uuid, rank in rows:
            uname = (username or "").strip()
            if not uname:
                continue
            rollups.append({
                "username": uname,
                "uuid": uuid,
                "rank": (rank or "").lower() or None,
                "joined": joined_by_uuid.get(uuid) or joined_by_username.get(uname.lower()),
            })

    # Declared inactivity, resolved to usernames so the model can exclude them.
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    inactive = set()
    for key, entry in (_load_json_file(_INACTIVITY_JSON) or {}).items():
        if not isinstance(entry, dict) or not (entry.get("weeks") or []):
            continue
        if str(key).startswith("mc_"):
            name = entry.get("username") or str(key)[3:]
        else:
            name = _mc_username(str(key), matches)
        if name:
            inactive.add(name.lower())

    # ESI points, completed cycles only.
    now = _dt.now(_tz.utc)
    latest_points = {}
    prior_points = {}
    completed_medians = []
    if os.path.exists(_POINTS_DB):
        try:
            conn = _sqlite3.connect(_POINTS_DB)
            cycle_ids = [
                int(row[0])
                for row in conn.execute(
                    "SELECT DISTINCT cycle_id FROM esi_points WHERE cycle_id IS NOT NULL"
                ).fetchall()
            ]
            conn.close()

            def _cycle_finished(cycle_id):
                try:
                    _start, end = _points_get_cycle_bounds(cycle_id)
                except Exception:
                    return False
                return end <= now

            completed = [cid for cid in sorted(cycle_ids) if _cycle_finished(cid)]
            completed = completed[-POINTS_HISTORY_CYCLES:]

            if completed:
                guild_ranks, guild_members, guild_uuids = _points_guild_ranks_and_members()
                cycle_graid_ep_by_user = {
                    cid: _points_graph_graid_ep_by_username(cid) for cid in completed
                }
                history_cache = {}
                per_cycle = {}
                for cid in completed:
                    board = _points_build_leaderboard(
                        [cid],
                        guild_ranks,
                        guild_members,
                        history_cache,
                        guild_uuids=guild_uuids,
                        cycle_graid_ep_by_user=cycle_graid_ep_by_user,
                    )
                    per_cycle[cid] = {
                        (p.get("username") or "").lower(): int(p.get("points") or 0)
                        for p in (board.get("players") or [])
                        if p.get("username")
                    }
                completed_medians = [
                    _gh_median(per_cycle[cid].values()) for cid in completed
                ]
                latest_points = per_cycle.get(completed[-1]) or {}
                if len(completed) > 1:
                    prior_points = per_cycle.get(completed[-2]) or {}
        except Exception:
            pass

    aspects = _load_json_file(_ASPECTS_JSON) or {}

    joins = []
    leaves = []
    for ev in (tracked.get("event_history") or []):
        if not isinstance(ev, dict):
            continue
        etype = ev.get("type")
        if etype == "member_joined":
            joins.append({
                "username": ev.get("username"),
                "uuid": ev.get("uuid"),
                "timestamp": ev.get("timestamp"),
            })
        elif etype == "member_left":
            uuid = ev.get("uuid")
            mh = member_history.get(uuid) if uuid else None
            ts_left = _parse_iso_datetime(ev.get("timestamp"))
            ts_joined = _parse_iso_datetime(mh.get("joined") if isinstance(mh, dict) else None)
            tenure = None
            if ts_left and ts_joined:
                try:
                    tenure = max(0, int((ts_left - ts_joined).total_seconds()))
                except (TypeError, ValueError):
                    tenure = None
            leaves.append({
                "username": ev.get("username"),
                "uuid": uuid,
                "timestamp": ev.get("timestamp"),
                "tenure_seconds": tenure,
            })

    metric_data_end = _gh_newest_tracking_day(_API_TRACKING_DIR, "api_")
    playtime_data_end = _gh_newest_tracking_day(
        os.path.join(_ESI_BOT_DIR, "databases", "playtime_tracking"), "playtime_"
    )

    return {
        "now": _dt.now(_tz.utc),
        "guild": guild,
        "members": members,
        "rollups": rollups,
        "metric_data_end": metric_data_end.isoformat() if metric_data_end else None,
        "playtime_data_end": playtime_data_end.isoformat() if playtime_data_end else None,
        "inactive": inactive,
        "points_latest_by_user": latest_points,
        "points_prior_by_user": prior_points,
        "points_completed_medians": completed_medians,
        "points_latest_median": _gh_median(latest_points.values()),
        "points_prior_median": _gh_median(prior_points.values()),
        "aspects": {"total": aspects.get("total_aspects")},
        "territories": _territory_inputs(),
        "queue_history": _statistics_queue_history(180),
        "joins": joins,
        "leaves": leaves,
    }


@app.route("/api/guild/health")
@rate_limit(20)
def guild_health():
    """Guild health index, dimension breakdown and member churn watchlist."""
    user, err = _require_role(_PARLIAMENT_PLUS)
    if err:
        return err
    try:
        import guild_health as _guild_health
    except Exception as exc:
        return jsonify({"available": False, "reason": f"model unavailable: {exc}"}), 503
    try:
        report = _guild_health.build_report(_guild_health_inputs())
    except Exception as exc:
        return jsonify({"available": False, "reason": str(exc)}), 500
    resp = jsonify(report)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


@app.route("/api/player/<username>")
@rate_limit(10)
def player(username: str):
    def _friendly_http_error(e):
        status = e.response.status_code if e.response is not None else 502
        if status == 404:
            abort(404, description=f'Player "{username}" was not found on Wynncraft. Check the username and try again.')
        if status == 429:
            abort(429, description="Wynncraft is rate limiting requests right now. Please wait a moment and try again.")
        if status >= 500:
            abort(502, description="Wynncraft is having trouble right now. Please try again in a moment.")
        abort(502, description="Could not fetch player data from Wynncraft. Please try again.")

    try:
        data = cached_get(f"{WYNN_BASE}/player/{username}?fullResult")
        _track_server("lookup", {"type": "player", "ok": True})
        return jsonify(data)
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else 502
        if status == 404:
            _track_server("lookup", {"type": "player", "ok": False})
        if status in (404, 429) or status >= 500:
            _friendly_http_error(e)
    except (requests.Timeout, requests.RequestException):
        abort(502, description="Could not reach Wynncraft right now. Please try again.")

    try:
        data = cached_get(f"{WYNN_BASE}/player/{username}")
        resp = jsonify(data)
        resp.headers['X-Wynncraft-Fallback'] = '1'
        return resp
    except requests.HTTPError as e:
        _friendly_http_error(e)
    except requests.Timeout:
        abort(502, description="Wynncraft took too long to respond. Please try again.")
    except requests.RequestException:
        abort(502, description="Could not reach Wynncraft right now. Please try again.")


@app.route("/api/guild/prefix/<prefix>")
@rate_limit(10)
def guild_by_prefix(prefix: str):
    try:
        data = cached_get(f"{WYNN_BASE}/guild/prefix/{prefix}")
        return jsonify(data)
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else 502
        abort(status, description=f"Wynncraft API error: {e}")
    except requests.RequestException as e:
        abort(502, description=f"Could not reach Wynncraft API: {e}")


@app.route("/api/guild/name/<name>")
@rate_limit(60)
def guild_by_name(name: str):
    try:
        data = cached_get(f"{WYNN_BASE}/guild/{name}")
        _track_server("lookup", {"type": "guild", "ok": True})
        return jsonify(data)
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else 502
        if status == 404:
            _track_server("lookup", {"type": "guild", "ok": False})
        abort(status, description=f"Wynncraft API error: {e}")
    except requests.RequestException as e:
        abort(502, description=f"Could not reach Wynncraft API: {e}")


_OG_USERNAME_RE = _re.compile(r"^[A-Za-z0-9_]{1,16}$")
_OG_GUILD_PREFIX = "ESI"
_OG_GUILD_FALLBACK_NAME = "Empire of Sindria"


def _og_cards_module():
    """Import the card renderer lazily so a missing dependency is survivable."""
    try:
        import og_cards
        return og_cards
    except Exception:
        return None


def _og_playwright_available() -> bool:
    module = _og_cards_module()
    if module is None:
        return False
    try:
        return bool(module.is_available())
    except Exception:
        return False


def _og_int(value):
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _og_player_payload(username: str):
    """Normalised card data for one player, or None when they can't be found."""
    try:
        player = cached_get(f"{WYNN_BASE}/player/{username}?fullResult")
    except Exception:
        player = None
    if not isinstance(player, dict) or not player.get("username"):
        return None
    guild = player.get("guild") if isinstance(player.get("guild"), dict) else {}
    global_data = player.get("globalData") if isinstance(player.get("globalData"), dict) else {}
    graids = global_data.get("guildRaids") if isinstance(global_data.get("guildRaids"), dict) else {}
    return {
        "username": player.get("username") or username,
        "uuid": player.get("uuid") or "",
        "guild_name": guild.get("name") or "",
        "guild_prefix": guild.get("prefix") or "",
        "guild_rank": guild.get("rank") or "",
        "guild_rank_stars": guild.get("rankStars") or "",
        "online": bool(player.get("online")),
        "total_level": global_data.get("totalLevel"),
        "playtime_hours": player.get("playtime"),
        "wars": global_data.get("wars"),
        "guild_raids": graids.get("total"),
    }


def _og_guild_payload():
    """Normalised card data for the tracked guild, or None when unavailable."""
    try:
        guild = cached_get(f"{WYNN_BASE}/guild/prefix/{_OG_GUILD_PREFIX}")
    except Exception:
        guild = None
    if not isinstance(guild, dict) or not guild.get("name"):
        return None
    members = guild.get("members") if isinstance(guild.get("members"), dict) else {}
    total = _og_int(members.get("total"))
    if total is None:
        total = 0
        for rank, group in members.items():
            if rank in ("total", "totalMembers"):
                continue
            if isinstance(group, dict):
                total += len(group)
    territories = guild.get("territories")
    if isinstance(territories, dict):
        territories = len(territories)
    else:
        territories = _og_int(territories)
    return {
        "name": guild.get("name") or _OG_GUILD_FALLBACK_NAME,
        "prefix": guild.get("prefix") or _OG_GUILD_PREFIX,
        "level": guild.get("level"),
        "xp_percent": guild.get("xpPercent"),
        "members": total,
        "online": guild.get("online"),
        "wars": guild.get("wars"),
        "territories": territories,
    }


@app.route("/api/og/meta")
@rate_limit(120)
def og_meta():
    """Preview metadata for the gateway to inject into the SPA shell."""
    card_type = (request.args.get("type") or "").strip().lower()
    name = (request.args.get("name") or "").strip()
    image_available = _og_playwright_available()

    if card_type == "guild":
        payload = _og_guild_payload()
        if payload:
            parts = []
            level = _og_int(payload.get("level"))
            if level is not None:
                parts.append(f"Level {level}")
            members = _og_int(payload.get("members"))
            if members is not None:
                parts.append(f"{members:,} members")
            wars = _og_int(payload.get("wars"))
            if wars is not None:
                parts.append(f"{wars:,} wars")
            return jsonify({
                "title": f"{payload['name']} [{payload['prefix']}]",
                "description": " \u00b7 ".join(parts) or "Wynncraft guild dashboard",
                "found": True,
                "image_available": image_available,
            })
        return jsonify({
            "title": _OG_GUILD_FALLBACK_NAME,
            "description": "Wynncraft guild dashboard",
            "found": False,
            "image_available": False,
        })

    if card_type == "player":
        if not _OG_USERNAME_RE.match(name):
            return jsonify({
                "title": _OG_GUILD_FALLBACK_NAME,
                "description": "Wynncraft player dashboard",
                "found": False,
                "image_available": False,
            })
        payload = _og_player_payload(name)
        if not payload:
            return jsonify({
                "title": f"{name} \u2014 {_OG_GUILD_FALLBACK_NAME}",
                "description": "Wynncraft player dashboard",
                "found": False,
                "image_available": image_available,
            })
        parts = []
        level = _og_int(payload.get("total_level"))
        if level is not None:
            parts.append(f"Total Level {level}")
        try:
            if payload.get("playtime_hours") is not None:
                parts.append(f"{float(payload['playtime_hours']):,.0f}h playtime")
        except (TypeError, ValueError):
            pass
        wars = _og_int(payload.get("wars"))
        if wars is not None:
            parts.append(f"{wars:,} wars")
        rank = (payload.get("guild_rank") or "").strip()
        if rank:
            parts.append(f"Rank: {rank}")
        return jsonify({
            "title": f"{payload['username']} \u2014 {_OG_GUILD_FALLBACK_NAME}",
            "description": " \u00b7 ".join(parts) or "Wynncraft player dashboard",
            "found": True,
            "image_available": image_available,
        })

    return jsonify({
        "title": _OG_GUILD_FALLBACK_NAME,
        "description": "Wynncraft guild dashboard",
        "found": False,
        "image_available": False,
    })


def _og_png_response(png: bytes, ttl: int):
    resp = _Response(png, status=200, mimetype="image/png")
    resp.headers["Cache-Control"] = f"public, max-age={int(ttl)}"
    return resp


@app.route("/api/og/player/<username>.png")
@rate_limit(30)
def og_player_image(username: str):
    if not _OG_USERNAME_RE.match(username or ""):
        abort(404)
    payload = _og_player_payload(username)
    if not payload:
        abort(404)
    module = _og_cards_module()
    if module is None:
        abort(503)
    png = module.render_player_card(payload)
    if not png:
        abort(503)
    return _og_png_response(png, module.PLAYER_TTL)


@app.route("/api/og/guild.png")
@rate_limit(30)
def og_guild_image():
    payload = _og_guild_payload()
    if not payload:
        abort(404)
    module = _og_cards_module()
    if module is None:
        abort(503)
    png = module.render_guild_card(payload)
    if not png:
        abort(503)
    return _og_png_response(png, module.GUILD_TTL)


# bot info / status

@app.route("/api/bot/info")
@rate_limit(30)
def bot_info():
    if not DISCORD_TOKEN:
        return jsonify({"error": "No bot token configured"}), 503
    try:
        resp = requests.get(
            f"{DISCORD_API}/users/@me",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        resp.raise_for_status()
        return jsonify(resp.json())
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else 502
        abort(status, description=f"Discord API error: {e}")
    except requests.RequestException as e:
        abort(502, description=f"Could not reach Discord API: {e}")


@app.route("/api/bot/discord")
@rate_limit(30)
def bot_discord_snapshot():
    if not DISCORD_TOKEN or not DISCORD_GUILD_ID:
        return jsonify({"error": "Not configured"}), 503
    try:
        resp = requests.get(
            f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}?with_counts=true",
            headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
            timeout=10,
        )
        resp.raise_for_status()
        g = resp.json()
        return jsonify({
            "name":          g.get("name"),
            "icon":          g.get("icon"),
            "member_count":  g.get("approximate_member_count"),
            "online_count":  g.get("approximate_presence_count"),
            "boost_level":   g.get("premium_tier", 0),
            "boost_count":   g.get("premium_subscription_count", 0),
            "channel_count": len(g.get("channels", [])),
        })
    except requests.RequestException as e:
        abort(502, description=f"Could not reach Discord API: {e}")


@app.route("/api/guild/member-history")
@rate_limit(60)
def guild_member_history():
    data = _load_json_file(_TRACKED_GUILD_JSON)
    if not data:
        return jsonify([])
    return jsonify(data.get("event_history", []))


@app.route("/api/guild/levels")
@rate_limit(60)
def guild_levels_get():
    data = _load_json_file(_GUILD_LEVELS_JSON)
    if not data:
        return jsonify({})
    return jsonify(data)


@app.route("/api/guild/territories")
@rate_limit(60)
def guild_territories_get():
    data = _load_json_file(_GUILD_TERRITORIES_JSON)
    if not data:
        return jsonify({})
    return jsonify({
        "guild":       data.get("guild"),
        "territories": data.get("territories", {}),
        "history":     data.get("history", []),
        "last_update": data.get("last_update"),
    })


def _snipes_player_table(uuid: str) -> str:
    """Mirror ESI-Bot claim_snipe.py table naming convention."""
    return "player_" + (uuid or "").replace("-", "_")


@app.route("/api/guild/snipes")
@rate_limit(30)
def guild_snipes():
    """Return claim-snipe records, per-player aggregates, and overall stats.

    If the claim_snipes.db file does not exist or contains no snipes, returns
    ``{"available": false}`` so the frontend can hide the view entirely.
    """
    if not os.path.exists(_SNIPES_DB):
        return jsonify({"available": False})

    try:
        conn = _sqlite3.connect(_SNIPES_DB)
        conn.row_factory = _sqlite3.Row
        c = conn.cursor()

        # Bail out cleanly if the schema hasn't been initialised yet.
        c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='snipes'"
        )
        if not c.fetchone():
            conn.close()
            return jsonify({"available": False})

        c.execute(
            "SELECT snipe_id, base_damage, base_speed, points, player_uuids, timestamp "
            "FROM snipes ORDER BY timestamp DESC"
        )
        snipe_rows = c.fetchall()
        if not snipe_rows:
            conn.close()
            return jsonify({"available": False})

        # Load every per-player table once so we don't issue N*M queries.
        c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'player_%'"
        )
        player_tables = [row[0] for row in c.fetchall()]

        # participants[uuid][snipe_id] = {"username": str, "role": str}
        participants: dict = {}
        for table in player_tables:
            if not table.startswith("player_"):
                continue
            # Reverse the underscore substitution to recover the UUID.
            uuid = table[len("player_"):].replace("_", "-")
            try:
                c.execute(f'SELECT snipe_id, username, role FROM "{table}"')
                rows = c.fetchall()
            except _sqlite3.OperationalError:
                continue
            bucket = participants.setdefault(uuid, {})
            for r in rows:
                bucket[r[0]] = {
                    "username": r[1] or "",
                    "role": r[2] or "Unknown",
                }

        conn.close()
    except _sqlite3.Error as e:
        return jsonify({"available": False, "error": str(e)}), 200

    snipes_out = []
    player_stats: dict = {}
    overall_roles: dict = {}
    total_points = 0
    damage_sum = 0.0
    speed_sum = 0.0

    for row in snipe_rows:
        snipe_id = row["snipe_id"]
        try:
            uuids = json.loads(row["player_uuids"] or "[]")
            if not isinstance(uuids, list):
                uuids = []
        except (TypeError, ValueError):
            uuids = []

        snipe_players = []
        for uuid in uuids:
            info = participants.get(uuid, {}).get(snipe_id)
            if info is None:
                snipe_players.append({
                    "uuid": uuid,
                    "username": "",
                    "role": "Unknown",
                })
                continue
            snipe_players.append({
                "uuid": uuid,
                "username": info["username"],
                "role": info["role"],
            })

        base_damage = float(row["base_damage"] or 0)
        base_speed = float(row["base_speed"] or 0)
        points = int(row["points"] or 0)
        timestamp = row["timestamp"]

        snipes_out.append({
            "snipe_id": snipe_id,
            "base_damage": base_damage,
            "base_speed": base_speed,
            "points": points,
            "timestamp": timestamp,
            "players": snipe_players,
        })

        total_points += points
        damage_sum += base_damage
        speed_sum += base_speed

        for p in snipe_players:
            uuid = p["uuid"]
            if not uuid:
                continue
            role = p["role"] or "Unknown"
            overall_roles[role] = overall_roles.get(role, 0) + 1
            stat = player_stats.get(uuid)
            if stat is None:
                stat = {
                    "uuid": uuid,
                    "username": p["username"],
                    "snipe_count": 0,
                    "total_points": 0,
                    "roles": {},
                    "last_snipe": timestamp,
                    "_damage_sum": 0.0,
                    "_speed_sum": 0.0,
                }
                player_stats[uuid] = stat
            stat["snipe_count"] += 1
            stat["total_points"] += points
            stat["roles"][role] = stat["roles"].get(role, 0) + 1
            stat["_damage_sum"] += base_damage
            stat["_speed_sum"] += base_speed
            # Keep the most recent username we saw for this player.
            if p["username"] and (timestamp or "") >= (stat["last_snipe"] or ""):
                stat["username"] = p["username"]
                stat["last_snipe"] = timestamp

    players_out = []
    for stat in player_stats.values():
        count = stat["snipe_count"] or 1
        primary_role = (
            max(stat["roles"].items(), key=lambda kv: kv[1])[0]
            if stat["roles"] else "Unknown"
        )
        players_out.append({
            "uuid": stat["uuid"],
            "username": stat["username"],
            "snipe_count": stat["snipe_count"],
            "total_points": stat["total_points"],
            "roles": stat["roles"],
            "primary_role": primary_role,
            "last_snipe": stat["last_snipe"],
            "avg_damage": round(stat["_damage_sum"] / count, 2),
            "avg_speed": round(stat["_speed_sum"] / count, 3),
        })
    players_out.sort(
        key=lambda p: (-p["snipe_count"], -p["total_points"], (p["username"] or "").lower())
    )

    total_snipes = len(snipes_out)
    stats_payload = {
        "total_snipes": total_snipes,
        "total_points": total_points,
        "unique_players": len(players_out),
        "avg_damage": round(damage_sum / total_snipes, 2) if total_snipes else 0,
        "avg_speed": round(speed_sum / total_snipes, 3) if total_snipes else 0,
        "roles_distribution": overall_roles,
    }

    return jsonify({
        "available": True,
        "snipes": snipes_out,
        "players": players_out,
        "stats": stats_payload,
    })


@app.route("/api/player/<username>/snipes")
@rate_limit(30)
def player_snipes(username: str):
    """Return snipes + aggregate stats for a single player (by username).

    If the DB is missing or the player has never been recorded in a snipe,
    returns ``{"available": false}`` so the frontend can hide the view.
    """
    if not os.path.exists(_SNIPES_DB):
        return jsonify({"available": False})

    ulow = (username or "").strip().lower()
    if not ulow:
        return jsonify({"available": False})

    try:
        conn = _sqlite3.connect(_SNIPES_DB)
        conn.row_factory = _sqlite3.Row
        c = conn.cursor()

        c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='snipes'"
        )
        if not c.fetchone():
            conn.close()
            return jsonify({"available": False})

        # Find any player table that has a row with this username.
        c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'player_%'"
        )
        player_tables = [row[0] for row in c.fetchall()]

        # Collect every (snipe_id, role, display_username) for the requested user
        # across any table where they appear. Most players only show up in their
        # own table, but usernames can change so we search defensively.
        snipe_role_map: dict = {}
        resolved_username = None
        resolved_uuid = None
        for table in player_tables:
            try:
                c.execute(
                    f'SELECT snipe_id, username, role FROM "{table}" '
                    f'WHERE LOWER(username) = ?',
                    (ulow,),
                )
                rows = c.fetchall()
            except _sqlite3.OperationalError:
                continue
            if not rows:
                continue
            for r in rows:
                sid = r[0]
                if sid in snipe_role_map:
                    continue
                snipe_role_map[sid] = {
                    "username": r[1] or username,
                    "role": r[2] or "Unknown",
                }
                if not resolved_username:
                    resolved_username = r[1] or username
                if not resolved_uuid and table.startswith("player_"):
                    resolved_uuid = table[len("player_"):].replace("_", "-")

        if not snipe_role_map:
            conn.close()
            return jsonify({
                "available": True,
                "found": False,
                "username": username,
            })

        # Load the matching snipes (and every participant, for display).
        placeholders = ",".join("?" * len(snipe_role_map))
        c.execute(
            f"SELECT snipe_id, base_damage, base_speed, points, player_uuids, timestamp "
            f"FROM snipes WHERE snipe_id IN ({placeholders}) "
            f"ORDER BY timestamp DESC",
            list(snipe_role_map.keys()),
        )
        snipe_rows = c.fetchall()

        # Pre-load participant tables so we can build each snipe's roster.
        participants: dict = {}
        for table in player_tables:
            if not table.startswith("player_"):
                continue
            uuid = table[len("player_"):].replace("_", "-")
            try:
                c.execute(f'SELECT snipe_id, username, role FROM "{table}"')
                rows = c.fetchall()
            except _sqlite3.OperationalError:
                continue
            bucket = participants.setdefault(uuid, {})
            for r in rows:
                bucket[r[0]] = {
                    "username": r[1] or "",
                    "role": r[2] or "Unknown",
                }

        conn.close()
    except _sqlite3.Error as e:
        return jsonify({"available": False, "error": str(e)}), 200

    snipes_out = []
    roles_breakdown: dict = {}
    total_points = 0
    damage_sum = 0.0
    speed_sum = 0.0
    last_snipe = None

    for row in snipe_rows:
        snipe_id = row["snipe_id"]
        try:
            uuids = json.loads(row["player_uuids"] or "[]")
            if not isinstance(uuids, list):
                uuids = []
        except (TypeError, ValueError):
            uuids = []

        snipe_players = []
        for uuid in uuids:
            info = participants.get(uuid, {}).get(snipe_id)
            if info is None:
                snipe_players.append({
                    "uuid": uuid,
                    "username": "",
                    "role": "Unknown",
                })
                continue
            snipe_players.append({
                "uuid": uuid,
                "username": info["username"],
                "role": info["role"],
            })

        base_damage = float(row["base_damage"] or 0)
        base_speed = float(row["base_speed"] or 0)
        points = int(row["points"] or 0)
        timestamp = row["timestamp"]
        my_role = snipe_role_map[snipe_id]["role"]

        snipes_out.append({
            "snipe_id": snipe_id,
            "base_damage": base_damage,
            "base_speed": base_speed,
            "points": points,
            "timestamp": timestamp,
            "my_role": my_role,
            "players": snipe_players,
        })

        total_points += points
        damage_sum += base_damage
        speed_sum += base_speed
        roles_breakdown[my_role] = roles_breakdown.get(my_role, 0) + 1
        if timestamp and (last_snipe is None or timestamp > last_snipe):
            last_snipe = timestamp

    total_snipes = len(snipes_out)
    primary_role = (
        max(roles_breakdown.items(), key=lambda kv: kv[1])[0]
        if roles_breakdown else "Unknown"
    )
    stats_payload = {
        "total_snipes": total_snipes,
        "total_points": total_points,
        "primary_role": primary_role,
        "avg_damage": round(damage_sum / total_snipes, 2) if total_snipes else 0,
        "avg_speed": round(speed_sum / total_snipes, 3) if total_snipes else 0,
        "last_snipe": last_snipe,
        "roles": roles_breakdown,
    }

    return jsonify({
        "available": True,
        "found": True,
        "username": resolved_username or username,
        "uuid": resolved_uuid,
        "snipes": snipes_out,
        "stats": stats_payload,
    })


# public API routes

@app.route("/api/player/rank-history/<username>")
@rate_limit(10)
def public_rank_history(username: str):
    data = _load_json_file(_TRACKED_GUILD_JSON)
    member_history = data.get("member_history", {})
    ulow = (username or "").strip().lower()
    target_entry = None
    if ulow in member_history:
        target_entry = member_history[ulow]
    else:
        for uid_key, entry in member_history.items():
            if (entry.get("username") or "").lower() == ulow or uid_key.lower() == ulow:
                target_entry = entry
                break
        if not target_entry and os.path.exists(_POINTS_DB):
            try:
                conn = _sqlite3.connect(_POINTS_DB)
                row = conn.execute("SELECT uuid FROM esi_points WHERE LOWER(username) = ? LIMIT 1", (ulow,)).fetchone()
                conn.close()
                if row and row[0] and row[0].lower() in member_history:
                    target_entry = member_history[row[0].lower()]
            except Exception:
                pass
    if target_entry:
        changes = target_entry.get("rank_changes") or []
        if changes:
            return jsonify({
                "username": target_entry.get("username") or username,
                "rank_changes": changes,
                "joined": target_entry.get("joined"),
            })
    return jsonify({"username": username, "rank_changes": []})


_playtime_cache: dict = {}
_playtime_cache_lock = _threading.Lock()


@app.route("/api/player/playtime/<username>")
@rate_limit(10)
def public_playtime(username: str):
    from datetime import datetime as _dt
    from concurrent.futures import ThreadPoolExecutor
    now = time()
    cache_key = username.lower()
    with _playtime_cache_lock:
        _pt_entry = _playtime_cache.get(cache_key)
    if _pt_entry:
        cached, ts = _pt_entry
        if now - ts < PLAYTIME_CACHE_TTL:
            return jsonify({"username": cached["username"], "data": cached["data"]})
    tracking_folder = os.path.join(_ESI_BOT_DIR, "databases", "playtime_tracking")
    if not os.path.isdir(tracking_folder):
        return jsonify({"username": username, "data": []})
    all_snapshots = []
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
            if fname.endswith(".db"):
                all_snapshots.append((day_dt, fname, os.path.join(day_folder_path, fname)))
    if not all_snapshots:
        return jsonify({"username": username, "data": []})
    all_snapshots.sort(key=lambda x: (x[0], x[1]))

    # Collect all historical usernames for this player
    names_to_check = {username.lower()}
    if os.path.exists(_POINTS_DB):
        try:
            conn = _sqlite3.connect(_POINTS_DB)
            row = conn.execute("SELECT uuid FROM esi_points WHERE LOWER(username) = ? LIMIT 1", (username.lower(),)).fetchone()
            if row and row[0]:
                for un in conn.execute("SELECT DISTINCT username FROM esi_points WHERE uuid = ?", (row[0],)).fetchall():
                    if un and un[0]:
                        names_to_check.add(un[0].lower())
            conn.close()
        except Exception:
            pass

    def read_hours(db_path):
        try:
            conn = _sqlite3.connect(db_path, check_same_thread=False)
            placeholders = ",".join("?" * len(names_to_check))
            rows = conn.execute(f"SELECT playtime_seconds FROM playtime WHERE LOWER(username) IN ({placeholders})", list(names_to_check)).fetchall()
            conn.close()
            max_secs = max([r[0] for r in rows if r and r[0] is not None], default=0)
            return round(max_secs / 3600, 1)
        except Exception:
            return 0.0
    day_groups = {}
    for day_dt, fname, db_path in all_snapshots:
        day_groups.setdefault(day_dt.date(), []).append((fname, db_path))
    sorted_days = sorted(day_groups.keys())[-60:]
    daily_paths = [day_groups[d][-1][1] for d in sorted_days]
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = dict(zip(daily_paths, ex.map(read_hours, daily_paths)))
    daily = [results[p] for p in daily_paths]
    return jsonify({"username": username, "data": daily})


@app.route("/api/player/metrics/<username>")
@rate_limit(30)
def public_metrics(username: str):
    ulow = username.lower()
    member = _fetch_cache(f"/cache/activity/member/{ulow}")
    metrics = {}
    for key in PLAYER_BULK_METRIC_KEYS:
        if key == "playtime":
            metrics[key] = list(member.get("data", [])) if member else []
        elif key == "contentDone":
            if member and isinstance(member.get("wars"), list):
                metrics[key] = [0] * len(member.get("wars", []))
            else:
                metrics[key] = []
        else:
            metrics[key] = list(member.get(key, [])) if member else []
    return jsonify({
        "username": member.get("username", username) if member else username,
        "metrics":  metrics,
    })


# bot status / trackers

_DURATION_UNITS_RE = _re.compile(
    r"(\d+)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
    _re.IGNORECASE,
)
_DURATION_CLOCK_RE = _re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)")
_bot_status_cache = {"data": None, "ts": 0}
_bot_status_lock = _threading.Lock()


def _run_capture(args, timeout=4):
    try:
        proc = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=timeout, check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.SubprocessError):
        return None, "", ""


def _screen_session_pid(session_name):
    if not session_name:
        return None
    code, out, err = _run_capture(["screen", "-ls"], timeout=4)
    if code is None:
        return None
    text = (out or "") + "\n" + (err or "")
    m = _re.search(rf"^\s*(\d+)\.{_re.escape(session_name)}\s", text, _re.MULTILINE)
    if not m:
        return None
    try:
        return int(m.group(1))
    except (TypeError, ValueError):
        return None


def _screen_session_uptime_seconds(session_name):
    pid = _screen_session_pid(session_name)
    if not pid:
        return None
    code, out, _ = _run_capture(["ps", "-o", "etimes=", "-p", str(pid)], timeout=4)
    if code is None:
        return None
    m = _re.search(r"\d+", out or "")
    if not m:
        return None
    try:
        return int(m.group(0))
    except (TypeError, ValueError):
        return None


def _read_screen_hardcopy(session_name):
    if not session_name:
        return ""
    fd, tmp_path = tempfile.mkstemp(prefix="esi_screen_", suffix=".log")
    os.close(fd)
    try:
        code, _, _ = _run_capture(["screen", "-S", session_name, "-X", "hardcopy", "-h", tmp_path], timeout=5)
        if code != 0:
            return ""
        with open(tmp_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _parse_duration_seconds(text):
    if not text:
        return None
    total = 0
    found_units = False
    for amt, unit in _DURATION_UNITS_RE.findall(text):
        try:
            n = int(amt)
        except (TypeError, ValueError):
            continue
        u = (unit or "").lower()
        if u.startswith("h"):
            total += n * 3600
        elif u.startswith("m"):
            total += n * 60
        else:
            total += n
        found_units = True
    if found_units and total > 0:
        return total
    lower = text.lower()
    if not any(hint in lower for hint in ("left", "remaining", "next", "eta", " in ")):
        return None
    m = _DURATION_CLOCK_RE.search(text)
    if not m:
        return None
    try:
        a = int(m.group(1))
        b = int(m.group(2))
        c = m.group(3)
        if c is None:
            return (a * 60) + b
        return (a * 3600) + (b * 60) + int(c)
    except (TypeError, ValueError):
        return None


def _normalize_remaining(seconds, interval):
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return None
    if s <= 0:
        return interval
    if interval <= 0:
        return s
    if s > interval:
        s = s % interval
        if s == 0:
            s = interval
    return s


def _extract_tracker_countdowns(console_text):
    lines = (console_text or "").splitlines()
    by_name = {}
    for line in reversed(lines):
        low = line.lower()
        for spec in TRACKER_SCREEN_SPECS:
            name = spec["name"]
            if name in by_name:
                continue
            if not any(k in low for k in spec["keywords"]):
                continue
            seconds = _parse_duration_seconds(line)
            if seconds is None:
                continue
            remaining = _normalize_remaining(seconds, spec["interval"])
            if remaining is None:
                continue
            by_name[name] = remaining
        if len(by_name) == len(TRACKER_SCREEN_SPECS):
            break
    return by_name


def _remaining_from_last_update(last_update_ts, interval, now_ts=None):
    if last_update_ts is None:
        return None
    try:
        interval = int(interval)
    except (TypeError, ValueError):
        return None
    if interval <= 0:
        return None
    if now_ts is None:
        now_ts = time()
    elapsed = int(max(0, now_ts - float(last_update_ts)))
    stale_after = max(interval * 20, interval + 120)
    if elapsed > stale_after:
        return None
    remaining = interval - (elapsed % interval)
    if remaining <= 0 or remaining > interval:
        remaining = interval
    return remaining


def _safe_mtime(path):
    if not path:
        return None
    try:
        if os.path.isfile(path):
            return os.path.getmtime(path)
    except OSError:
        return None
    return None


def _first_existing_mtime(paths):
    for p in paths:
        mt = _safe_mtime(p)
        if mt is not None:
            return mt
    return None


def _estimate_tracker_countdowns_from_files():
    now_ts = time()
    api_latest = _get_latest_api_db()
    playtime_db = os.path.join(_ESI_BOT_DIR, "databases", "playtime_tracking.db")
    tracked_guild_root = os.path.join(_ESI_BOT_DIR, "tracked_guild.json")
    territories_root = os.path.join(_ESI_BOT_DIR, "guild_territories.json")
    guild_mtime = _first_existing_mtime([_TRACKED_GUILD_JSON, tracked_guild_root])
    claim_mtime = _first_existing_mtime([_GUILD_TERRITORIES_JSON, territories_root])
    return {
        "API Tracker": _remaining_from_last_update(_safe_mtime(api_latest), 300, now_ts=now_ts),
        "Playtime Tracker": _remaining_from_last_update(_safe_mtime(playtime_db), 300, now_ts=now_ts),
        "Guild Tracker": _remaining_from_last_update(guild_mtime, 30, now_ts=now_ts),
        "Claim Tracker": _remaining_from_last_update(claim_mtime, 3, now_ts=now_ts),
    }


@app.route("/api/bot/status")
@rate_limit(30)
def bot_status():
    now = time()
    screen_uptime = _screen_session_uptime_seconds(BOT_SCREEN_SESSION)
    status_path = os.path.join(_BASE_DIR, "bot_status.json")
    if os.path.exists(status_path):
        try:
            with open(status_path) as f:
                data = json.load(f)
            last_hb = data.get("last_heartbeat", 0)
            if time() - last_hb > 60:
                data["online"] = False
            if screen_uptime is not None:
                data["uptime_seconds"] = int(screen_uptime)
                data["uptime_since"] = int(now - screen_uptime)
            return jsonify(data)
        except (json.JSONDecodeError, IOError):
            pass
    with _bot_status_lock:
        _bsc = (_bot_status_cache["data"], _bot_status_cache["ts"])
    if now - _bsc[1] < 60 and _bsc[0] is not None:
        cached = dict(_bsc[0])
        if screen_uptime is not None:
            cached["uptime_seconds"] = int(screen_uptime)
            cached["uptime_since"] = int(now - screen_uptime)
        return jsonify(cached)
    if DISCORD_TOKEN:
        try:
            start = time()
            resp = requests.get(
                f"{DISCORD_API}/users/@me",
                headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
                timeout=10,
            )
            latency_ms = round((time() - start) * 1000)
            if resp.ok:
                result = {
                    "online": True,
                    "latency": latency_ms,
                    "uptime_since": int(now - screen_uptime) if screen_uptime is not None else None,
                    "uptime_seconds": int(screen_uptime) if screen_uptime is not None else None,
                    "last_heartbeat": None,
                }
                with _bot_status_lock:
                    _bot_status_cache["data"] = result
                    _bot_status_cache["ts"] = now
                return jsonify(result)
        except requests.RequestException:
            pass
    offline = {
        "online": bool(screen_uptime),
        "latency": None,
        "uptime_since": int(now - screen_uptime) if screen_uptime is not None else None,
        "uptime_seconds": int(screen_uptime) if screen_uptime is not None else None,
        "last_heartbeat": None,
    }
    with _bot_status_lock:
        _bot_status_cache["data"] = offline
        _bot_status_cache["ts"] = now
    return jsonify(offline)


@app.route("/api/bot/trackers")
@rate_limit(30)
def bot_trackers():
    console_text = _read_screen_hardcopy(TRACKER_SCREEN_SESSION)
    by_name = _extract_tracker_countdowns(console_text)
    by_file = _estimate_tracker_countdowns_from_files()
    trackers = []
    screen_has_values = any(v is not None for v in by_name.values())
    file_has_values = any(v is not None for v in by_file.values())
    for spec in TRACKER_SCREEN_SPECS:
        screen_value = by_name.get(spec["name"])
        file_value = by_file.get(spec["name"])
        trackers.append({
            "name": spec["name"],
            "interval": spec["interval"],
            "remaining_seconds": screen_value if screen_value is not None else file_value,
        })
    # Activity data refresh - from cache service
    status = _fetch_cache("/cache/status") or {}
    activity_ts = status.get("cache_ts", 0)
    activity_remaining = _remaining_from_last_update(activity_ts if activity_ts else None, BULK_PLAYTIME_REFRESH)
    trackers.append({
        "name": "Activity Data Refresh",
        "interval": BULK_PLAYTIME_REFRESH,
        "remaining_seconds": activity_remaining,
    })
    source = "fallback"
    if screen_has_values:
        source = "screen"
    elif file_has_values:
        source = "file"
    elif console_text:
        source = "screen-unparsed"
    tracker_uptime = _screen_session_uptime_seconds(TRACKER_SCREEN_SESSION)
    return jsonify({
        "trackers": trackers,
        "source": source,
        "uptime_seconds": int(tracker_uptime) if tracker_uptime is not None else None,
    })


# IP ban summary (Cuck List)

_IP_BAN_DB = os.path.join(_BASE_DIR, "logs", "ip_bans.db")


def _truncate_ip_for_display(ip):
    """Return a GDPR-anonymised version of *ip* for display.

    IPv4: zero the last octet      (203.0.113.42  -> 203.0.113.0)
    IPv6: keep first 3 hextets     (2001:db8:1::1 -> 2001:db8:1::)
    Matches the truncation scheme used by access_logger for stored IPs.
    """
    if not ip:
        return "unknown"
    if ":" in ip:
        parts = ip.split(":")
        kept = [p for p in parts[:3] if p]
        return ":".join(kept) + "::" if kept else "::"
    if "." in ip:
        parts = ip.split(".")
        if len(parts) == 4:
            parts[-1] = "0"
            return ".".join(parts)
    return ip


@app.route("/api/bot/ip-bans")
@rate_limit(30)
def bot_ip_bans():
    """Return a summary of the IP ban system (Cuck List).

    All IPs are truncated (last octet / last 80 bits zeroed) before leaving
    the server, so the response is safe to display under GDPR
    legitimate-interest processing (Art. 6(1)(f)) without exposing
    identifiable personal data to the browser.
    """
    empty = {
        "available": False,
        "truncated": True,
        "total_blacklists": 0,
        "total_temp_bans": 0,
        "categories": [],
    }
    if not os.path.exists(_IP_BAN_DB):
        return jsonify(empty)

    now = time()
    try:
        conn = _sqlite3.connect(_IP_BAN_DB, timeout=5, check_same_thread=False)
        conn.row_factory = _sqlite3.Row
        try:
            temp_rows = conn.execute(
                "SELECT ip, expires_at, jail, banned_at, ban_count"
                " FROM active_bans WHERE expires_at > ?"
                " ORDER BY banned_at DESC",
                (now,),
            ).fetchall()
        except _sqlite3.OperationalError:
            temp_rows = []
        try:
            bl_rows = conn.execute(
                "SELECT ip, reason, added_at FROM blacklist ORDER BY added_at DESC"
            ).fetchall()
        except _sqlite3.OperationalError:
            bl_rows = []
        conn.close()
    except _sqlite3.Error:
        return jsonify(empty)

    def _format_temp(r):
        expires_at = r["expires_at"] or 0
        return {
            "ip": _truncate_ip_for_display(r["ip"]),
            "expires_at": expires_at,
            "remaining_seconds": max(0, int(expires_at - now)),
            "jail": r["jail"] or "unknown",
            "banned_at": r["banned_at"] or 0,
            "ban_count": r["ban_count"] or 1,
        }

    # Normalise reasons so near-duplicates (e.g. different N in
    # "Auto-blacklisted after N temporary bans", or the same error class
    # with different detail payloads) collapse into one group, while every
    # distinct prefix keeps its own category.
    _AUTO_BL_RE = _re.compile(
        r"^auto-blacklisted after \d+ temporary bans?$", _re.IGNORECASE
    )

    def _group_for(reason):
        reason = (reason or "").strip()
        if not reason:
            return "Unspecified"
        if _AUTO_BL_RE.match(reason):
            return "Auto-blacklisted"
        # Everything before the first `: ` is treated as the category.
        # This collapses e.g. `WordPress probe: /wp-admin/setup-config.php`
        # and `WordPress probe: /wp-login.php` into `WordPress probe`, and
        # `Malformed HTTP (code 400): "..."` / `...: '...'` into
        # `Malformed HTTP (code 400)`.
        idx = reason.find(": ")
        if idx > 0:
            prefix = reason[:idx].rstrip().rstrip(":").strip()
            if prefix:
                return prefix
        return reason

    def _format_bl(r):
        reason = (r["reason"] or "").strip()
        return {
            "ip": _truncate_ip_for_display(r["ip"]),
            "reason": reason,
            "added_at": r["added_at"] or 0,
            "group": _group_for(reason),
        }

    def _slugify(s):
        return _re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "group"

    temp_entries = [_format_temp(r) for r in temp_rows]
    bl_entries = [_format_bl(r) for r in bl_rows]

    # Bucket blacklist entries by their normalised reason, preserving first
    # appearance order within each group.
    groups = {}
    group_order = []
    for entry in bl_entries:
        g = entry["group"]
        if g not in groups:
            groups[g] = []
            group_order.append(g)
        groups[g].append(entry)

    categories = [
        {
            "key": "blacklists_all",
            "label": "Total Blacklists",
            "count": len(bl_entries),
            "type": "blacklist",
            "entries": bl_entries,
        },
        {
            "key": "temp_bans_all",
            "label": "Total Temp Bans",
            "count": len(temp_entries),
            "type": "temp",
            "entries": temp_entries,
        },
    ]

    # One category per distinct reason, sorted by count descending so the
    # most common reasons bubble to the top.
    dynamic_categories = [
        {
            "key": "blacklists_" + _slugify(name),
            "label": name,
            "count": len(entries),
            "type": "blacklist",
            "entries": entries,
        }
        for name, entries in sorted(
            ((n, groups[n]) for n in group_order),
            key=lambda kv: (-len(kv[1]), kv[0].lower()),
        )
    ]
    categories.extend(dynamic_categories)

    return jsonify({
        "available": True,
        "truncated": True,
        "total_blacklists": len(bl_entries),
        "total_temp_bans": len(temp_entries),
        "categories": categories,
    })


@app.route("/api/bot/databases")
@rate_limit(30)
def bot_databases():

    db_root = os.path.join(_ESI_BOT_DIR, "databases")
    expected_snapshot_times_seconds = [
        idx * (30 * 60)
        for idx in range(48)
    ] + [((23 * 60) + 55) * 60]
    coverage_window_days = 60

    def folder_size(path):
        total = 0
        if os.path.isdir(path):
            for dirpath, _dirs, filenames in os.walk(path):
                for fname in filenames:
                    try:
                        total += os.path.getsize(os.path.join(dirpath, fname))
                    except OSError:
                        pass
        return total

    def folder_date_span(path, prefix):
        dates = []
        if os.path.isdir(path):
            for name in os.listdir(path):
                if not name.startswith(prefix):
                    continue
                date_str = name[len(prefix):]
                try:
                    dates.append(_dt.strptime(date_str, "%d-%m-%Y").date())
                except ValueError:
                    continue
        if not dates:
            return None, None, 0
        earliest = min(dates)
        latest = max(dates)
        total_days = (latest - earliest).days + 1
        return earliest.isoformat(), latest.isoformat(), total_days

    def expected_snapshot_count_for_day(day_date, now_utc):
        full_day_count = len(expected_snapshot_times_seconds)
        if full_day_count <= 0:
            return 1
        if day_date != now_utc.date():
            return full_day_count
        seconds_since_midnight = (
            now_utc.hour * 3600
            + now_utc.minute * 60
            + now_utc.second
        )
        elapsed_count = sum(
            1
            for expected_seconds in expected_snapshot_times_seconds
            if expected_seconds <= seconds_since_midnight
        )
        return max(1, elapsed_count)

    def compute_live_coverage_ratio(db_files, day_date, now_utc):
        expected_count = expected_snapshot_count_for_day(day_date, now_utc)
        observed_count = len(db_files or [])
        if observed_count <= 0:
            return 0.0
        return min(observed_count, expected_count) / expected_count

    def read_coverage_ratio_from_day_folder(folder_path, day_key=None):
        """Read coverage_ratio from a day folder's coverage.db."""
        if not folder_path or not os.path.isdir(folder_path):
            return None

        coverage_db_path = os.path.join(folder_path, "coverage.db")
        if not os.path.isfile(coverage_db_path):
            return None

        conn = None
        try:
            conn = _sqlite3.connect(coverage_db_path, timeout=3, check_same_thread=False)
            cursor = conn.cursor()
            if day_key:
                cursor.execute(
                    "SELECT coverage_ratio FROM daily_coverage WHERE day = ? LIMIT 1",
                    (day_key,),
                )
            else:
                cursor.execute(
                    "SELECT coverage_ratio FROM daily_coverage ORDER BY recorded_at_utc DESC LIMIT 1"
                )
            row = cursor.fetchone()
            if not row:
                return None
            return float(row[0])
        except (TypeError, ValueError, _sqlite3.Error):
            return None
        finally:
            if conn is not None:
                conn.close()

    def list_snapshot_db_files(folder_path):
        db_files = []
        if not folder_path or not os.path.isdir(folder_path):
            return db_files
        for filename in os.listdir(folder_path):
            if not filename.endswith(".db"):
                continue
            if filename.lower() == "coverage.db":
                continue
            full_path = os.path.join(folder_path, filename)
            if os.path.isfile(full_path):
                db_files.append(full_path)
        return db_files

    def collect_day_folders(tracking_path, prefix):
        folders = {}
        if not os.path.isdir(tracking_path):
            return folders
        for name in os.listdir(tracking_path):
            if not name.startswith(prefix):
                continue
            folder_path = os.path.join(tracking_path, name)
            if not os.path.isdir(folder_path):
                continue
            date_str = name[len(prefix):]
            try:
                folder_date = _dt.strptime(date_str, "%d-%m-%Y").date()
            except ValueError:
                continue
            folders[folder_date] = folder_path
        return folders

    def build_coverage_series(tracking_path, prefix):
        now_utc = _dt.now(_tz.utc)
        today = now_utc.date()
        day_folders = collect_day_folders(tracking_path, prefix)
        metric_dates = []
        values = []

        for offset in range(coverage_window_days - 1, -1, -1):
            day_date = today - timedelta(days=offset)
            day_iso = day_date.isoformat()
            day_key = day_date.strftime("%d-%m-%Y")
            metric_dates.append(day_iso)

            folder_path = day_folders.get(day_date)
            db_files = list_snapshot_db_files(folder_path)
            days_old = (today - day_date).days
            recorded_ratio = read_coverage_ratio_from_day_folder(folder_path, day_key)

            # Prefer live folder-derived coverage when detailed snapshots are present
            has_detailed_snapshots = len(db_files) > 1
            if days_old < 7 or has_detailed_snapshots:
                ratio = compute_live_coverage_ratio(db_files, day_date, now_utc)
            elif recorded_ratio is not None:
                ratio = recorded_ratio
            else:
                ratio = 1.0 if db_files else 0.0

            try:
                ratio = float(ratio)
            except (TypeError, ValueError):
                ratio = 0.0
            ratio = max(0.0, min(1.0, ratio))
            values.append(round(ratio * 100.0, 2))

        return {
            "metric_dates": metric_dates,
            "values": values,
        }

    playtime_path = os.path.join(db_root, "playtime_tracking")
    api_path      = os.path.join(db_root, "api_tracking")
    playtime_size = folder_size(playtime_path)
    api_size      = folder_size(api_path)
    total_size    = folder_size(db_root)
    pt_earliest, pt_latest, pt_days = folder_date_span(playtime_path, "playtime_")
    api_earliest, api_latest, api_days_count = folder_date_span(api_path, "api_")
    playtime_coverage = build_coverage_series(playtime_path, "playtime_")
    api_coverage = build_coverage_series(api_path, "api_")

    return jsonify({
        "total_size": total_size,
        "folders": {
            "playtime_tracking": {
                "total_size": playtime_size,
                "earliest_date": pt_earliest,
                "latest_date": pt_latest,
                "total_days": pt_days,
            },
            "api_tracking": {
                "total_size": api_size,
                "earliest_date": api_earliest,
                "latest_date": api_latest,
                "total_days": api_days_count,
            },
        },
        "coverage": {
            "metric_dates": playtime_coverage["metric_dates"],
            "playtime": playtime_coverage["values"],
            "api": api_coverage["values"],
        },
    })


# user settings

# Whitelist + validation rules. Anything not listed here is dropped.
_SETTINGS_STRING_ENUMS = {
    "defaultGraphMetric": {
        "playtime", "wars", "guildRaids", "mobsKilled", "chestsFound",
        "questsDone", "totalLevel", "contentDone", "dungeons", "raids",
        "worldEvents", "caves",
    },
    "guildDefaultMetric": {
        "playerCount", "wars", "guildRaids", "newMembers", "totalMembers",
    },
    "checkerType":   {"first", "second"},
    # "acive" preserved for back-compat with the existing typoed option value
    "checkerTab":    {"inactive", "active", "acive", "exempt"},
    "promotionsTab": {"recruiter", "captain"},
}

_SETTINGS_INT_RANGES = {
    "defaultGraphRange": (2, 60),
    "guildDefaultRange": (2, 60),
    "checkerHours":      (0, 10),
    "toastDuration":     (1, 15),
    "toastMax":          (1, 6),
}

_SETTINGS_BOOLS = {
    "toastsEnabled", "showEventsNavBadge", "showPinnedBanner",
    "shopAuctionDmOptOut",
}

_SETTINGS_STRING_MAXLEN = {
    "defaultPlayer": 16,  # Minecraft/Wynncraft username max length
}

_USERNAME_RE = _re.compile(r"^[A-Za-z0-9_]{0,16}$")

_SETTINGS_MAX_BODY_BYTES = 8 * 1024  # 8 KB - more than enough for the whitelist


def _sanitize_settings(body):
    """Return a new dict containing only known, validated settings."""
    clean = {}
    for key, val in body.items():
        if not isinstance(key, str):
            continue
        if key in _SETTINGS_STRING_ENUMS:
            if isinstance(val, str) and val in _SETTINGS_STRING_ENUMS[key]:
                clean[key] = val
        elif key in _SETTINGS_INT_RANGES:
            if isinstance(val, bool):
                continue  # bool is an int subclass, reject explicitly
            try:
                num = int(val)
            except (TypeError, ValueError):
                continue
            lo, hi = _SETTINGS_INT_RANGES[key]
            clean[key] = max(lo, min(hi, num))
        elif key in _SETTINGS_BOOLS:
            if isinstance(val, bool):
                clean[key] = val
        elif key in _SETTINGS_STRING_MAXLEN:
            if not isinstance(val, str):
                continue
            trimmed = val.strip()[: _SETTINGS_STRING_MAXLEN[key]]
            if key == "defaultPlayer":
                if trimmed == "" or _USERNAME_RE.match(trimmed):
                    clean[key] = trimmed
            else:
                clean[key] = trimmed
        # unknown keys are silently dropped
    return clean


@app.route("/api/settings", methods=["GET"])
@rate_limit(60)
def settings_get():
    user, err = _require_login()
    if err:
        return err
    discord_id = user.get("id", "")
    conn = _get_db()
    row = conn.execute(
        "SELECT settings FROM user_settings WHERE discord_id = ?", (discord_id,)
    ).fetchone()
    if row:
        try:
            return jsonify(json.loads(row[0]))
        except json.JSONDecodeError:
            pass
    return jsonify({})


@app.route("/api/settings", methods=["PUT"])
@rate_limit(60)
def settings_put():
    user, err = _require_login()
    if err:
        return err
    discord_id = user.get("id", "")
    if request.content_length is not None and request.content_length > _SETTINGS_MAX_BODY_BYTES:
        return jsonify({"error": "Settings payload too large"}), 413
    body = request.get_json(silent=True)
    if body is None or not isinstance(body, dict):
        return jsonify({"error": "Invalid settings"}), 400
    clean = _sanitize_settings(body)
    now = time()
    settings_str = json.dumps(clean)
    conn = _get_db()
    conn.execute(
        "INSERT INTO user_settings (discord_id, settings, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(discord_id) DO UPDATE SET settings = excluded.settings,"
        " updated_at = excluded.updated_at",
        (discord_id, settings_str, now),
    )
    conn.commit()
    return jsonify({"ok": True})


@app.route("/api/settings/default-player")
@rate_limit(60)
def settings_default_player():
    user, err = _require_login()
    if err:
        return err
    discord_id = user.get("id", "")
    if not discord_id:
        return jsonify({"username": None})
    matches = _load_json_file(_USERNAME_MATCHES_JSON)
    mc_name = _mc_username(discord_id, matches)
    return jsonify({"username": mc_name})


# file uploads

_UPLOAD_MAX_SIZE = 5 * 1024 * 1024
_UPLOAD_ALLOWED_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif",
    ".pdf", ".txt", ".log", ".json", ".csv",
}


@app.route("/api/upload", methods=["POST"])
@rate_limit(30)
def upload_file():
    user, err = _require_login()
    if err:
        return err
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    f = request.files["file"]
    if not f or not f.filename:
        return jsonify({"error": "Empty file"}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in _UPLOAD_ALLOWED_EXT:
        return jsonify({"error": f"File type '{ext}' is not allowed"}), 400
    data = f.read()
    if len(data) > _UPLOAD_MAX_SIZE:
        return jsonify({"error": "File too large (max 5 MB)"}), 400
    unique = secrets.token_hex(8)
    safe_name = _re.sub(r"[^\w.-]", "_", f.filename)
    filename = f"{unique}_{safe_name}"
    filepath = os.path.join(_UPLOAD_DIR, filename)
    with open(filepath, "wb") as out:
        out.write(data)
    url = f"/uploads/{filename}"
    return jsonify({"ok": True, "url": url, "filename": filename})


# GitHub issue creation

_ATTACH_RELEASE_TAG = "ticket-attachments"


def _get_or_create_attach_release():
    import sys
    gh_headers = {
        "Authorization": f"token {GITHUB_TOKEN}",
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "ESI-Dashboard/1.0",
    }
    r = requests.get(
        f"https://api.github.com/repos/{GITHUB_REPO}/releases/tags/{_ATTACH_RELEASE_TAG}",
        headers=gh_headers, timeout=10,
    )
    if r.ok:
        return r.json().get("upload_url", "").split("{")[0]
    r = requests.post(
        f"https://api.github.com/repos/{GITHUB_REPO}/releases",
        headers=gh_headers,
        json={
            "tag_name": _ATTACH_RELEASE_TAG,
            "name": "Ticket Attachments",
            "body": "Automatically managed - hosts files attached to support tickets.",
            "draft": False,
            "prerelease": True,
        },
        timeout=10,
    )
    if r.ok:
        return r.json().get("upload_url", "").split("{")[0]
    print(f"[TICKET] Failed to create attachments release: {r.status_code} {r.text[:200]}", file=sys.stderr)
    return None


def _upload_attachments_to_github(text):
    import sys
    import mimetypes as _mt
    if not GITHUB_TOKEN or not text:
        return text
    matches = list(_re.finditer(r'/uploads/([^\s)"]+)', text))
    if not matches:
        return text
    upload_base = _get_or_create_attach_release()
    if not upload_base:
        return text
    for match in matches:
        filename = match.group(1)
        clean_name = filename.split("?")[0]
        local_path = os.path.join(_UPLOAD_DIR, clean_name)
        if not os.path.isfile(local_path):
            continue
        content_type = _mt.guess_type(clean_name)[0] or "application/octet-stream"
        try:
            with open(local_path, "rb") as fh:
                file_data = fh.read()
            resp = requests.post(
                f"{upload_base}?name={clean_name}",
                headers={
                    "Authorization": f"token {GITHUB_TOKEN}",
                    "Content-Type": content_type,
                    "User-Agent": "ESI-Dashboard/1.0",
                },
                data=file_data,
                timeout=30,
            )
            if resp.ok:
                dl_url = resp.json().get("browser_download_url", "")
                if dl_url:
                    text = text.replace(match.group(0), dl_url)
            else:
                print(f"[TICKET] Release asset upload failed for {clean_name}: "
                      f"{resp.status_code} {resp.text[:200]}", file=sys.stderr)
        except Exception as exc:
            print(f"[TICKET] Failed to upload {clean_name}: {exc}", file=sys.stderr)
    return text


_ticket_rate: dict = {}
_ticket_rate_lock = _threading.Lock()
_TICKET_COOLDOWN  = 60.0


@app.route("/api/ticket", methods=["POST"])
@rate_limit(30)
def create_ticket():
    import sys
    user, err = _require_login()
    if err:
        return err
    uid = user.get("id", "")
    now = time()
    with _ticket_rate_lock:
        last = _ticket_rate.get(uid, 0)
        if now - last < _TICKET_COOLDOWN:
            return jsonify({"error": "Please wait before submitting another ticket."}), 429
        _ticket_rate[uid] = now
    body = request.get_json(silent=True) or {}
    title = (body.get("title") or "").strip()
    desc  = (body.get("body") or "").strip()
    VALID_LABELS = {"bug", "enhancement", "question", "documentation", "help wanted"}
    labels = [l for l in (body.get("labels") or []) if l in VALID_LABELS]
    if not title:
        return jsonify({"error": "Title is required"}), 400
    if not isinstance(labels, list):
        labels = []
    discord_name = user.get("nick") or user.get("username") or "Unknown"
    discord_id   = user.get("id", "")
    attribution  = f"*Submitted via ESI Dashboard by **{discord_name}** (`{discord_id}`)*"
    if not GITHUB_TOKEN:
        return jsonify({"error": "GitHub integration not configured"}), 503
    desc = _upload_attachments_to_github(desc)
    issue_body = f"{desc}\n\n---\n{attribution}" if desc else f"---\n{attribution}"
    try:
        resp = requests.post(
            f"https://api.github.com/repos/{GITHUB_REPO}/issues",
            headers={
                "Authorization": f"token {GITHUB_TOKEN}",
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "ESI-Dashboard/1.0",
            },
            json={"title": title, "body": issue_body, "labels": labels},
            timeout=10,
        )
        if not resp.ok:
            print(f"[TICKET] GitHub API error: {resp.status_code}", file=sys.stderr)
            return jsonify({"error": "Failed to create issue on GitHub"}), 502
        data = resp.json()
        return jsonify({"ok": True, "issue_url": data.get("html_url"), "issue_number": data.get("number")})
    except requests.RequestException as e:
        print(f"[TICKET] GitHub request failed: {e}", file=sys.stderr)
        return jsonify({"error": "Failed to reach GitHub"}), 502


# Guild Info management endpoints (/api/admin/guild-info/*)

# Roles that always grant full rights (act immediately + approve/deny).
_GUILD_INFO_FULL_ROLES = {_ROLE_EMPEROR}

# Cache of {role_id: permission_bits} for the login guild.
_gi_roles_cache = {"data": None, "ts": 0.0}
_gi_roles_lock = _threading.Lock()
_GI_ROLES_TTL = 300.0


def _guild_roles_permissions():
    """Return {role_id: perms_int} for the login guild, cached for a few minutes."""
    now = time()
    with _gi_roles_lock:
        data = _gi_roles_cache["data"]
        if data is not None and now - _gi_roles_cache["ts"] < _GI_ROLES_TTL:
            return data
    perms: dict = {}
    if DISCORD_TOKEN and DISCORD_GUILD_ID:
        try:
            r = requests.get(
                f"{DISCORD_API}/guilds/{DISCORD_GUILD_ID}/roles",
                headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
                timeout=10,
            )
            if r.ok:
                for role in r.json():
                    try:
                        perms[str(role["id"])] = int(role.get("permissions", "0"))
                    except (KeyError, ValueError, TypeError):
                        continue
        except requests.RequestException:
            perms = {}
    if perms:
        with _gi_roles_lock:
            _gi_roles_cache["data"] = perms
            _gi_roles_cache["ts"] = now
    return perms


def _user_is_discord_admin(user_roles) -> bool:
    """True if @everyone + the user's roles confer the Administrator permission."""
    role_perms = _guild_roles_permissions()
    if not role_perms:
        return False
    combined = role_perms.get(str(DISCORD_GUILD_ID), 0)  # @everyone role id == guild id
    for rid in (user_roles or []):
        combined |= role_perms.get(str(rid), 0)
    return bool(combined & _PERM_ADMINISTRATOR)


def _gi_can_approve_privilege(user) -> bool:
    """True only for the OWNER or the Emperor role (NOT plain Discord admins).

    Gates who may approve/deny *privilege* requests, distinct from the content
    queue which any full-tier user (incl. Discord admins) may approve.
    """
    if _is_owner_user(user):
        return True
    user_roles = set(str(r) for r in (user.get("roles") or []))
    return _ROLE_EMPEROR in user_roles


def _gi_resolve_access(user) -> dict:
    """Single source of truth for Guild Info access + privilege state.

    Returns a dict with:
      tier                  -> "full" | "parliament" | None
      can_approve           -> tier == "full" (content-queue approver)
      can_approve_privilege -> OWNER or Emperor only
      privilege_pending     -> a privilege request exists / was just created
      privilege_blocked     -> privileged role but not yet approved (no access)

    Privileged-role users (Parliament without admin/emperor/owner) are gated:
    on first detection a pending privilege request is created and they stay
    access-pending until an Emperor/OWNER approves them.
    """
    info = {
        "tier": None,
        "can_approve": False,
        "can_approve_privilege": _gi_can_approve_privilege(user),
        "privilege_pending": False,
        "privilege_blocked": False,
    }
    if _is_owner_user(user):
        info["tier"] = "full"
        info["can_approve"] = True
        return info
    user_roles = set(str(r) for r in (user.get("roles") or []))
    if (user_roles & _GUILD_INFO_FULL_ROLES) or _user_is_discord_admin(user_roles):
        info["tier"] = "full"
        info["can_approve"] = True
        return info
    if _ROLE_PARLIAMENT in user_roles:
        discord_id = user.get("id", "")
        if _gi_admin.is_privilege_approved(discord_id):
            info["tier"] = "parliament"
        else:
            username = user.get("nick") or user.get("username", "")
            _gi_admin.ensure_privilege_request(discord_id, username)
            info["privilege_pending"] = True
            info["privilege_blocked"] = True
        return info
    return info


def _require_guild_info_admin():
    """Returns (user, tier, err).

    tier == "full"       -> OWNER, Discord administrators, or the Emperor role:
                            act immediately and approve/deny queued requests.
    tier == "parliament" -> approved Parliament role without admin: create/edit/
                            delete are queued for approval.
    Anyone without access (incl. privileged users pending approval) gets a 403.
    """
    user, err = _require_login()
    if err:
        return None, None, err
    access = _gi_resolve_access(user)
    if access["tier"] is None:
        return None, None, (jsonify({"error": "Insufficient permissions"}), 403)
    return user, access["tier"], None


def _gi_actor(user) -> str:
    return user.get("nick") or user.get("username", "")


def _gi_body_empty(content) -> bool:
    if isinstance(content, (list, tuple)):
        return not any(str(s or "").strip() for s in content)
    return not (content or "").strip()


def _gi_body_from_request(body: dict):
    """Extract a body payload: a segments list (preferred) or a plain string."""
    if isinstance(body.get("segments"), list):
        return body.get("segments")
    return body.get("body")


def _gi_attachments_from_request(body: dict):
    """Per-message image lists parallel to the body segments, or ``None``."""
    atts = body.get("attachments")
    return atts if isinstance(atts, list) else None


def _gi_atts_nonempty(atts) -> bool:
    """True if any message in *atts* carries at least one image."""
    if not isinstance(atts, (list, tuple)):
        return False
    return any(isinstance(m, (list, tuple)) and len(m) for m in atts)


def _gi_norm_text(value) -> str:
    """Normalize text for optimistic-concurrency comparisons."""
    return str("" if value is None else value).replace("\r\n", "\n").replace("\r", "\n")


def _gi_result_http_status(result: dict, default: int = 502) -> int:
    """Map a guild-info helper result status (when present) to an HTTP code."""
    if not isinstance(result, dict):
        return default
    try:
        st = int(result.get("status"))
    except (TypeError, ValueError):
        return default
    return st if 100 <= st <= 599 else default


@app.route("/api/admin/guild-info/state")
@rate_limit(30)
def guild_info_state():
    user, err = _require_login()
    if err:
        return err
    access = _gi_resolve_access(user)
    # No guild-info role at all -> 403
    if access["tier"] is None and not access["privilege_blocked"]:
        return jsonify({"error": "Insufficient permissions"}), 403
    return jsonify({
        "access": True,
        "tier": access["tier"],
        "is_full": access["tier"] == "full",
        "can_approve": access["can_approve"],
        "can_approve_privilege": access["can_approve_privilege"],
        "privilege_pending": access["privilege_pending"],
        "privilege_blocked": access["privilege_blocked"],
        "devMode": DEV_MODE,
        "server_id": _GUILD_INFO_SERVER_ID,
        "forum_channel_id": _GUILD_INFO_FORUM_CHANNEL_ID,
    })


@app.route("/api/admin/guild-info/posts")
@rate_limit(30)
def guild_info_list_posts():
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    result = _gi_admin.list_posts()
    return jsonify(result), 200 if not result.get("error") else 502


@app.route("/api/admin/guild-info/posts/<thread_id>")
@rate_limit(30)
def guild_info_get_post(thread_id):
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    result = _gi_admin.get_post(thread_id)
    return jsonify(result), 200 if not result.get("error") else _gi_result_http_status(result, 502)


@app.route("/api/admin/guild-info/posts/upload-image", methods=["POST"])
@rate_limit(10)
def guild_info_upload_image():
    """Stage an image for a guild-info post message. Returns the served URL.

    The file is saved under ``images/guild-info/`` and referenced by the create/
    edit payloads via its staged ``file`` name; ``forum`` uploads it to Discord
    as a native attachment and deletes the staged copy on success.
    """
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    f = request.files["file"]
    if not f or not f.filename:
        return jsonify({"error": "No file selected"}), 400
    _ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
    _ALLOWED_FMT = {"PNG", "JPEG", "GIF", "WEBP"}
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in _ALLOWED_EXT:
        return jsonify({"error": "Unsupported type. Use PNG, JPG, GIF or WebP."}), 400
    f.seek(0, 2); size = f.tell(); f.seek(0)
    if size > 2 * 1024 * 1024:
        return jsonify({"error": "Image must be smaller than 2 MB"}), 400
    # Validate actual file content via Pillow magic-byte check
    try:
        from PIL import Image as _PIL_Image
        img = _PIL_Image.open(f)
        img.verify()          # raises if the header is corrupt or not a real image
        if img.format not in _ALLOWED_FMT:
            return jsonify({"error": f"File content is {img.format}, not a supported image type."}), 400
    except Exception:
        return jsonify({"error": "File does not appear to be a valid image."}), 400
    finally:
        f.seek(0)             # reset after Pillow reads the stream
    import uuid as _uid_local
    filename = _uid_local.uuid4().hex + ext
    save_dir = os.path.join(_BASE_DIR, "images", "guild-info")
    os.makedirs(save_dir, exist_ok=True)
    f.save(os.path.join(save_dir, filename))
    return jsonify({
        "ok": True,
        "url": "/images/guild-info/" + filename,
        "file": filename,
        "name": os.path.basename(f.filename),
    })


@app.route("/api/admin/guild-info/posts", methods=["POST"])
@rate_limit(10)
def guild_info_create_post():
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    title = (body.get("title") or "").strip()
    content = _gi_body_from_request(body)
    atts = _gi_attachments_from_request(body)
    if not title:
        return jsonify({"error": "Title is required"}), 400
    if _gi_body_empty(content) and not _gi_atts_nonempty(atts):
        return jsonify({"error": "Body is required"}), 400
    actor = _gi_actor(user)
    if tier == "full":
        result = _gi_admin.direct_action("create", actor, title=title,
                                         body=content, attachments=atts)
        return jsonify(result), 200 if not result.get("error") else 502
    req = _gi_admin.submit_request(
        "create", title=title, body=content, attachments=atts,
        requester_id=user.get("id", ""), requester_name=actor,
    )
    return jsonify({"ok": True, "queued": True, "request": req}), 202


@app.route("/api/admin/guild-info/posts/<thread_id>", methods=["PATCH"])
@rate_limit(10)
def guild_info_edit_post(thread_id):
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    # Once any change is pending, the post is locked for everyone
    if _gi_admin.thread_has_pending_request(thread_id):
        return jsonify({"error": "A change to this post is already pending approval. "
                                 "Approve, deny, or delete it first."}), 409
    body = request.get_json(silent=True) or {}
    has_title = "title" in body
    has_body = "body" in body or isinstance(body.get("segments"), list)
    if not has_title and not has_body:
        return jsonify({"error": "Nothing to update"}), 400
    title = (body.get("title") or "").strip() if has_title else None
    content = _gi_body_from_request(body) if has_body else None
    atts = _gi_attachments_from_request(body) if has_body else None
    if has_title and not title:
        return jsonify({"error": "Title cannot be empty"}), 400
    if has_body and _gi_body_empty(content) and not _gi_atts_nonempty(atts):
        return jsonify({"error": "Body cannot be empty"}), 400
    # Require optimistic-concurrency snapshot fields for all edits.
    if "expected_title" not in body or "expected_body" not in body:
        return jsonify({"error": "Missing expected post snapshot. Refresh and try again."}), 400
    expected_title = _gi_norm_text(body.get("expected_title"))
    expected_body = _gi_norm_text(body.get("expected_body"))
    current = _gi_admin.get_post(thread_id)
    if current.get("error"):
        status = _gi_result_http_status(current, 502)
        if status == 404:
            return jsonify({"error": "Post not found", "status": 404}), 404
        return jsonify(current), status
    current_title = _gi_norm_text(current.get("title"))
    current_body = _gi_norm_text(current.get("body"))
    if expected_title != current_title:
        return jsonify({
            "error": "This post title changed since you opened it. Refresh and try again.",
            "conflict": "title_mismatch",
        }), 409
    if expected_body != current_body:
        return jsonify({
            "error": "This post body changed since you opened it. Refresh and try again.",
            "conflict": "body_mismatch",
        }), 409
    actor = _gi_actor(user)
    if tier == "full":
        result = _gi_admin.direct_action(
            "edit", actor, thread_id=thread_id,
            title=title if has_title else None,
            body=content if has_body else None,
            attachments=atts if has_body else None,
            prev_title=current.get("title") if has_title else None,
            prev_body=current.get("body") if has_body else None,
        )
        return jsonify(result), 200 if not result.get("error") else _gi_result_http_status(result, 502)
    # Snapshot the current post so reviewers can see what the request changes
    prev_title = current.get("title")
    prev_body = current.get("body")
    queued = []
    if has_title:
        queued.append(_gi_admin.submit_request(
            "edit_title", thread_id=thread_id, title=title, prev_title=prev_title,
            requester_id=user.get("id", ""), requester_name=actor,
        ))
    if has_body:
        queued.append(_gi_admin.submit_request(
            "edit_body", thread_id=thread_id, body=content, attachments=atts,
            prev_body=prev_body,
            requester_id=user.get("id", ""), requester_name=actor,
        ))
    return jsonify({"ok": True, "queued": True, "requests": queued}), 202


@app.route("/api/admin/guild-info/posts/<thread_id>", methods=["DELETE"])
@rate_limit(10)
def guild_info_delete_post(thread_id):
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    # Always require at least title snapshot so stale deletes are blocked server-side.
    if "expected_title" not in body:
        return jsonify({"error": "Missing expected post snapshot. Refresh and try again."}), 400
    expected_title = _gi_norm_text(body.get("expected_title"))
    has_expected_body = "expected_body" in body
    expected_body = _gi_norm_text(body.get("expected_body")) if has_expected_body else None
    current = _gi_admin.get_post(thread_id)
    if current.get("error"):
        status = _gi_result_http_status(current, 502)
        if status == 404:
            return jsonify({"error": "Post not found", "status": 404}), 404
        return jsonify(current), status
    current_title = _gi_norm_text(current.get("title"))
    current_body = _gi_norm_text(current.get("body"))
    if expected_title != current_title:
        return jsonify({
            "error": "This post title changed since you opened it. Refresh and try again.",
            "conflict": "title_mismatch",
        }), 409
    if has_expected_body and expected_body != current_body:
        return jsonify({
            "error": "This post body changed since you opened it. Refresh and try again.",
            "conflict": "body_mismatch",
        }), 409
    actor = _gi_actor(user)
    if tier == "full":
        result = _gi_admin.direct_action(
            "delete", actor, thread_id=thread_id,
            title=current.get("title"), prev_body=current.get("body"),
        )
        return jsonify(result), 200 if not result.get("error") else _gi_result_http_status(result, 502)
    # Deletion is the one action still allowed while a change is pending
    if _gi_admin.thread_has_pending_delete(thread_id):
        return jsonify({"error": "A deletion of this post is already pending approval."}), 409
    req = _gi_admin.submit_request(
        "delete", thread_id=thread_id,
        prev_title=current.get("title"), prev_body=current.get("body"),
        requester_id=user.get("id", ""), requester_name=actor,
    )
    return jsonify({"ok": True, "queued": True, "request": req}), 202


@app.route("/api/admin/guild-info/queue")
@rate_limit(30)
def guild_info_queue():
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    if tier != "full":
        return jsonify({"error": "Approver access required"}), 403
    result = {"queue": _gi_admin.get_queue()}
    # Privilege requests are visible only to Emperor/OWNER (not plain admins)
    if _gi_can_approve_privilege(user):
        result["privilege_requests"] = _gi_admin.get_privilege_queue()
    return jsonify(result)


@app.route("/api/admin/guild-info/queue/<request_id>/approve", methods=["POST"])
@rate_limit(10)
def guild_info_queue_approve(request_id):
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    if tier != "full":
        return jsonify({"error": "Approver access required"}), 403
    body = request.get_json(silent=True) or {}
    edited_title = body.get("title")  # None -> keep stored title
    edited_body = _gi_body_from_request(body) if ("body" in body or isinstance(body.get("segments"), list)) else None
    edited_atts = _gi_attachments_from_request(body) if isinstance(body.get("segments"), list) else None
    result = _gi_admin.approve_request(
        request_id, _gi_actor(user),
        edited_title=edited_title, edited_body=edited_body,
        edited_attachments=edited_atts,
    )
    return jsonify(result), 200 if result.get("ok") else 400


@app.route("/api/admin/guild-info/queue/<request_id>/deny", methods=["POST"])
@rate_limit(10)
def guild_info_queue_deny(request_id):
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    if tier != "full":
        return jsonify({"error": "Approver access required"}), 403
    body = request.get_json(silent=True) or {}
    reason = (body.get("reason") or "").strip()[:500]
    if not reason:
        return jsonify({"error": "Reason is required"}), 400
    result = _gi_admin.deny_request(request_id, _gi_actor(user), reason)
    if not result.get("ok"):
        return jsonify(result), 400
    return jsonify({"ok": True, "request_id": request_id}), 200


@app.route("/api/admin/guild-info/privilege-requests/<request_id>/approve", methods=["POST"])
@rate_limit(10)
def guild_info_privilege_approve(request_id):
    """Approve a Guild Info privilege request (Emperor / OWNER only)."""
    user, err = _require_login()
    if err:
        return err
    if not _gi_can_approve_privilege(user):
        return jsonify({"error": "Only Emperor or the owner can approve privilege requests"}), 403
    result = _gi_admin.approve_privilege_request(request_id, _gi_actor(user))
    if not result.get("ok"):
        return jsonify(result), 400
    return jsonify({"ok": True, "request_id": request_id}), 200


@app.route("/api/admin/guild-info/privilege-requests/<request_id>/deny", methods=["POST"])
@rate_limit(10)
def guild_info_privilege_deny(request_id):
    """Deny a Guild Info privilege request (Emperor / OWNER only)."""
    user, err = _require_login()
    if err:
        return err
    if not _gi_can_approve_privilege(user):
        return jsonify({"error": "Only Emperor or the owner can deny privilege requests"}), 403
    result = _gi_admin.deny_privilege_request(request_id, _gi_actor(user))
    if not result.get("ok"):
        return jsonify(result), 400
    return jsonify({"ok": True, "request_id": request_id}), 200


@app.route("/api/admin/guild-info/logs")
@rate_limit(30)
def guild_info_logs():
    user, tier, err = _require_guild_info_admin()
    if err:
        return err
    try:
        page = int(request.args.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(request.args.get("per_page", 50))
    except (TypeError, ValueError):
        per_page = 50
    return jsonify(_gi_admin.get_logs(page=page, per_page=per_page))


# analytics beacon
#
# Everything reaching these two endpoints is attacker-controlled. The token
# proves the caller loaded a real page, the allow-list in analytics.py bounds
# what can be stored, and the server derives the timestamp, page, panel, user
# and IP hash instead of believing the payload. Nothing here feeds the ban
# system: a burst of real traffic must never ban a real visitor.

_TRACK_MAX_EVENTS = 20
_TRACK_MAX_ERRORS = 10
_TRACK_TOKEN_TTL = 1800
_TRACK_SESSION_CALLS = 60
_TRACK_SESSION_PERIOD = 60.0
_SAME_SITE_VALUES = ("same-origin", "same-site", "none")
_SEARCH_HOST_MARKERS = (
    "google.", "bing.", "duckduckgo.", "ecosia.", "search.brave.", "yandex.",
)
_SOCIAL_HOST_MARKERS = (
    "discord.", "twitter.", "x.com", "facebook.", "reddit.", "t.co", "bsky.",
)


def _track_origin_error():
    """Reject beacons that did not come from our own pages.

    Sec-Fetch-Site is the reliable signal where the browser sends it; the
    Origin/Referer comparison is the fallback. Either way a cross-site caller
    never gets past here.
    """
    site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site:
        if site in _SAME_SITE_VALUES:
            return None
        return jsonify({"error": "Cross-origin beacon rejected"}), 403
    origin = (request.headers.get("Origin") or request.headers.get("Referer") or "").strip()
    if not origin:
        return jsonify({"error": "Missing origin"}), 403
    try:
        host = (_urlparse(origin).netloc or "").lower()
    except ValueError:
        return jsonify({"error": "Invalid origin"}), 403
    if host and host == (request.host or "").lower():
        return None
    return jsonify({"error": "Cross-origin beacon rejected"}), 403


def _track_clean_path(value):
    """Accept only something that looks like one of our own page paths."""
    if not isinstance(value, str):
        return None
    path = value.strip()
    if not path.startswith("/") or ".." in path or "//" in path[1:]:
        return None
    return (path[:200] or "/")


def _track_page_path(claimed=None):
    """The page the beacon came from.

    A same-origin Referer is the one thing the client cannot fake, so it wins.
    The claimed path is only a fallback, and is taken solely if it looks like
    one of ours.
    """
    referer = (request.headers.get("Referer") or "").strip()
    if referer:
        try:
            parsed = _urlparse(referer)
        except ValueError:
            parsed = None
        if parsed is not None and (parsed.netloc or "").lower() == (request.host or "").lower():
            return _track_clean_path(parsed.path)
    return _track_clean_path(claimed)


def _track_panel_from_path(path):
    """Derive the panel id from a /panel/<section>/<page> path."""
    if not path:
        return None
    parts = path.strip("/").split("/")
    if len(parts) >= 3 and parts[0] == "panel":
        return (parts[1] + "/" + parts[2])[:40]
    return None


def _track_source():
    """Coarse traffic source, derived from the referring host."""
    referer = (request.headers.get("Referer") or "").strip()
    if not referer:
        return "direct"
    try:
        host = (_urlparse(referer).netloc or "").lower()
    except ValueError:
        return "direct"
    if not host:
        return "direct"
    if host == (request.host or "").lower():
        return "internal"
    if any(marker in host for marker in _SEARCH_HOST_MARKERS):
        return "search"
    if any(marker in host for marker in _SOCIAL_HOST_MARKERS):
        return "social"
    return "external"


def _track_referrer_host():
    """The referring host, or None. Capped on the way into the table."""
    referer = (request.headers.get("Referer") or "").strip()
    if not referer:
        return None
    try:
        host = (_urlparse(referer).netloc or "").lower()
    except ValueError:
        return None
    return host or None


@app.route("/api/track/token")
@rate_limit(30, 60)
def track_token():
    """Mint a short-lived beacon token bound to this visitor's session."""
    if _analytics is None:
        return jsonify({"error": "Analytics unavailable"}), 503
    origin_error = _track_origin_error()
    if origin_error:
        return origin_error
    sid, fresh = _analytics.ensure_session_cookie(
        request.cookies.get(_analytics.SESSION_COOKIE)
    )
    response = jsonify({
        "token": _analytics.issue_track_token(_analytics.hash_session(sid)),
        "expires_in": _TRACK_TOKEN_TTL,
        "max_events": _TRACK_MAX_EVENTS,
        "max_errors": _TRACK_MAX_ERRORS,
    })
    if fresh:
        _analytics.set_session_cookie(response, fresh, secure=not DEV_MODE)
    return response


@app.route("/api/track", methods=["POST"])
@rate_limit(120, 60)
def track_events():
    """Accept one batch of client events.

    Order matters: origin, then token, then rate limit, then allow-list.
    Nothing is stored until all four have passed, and anything that fails is
    counted as a rejection instead.
    """
    if _analytics is None:
        return jsonify({"error": "Analytics unavailable"}), 503
    origin_error = _track_origin_error()
    if origin_error:
        _analytics.record_rejected("bad_origin")
        return origin_error

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        _analytics.record_rejected("bad_body")
        return jsonify({"error": "Invalid request body"}), 400

    sid, fresh = _analytics.ensure_session_cookie(
        request.cookies.get(_analytics.SESSION_COOKIE)
    )
    session_hash = _analytics.hash_session(sid)
    if not _analytics.verify_track_token(body.get("token"), session_hash):
        _analytics.record_rejected("bad_token")
        return jsonify({"error": "Invalid or expired token"}), 403
    if not _analytics.session_rate_ok(session_hash, _TRACK_SESSION_CALLS, _TRACK_SESSION_PERIOD):
        _analytics.record_rejected("session_rate")
        return jsonify({"error": "Too many batches"}), 429

    events = body.get("events") or []
    errors = body.get("errors") or []
    if not isinstance(events, list) or not isinstance(errors, list):
        _analytics.record_rejected("bad_batch")
        return jsonify({"error": "events and errors must be arrays"}), 400
    if len(events) > _TRACK_MAX_EVENTS or len(errors) > _TRACK_MAX_ERRORS:
        _analytics.record_rejected("batch_too_large")
        return jsonify({"error": "Batch too large"}), 413
    if not _analytics.session_budget_ok(session_hash, len(events) + len(errors)):
        _analytics.record_rejected("session_budget")
        return jsonify({"error": "Daily event budget reached"}), 429

    client, client_reason = _analytics.clean_client(body.get("client"))
    if client_reason:
        _analytics.record_rejected(client_reason)
        client = {}

    raw_path = _track_page_path(body.get("path"))
    user = session.get("user") or {}
    context = {
        "session_hash": session_hash,
        "user_id": user.get("id"),
        "path": _analytics.normalise_route(raw_path) if raw_path else None,
        "panel": _track_panel_from_path(raw_path),
        "referrer": _track_referrer_host(),
        "source": _track_source(),
        "device": client.get("device"),
        "os_name": client.get("os"),
        "browser": client.get("browser"),
        "locale": client.get("locale"),
        "tz_name": client.get("timezone"),
    }

    accepted = 0
    rejected = 0
    for item in events:
        if not isinstance(item, dict):
            rejected += 1
            _analytics.record_rejected("event:not_object")
            continue
        kind = item.get("kind")
        if not _analytics.is_known_kind(kind):
            rejected += 1
            _analytics.record_rejected("event:unknown_kind")
            continue
        props, prop_reason = _analytics.clean_event_props(kind, item.get("props"))
        if prop_reason:
            rejected += 1
            _analytics.record_rejected(prop_reason)
            continue
        _analytics.record_event(
            kind=kind, name=item.get("name"), props=props,
            ip=_real_ip(), **context
        )
        accepted += 1

    for item in errors:
        if not isinstance(item, dict):
            rejected += 1
            _analytics.record_rejected("error:not_object")
            continue
        if not _analytics.record_client_error(
            kind=item.get("kind"),
            message=item.get("message"),
            source=item.get("source"),
            line=item.get("line"),
            build=item.get("build"),
            path=context["path"],
            session_hash=session_hash,
        ):
            rejected += 1
            _analytics.record_rejected("error:unknown_kind")
            continue
        accepted += 1

    response = jsonify({"ok": True, "accepted": accepted, "rejected": rejected})
    if fresh:
        _analytics.set_session_cookie(response, fresh, secure=not DEV_MODE)
    return response


# error handlers

@app.errorhandler(404)
def not_found(e):
    msg = getattr(e, "description", None) or "Not found."
    return jsonify({"error": "Not found", "message": msg}), 404

@app.errorhandler(429)
def too_many_requests(e):
    msg = getattr(e, "description", None) or "Too many requests. Please try again shortly."
    return jsonify({"error": "Too many requests", "message": msg}), 429

@app.errorhandler(502)
def bad_gateway(e):
    msg = getattr(e, "description", None) or "Could not reach an upstream service."
    return jsonify({"error": "Bad gateway", "message": msg}), 502


# startup


def _publish_route_registry():
    """Hand this service's url_map to the analytics store.

    The panel derives "never called" from this rather than a hand-maintained
    list. Rules are stored in the same normalised form as the request log, so
    the two can be compared directly.
    """
    if _analytics is None:
        return
    try:
        entries = []
        for rule in app.url_map.iter_rules():
            path = str(rule.rule)
            if not path.startswith(("/api/", "/auth/")):
                continue
            if "<path:" in path:
                continue
            if path.startswith("/api/track"):
                continue
            methods = sorted(rule.methods - {"HEAD", "OPTIONS"})
            entries.append((_analytics.normalise_route(path), ",".join(methods)))
        _analytics.write_route_registry(entries)
    except Exception:
        pass


_publish_route_registry()


if __name__ == "__main__":
    _auction_worker_on = start_auction_close_worker()
    start_weekly_quest_announcement_worker()
    _mark_interrupted_application_deliveries()
    _threading.Thread(target=_application_delivery_worker, daemon=True).start()
    print()
    print("  ESI Routes Service")
    print("  \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
    print(f"  Listening on 127.0.0.1:{ROUTES_PORT}")
    print("  Auction close worker "
          + ("running (60s interval)" if _auction_worker_on else "DISABLED (dev mode)"))
    print("  Press Ctrl+C to stop")
    print()
    app.run(host="127.0.0.1", port=ROUTES_PORT, debug=False, threaded=True)
