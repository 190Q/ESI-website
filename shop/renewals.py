"""Buyer-authorized 30-day renewals for fixed-price shop items."""

import os
import sqlite3
import sys
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

from config import _SHOP_DB
from shop.state import get_shop_enabled


INTERVAL = timedelta(days=30)


def ensure_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bin_renewals (
            discord_id TEXT NOT NULL,
            uuid TEXT NOT NULL,
            item_id TEXT NOT NULL,
            item_name TEXT NOT NULL,
            creator_id TEXT NOT NULL,
            variant_index INTEGER,
            variant_name TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            price INTEGER NOT NULL,
            purchase_id TEXT NOT NULL UNIQUE,
            next_at TEXT NOT NULL,
            PRIMARY KEY (discord_id, item_id)
        )
    """)


def next_date(due_at, now):
    due = datetime.fromisoformat(due_at)
    return (due + ((now - due) // INTERVAL + 1) * INTERVAL).isoformat()


def cancel_renewal(discord_id, item_id):
    if not os.path.isfile(_SHOP_DB):
        return
    with closing(sqlite3.connect(_SHOP_DB, timeout=10)) as conn, conn:
        ensure_table(conn)
        conn.execute("DELETE FROM bin_renewals WHERE discord_id = ? AND item_id = ?",
                     (discord_id, item_id))


def process_due_renewals(fetch_roles):
    from shop.admin import is_shop_banned
    from shop.bin import execute_cart_checkout, is_guild_member, PurchaseError
    from shop.ep_balance import InsufficientFunds

    if not os.path.isfile(_SHOP_DB) or not get_shop_enabled():
        return
    now = datetime.now(timezone.utc)
    with closing(sqlite3.connect(_SHOP_DB, timeout=10)) as conn, conn:
        ensure_table(conn)
        conn.row_factory = sqlite3.Row
        due = conn.execute("""
            SELECT r.*, p.status FROM bin_renewals r
            LEFT JOIN bin_purchases p ON p.purchase_id = r.purchase_id
            WHERE r.next_at <= ? ORDER BY r.next_at
        """, (now.isoformat(),)).fetchall()

    for renewal in due:
        # A renewal must spend from the same linked account and build on a completed order.
        if renewal["status"] == "fulfilled" and not is_shop_banned(renewal["uuid"]):
            roles = fetch_roles(renewal["discord_id"])
            if is_guild_member(roles):
                try:
                    execute_cart_checkout(renewal["discord_id"], roles, [{
                        "item_id": renewal["item_id"],
                        "quantity": renewal["quantity"],
                        "variant_index": renewal["variant_index"],
                    }], renewal=renewal)
                    continue
                except InsufficientFunds:
                    pass
                except PurchaseError as exc:
                    if exc.status >= 500:
                        print(f"[SHOP] Renewal checkout failed for {renewal['item_id']}: {exc}", file=sys.stderr)
                        continue
        with closing(sqlite3.connect(_SHOP_DB, timeout=10)) as conn, conn:
            conn.execute("""
                UPDATE bin_renewals SET next_at = ?
                WHERE discord_id = ? AND item_id = ? AND purchase_id = ? AND next_at = ?
            """, (next_date(renewal["next_at"], now), renewal["discord_id"],
                  renewal["item_id"], renewal["purchase_id"], renewal["next_at"]))


def start_renewal_worker(fetch_roles):
    def run():
        timer = threading.Event()
        while not timer.wait(60):
            try:
                process_due_renewals(fetch_roles)
            except Exception as exc:
                print(f"[SHOP] Renewal worker error: {exc}", file=sys.stderr)

    threading.Thread(target=run, name="shop-renewals", daemon=True).start()
