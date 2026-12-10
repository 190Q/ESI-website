import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing

from config import _WEBSITE_DATA_DIR

_API_KEY_DB = os.path.join(_WEBSITE_DATA_DIR, "databases", "shop_api_keys.db")
KEY_PREFIX = "esi_shop_"
_KEY_RE = re.compile(r"^esi_shop_([0-9a-f]{16})\.([A-Za-z0-9_-]{43})$")
DEFAULT_RATE = 20
GLOBAL_RATE = 300
SHOP_KEY_ROUTES = frozenset({
    ("GET", "/api/shop/state"),
    ("GET", "/api/shop/bin"),
    ("POST", "/api/shop/bin/purchase"),
    ("POST", "/api/shop/bin/cart/checkout"),
    ("GET", "/api/shop/cart"),
    ("PUT", "/api/shop/cart"),
    ("GET", "/api/shop/auctions"),
    ("POST", "/api/shop/auctions/bid"),
    ("POST", "/api/shop/donate"),
    ("GET", "/api/shop/donations"),
    ("GET", "/api/shop/orders"),
    ("POST", "/api/shop/orders/refund"),
    ("GET", "/api/me/ep-balance"),
    ("GET", "/api/me/shop-stats"),
})
SHOP_KEY_PATHS = frozenset(path for _, path in SHOP_KEY_ROUTES)


def is_key_request(path, authorization):
    scheme, _, token = (authorization or "").partition(" ")
    return scheme.lower() == "bearer" and (
        path in SHOP_KEY_PATHS or token.strip().startswith(KEY_PREFIX)
    )


