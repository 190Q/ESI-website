"""Buyer-authorized 30-day renewals for fixed-price shop items."""

import os
import sqlite3
import sys
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from math import ceil

from config import _SHOP_DB
from shop.state import get_shop_enabled


INTERVAL = timedelta(days=30)
WARNING_WINDOW = timedelta(hours=24)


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
            checked_next_at TEXT,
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
        if "checked_next_at" not in {col[1] for col in conn.execute("PRAGMA table_info(bin_renewals)")}:
            conn.execute("BEGIN IMMEDIATE")
            if "checked_next_at" not in {col[1] for col in conn.execute("PRAGMA table_info(bin_renewals)")}:
                conn.execute("ALTER TABLE bin_renewals ADD COLUMN checked_next_at TEXT")
        conn.row_factory = sqlite3.Row
        due = conn.execute("""
            SELECT r.*, p.status FROM bin_renewals r
            LEFT JOIN bin_purchases p ON p.purchase_id = r.purchase_id
            WHERE r.next_at <= ? OR (
                r.next_at <= ? AND r.checked_next_at IS NOT r.next_at AND p.status = 'fulfilled'
            ) ORDER BY r.next_at
        """, (now.isoformat(), (now + WARNING_WINDOW).isoformat())).fetchall()

    for renewal in due:
        preview = renewal["next_at"] > now.isoformat()
        shortfall = None
        # A renewal must spend from the same linked account and build on a completed order.
        if renewal["status"] == "fulfilled" and not is_shop_banned(renewal["uuid"]):
            roles = fetch_roles(renewal["discord_id"])
            if is_guild_member(roles):
                try:
                    execute_cart_checkout(renewal["discord_id"], roles, [{
                        "item_id": renewal["item_id"],
                        "quantity": renewal["quantity"],
                        "variant_index": renewal["variant_index"],
                    }], renewal=renewal, renewal_preview=preview)
                    if not preview:
                        continue
                except InsufficientFunds as exc:
                    shortfall = exc
                except PurchaseError as exc:
                    if exc.status >= 500:
                        print(f"[SHOP] Renewal checkout failed for {renewal['item_id']}: {exc}", file=sys.stderr)
                        continue
        with closing(sqlite3.connect(_SHOP_DB, timeout=10)) as conn, conn:
            key = (renewal["discord_id"], renewal["item_id"], renewal["purchase_id"], renewal["next_at"])
            if preview:
                claimed = conn.execute("""
                    UPDATE bin_renewals SET checked_next_at = next_at
                    WHERE discord_id = ? AND item_id = ? AND purchase_id = ? AND next_at = ?
                    AND checked_next_at IS NOT next_at
                """, key).rowcount
            else:
                claimed = conn.execute("""
                    UPDATE bin_renewals SET next_at = ?
                    WHERE discord_id = ? AND item_id = ? AND purchase_id = ? AND next_at = ?
                """, (next_date(renewal["next_at"], now), *key)).rowcount
        if claimed and shortfall is not None:
            _send_low_ep_card(renewal, shortfall, now, preview)


def _send_low_ep_card(renewal, shortfall, now, preview):
    from shop.auction import _dm_card_in_background

    name = renewal["item_name"]
    if renewal["variant_name"]:
        name += f" ({renewal['variant_name']})"
    missing = shortfall.needed - shortfall.available
    fields = [("AVAILABLE", f"{shortfall.available:,} EP"), ("SHORT BY", f"{missing:,} EP")]
    if preview:
        due = datetime.fromisoformat(renewal["next_at"])
        seconds = (due - now).total_seconds()
        time_left = f"{ceil(seconds / 3600)}h" if seconds >= 3600 else f"{ceil(seconds / 60)} min"
        fields.append(("TIME LEFT", time_left))
        card_type = "renewal_low_ep"
        message = f"Earn {missing:,} more EP in the next {time_left}, or this renewal will be skipped."
    else:
        card_type = "renewal_missed"
        message = "Your balance was too low at renewal time. No EP was spent."
    _dm_card_in_background(
        renewal["discord_id"], card_type, name, shortfall.needed,
        amount_label="renewal cost", fields=fields, comment=message,
        fallback_text=f"Your EP balance is too low to auto-renew {name}. {message}",
    )


def start_renewal_worker(fetch_roles):
    def run():
        timer = threading.Event()
        while not timer.wait(60):
            try:
                process_due_renewals(fetch_roles)
            except Exception as exc:
                print(f"[SHOP] Renewal worker error: {exc}", file=sys.stderr)

    threading.Thread(target=run, name="shop-renewals", daemon=True).start()
