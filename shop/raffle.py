import os
import random
import sqlite3
import uuid
from datetime import datetime, timezone

from config import _SHOP_DB


def ensure_raffle_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS raffle_rounds (
            cycle_id INTEGER NOT NULL,
            item_id TEXT NOT NULL,
            item_name TEXT NOT NULL,
            winner_count INTEGER NOT NULL,
            ends_at TEXT NOT NULL,
            drawn_at TEXT,
            PRIMARY KEY (cycle_id, item_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS raffle_entries (
            purchase_id TEXT PRIMARY KEY,
            cycle_id INTEGER NOT NULL,
            item_id TEXT NOT NULL,
            variant_label TEXT NOT NULL DEFAULT ''
        )
    """)
    try:
        conn.execute("SELECT variant_label FROM raffle_entries LIMIT 0")
    except sqlite3.OperationalError:
        conn.execute("ALTER TABLE raffle_entries ADD COLUMN variant_label TEXT NOT NULL DEFAULT ''")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS raffle_winners (
            cycle_id INTEGER NOT NULL,
            item_id TEXT NOT NULL,
            uuid TEXT NOT NULL,
            username TEXT NOT NULL,
            prize_purchase_id TEXT NOT NULL,
            PRIMARY KEY (cycle_id, item_id, uuid)
        )
    """)


def record_entry(conn: sqlite3.Connection, item: dict, purchase_id: str, now: datetime,
                 variant: dict | None = None) -> None:
    from shop.bin import _get_cycle_bounds, _get_cycle_id

    cycle_id = _get_cycle_id(now)
    _, ends_at = _get_cycle_bounds(cycle_id)
    ensure_raffle_tables(conn)
    conn.execute(
        "INSERT OR IGNORE INTO raffle_rounds "
        "(cycle_id, item_id, item_name, winner_count, ends_at) VALUES (?, ?, ?, ?, ?)",
        (cycle_id, item["id"], item.get("name") or item["id"],
         max(1, int(item.get("winner_count") or 1)), ends_at.isoformat()),
    )
    round_row = conn.execute(
        "SELECT winner_count, drawn_at FROM raffle_rounds WHERE cycle_id = ? AND item_id = ?",
        (cycle_id, item["id"]),
    ).fetchone()
    if round_row[1] or round_row[0] != max(1, int(item.get("winner_count") or 1)):
        raise ValueError("Raffle settings changed; refresh the shop")
    conn.execute(
        "INSERT INTO raffle_entries (purchase_id, cycle_id, item_id, variant_label) VALUES (?, ?, ?, ?)",
        (purchase_id, cycle_id, item["id"], (variant or {}).get("label") or ""),
    )


def purchase_kind(conn: sqlite3.Connection, purchase_id: str) -> tuple[str | None, str | None]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'raffle_entries'"
    ).fetchone()
    if not exists:
        return None, None
    row = conn.execute(
        "SELECT r.ends_at FROM raffle_entries e JOIN raffle_rounds r "
        "ON r.cycle_id = e.cycle_id AND r.item_id = e.item_id WHERE e.purchase_id = ?",
        (purchase_id,),
    ).fetchone()
    if row:
        return "entry", row[0]
    row = conn.execute(
        "SELECT 1 FROM raffle_winners WHERE prize_purchase_id = ?", (purchase_id,),
    ).fetchone()
    return ("prize", None) if row else (None, None)


def draw_due_raffles(now: datetime | None = None) -> None:
    if not os.path.isfile(_SHOP_DB):
        return
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN IMMEDIATE")
        ensure_raffle_tables(conn)
        rounds = conn.execute(
            "SELECT * FROM raffle_rounds WHERE drawn_at IS NULL AND ends_at <= ? "
            "ORDER BY cycle_id, item_id", (now_iso,),
        ).fetchall()
        rng = random.SystemRandom()
        for raffle in rounds:
            entries = [dict(row) for row in conn.execute(
                "SELECT p.uuid, p.username, p.quantity, p.variant_name, p.fulfillment_note "
                "FROM raffle_entries e JOIN bin_purchases p ON p.purchase_id = e.purchase_id "
                "WHERE e.cycle_id = ? AND e.item_id = ? AND p.status = 'fulfilled' "
                "AND p.quantity > 0 ORDER BY p.purchase_id",
                (raffle["cycle_id"], raffle["item_id"]),
            ).fetchall()]
            for _ in range(min(raffle["winner_count"], len({e["uuid"] for e in entries}))):
                ticket = rng.randrange(sum(e["quantity"] for e in entries))
                for entry in entries:
                    ticket -= entry["quantity"]
                    if ticket < 0:
                        break
                prize_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO bin_purchases "
                    "(purchase_id, item_id, uuid, username, ep_spent, clean_ep_spent, "
                    "dirty_ep_spent, status, fulfillment_note, purchased_at, resolved_at, quantity, variant_name) "
                    "VALUES (?, ?, ?, ?, 0, 0, 0, 'pending', ?, ?, NULL, 1, ?)",
                    (prize_id, raffle["item_id"], entry["uuid"], entry["username"],
                     entry["fulfillment_note"], now_iso, entry["variant_name"] or ""),
                )
                conn.execute(
                    "INSERT INTO raffle_winners "
                    "(cycle_id, item_id, uuid, username, prize_purchase_id) VALUES (?, ?, ?, ?, ?)",
                    (raffle["cycle_id"], raffle["item_id"], entry["uuid"], entry["username"] or "", prize_id),
                )
                entries = [e for e in entries if e["uuid"] != entry["uuid"]]
            conn.execute(
                "UPDATE raffle_rounds SET drawn_at = ? WHERE cycle_id = ? AND item_id = ?",
                (now_iso, raffle["cycle_id"], raffle["item_id"]),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_cycle_winners(cycle_id: int, db_path: str | None = None) -> list[dict]:
    db_path = db_path or _SHOP_DB
    if not os.path.isfile(db_path):
        return []
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'raffle_rounds'"
        ).fetchone():
            return []
        pending = conn.execute(
            "SELECT 1 FROM raffle_rounds WHERE cycle_id = ? AND drawn_at IS NULL LIMIT 1",
            (cycle_id,),
        ).fetchone()
        if pending:
            raise RuntimeError("Raffle results are not ready yet")
        rows = conn.execute(
            "SELECT r.item_id, r.item_name, w.uuid, w.username "
            "FROM raffle_winners w JOIN raffle_rounds r "
            "ON r.cycle_id = w.cycle_id AND r.item_id = w.item_id "
            "WHERE w.cycle_id = ? ORDER BY r.item_name COLLATE NOCASE, w.username COLLATE NOCASE",
            (cycle_id,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()
