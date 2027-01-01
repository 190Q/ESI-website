"""Quest board SQLite helpers."""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from config import _QUESTS_DB

_lock = threading.Lock()
_init_done = False


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(_QUESTS_DB), exist_ok=True)
    conn = sqlite3.connect(_QUESTS_DB, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def ensure_schema() -> None:
    global _init_done
    if _init_done and os.path.isfile(_QUESTS_DB):
        return
    with _lock:
        if _init_done and os.path.isfile(_QUESTS_DB):
            return
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS quests (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    cadence TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '[]',
                    visible_to_ranks TEXT,
                    joined_from TEXT,
                    joined_to TEXT,
                    verification TEXT NOT NULL,
                    metric_key TEXT,
                    metric_target INTEGER,
                    starts_at TEXT,
                    ends_at TEXT,
                    once_only INTEGER NOT NULL DEFAULT 0,
                    base_ep INTEGER NOT NULL DEFAULT 40,
                    le_amount INTEGER NOT NULL DEFAULT 4,
                    ep_per_le INTEGER NOT NULL DEFAULT 15,
                    quest_points INTEGER NOT NULL DEFAULT 1,
                    allow_ep_alternative INTEGER NOT NULL DEFAULT 1,
                    image_url TEXT,
                    status TEXT NOT NULL DEFAULT 'draft',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_by TEXT NOT NULL DEFAULT '',
                    updated_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS claims (
                    id TEXT PRIMARY KEY,
                    quest_id TEXT NOT NULL,
                    discord_id TEXT NOT NULL,
                    uuid TEXT NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    reward_choice TEXT NOT NULL,
                    status TEXT NOT NULL,
                    proof_url TEXT,
                    proof_files TEXT,
                    proof_note TEXT,
                    progress_start INTEGER,
                    progress_end INTEGER,
                    progress_delta INTEGER,
                    progress_metric_key TEXT,
                    progress_target INTEGER,
                    progress_started_at TEXT,
                    base_ep INTEGER NOT NULL,
                    le_amount INTEGER NOT NULL,
                    ep_per_le INTEGER NOT NULL,
                    converted_ep INTEGER NOT NULL DEFAULT 0,
                    quest_points INTEGER NOT NULL DEFAULT 1,
                    quest_title TEXT NOT NULL DEFAULT '',
                    quest_cadence TEXT NOT NULL DEFAULT '',
                    quest_ends_at TEXT,
                    is_override INTEGER NOT NULL DEFAULT 0,
                    override_note TEXT,
                    rejection_reason TEXT,
                    reward_error TEXT,
                    reviewed_by TEXT,
                    reviewed_at TEXT,
                    rewarded_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(quest_id) REFERENCES quests(id)
                );

                CREATE TABLE IF NOT EXISTS le_tickets (
                    id TEXT PRIMARY KEY,
                    claim_id TEXT NOT NULL UNIQUE,
                    quest_id TEXT NOT NULL,
                    discord_id TEXT NOT NULL,
                    uuid TEXT NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    le_amount INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    note TEXT,
                    paid_by TEXT,
                    paid_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(claim_id) REFERENCES claims(id)
                );

                CREATE TABLE IF NOT EXISTS quest_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_id TEXT,
                    details TEXT
                );

                CREATE TABLE IF NOT EXISTS quest_access (
                    discord_id TEXT PRIMARY KEY,
                    approved_level INTEGER NOT NULL DEFAULT 0,
                    override_level INTEGER,
                    board_banned INTEGER NOT NULL DEFAULT 0,
                    admin_banned INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS quest_approvals (
                    id TEXT PRIMARY KEY,
                    discord_id TEXT NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    requested_level INTEGER NOT NULL,
                    previous_level INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    resolved_by TEXT,
                    rejection_reason TEXT
                );

                CREATE TABLE IF NOT EXISTS quest_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_quests_status ON quests(status);
                CREATE INDEX IF NOT EXISTS idx_quests_cadence ON quests(cadence);
                CREATE INDEX IF NOT EXISTS idx_claims_quest ON claims(quest_id);
                CREATE INDEX IF NOT EXISTS idx_claims_discord ON claims(discord_id);
                CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(status);
                CREATE INDEX IF NOT EXISTS idx_le_status ON le_tickets(status);
                CREATE INDEX IF NOT EXISTS idx_qlog_ts ON quest_logs(timestamp);
                CREATE INDEX IF NOT EXISTS idx_qlog_target ON quest_logs(target_id, id);
                CREATE INDEX IF NOT EXISTS idx_quest_approvals_status ON quest_approvals(status, discord_id);
                CREATE INDEX IF NOT EXISTS idx_quest_approvals_discord ON quest_approvals(discord_id);
                """
            )
            quest_columns = {row[1] for row in conn.execute("PRAGMA table_info(quests)").fetchall()}
            for column in ("visible_to_ranks", "joined_from", "joined_to"):
                if column not in quest_columns:
                    conn.execute(f"ALTER TABLE quests ADD COLUMN {column} TEXT")
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(claims)").fetchall()
            }
            if "reward_error" not in columns:
                conn.execute("ALTER TABLE claims ADD COLUMN reward_error TEXT")
            for column, kind in (
                ("proof_files", "TEXT"),
                ("progress_metric_key", "TEXT"),
                ("progress_target", "INTEGER"),
                ("progress_started_at", "TEXT"),
            ):
                if column not in columns:
                    conn.execute(f"ALTER TABLE claims ADD COLUMN {column} {kind}")
            approval_columns = {row[1] for row in conn.execute("PRAGMA table_info(quest_approvals)")}
            if "rejection_reason" not in approval_columns:
                conn.execute("ALTER TABLE quest_approvals ADD COLUMN rejection_reason TEXT")
            conn.commit()
        finally:
            conn.close()
        _init_done = True


@contextmanager
def db_conn(*, write: bool = False):
    ensure_schema()
    conn = _connect()
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.commit()
    except Exception:
        if write:
            conn.rollback()
        raise
    finally:
        conn.close()


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}