def _connect():
    conn = sqlite3.connect(_API_KEY_DB, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def initialise():
    os.makedirs(os.path.dirname(_API_KEY_DB), mode=0o700, exist_ok=True)
    with closing(_connect()) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS api_keys (
                id TEXT PRIMARY KEY,
                token_hash BLOB NOT NULL,
                discord_id TEXT NOT NULL,
                label TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                suspended_until INTEGER,
                revoked_at INTEGER,
                rate_limit INTEGER,
                window INTEGER NOT NULL DEFAULT 0,
                requests INTEGER NOT NULL DEFAULT 0,
                last_used_at INTEGER
            );
            CREATE TABLE IF NOT EXISTS api_key_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                default_rate INTEGER NOT NULL,
                global_rate INTEGER NOT NULL,
                window INTEGER NOT NULL DEFAULT 0,
                requests INTEGER NOT NULL DEFAULT 0
            );
        """)
        conn.execute(
            "INSERT OR IGNORE INTO api_key_settings (id, default_rate, global_rate) VALUES (1, ?, ?)",
            (DEFAULT_RATE, GLOBAL_RATE),
        )
        conn.commit()
    if os.name != "nt":
        os.chmod(_API_KEY_DB, 0o600)


def create_key(discord_id, label, expires_at, rate_limit=None):
    discord_id = str(discord_id)
    if not re.fullmatch(r"[0-9]{5,20}", discord_id):
        raise ValueError("Discord ID must contain 5 to 20 digits")
    if not isinstance(label, str) or len(label) > 80 or not label.isprintable() and label:
        raise ValueError("Label must be printable and at most 80 characters")
    if expires_at <= int(time.time()):
        raise ValueError("Expiry must be in the future")
    _validate_rate(rate_limit)
    initialise()
    key_id = secrets.token_hex(8)
    token = f"{KEY_PREFIX}{key_id}.{secrets.token_urlsafe(32)}"
    digest = hashlib.sha256(token.encode("ascii")).digest()
    with closing(_connect()) as conn:
        conn.execute(
            "INSERT INTO api_keys (id, token_hash, discord_id, label, created_at, expires_at, rate_limit) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (key_id, digest, discord_id, label, int(time.time()), expires_at, rate_limit),
        )
        conn.commit()
    return key_id, token


def _validate_rate(rate):
    if rate is not None and (not isinstance(rate, int) or isinstance(rate, bool) or not 1 <= rate <= 2000):
        raise ValueError("Rate must be between 1 and 2000 requests per minute")


def list_keys():
    initialise()
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT id, discord_id, label, created_at, expires_at, suspended_until, "
            "revoked_at, rate_limit, last_used_at FROM api_keys ORDER BY created_at, id"
        ).fetchall()
        settings = conn.execute(
            "SELECT default_rate, global_rate FROM api_key_settings WHERE id = 1"
        ).fetchone()
    return {"settings": dict(settings), "keys": [dict(row) for row in rows]}


def list_user_keys(discord_id):
    if not os.path.isfile(_API_KEY_DB):
        return []
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT id, discord_id, label, created_at, expires_at, suspended_until, "
            "revoked_at, rate_limit, last_used_at FROM api_keys WHERE discord_id = ?",
            (discord_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def delete_user_keys(discord_id):
    if not os.path.isfile(_API_KEY_DB):
        return 0
    with closing(_connect()) as conn:
        deleted = conn.execute("DELETE FROM api_keys WHERE discord_id = ?", (discord_id,)).rowcount
        conn.commit()
        return deleted


def delete_key(key_id):
    if not os.path.isfile(_API_KEY_DB):
        return False
    with closing(_connect()) as conn:
        deleted = conn.execute("DELETE FROM api_keys WHERE id = ?", (key_id,)).rowcount
        conn.commit()
        return deleted == 1


def update_key(key_id, *, rate_limit=..., suspended_until=..., expires_at=..., revoke=False):
    updates = {}
    if rate_limit is not ...:
        _validate_rate(rate_limit)
        updates["rate_limit"] = rate_limit
    if suspended_until is not ...:
        updates["suspended_until"] = suspended_until
    if expires_at is not ...:
        if expires_at <= int(time.time()):
            raise ValueError("Expiry must be in the future")
        updates["expires_at"] = expires_at
    if revoke:
        updates["revoked_at"] = int(time.time())
    if not updates:
        raise ValueError("No changes specified")
    initialise()
    with closing(_connect()) as conn:
        fields = ", ".join(f"{field} = ?" for field in updates)
        cur = conn.execute(
            f"UPDATE api_keys SET {fields} WHERE id = ? AND revoked_at IS NULL",
            (*updates.values(), key_id),
        )
        conn.commit()
        return cur.rowcount == 1


def set_limits(*, default_rate=None, global_rate=None):
    if default_rate is None and global_rate is None:
        raise ValueError("At least one rate is required")
    _validate_rate(default_rate)
    _validate_rate(global_rate)
    initialise()
    with closing(_connect()) as conn:
        conn.execute(
            "UPDATE api_key_settings SET default_rate = COALESCE(?, default_rate), "
            "global_rate = COALESCE(?, global_rate) WHERE id = 1",
            (default_rate, global_rate),
        )
        conn.commit()


def authenticate(token, now=None):
    """Return (Discord ID, retry seconds); invalid keys return (None, 0)."""
    if not isinstance(token, str) or not _KEY_RE.fullmatch(token):
        return None, 0
    if not os.path.isfile(_API_KEY_DB):
        return None, 0
    now = int(time.time() if now is None else now)
    window = now // 60
    key_id = _KEY_RE.fullmatch(token).group(1)
    digest = hashlib.sha256(token.encode("ascii")).digest()
    with closing(_connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
        if not row or not hmac.compare_digest(row["token_hash"], digest):
            return None, 0
        if row["revoked_at"] is not None or row["expires_at"] <= now:
            return None, 0
        if row["suspended_until"] is not None and row["suspended_until"] > now:
            return None, 0
        settings = conn.execute("SELECT * FROM api_key_settings WHERE id = 1").fetchone()
        if settings is None:
            raise sqlite3.DatabaseError("API key settings missing")
        key_count = row["requests"] if row["window"] == window else 0
        global_count = settings["requests"] if settings["window"] == window else 0
        key_limit = row["rate_limit"] if row["rate_limit"] is not None else settings["default_rate"]
        if key_count >= key_limit or global_count >= settings["global_rate"]:
            return None, 60 - now % 60
        conn.execute(
            "UPDATE api_keys SET window = ?, requests = ?, last_used_at = ? WHERE id = ?",
            (window, key_count + 1, now, key_id),
        )
        conn.execute(
            "UPDATE api_key_settings SET window = ?, requests = ? WHERE id = 1",
            (window, global_count + 1),
        )
        conn.commit()
        return row["discord_id"], 0
