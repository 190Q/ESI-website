import json
import os
import sqlite3
import sys
import threading
import time as _time
import uuid as _uuid_mod
from datetime import datetime as _dt, timezone as _tz, timedelta as _td

from config import _SHOP_DB, _POINTS_DB, _SHOP_ITEMS_JSON, _USERNAME_MATCHES_JSON, _get_latest_api_db, _load_json_file as _cfg_load_json
from shop.items import get_items, reload as _reload_items
from shop.auction import (
    _resolve_discord_id_for_uuid, _dm_card_in_background, _sync_auction_winners,
)


_now = lambda: _dt.now(_tz.utc)
_now_iso = lambda: _now().isoformat()


def _ensure_admin_log_table(conn: sqlite3.Connection) -> None:
    """Create shop_admin_log if it doesn't exist yet (idempotent)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS shop_admin_log (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT    NOT NULL,
            actor     TEXT    NOT NULL,
            action    TEXT    NOT NULL,
            target_id TEXT,
            details   TEXT
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sal_timestamp ON shop_admin_log (timestamp)"
    )

def _log_admin_action(
    actor: str,
    action: str,
    target_id: str | None = None,
    details: dict | None = None,
) -> None:
    """Insert a row into shop_admin_log. Silently ignores errors."""
    if not os.path.isfile(_SHOP_DB):
        return
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_admin_log_table(conn)
        conn.execute(
            "INSERT INTO shop_admin_log (timestamp, actor, action, target_id, details)"
            " VALUES (?, ?, ?, ?, ?)",
            (_now_iso(), actor, action, target_id,
             json.dumps(details, ensure_ascii=False) if details else None),
        )
        conn.commit()
        conn.close()
    except Exception:  # pragma: no cover
        pass

_USERS_CACHE_TTL: float    = 60.0   # seconds
_users_cache_lock          = threading.Lock()
_users_cache: dict         = {"data": None, "ts": 0.0}

def _load_current_guild_members(*, require_guild_prefix: bool = False) -> tuple[set[str], set[str]]:
    """Return (uuid_set, username_set) for current ESI guild members."""
    latest_db = _get_latest_api_db()
    if not latest_db:
        return set(), set()
    conn = None
    try:
        conn = sqlite3.connect(latest_db, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT username, uuid FROM player_stats "
                "WHERE UPPER(COALESCE(guild_prefix, '')) = 'ESI'"
            ).fetchall()
        except sqlite3.OperationalError:
            if require_guild_prefix:
                return set(), set()
            # Older snapshots may not have guild_prefix; fall back to all rows.
            rows = conn.execute(
                "SELECT username, uuid FROM player_stats"
            ).fetchall()
    except sqlite3.Error:
        return set(), set()
    finally:
        if conn is not None:
            conn.close()

    member_uuids: set[str] = set()
    member_usernames: set[str] = set()
    for row in rows:
        uid = (row["uuid"] or "").strip().lower()
        uname = (row["username"] or "").strip().lower()
        if uid:
            member_uuids.add(uid)
        if uname:
            member_usernames.add(uname)
    return member_uuids, member_usernames


def _load_player_identity_maps(*, guild_only: bool = True) -> tuple[dict, dict, dict, dict]:
    uuid_to_discord: dict = {}
    uuid_to_username: dict = {}
    uuid_to_latest_username: dict = {}
    uuid_aliases: dict = {}
    try:
        matches = _cfg_load_json(_USERNAME_MATCHES_JSON) or {}
        for did, entry in matches.items():
            if isinstance(entry, dict):
                u = entry.get("uuid")
                if u:
                    u_norm = u.strip().lower()
                    uuid_to_discord[u] = did
                    uuid_to_discord[u_norm] = did
                    uname = entry.get("username")
                    if uname:
                        uuid_to_username[u] = uname
                        uuid_to_username[u_norm] = uname
                        uuid_aliases.setdefault(u_norm, set()).add(uname)
    except Exception:
        pass

    latest_db = _get_latest_api_db()
    if latest_db:
        conn = None
        try:
            conn = sqlite3.connect(latest_db, timeout=5)
            query = "SELECT uuid, username FROM player_stats"
            if guild_only:
                query += " WHERE UPPER(COALESCE(guild_prefix, '')) = 'ESI'"
            for uuid, username in conn.execute(query).fetchall():
                if uuid and username:
                    u_norm = uuid.strip().lower()
                    uuid_to_latest_username[u_norm] = username
                    uuid_aliases.setdefault(u_norm, set()).add(username)
        except Exception:
            pass
        finally:
            if conn is not None:
                conn.close()

    if os.path.isfile(_POINTS_DB):
        conn = None
        try:
            conn = sqlite3.connect(_POINTS_DB, timeout=5)
            for uuid, username in conn.execute(
                "SELECT DISTINCT uuid, username FROM esi_points WHERE uuid IS NOT NULL"
            ).fetchall():
                if uuid and username:
                    uuid_aliases.setdefault(uuid.strip().lower(), set()).add(username)
        except Exception:
            pass
        finally:
            if conn is not None:
                conn.close()
    return uuid_to_discord, uuid_to_username, uuid_to_latest_username, uuid_aliases


def _invalidate_users_cache() -> None:
    """Force the next admin_get_users() call to recompute."""
    with _users_cache_lock:
        _users_cache["ts"] = 0.0


def _clear_item_cooldowns(item_id: str) -> None:
    """Delete all cooldown records for item_id.

    Called when the item's cooldown config changes so no user is retroactively
    locked out (added cooldown) or carries a stale lock (removed cooldown).
    """
    if not os.path.isfile(_SHOP_DB):
        return
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("DELETE FROM cooldowns WHERE item_id = ?", (item_id,))
        conn.commit()
        conn.close()
    except sqlite3.Error:
        pass


def _evict_item_from_carts(item_id: str) -> None:
    """Remove item_id from every saved cart so users can't check out stale data."""
    if not os.path.isfile(_SHOP_DB):
        return
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("DELETE FROM cart_items WHERE item_id = ?", (item_id,))
        conn.commit()
        conn.close()
    except sqlite3.Error:
        pass


def admin_list_items() -> list:
    """Return ALL items (including inactive), merged with overrides."""
    _reload_items()
    return get_items(tags=None) or []   # tags=None -> no visibility filter

def admin_list_all_items_unfiltered() -> list:
    """Return every item regardless of visibility, with overrides applied and creator status enriched."""
    valid_creator_ids = set()
    try:
        from shop.creator import get_all_creator_ids
        valid_creator_ids = get_all_creator_ids()
    except Exception:
        pass

    _reload_items()
    from shop.items import _load_json, _load_overrides, _merge
    items = _load_json()
    overrides = _load_overrides()
    merged = _merge(items, overrides)

    for it in merged:
        variants = it.get("variants")
        override = overrides.get(it.get("id")) or {}
        if isinstance(variants, list) and len(variants) == 1 and "stock" in override:
            it["variants"] = [{**variants[0], "stock": override["stock"]}]
        c_did = (it.get("creator_discord_id") or "").strip()
        if c_did:
            is_valid = c_did in valid_creator_ids
            it["creator_valid"] = is_valid
            it["creator_orphaned"] = not is_valid
            try:
                from shop.creator import _resolve_creator_username
                it["creator_username"] = _resolve_creator_username(c_did)
            except Exception:
                it["creator_username"] = c_did
        else:
            it["creator_valid"] = None
            it["creator_orphaned"] = False
            it["creator_username"] = None
    return merged

def admin_set_override(item_id: str, active: bool | None, stock: int | None,
                       updated_by: str, clear_stock: bool = False) -> dict:
    """Create or update an item override. Returns the new override state.

    *clear_stock*: when ``True``, explicitly sets stock to NULL (unlimited)
    even though *stock* is ``None``.  Without this flag, ``stock=None``
    means "don't change the existing stock".
    """
    now_iso = _now_iso()
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    _old_stock = None
    _stock_changed = stock is not None or clear_stock
    if _stock_changed:
        # Read the effective stock the user actually sees (merged JSON + override)
        from shop.items import get_item_unfiltered
        _visible = get_item_unfiltered(item_id)
        if _visible is not None:
            _old_stock = _visible.get("stock")
            # Reject direct stock changes on multi-variant items
            _item_variants = _visible.get("variants") or []
            if len(_item_variants) > 1:
                conn.close()
                return {"error": "Cannot set stock directly on multi-variant items. Update stock per variant instead."}
    if clear_stock:
        conn.execute(
            "INSERT INTO item_overrides (item_id, active, stock, updated_by, updated_at) "
            "VALUES (?, ?, NULL, ?, ?) "
            "ON CONFLICT(item_id) DO UPDATE SET "
            "  active = COALESCE(excluded.active, item_overrides.active), "
            "  stock = NULL, "
            "  updated_by = excluded.updated_by, "
            "  updated_at = excluded.updated_at",
            (item_id, active, updated_by, now_iso),
        )
    else:
        conn.execute(
            "INSERT INTO item_overrides (item_id, active, stock, updated_by, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(item_id) DO UPDATE SET "
            "  active = COALESCE(excluded.active, item_overrides.active), "
            "  stock = COALESCE(excluded.stock, item_overrides.stock), "
            "  updated_by = excluded.updated_by, "
            "  updated_at = excluded.updated_at",
            (item_id, active, stock, updated_by, now_iso),
        )
    conn.commit()
    conn.close()
    # Keep JSON in sync so the override and catalogue always agree on stock
    if _stock_changed:
        try:
            with _json_write_lock:
                from shop.items import _load_json
                _json_items = _load_json()
                for _ji, _jit in enumerate(_json_items):
                    if _jit.get("id") == item_id:
                        _json_items[_ji] = dict(_jit)
                        _json_items[_ji]["stock"] = stock
                        # Also sync single-variant stock in JSON
                        _jvars = _json_items[_ji].get("variants")
                        if isinstance(_jvars, list) and len(_jvars) == 1:
                            _json_items[_ji]["variants"] = [dict(_jvars[0])]
                            _json_items[_ji]["variants"][0]["stock"] = stock
                        break
                _atomic_write_json(_SHOP_ITEMS_JSON, _json_items)
        except Exception:
            pass  # best-effort; DB override is the authority
    # When activating an item whose variants are ALL inactive, reactivate them
    if active is True:
        try:
            from shop.items import _load_json
            with _json_write_lock:
                _act_items = _load_json()
                for _ai, _ait in enumerate(_act_items):
                    if _ait.get("id") != item_id:
                        continue
                    _avars = _ait.get("variants")
                    if not isinstance(_avars, list) or len(_avars) < 2:
                        break
                    _all_off = all(sv.get("active") is False for sv in _avars)
                    if not _all_off:
                        break
                    _act_items[_ai] = dict(_ait)
                    _act_items[_ai]["variants"] = [
                        dict(sv, active=True) for sv in _avars
                    ]
                    _atomic_write_json(_SHOP_ITEMS_JSON, _act_items)
                    break
        except Exception:
            pass  # best-effort
    _evict_item_from_carts(item_id)
    _reload_items()
    if active is not None:
        _log_admin_action(
            updated_by,
            "item_activated" if active else "item_deactivated",
            item_id,
            {"item_id": item_id},
        )
    if _stock_changed:
        _log_admin_action(
            updated_by, "stock_updated", item_id,
            {"item_id": item_id, "old_stock": _old_stock, "new_stock": stock},
        )
    return {"item_id": item_id, "active": active, "stock": stock,
            "updated_by": updated_by, "updated_at": now_iso}

def _restore_stock(conn, item_id: str, quantity: int, now_iso: str) -> None:
    """Increment item stock in item_overrides by *quantity* (rejection refund)."""
    row = conn.execute(
        "SELECT stock FROM item_overrides WHERE item_id = ?", (item_id,)
    ).fetchone()
    if row is not None and row[0] is not None:
        conn.execute(
            "UPDATE item_overrides SET stock = stock + ?, "
            "updated_by = 'system:reject', updated_at = ? "
            "WHERE item_id = ?",
            (quantity, now_iso, item_id),
        )


def _restore_raffle_stock(conn, purchase, quantity: int, now_iso: str) -> None:
    from shop.items import _load_json
    from shop.raffle import ensure_raffle_tables

    ensure_raffle_tables(conn)
    entry = conn.execute(
        "SELECT variant_label FROM raffle_entries WHERE purchase_id = ?",
        (purchase["purchase_id"],),
    ).fetchone()
    label = entry[0] if entry else ""
    variants_name = purchase["variant_name"] or ""
    catalogue = _load_json()
    item = next((it for it in catalogue if it.get("id") == purchase["item_id"]), None)
    variants = item.get("variants") if item else None
    if isinstance(variants, list) and len(variants) > 1:
        matches = [v for v in variants if label and v.get("label") == label]
        if len(matches) != 1:
            matches = [v for v in variants if (v.get("name") or v.get("label") or "") == variants_name]
        if len(matches) == 1:
            variant = matches[0]
            if variant.get("stock") is not None:
                variant["stock"] += quantity
                stocks = [v.get("stock") for v in variants]
                item["stock"] = None if any(stock is None for stock in stocks) else sum(stocks)
                conn.execute(
                    "INSERT INTO item_overrides (item_id, stock, updated_by, updated_at) "
                    "VALUES (?, ?, 'system:refund', ?) ON CONFLICT(item_id) DO UPDATE SET "
                    "stock = excluded.stock, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                    (purchase["item_id"], item["stock"], now_iso),
                )
                _atomic_write_json(_SHOP_ITEMS_JSON, catalogue)
            return
    _restore_stock(conn, purchase["item_id"], quantity, now_iso)


def admin_cancel_purchase(purchase_id: str, reason: str, chief_name: str) -> dict:
    with _json_write_lock:
        return _admin_cancel_purchase(purchase_id, reason, chief_name)


def _admin_cancel_purchase(purchase_id: str, reason: str, chief_name: str) -> dict:
    """Reject a bin purchase. EP refund is automatic (status='rejected' excluded from balance)."""
    now_iso = _now_iso()
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("BEGIN IMMEDIATE")
    now_iso = _now_iso()

    row = conn.execute(
        "SELECT * FROM bin_purchases WHERE purchase_id = ?", (purchase_id,),
    ).fetchone()
    if not row:
        conn.close()
        return {"error": "Purchase not found"}
    if row["status"] == "rejected":
        conn.close()
        return {"error": "Purchase already rejected"}

    from shop.raffle import purchase_kind
    kind, ends_at = purchase_kind(conn, purchase_id)
    if kind == "entry" and row["status"] != "fulfilled":
        conn.close()
        return {"error": "Raffle ticket has already been refunded or rejected"}
    if kind == "entry" and now_iso >= ends_at:
        conn.close()
        return {"error": "Raffle tickets cannot be refunded after the cycle ends"}

    conn.execute(
        "UPDATE bin_purchases SET status = 'rejected', chief_note = ?, resolved_at = ? "
        "WHERE purchase_id = ?",
        (reason, now_iso, purchase_id),
    )
    try:
        qty = row["quantity"] or 1
    except (IndexError, KeyError):
        qty = 1
    if kind == "entry":
        _restore_raffle_stock(conn, row, qty, now_iso)
    elif kind != "prize":
        _restore_stock(conn, row["item_id"], qty, now_iso)
    conn.commit()
    conn.close()
    _reload_items()

    # notify user via Discord DM
    did = _resolve_discord_id_for_uuid(row["uuid"])
    if did:
        _dm_card_in_background(
            did, "purchase_rejected", row["item_id"], row["ep_spent"],
            fields=[
                ("REASON", reason[:50]),
                ("REFUNDED", f"{row['ep_spent']} EP"),
                ("BY", chief_name),
            ],
            fallback_text=f"Purchase of {row['item_id']} rejected by {chief_name}. {row['ep_spent']} EP refunded.",
        )

    _log_admin_action(
        chief_name, "purchase_rejected", purchase_id,
        {"purchase_id": purchase_id, "item_id": row["item_id"], "reason": reason},
    )
    _invalidate_users_cache()
    return {"ok": True, "purchase_id": purchase_id, "status": "rejected"}

def admin_cancel_auction(auction_id: str, chief_name: str) -> dict:
    """Cancel an active auction, release all reservations, notify bidders."""
    now_iso = _now_iso()
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("BEGIN IMMEDIATE")

    arow = conn.execute(
        "SELECT * FROM auctions WHERE auction_id = ?", (auction_id,),
    ).fetchone()
    if not arow:
        conn.rollback(); conn.close()
        return {"error": "Auction not found"}
    if arow["status"] != "active":
        conn.rollback(); conn.close()
        return {"error": "Auction is not active"}

    conn.execute(
        "UPDATE auctions SET status = 'cancelled' WHERE auction_id = ?",
        (auction_id,),
    )

    # get all bidder UUIDs for notification
    bidders = conn.execute(
        "SELECT DISTINCT uuid FROM bids WHERE auction_id = ?", (auction_id,),
    ).fetchall()

    conn.commit()
    conn.close()

    # release EP reservations
    source = f"auction:{auction_id}"
    if os.path.isfile(_SHOP_DB):
        try:
            shop = sqlite3.connect(_SHOP_DB, timeout=10)
            shop.execute("PRAGMA journal_mode=WAL")
            shop.execute(
                "UPDATE ep_reservations SET released_at = ? "
                "WHERE source = ? AND released_at IS NULL",
                (now_iso, source),
            )
            shop.commit()
            shop.close()
        except sqlite3.Error as exc:
            print(f"[ADMIN] Failed to release reservations: {exc}", file=sys.stderr)

    _log_admin_action(
        chief_name, "auction_cancelled", auction_id,
        {"auction_id": auction_id, "item_id": arow["item_id"]},
    )

    # notify bidders
    item_name = arow["item_id"]
    for b in bidders:
        did = _resolve_discord_id_for_uuid(b["uuid"])
        if did:
            _dm_card_in_background(
                did, "auction_cancelled", item_name, 0,
                fields=[
                    ("REASON", "Admin"),
                    ("REFUNDED", "Yes"),
                    ("STATUS", "Void"),
                ],
                fallback_text=f"Auction for {item_name} cancelled by {chief_name}. EP released.",
            )

    return {"ok": True, "auction_id": auction_id, "status": "cancelled"}

def admin_auction_detail(auction_id: str) -> dict:
    """Return auction info + bid stats + item metadata for the admin manage modal."""
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.row_factory = sqlite3.Row
        arow = conn.execute(
            "SELECT * FROM auctions WHERE auction_id = ?", (auction_id,),
        ).fetchone()
        if not arow:
            conn.close()
            return {"error": "Auction not found"}

        bid_count = conn.execute(
            "SELECT COUNT(*) FROM bids WHERE auction_id = ?", (auction_id,),
        ).fetchone()[0]
        bidder_count = conn.execute(
            "SELECT COUNT(DISTINCT uuid) FROM bids WHERE auction_id = ?", (auction_id,),
        ).fetchone()[0]
        recent = conn.execute(
            "SELECT bid_id, username, amount, placed_at, is_winning FROM bids "
            "WHERE auction_id = ? ORDER BY placed_at DESC LIMIT 5",
            (auction_id,),
        ).fetchall()
        conn.close()

        from shop.items import get_item_unfiltered
        from shop.auction import _compute_extended_hours
        item = get_item_unfiltered(arow["item_id"]) or {}

        return {
            "ok": True,
            "auction_id": arow["auction_id"],
            "item_id": arow["item_id"],
            "status": arow["status"],
            "current_highest_bid": arow["current_highest_bid"],
            "ends_at": arow["ends_at"],
            "created_at": arow["created_at"],
            "extended": _compute_extended_hours(arow, item) != 0,
            "extended_hours": _compute_extended_hours(arow, item),
            "bid_count": bid_count,
            "bidder_count": bidder_count,
            "min_increment": item.get("min_increment", 1),
            "anti_snipe_seconds": item.get("anti_snipe_seconds", 0) or 0,
            "winner_count": item.get("winner_count", 1) or 1,
            "recent_bids": [
                {"bid_id": r["bid_id"], "username": r["username"], "amount": r["amount"],
                 "placed_at": r["placed_at"], "is_winning": bool(r["is_winning"])}
                for r in recent
            ],
        }
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}

def admin_remove_bid(bid_id: str, chief_name: str, reason: str | None = None) -> dict:
    """Remove a winning bid from an active auction and notify the user.

    The next highest bidder is promoted into the freed slot. The removed bidder's
    EP hold is only released if they are no longer in the winning set.
    """
    now_iso = _now_iso()
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}

    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("BEGIN IMMEDIATE")

    bid = conn.execute("SELECT * FROM bids WHERE bid_id = ?", (bid_id,)).fetchone()
    if not bid:
        conn.rollback(); conn.close()
        return {"error": "Bid not found"}

    auction_id = bid["auction_id"]
    auction = conn.execute(
        "SELECT status, item_id, current_highest_bid, current_highest_bidder_uuid "
        "FROM auctions WHERE auction_id = ?",
        (auction_id,),
    ).fetchone()
    if not auction:
        conn.rollback(); conn.close()
        return {"error": "Auction not found"}
    if auction["status"] != "active":
        conn.rollback(); conn.close()
        return {"error": "Only bids from active auctions can be removed"}
    bidder_uuid = bid["uuid"]
    bid_amount = bid["amount"]
    if not bool(bid["is_winning"]):
        conn.rollback(); conn.close()
        return {"error": "Only a currently winning bid can be removed"}

    # Delete the bid
    conn.execute("DELETE FROM bids WHERE bid_id = ?", (bid_id,))

    # Recalculate the new highest
    new_top = conn.execute(
        "SELECT bid_id, uuid, amount FROM bids "
        "WHERE auction_id = ? ORDER BY amount DESC, placed_at ASC LIMIT 1",
        (auction_id,),
    ).fetchone()
    if new_top:
        conn.execute(
            "UPDATE auctions SET current_highest_bid = ?, current_highest_bidder_uuid = ? "
            "WHERE auction_id = ?",
            (new_top["amount"], new_top["uuid"], auction_id),
        )
    else:
        conn.execute(
            "UPDATE auctions SET current_highest_bid = 0, current_highest_bidder_uuid = NULL "
            "WHERE auction_id = ?",
            (auction_id,),
        )

    from shop.items import get_item_unfiltered
    _item = get_item_unfiltered(auction["item_id"]) or {}
    winners = _sync_auction_winners(
        conn, auction_id, _item.get("winner_count", 1) or 1, now_iso,
    )
    removed_still_winning = any(w["uuid"] == bidder_uuid for w in winners)

    conn.commit()
    conn.close()

    # Notify the user
    did = _resolve_discord_id_for_uuid(bidder_uuid)
    if did:
        if removed_still_winning:
            _refund_txt = "No - still winning"
            _removed_text = (
                f"Your top bid of {bid_amount:,} EP was removed by {chief_name}, but you are "
                f"still in a winning position. Your EP stays reserved."
            )
        else:
            _refund_txt = f"{bid_amount:,} EP"
            _removed_text = f"Bid of {bid_amount:,} EP removed by {chief_name}. EP released."
        _dm_card_in_background(
            did, "bid_removed", auction_id, bid_amount,
            fields=[
                ("REMOVED BY", chief_name),
                ("REFUNDED", _refund_txt),
                *( [("REASON", reason[:50])] if reason else [] ),
            ],
            fallback_text=_removed_text,
        )

    _log_admin_action(
        chief_name, "bid_removed", bid_id,
        {"bid_id": bid_id, "auction_id": auction_id,
         "amount": bid_amount, "reason": reason or None},
    )
    return {"ok": True, "bid_id": bid_id, "auction_id": auction_id}


def admin_extend_auction(auction_id: str, extra_hours: int,
                         actor: str = "unknown") -> dict:
    """Extend (or reduce if negative) an active auction's end time."""
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    arow = conn.execute(
        "SELECT * FROM auctions WHERE auction_id = ?", (auction_id,),
    ).fetchone()
    if not arow:
        conn.close()
        return {"error": "Auction not found"}
    if arow["status"] != "active":
        conn.close()
        return {"error": "Auction is not active"}

    old_ends = _dt.fromisoformat(arow["ends_at"])
    if old_ends.tzinfo is None:
        old_ends = old_ends.replace(tzinfo=_tz.utc)
    new_ends = old_ends + _td(hours=extra_hours)

    # Enforce min 2h remaining from now
    now = _now()
    min_ends = now + _td(hours=2)
    clamped_to_min = False
    if new_ends < min_ends:
        new_ends = min_ends
        clamped_to_min = True

    # Determine extended flag from whether the new end differs from original
    from shop.items import get_item_unfiltered
    item = get_item_unfiltered(arow["item_id"]) or {}
    from shop.auction import _compute_extended_hours
    old_ext_hours = _compute_extended_hours(arow, item)
    # Temporarily build a fake row with new ends_at to compute extended_hours
    fake_row = {"created_at": arow["created_at"], "ends_at": new_ends.isoformat()}
    new_ext_hours = _compute_extended_hours(fake_row, item)
    extended = 1 if new_ext_hours != 0 else 0
    applied_delta_seconds = (new_ends - old_ends).total_seconds()
    applied_delta_hours = round(applied_delta_seconds / 3600, 2)
    applied_extra_hours = new_ext_hours - old_ext_hours

    conn.execute(
        "UPDATE auctions SET ends_at = ?, extended = ? WHERE auction_id = ?",
        (new_ends.isoformat(), extended, auction_id),
    )
    bidders = conn.execute(
        "SELECT DISTINCT uuid FROM bids WHERE auction_id = ?",
        (auction_id,),
    ).fetchall()
    conn.commit()
    conn.close()

    item_name = item.get("name", arow["item_id"])
    change_word = "extended" if applied_delta_seconds > 0 else "reduced"
    abs_hours = abs(applied_delta_hours)
    abs_hours_txt = f"{abs_hours:.2f}".rstrip("0").rstrip(".")
    if not abs_hours_txt:
        abs_hours_txt = "0"
    hours_label = "hour" if abs_hours_txt == "1" else "hours"
    old_end_utc = old_ends.astimezone(_tz.utc).strftime("%Y-%m-%d %H:%M UTC")
    new_end_utc = new_ends.astimezone(_tz.utc).strftime("%Y-%m-%d %H:%M UTC")
    if applied_delta_seconds != 0:
        for b in bidders:
            did = _resolve_discord_id_for_uuid(b["uuid"])
            if did:
                _dm_card_in_background(
                    did, "admin_time_adjusted", item_name,
                    int(arow["current_highest_bid"] or 0),
                    amount_label="current high bid",
                    fields=[
                        ("CHANGE", f"{change_word.title()} by {abs_hours_txt} {hours_label}"),
                        ("OLD END", old_end_utc),
                        ("NEW END", new_end_utc),
                        ("BY", (actor or "Admin")[:30]),
                    ],
                    fallback_text=(
                        f"Auction for {item_name} was {change_word} by {abs_hours_txt} {hours_label} by an admin. "
                        f"Old end: {old_end_utc}. New end: {new_end_utc}. By: {actor}"
                    ),
                )
    _log_admin_action(
        actor, "auction_extended", auction_id,
        {"auction_id": auction_id,
         "requested_hours": extra_hours,
         "extra_hours": applied_delta_hours,
         "applied_extra_hours": applied_extra_hours,
         "clamped_to_min": clamped_to_min,
         "new_ends_at": new_ends.isoformat()},
    )
    return {"ok": True,
            "auction_id": auction_id,
            "new_ends_at": new_ends.isoformat(),
            "new_extended_hours": new_ext_hours,
            "applied_hours": applied_delta_hours,
            "clamped_to_min": clamped_to_min}

def _ensure_log_indexes(conn: sqlite3.Connection) -> None:
    """Idempotently create performance indexes for the log queries."""
    stmts = [
        "CREATE INDEX IF NOT EXISTS idx_bin_purchases_purchased_at "
        "ON bin_purchases (purchased_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_bin_purchases_username "
        "ON bin_purchases (username)",
        "CREATE INDEX IF NOT EXISTS idx_bin_purchases_item_id "
        "ON bin_purchases (item_id)",
        "CREATE INDEX IF NOT EXISTS idx_bids_placed_at "
        "ON bids (placed_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_bids_username "
        "ON bids (username)",
    ]
    for s in stmts:
        try:
            conn.execute(s)
        except sqlite3.OperationalError:
            pass

def admin_get_logs(page: int = 1, per_page: int = 50,
                   username: str | None = None, item_id: str | None = None,
                   status: str | None = None, entry_type: str | None = None,
                   date_from: str | None = None, date_to: str | None = None) -> dict:
    """Paginated view of bin_purchases + bids + donation_tickets.  Uses LIMIT
    N+1 to avoid COUNT(*) scans; returns ``has_more`` instead of totals."""
    offset = (page - 1) * per_page
    fetch  = per_page + 1
    purchases: list  = []
    bids:      list  = []
    donations: list  = []
    has_more_p = False
    has_more_b = False
    has_more_d = False

    is_active_filter   = (status == "active")
    is_bid_only_status = status in ("won", "outbid")
    # statuses that only exist on purchases (not bids or donations)
    is_purchase_only_status = status in ("fulfilled", "refunded", "refund_pending")
    # statuses that never appear on bids
    is_not_bid_status = status in ("pending", "fulfilled", "rejected", "confirmed",
                                   "refunded", "refund_pending")
    want_purchases = not entry_type or entry_type == "purchase"
    want_bids      = not entry_type or entry_type == "bid"
    want_donations = not entry_type or entry_type == "donation"

    if os.path.isfile(_SHOP_DB):
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.row_factory = sqlite3.Row
        _ensure_log_indexes(conn)

        # purchases (skip when type!=purchase or status=active or bid-only status)
        if want_purchases and not is_active_filter and not is_bid_only_status:
            pw = ["1=1"]
            pp: list = []
            if username:
                pw.append("username LIKE ?"); pp.append(f"%{username}%")
            if item_id:
                pw.append("item_id = ?"); pp.append(item_id)
            if status:
                pw.append("status = ?"); pp.append(status)
            if date_from:
                pw.append("purchased_at >= ?"); pp.append(date_from)
            if date_to:
                pw.append("purchased_at <= ?"); pp.append(date_to)

            where = " AND ".join(pw)
            raw = conn.execute(
                f"SELECT * FROM bin_purchases WHERE {where}"
                f" ORDER BY purchased_at DESC LIMIT ? OFFSET ?",
                pp + [fetch, offset],
            ).fetchall()
            has_more_p = len(raw) > per_page
            purchases  = [dict(r) for r in raw[:per_page]]
            if purchases and conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'raffle_entries'"
            ).fetchone():
                purchase_ids = [p["purchase_id"] for p in purchases]
                placeholders = ",".join("?" for _ in purchase_ids)
                entries = {
                    row["purchase_id"]: row["ends_at"] for row in conn.execute(
                        "SELECT e.purchase_id, r.ends_at FROM raffle_entries e "
                        "JOIN raffle_rounds r ON r.cycle_id = e.cycle_id AND r.item_id = e.item_id "
                        f"WHERE e.purchase_id IN ({placeholders})",
                        purchase_ids,
                    )
                }
                for purchase in purchases:
                    if purchase["purchase_id"] in entries:
                        purchase["purchase_kind"] = "raffle_entry"
                        purchase["raffle_ends_at"] = entries[purchase["purchase_id"]]

        # bids (skip when type!=bid, status=active applies as filter, skip on non-bid statuses)
        if want_bids and not is_not_bid_status:
            bw = ["1=1"]
            bp: list = []
            if username:
                bw.append("b.username LIKE ?"); bp.append(f"%{username}%")
            if item_id:
                bw.append("a.item_id = ?"); bp.append(item_id)
            if is_active_filter:
                bw.append("a.status = 'active'")
            elif status == "won":
                bw.append("a.status = 'closed'")
                bw.append("b.is_winning = 1")
            elif status == "outbid":
                bw.append("a.status = 'closed'")
                bw.append("(b.is_winning = 0 OR b.is_winning IS NULL)")
            if date_from:
                bw.append("b.placed_at >= ?"); bp.append(date_from)
            if date_to:
                bw.append("b.placed_at <= ?"); bp.append(date_to)

            bwhere = " AND ".join(bw)
            raw = conn.execute(
                f"SELECT b.*, a.item_id, a.status AS auction_status "
                f"FROM bids b LEFT JOIN auctions a ON a.auction_id = b.auction_id "
                f"WHERE {bwhere} ORDER BY b.placed_at DESC LIMIT ? OFFSET ?",
                bp + [fetch, offset],
            ).fetchall()
            has_more_b = len(raw) > per_page
            bids       = [dict(r) for r in raw[:per_page]]

        # donations (skip when type!=donation, skip on bid-only or purchase-only statuses)
        if want_donations and not is_active_filter and not is_purchase_only_status and not is_bid_only_status:
            dw = ["1=1"]
            dp: list = []
            if username:
                dw.append("username LIKE ?"); dp.append(f"%{username}%")
            if status:
                dw.append("status = ?"); dp.append(status)
            if date_from:
                dw.append("submitted_at >= ?"); dp.append(date_from)
            if date_to:
                dw.append("submitted_at <= ?"); dp.append(date_to)

            dwhere = " AND ".join(dw)
            raw = conn.execute(
                f"SELECT * FROM donation_tickets WHERE {dwhere}"
                f" ORDER BY submitted_at DESC LIMIT ? OFFSET ?",
                dp + [fetch, offset],
            ).fetchall()
            has_more_d = len(raw) > per_page
            donations  = [dict(r) for r in raw[:per_page]]

        conn.close()

    return {
        "purchases": purchases,
        "bids":      bids,
        "donations": donations,
        "has_more":  has_more_p or has_more_b or has_more_d,
        "page":      page,
        "per_page":  per_page,
    }

def admin_get_reservations() -> list:
    """Return all active (unreleased) EP reservations."""
    if not os.path.isfile(_SHOP_DB):
        return []
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM ep_reservations WHERE released_at IS NULL "
            "ORDER BY created_at DESC"
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []

def admin_release_reservation(reservation_id: str, chief_name: str) -> dict:
    """Manually release a stuck EP reservation."""
    now_iso = _now_iso()
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        row = conn.execute(
            "SELECT * FROM ep_reservations WHERE reservation_id = ?",
            (reservation_id,),
        ).fetchone()
        if not row:
            conn.close()
            return {"error": "Reservation not found"}
        conn.execute(
            "UPDATE ep_reservations SET released_at = ? WHERE reservation_id = ?",
            (now_iso, reservation_id),
        )
        conn.commit()
        conn.close()
        return {"ok": True, "reservation_id": reservation_id, "released_at": now_iso}
    except sqlite3.Error as exc:
        return {"error": str(exc)}

def admin_reject_refund(purchase_id: str, chief_name: str) -> dict:
    """Reject a refund request — set status back to 'fulfilled'."""
    now_iso = _now_iso()
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    row = conn.execute(
        "SELECT * FROM bin_purchases WHERE purchase_id = ? AND status = 'refund_pending'",
        (purchase_id,),
    ).fetchone()
    if not row:
        conn.close()
        return {"error": "Refund request not found or not pending"}
    conn.execute(
        "UPDATE bin_purchases SET status = 'fulfilled', chief_note = NULL WHERE purchase_id = ?",
        (purchase_id,),
    )
    conn.commit()
    conn.close()

    did = _resolve_discord_id_for_uuid(row["uuid"])
    if did:
        _dm_card_in_background(
            did, "purchase_rejected", row["item_id"], 0,
            fields=[
                ("ITEM", row["item_id"][:30]),
                ("STATUS", "Refund Denied"),
                ("BY", chief_name[:30]),
            ],
            fallback_text=f"Your refund request for {row['item_id']} was denied by {chief_name}.",
        )
    _log_admin_action(chief_name, "refund_rejected", purchase_id, {
        "purchase_id": purchase_id, "item_id": row["item_id"],
    })
    _invalidate_users_cache()
    return {"ok": True, "purchase_id": purchase_id, "status": "fulfilled"}


def admin_get_queue() -> dict:
    """Return pending bin_purchases + refunds + donations + knight bonuses."""
    pending_purchases = []
    refund_requests = []
    pending_donations = []
    pending_knight_bonuses = []

    if os.path.isfile(_SHOP_DB):
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.row_factory = sqlite3.Row

        rows = conn.execute(
            "SELECT * FROM bin_purchases "
            "WHERE status = 'pending' "
            "ORDER BY purchased_at ASC"
        ).fetchall()
        pending_purchases = [dict(r) for r in rows]

        if pending_purchases and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'raffle_winners'"
        ).fetchone():
            prizes = {r[0] for r in conn.execute("SELECT prize_purchase_id FROM raffle_winners")}
            for purchase in pending_purchases:
                if purchase["purchase_id"] in prizes:
                    purchase["purchase_kind"] = "raffle_prize"

        # Enrich each pending purchase with the assigned creator's username
        if pending_purchases:
            from shop.items import get_item_unfiltered as _get_item_unf
            _matches = _cfg_load_json(_USERNAME_MATCHES_JSON) or {}
            for _p in pending_purchases:
                _item_obj = _get_item_unf(_p.get("item_id", ""))
                _creator_did = _item_obj.get("creator_discord_id") if _item_obj else None
                if _creator_did:
                    _entry = _matches.get(str(_creator_did))
                    _creator_uname = (
                        _entry.get("username") if isinstance(_entry, dict)
                        else (_entry if isinstance(_entry, str) else None)
                    ) or _creator_did
                    _p["creator_username"] = _creator_uname
                else:
                    _p["creator_username"] = None

        rows = conn.execute(
            "SELECT * FROM bin_purchases "
            "WHERE status = 'refund_pending' "
            "ORDER BY purchased_at DESC"
        ).fetchall()
        refund_requests = [dict(r) for r in rows]

        rows = conn.execute(
            "SELECT * FROM donation_tickets "
            "WHERE status = 'pending' "
            "ORDER BY submitted_at ASC"
        ).fetchall()
        pending_donations = [dict(r) for r in rows]

        conn.close()

    try:
        from shop.knight_bonus import list_pending_knight_bonuses
        pending_knight_bonuses = list_pending_knight_bonuses()
    except Exception:
        pending_knight_bonuses = []

    return {
        "purchases": pending_purchases,
        "refund_requests": refund_requests,
        "donations": pending_donations,
        "knight_bonuses": pending_knight_bonuses,
    }

def admin_fulfill(ticket_type: str, ticket_id: str, chief_note: str | None,
                  chief_name: str) -> dict:
    """Mark a purchase, donation, or knight bonus as fulfilled and notify the user."""
    if ticket_type == "knight_bonus":
        from shop.knight_bonus import resolve_knight_bonus
        return resolve_knight_bonus(
            ticket_id,
            approve=True,
            chief_name=chief_name,
            chief_note=chief_note,
        )

    now_iso = _now_iso()
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")

    row_data = None
    if ticket_type == "purchase":
        row_data = conn.execute(
            "SELECT * FROM bin_purchases WHERE purchase_id = ? AND status = 'pending'",
            (ticket_id,),
        ).fetchone()
        if not row_data:
            conn.close()
            return {"error": "Ticket not found or not pending"}
        conn.execute(
            "UPDATE bin_purchases SET status = 'fulfilled', chief_note = ?, resolved_at = ? "
            "WHERE purchase_id = ?",
            (chief_note, now_iso, ticket_id),
        )
    elif ticket_type == "donation":
        row_data = conn.execute(
            "SELECT * FROM donation_tickets WHERE ticket_id = ? AND status = 'pending'",
            (ticket_id,),
        ).fetchone()
        if not row_data:
            conn.close()
            return {"error": "Ticket not found or not pending"}
        conn.execute(
            "UPDATE donation_tickets SET status = 'confirmed', chief_note = ?, resolved_at = ? "
            "WHERE ticket_id = ?",
            (chief_note, now_iso, ticket_id),
        )
    else:
        conn.close()
        return {"error": "Invalid ticket_type"}

    conn.commit()
    conn.close()

    # DM the user
    if row_data:
        did = _resolve_discord_id_for_uuid(row_data["uuid"])
        if did:
            if ticket_type == "purchase":
                _dm_card_in_background(
                    did, "purchase_fulfilled", row_data["item_id"], row_data["ep_spent"],
                    fields=[
                        ("EP SPENT", f"{row_data['ep_spent']:,} EP"),
                        ("STATUS", "Fulfilled"),
                        *( [("NOTE", chief_note[:50])] if chief_note else [] ),
                    ],
                    fallback_text=f"Your purchase of {row_data['item_id']} ({row_data['ep_spent']} EP) has been fulfilled.",
                )
            else:
                _dm_card_in_background(
                    did, "donation_confirmed", "LE Donation", row_data["dirty_ep_to_grant"],
                    amount_label="dirty EP credited",
                    fields=[
                        ("LE DONATED", f"{row_data['le_amount']:,} LE"),
                        ("DIRTY EP", f"+{row_data['dirty_ep_to_grant']:,} EP"),
                        ("STATUS", "Confirmed"),
                    ],
                    fallback_text=f"Your donation of {row_data['le_amount']} LE confirmed. {row_data['dirty_ep_to_grant']} dirty EP credited.",
                    comment=chief_note or "",
                )

    if ticket_type == "purchase":
        _log_admin_action(
            chief_name, "purchase_fulfilled", ticket_id,
            {"purchase_id": ticket_id, "item_id": row_data["item_id"],
             "ep_spent": row_data["ep_spent"], "username": row_data["username"],
             "note": chief_note},
        )
    else:
        _log_admin_action(
            chief_name, "donation_confirmed", ticket_id,
            {"ticket_id": ticket_id, "le_amount": row_data["le_amount"],
             "username": row_data["username"], "note": chief_note},
        )
    _invalidate_users_cache()

    # Creator commission: grant 35% of ep_spent as dirty EP when fulfilling a purchase
    if ticket_type == "purchase" and row_data:
        from shop.creator import _grant_creator_commission
        from shop.items import get_item_unfiltered as _get_item_unfiltered
        _item_obj = _get_item_unfiltered(row_data["item_id"])
        if _item_obj and _item_obj.get("creator_discord_id"):
            _grant_creator_commission(
                _item_obj["creator_discord_id"],
                row_data["item_id"],
                row_data["ep_spent"],
                ticket_id,
                chief_name,
            )

    return {"ok": True, "ticket_id": ticket_id, "status": "fulfilled", "resolved_at": now_iso}

def admin_reject(ticket_type: str, ticket_id: str, reason: str,
                 chief_name: str) -> dict:
    """Reject a purchase, donation, or knight bonus with mandatory reason."""
    if not reason:
        return {"error": "Reason is required"}
    if ticket_type == "knight_bonus":
        from shop.knight_bonus import resolve_knight_bonus
        return resolve_knight_bonus(
            ticket_id,
            approve=False,
            chief_name=chief_name,
            chief_note=reason,
        )
    now_iso = _now_iso()
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")

    uuid = None
    ep_info = ""

    if ticket_type == "purchase":
        row = conn.execute(
            "SELECT * FROM bin_purchases WHERE purchase_id = ? AND status = 'pending'",
            (ticket_id,),
        ).fetchone()
        if not row:
            conn.close()
            return {"error": "Purchase not found or not pending"}
        uuid = row["uuid"]
        ep_info = f"{row['ep_spent']} EP"
        conn.execute(
            "UPDATE bin_purchases SET status = 'rejected', chief_note = ?, resolved_at = ? "
            "WHERE purchase_id = ?",
            (reason, now_iso, ticket_id),
        )
        try:
            qty = row["quantity"] or 1
        except (IndexError, KeyError):
            qty = 1
        from shop.raffle import purchase_kind
        kind, _ = purchase_kind(conn, ticket_id)
        if kind != "prize":
            _restore_stock(conn, row["item_id"], qty, now_iso)
    elif ticket_type == "donation":
        row = conn.execute(
            "SELECT * FROM donation_tickets WHERE ticket_id = ? AND status = 'pending'",
            (ticket_id,),
        ).fetchone()
        if not row:
            conn.close()
            return {"error": "Donation not found or not pending"}
        uuid = row["uuid"]
        ep_info = f"{row['le_amount']} LE"
        conn.execute(
            "UPDATE donation_tickets SET status = 'rejected', chief_note = ?, resolved_at = ? "
            "WHERE ticket_id = ?",
            (reason, now_iso, ticket_id),
        )
    else:
        conn.close()
        return {"error": "Invalid ticket_type"}

    conn.commit()
    conn.close()
    if ticket_type == "purchase":
        _reload_items()

    # DM the user
    if uuid:
        did = _resolve_discord_id_for_uuid(uuid)
        if did:
            _card = "purchase_rejected" if ticket_type == "purchase" else "donation_rejected"
            _dm_card_in_background(
                did, _card, row["item_id"] if ticket_type == "purchase" else "LE Donation",
                int(row["ep_spent"]) if ticket_type == "purchase" else 0,
                fields=[
                    ("REASON", reason[:50]),
                    ("REFUNDED", ep_info),
                    ("BY", chief_name),
                ],
                fallback_text=f"Your {ticket_type} ({ep_info}) was rejected by {chief_name}. Reason: {reason}",
            )

    if ticket_type == "purchase":
        _log_admin_action(
            chief_name, "purchase_rejected", ticket_id,
            {"purchase_id": ticket_id, "item_id": row["item_id"],
             "ep_spent": row["ep_spent"], "username": row["username"],
             "reason": reason},
        )
    else:
        _log_admin_action(
            chief_name, "donation_rejected", ticket_id,
            {"ticket_id": ticket_id, "le_amount": row["le_amount"],
             "username": row["username"], "reason": reason},
        )
    _invalidate_users_cache()
    return {"ok": True, "ticket_id": ticket_id, "status": "rejected", "resolved_at": now_iso}

def admin_refund_purchase(purchase_id: str, reason: str, chief_name: str) -> dict:
    with _json_write_lock:
        return _admin_refund_purchase(purchase_id, reason, chief_name)


def _admin_refund_purchase(purchase_id: str, reason: str, chief_name: str) -> dict:
    """Approve a refund (from refund_pending or fulfilled). Sets status='refunded', restores stock, DMs user."""
    now_iso = _now_iso()
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("BEGIN IMMEDIATE")
    now_iso = _now_iso()

    row = conn.execute(
        "SELECT * FROM bin_purchases WHERE purchase_id = ?", (purchase_id,),
    ).fetchone()
    if not row:
        conn.close()
        return {"error": "Purchase not found"}
    if row["status"] not in ("fulfilled", "refund_pending"):
        conn.close()
        return {"error": "Only fulfilled or refund-pending purchases can be refunded (current: " + row["status"] + ")"}

    from shop.raffle import purchase_kind
    kind, ends_at = purchase_kind(conn, purchase_id)
    if kind == "prize":
        conn.close()
        return {"error": "Raffle prizes cannot be refunded"}
    if kind == "entry" and now_iso >= ends_at:
        conn.close()
        return {"error": "Raffle tickets cannot be refunded after the cycle ends"}

    conn.execute(
        "UPDATE bin_purchases SET status = 'refunded', chief_note = ?, resolved_at = ? "
        "WHERE purchase_id = ?",
        (reason or "Refunded", now_iso, purchase_id),
    )
    try:
        qty = row["quantity"] or 1
    except (IndexError, KeyError):
        qty = 1
    if kind == "entry":
        _restore_raffle_stock(conn, row, qty, now_iso)
    else:
        _restore_stock(conn, row["item_id"], qty, now_iso)
    conn.commit()
    conn.close()
    _reload_items()

    # DM the user
    did = _resolve_discord_id_for_uuid(row["uuid"])
    if did:
        _dm_card_in_background(
            did, "purchase_refunded", row["item_id"], row["ep_spent"],
            fields=[
                ("REASON", (reason or "Refunded")[:50]),
                ("EP RETURNED", f"{row['ep_spent']} EP"),
                ("BY", chief_name),
            ],
            fallback_text=f"Purchase of {row['item_id']} refunded by {chief_name}. {row['ep_spent']} EP returned.",
        )

    _log_admin_action(
        chief_name, "purchase_refunded", purchase_id,
        {"purchase_id": purchase_id, "item_id": row["item_id"],
         "ep_spent": row["ep_spent"], "reason": reason},
    )
    _invalidate_users_cache()
    return {"ok": True, "purchase_id": purchase_id, "status": "refunded"}


# Item catalogue write operations
_json_write_lock = threading.RLock()


def _atomic_write_json(path: str, data) -> None:
    """Write JSON to *path* atomically via write-to-temp-then-rename.

    On Windows ``os.replace`` is atomic within the same volume, so a
    crash mid-write leaves either the old file or the new file intact,
    never a truncated one.
    """
    import tempfile
    dir_name = os.path.dirname(path) or "."
    fd, tmp_path = tempfile.mkstemp(suffix=".tmp", dir=dir_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=4, ensure_ascii=False)
        os.replace(tmp_path, path)
    except BaseException:
        # Clean up the temp file if the rename didn't happen
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _coerce_int(v):
    """Return int if v is non-empty, else None."""
    if v in (None, "", "null"):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None

def _cap_int(v, cap: int):
    """Coerce to non-negative int, capped at *cap*. Returns None if blank."""
    i = _coerce_int(v)
    return None if i is None else min(abs(i), cap)

def _sanitize_str(v, maxlen: int):
    """Strip and truncate a string field. Returns None if blank."""
    s = (v or "").strip()[:maxlen]
    return s or None

def _sanitize_description(value: object) -> str | None:
    return _sanitize_str(value, 500) if isinstance(value, str) else None

def _sanitize_digits(v, maxlen: int = 20) -> str | None:
    """Return only the digit characters of *v*, capped to *maxlen*."""
    s = ''.join(c for c in str(v or "") if c.isdigit())[:maxlen]
    return s or None

def _coerce_bool(v, default=True) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "0", "no", "off")
    if v is None:
        return default
    return bool(v)

def _parse_categories(raw) -> list | None:
    """Parse a category field into a list of trimmed, non-empty strings.

    Accepts a comma/semicolon-separated string or a list.  Returns ``None``
    if there are no categories.
    """
    if isinstance(raw, str):
        parts = [s.strip()[:25] for s in raw.replace(";", ",").split(",") if s.strip()]
    elif isinstance(raw, list):
        parts = [str(s).strip()[:25] for s in raw if str(s).strip()]
    else:
        return None
    # Deduplicate while preserving order
    seen: set = set()
    out: list = []
    for p in parts:
        key = p.lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out or None

def _parse_images(raw) -> list | None:
    """Parse an images field into an ordered list of URL strings, max 3."""
    if isinstance(raw, list):
        parts = [str(s).strip() for s in raw if str(s).strip()][:3]
    elif isinstance(raw, str):
        parts = [s.strip() for s in raw.split(",") if s.strip()][:3]
    else:
        return None
    return parts or None

def _build_item(fields: dict) -> dict:
    """Build a canonical item dict from raw form fields."""
    import re as _re
    item_type = (fields.get("type") or "bin").strip().lower()
    if item_type not in ("bin", "raffle", "auction", "donate"):
        item_type = "bin"

    # visible_to_ranks
    vtr = fields.get("visible_to_ranks")
    if isinstance(vtr, str):
        vtr = [s.strip().lower() for s in vtr.replace(";", ",").split(",") if s.strip()]
    elif isinstance(vtr, list):
        vtr = [str(s).strip().lower() for s in vtr if str(s).strip()]
    else:
        vtr = None
    if not vtr:
        vtr = None

    # Normalise accepts_dirty_ep / spend_order so they're always consistent
    _raw_accepts_dirty = _coerce_bool(fields.get("accepts_dirty_ep"), True)
    _raw_spend_order   = (fields.get("spend_order") or "clean_first").strip()
    if not _raw_accepts_dirty and _raw_spend_order in ("dirty_only", "dirty_first"):
        _raw_spend_order = "clean_only"   # force-correct
    if _raw_spend_order == "dirty_only" and not _raw_accepts_dirty:
        _raw_accepts_dirty = True          # dirty_only implies accepts dirty
    if _raw_spend_order == "clean_only":
        _raw_accepts_dirty = False         # clean_only implies no dirty EP

    # visible_to_top_n
    _raw_top_n = _cap_int(fields.get("visible_to_top_n"), 999)
    if _raw_top_n is not None and _raw_top_n <= 0:
        _raw_top_n = None

    # Schedule fields
    _raw_activate_at = (fields.get("activate_at") or "").strip() or None
    _raw_deactivate_at = (fields.get("deactivate_at") or "").strip() or None

    # Auto-deactivate if activate_at is in the future
    if _raw_activate_at:
        try:
            act_dt = _dt.fromisoformat(_raw_activate_at.replace("Z", "+00:00"))
            if act_dt > _now():
                fields["active"] = False  # force inactive until the schedule fires
        except (ValueError, TypeError):
            pass

    item = {
        "id":                    (fields.get("id") or "").strip(),
        "type":                  item_type,
        "name":                  _sanitize_str(fields.get("name"), 45) or "",
        "description":           _sanitize_description(fields.get("description")),
        "images":                _parse_images(fields.get("images")),
        "category":              _parse_categories(fields.get("category")),
        "accepts_dirty_ep":      _raw_accepts_dirty,
        "spend_order":           _raw_spend_order,
        "price":                 _cap_int(fields.get("price"), 999_999),
        "stock":                 _cap_int(fields.get("stock"), 999_999),
        "cooldown":              (fields.get("cooldown") or "").strip() or None,
        "starting_bid":          _cap_int(fields.get("starting_bid"), 999_999),
        "min_increment":         _cap_int(fields.get("min_increment"), 999_999),
        "duration_hours":        _cap_int(fields.get("duration_hours"), 9_999),
        "duration_type":         (fields.get("duration_type") or "fixed"),
        "anti_snipe_seconds":    _cap_int(fields.get("anti_snipe_seconds"), 9_999),
        "winner_count":          _cap_int(fields.get("winner_count"), 99),
        "max_quantity":          _cap_int(fields.get("max_quantity"), 99),
        "active":                _coerce_bool(fields.get("active"), True),
        "visible_to_ranks":      vtr,
        "visible_to_top_n":      _raw_top_n,
        "activate_at":           _raw_activate_at,
        "deactivate_at":         _raw_deactivate_at,
    }

    # Creator assignment (not for donate items)
    _raw_creator = (fields.get("creator_discord_id") or "").strip() or None

    if item_type == "donate":
        # Donate items have no price, stock, cooldown, or auction fields
        item["price"]              = None
        item["stock"]              = None
        item["cooldown"]           = None
        item["max_quantity"]       = None
        item["duration_type"]      = None
        item["starting_bid"]       = None
        item["min_increment"]      = None
        item["duration_hours"]     = None
        item["anti_snipe_seconds"] = None
        item["winner_count"]       = None
        item["auto_start"]         = None
        _raw_creator = None  # donate items cannot have a creator
    elif item_type in ("bin", "raffle"):
        item["price"]         = item["price"] if item["price"] is not None else 0
        item["duration_type"] = None
        item["starting_bid"]     = None
        item["min_increment"]    = None
        item["duration_hours"]   = None
        item["anti_snipe_seconds"] = None
        item["winner_count"]     = (item["winner_count"] or 1) if item_type == "raffle" else None
        item["auto_start"]       = None
    else:
        item["price"]            = None
        item["stock"]            = None
        item["max_quantity"]     = None
        item["cooldown"]         = None
        dur_type = item["duration_type"]
        item["starting_bid"]     = item["starting_bid"] or 1
        item["min_increment"]    = item["min_increment"] or 1
        item["duration_hours"]   = None if dur_type == "eoc_minus_2" else (item["duration_hours"] or 48)
        item["winner_count"]     = item["winner_count"] or 1
        item["auto_start"]       = _coerce_bool(fields.get("auto_start"), False)

    # Variants
    raw_variants = fields.get("variants")
    if isinstance(raw_variants, list) and raw_variants and item_type != "auction":
        sanitized_variants = []
        for sv in raw_variants:
            if not isinstance(sv, dict):
                continue
            _sv_accepts = _coerce_bool(sv.get("accepts_dirty_ep"), True)
            _sv_spend = (sv.get("spend_order") or "clean_first").strip()
            if not _sv_accepts and _sv_spend in ("dirty_only", "dirty_first"):
                _sv_spend = "clean_only"
            if _sv_spend == "dirty_only" and not _sv_accepts:
                _sv_accepts = True
            if _sv_spend == "clean_only":
                _sv_accepts = False
            _sv_price = _cap_int(sv.get("price"), 999_999)
            if item_type in ("bin", "raffle") and _sv_price is None:
                _sv_price = 0
            sanitized_variants.append({
                "label":            _sanitize_str(sv.get("label"), 30) or "Variant",
                "name":             _sanitize_str(sv.get("name"), 45) or "",
                "description":      _sanitize_description(sv.get("description")),
                "price":            _sv_price if item_type != "donate" else None,
                "stock":            _cap_int(sv.get("stock"), 999_999),
                "max_quantity":     _cap_int(sv.get("max_quantity"), 99),
                "accepts_dirty_ep": _sv_accepts,
                "spend_order":      _sv_spend,
                "cooldown":         (sv.get("cooldown") or "").strip() or None,
                "activate_at":      (sv.get("activate_at") or "").strip() or None,
                "deactivate_at":    (sv.get("deactivate_at") or "").strip() or None,
                "active":           _coerce_bool(sv.get("active"), True),
            })
        if sanitized_variants:
            item["variants"] = sanitized_variants
            # Sync top-level stock from variants (bin items only)
            if item_type in ("bin", "raffle"):
                if len(sanitized_variants) == 1:
                    item["stock"] = sanitized_variants[0]["stock"]
                else:
                    if any(sv["stock"] is None for sv in sanitized_variants):
                        item["stock"] = None
                    else:
                        item["stock"] = sum(sv["stock"] for sv in sanitized_variants)
    elif item_type != "auction":
        # Ensure no stale variants key if empty
        item.pop("variants", None)

    if _raw_creator:
        item["creator_discord_id"] = _raw_creator

    return item

def _collapse_default_single_variant(item: dict) -> dict:
    """Treat legacy top-level and implicit single-variant shapes as equivalent."""
    if not isinstance(item, dict):
        return {}
    out = dict(item)
    if out.get("type") == "auction":
        return out
    variants = out.get("variants")
    if not isinstance(variants, list) or len(variants) != 1:
        return out
    v = variants[0]
    if not isinstance(v, dict):
        return out
    v_name = (v.get("name") or "").strip()
    v_label = (v.get("label") or "").strip().lower()
    if v_name or v.get("description"):
        return out
    if v_label not in ("", "variant", "variant 1"):
        return out
    shared_keys = (
        "price", "stock", "max_quantity", "accepts_dirty_ep", "spend_order",
        "cooldown", "activate_at", "deactivate_at", "active",
    )
    for key in shared_keys:
        if v.get(key) != out.get(key):
            return out
    out.pop("variants", None)
    return out

def _canonical_item_for_compare(raw_item: dict | None) -> dict:
    """Build a stable, semantic representation for no-op checks and diffs."""
    if not isinstance(raw_item, dict):
        return {}
    canonical = _build_item(dict(raw_item))
    return _collapse_default_single_variant(canonical)

def _items_semantically_equal(old_item: dict | None, new_item: dict | None) -> bool:
    return _canonical_item_for_compare(old_item) == _canonical_item_for_compare(new_item)

def admin_write_item(item_id: str | None, fields: dict, is_new: bool,
                     actor: str = "unknown") -> dict:
    with _json_write_lock:
        return _admin_write_item(item_id, fields, is_new, actor)


def _admin_write_item(item_id: str | None, fields: dict, is_new: bool,
                      actor: str = "unknown") -> dict:
    """Create (is_new=True) or fully update (is_new=False) an item in shop_items.json.

    Returns ``{"ok": True, "item": {...}}`` or ``{"error": "..."}"""
    import re as _re

    if not (fields.get("name") or "").strip():
        return {"error": "Name is required"}

    _item_type_for_check = (fields.get("type") or "bin").strip().lower()
    _raw_variants = fields.get("variants")
    _has_variants = isinstance(_raw_variants, list) and len(_raw_variants) > 0

    if _has_variants and _item_type_for_check != "auction":
        # Per-variant validation
        _multi_variant = len(_raw_variants) > 1
        for _vi, _vf in enumerate(_raw_variants):
            if not isinstance(_vf, dict):
                continue
            _vlabel = (_vf.get("name") or "").strip() or (_vf.get("label") or f"Variant {_vi + 1}")
            # Multi-variant: require display name
            if _multi_variant and not (_vf.get("name") or "").strip():
                return {"error": f"Variant {_vi + 1}: Display name is required"}
            # Price: whole number check for bin variants
            if _item_type_for_check in ("bin", "raffle"):
                _vp_raw = _vf.get("price")
                if _vp_raw not in (None, "", "null"):
                    try:
                        _vpf = float(str(_vp_raw).strip())
                        if _vpf != int(_vpf):
                            return {"error": f"{_vlabel}: Price must be a whole number"}
                    except (TypeError, ValueError):
                        pass
            # EP / spend order consistency per variant
            _vso = (_vf.get("spend_order") or "").strip()
            _vdirty = _vf.get("accepts_dirty_ep")
            _vaccepts = _coerce_bool(_vdirty, True)
            if not _vaccepts and _vso in ("dirty_only", "dirty_first"):
                return {"error": f"{_vlabel}: Spend order '{_vso}' requires Accepts Dirty EP to be Yes"}
            if _vso == "dirty_only" and not _vaccepts:
                return {"error": f"{_vlabel}: Spend order 'dirty_only' requires Accepts Dirty EP to be Yes"}
            if _vso == "clean_only" and _vaccepts and _vdirty not in (None, ""):
                return {"error": f"{_vlabel}: Spend order 'clean_only' requires Accepts Dirty EP to be No"}
    else:
        # Top-level validation (no variants)
        if _item_type_for_check in ("bin", "raffle"):
            _price_raw = fields.get("price")
            if _price_raw not in (None, "", "null"):
                try:
                    _pf = float(str(_price_raw).strip())
                    if _pf != int(_pf):
                        return {"error": "Price must be a whole number (no decimal places)"}
                except (TypeError, ValueError):
                    pass

        _so_raw     = (fields.get("spend_order") or "").strip()
        _dirty_raw  = fields.get("accepts_dirty_ep")
        _accepts    = _coerce_bool(_dirty_raw, True)
        if not _accepts and _so_raw in ("dirty_only", "dirty_first"):
            return {"error": f"Spend order '{_so_raw}' requires Accepts Dirty EP to be Yes"}
        if _so_raw == "dirty_only" and not _accepts:
            return {"error": "Spend order 'dirty_only' requires Accepts Dirty EP to be Yes"}
        if _so_raw == "clean_only" and _accepts and _dirty_raw not in (None, ""):
            return {"error": "Spend order 'clean_only' requires Accepts Dirty EP to be No"}

    old_item = None

    with _json_write_lock:
        from shop.items import _load_json, _load_overrides
        items = _load_json()

        if is_new:
            new_id = (fields.get("id") or "").strip().lower()
            if not new_id:
                return {"error": "Item id is required"}
            if not _re.match(r'^[a-z0-9][a-z0-9\-]*$', new_id):
                return {"error": "Item id must be lowercase letters, numbers, and hyphens"}
            if any(i.get("id") == new_id for i in items):
                return {"error": f"An item with id '{new_id}' already exists"}
            fields["id"] = new_id
            item = _build_item(fields)
            items.append(item)
        else:
            idx = next((i for i, it in enumerate(items) if it.get("id") == item_id), None)
            if idx is None:
                return {"error": f"Item '{item_id}' not found in catalogue"}
            old_item     = dict(items[idx])            # snapshot for edit diff
            old_type     = items[idx].get("type")      # capture before overwrite
            old_cooldown = items[idx].get("cooldown")  # capture before overwrite
            # Preserve creator_discord_id if not explicitly provided in fields
            if "creator_discord_id" not in fields and items[idx].get("creator_discord_id"):
                fields["creator_discord_id"] = items[idx]["creator_discord_id"]
            fields["id"] = item_id
            _requested_active = _coerce_bool(fields.get("active"), True)
            item = _build_item(fields)
            if _requested_active and not item.get("active") and item.get("activate_at"):
                return {
                    "error": (
                        "This item is scheduled to auto-activate at "
                        f"{item['activate_at']}. Clear the 'Auto-activate at' "
                        "field to activate it now."
                    )
                }
            _override = _load_overrides().get(item_id) or {}
            if "_conversion_stocks" in fields and item.get("type") == "raffle":
                old_variants = old_item.get("variants") or []
                if len(old_variants) > 1:
                    current_stocks = [v.get("stock") for v in old_variants]
                else:
                    stock = _override.get("stock", old_item.get("stock"))
                    if stock is None and old_variants:
                        stock = old_variants[0].get("stock")
                    current_stocks = [stock]
                expected = fields["_conversion_stocks"]
                if (old_type != fields.get("_conversion_type") or not isinstance(expected, list)
                        or [_coerce_int(stock) for stock in expected] != current_stocks):
                    return {"error": "Item stock or type changed while editing. Refresh Manage Shop and try again."}
            _old_for_compare = dict(old_item)
            if "active" in _override:
                _old_for_compare["active"] = _override["active"]
            if _items_semantically_equal(_old_for_compare, item):
                return {"error": "No changes to save"}
            items[idx] = item

        if item.get("type") == "raffle" and os.path.isfile(_SHOP_DB):
            from contextlib import closing
            from shop.bin import _get_cycle_id
            with closing(sqlite3.connect(_SHOP_DB, timeout=5)) as raffle_conn:
                if raffle_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'raffle_rounds'"
                ).fetchone():
                    raffle_round = raffle_conn.execute(
                        "SELECT winner_count FROM raffle_rounds WHERE cycle_id = ? AND item_id = ?",
                        (_get_cycle_id(_now()), item["id"]),
                    ).fetchone()
                    if raffle_round and raffle_round[0] != item["winner_count"]:
                        return {"error": "The number of raffle winners cannot be changed after tickets are sold this cycle"}

        try:
            _atomic_write_json(_SHOP_ITEMS_JSON, items)
        except OSError as exc:
            return {"error": f"Failed to write catalogue: {exc}"}

    _reload_items()

    # Sync the DB overrides so they don't shadow the JSON values.
    if not is_new and os.path.isfile(_SHOP_DB):
        _sync_conn = None
        try:
            _sync_conn = sqlite3.connect(_SHOP_DB, timeout=5)
            _sync_conn.execute("PRAGMA journal_mode=WAL")
            _ov_row = _sync_conn.execute(
                "SELECT stock, active FROM item_overrides WHERE item_id = ?",
                (item["id"],),
            ).fetchone()
            if _ov_row is not None:
                _ov_stock, _ov_active = _ov_row[0], _ov_row[1]
                _new_stock = item.get("stock")
                _new_active = bool(item.get("active", True))
                _sets: list = []
                _params: list = []
                if _ov_stock != _new_stock:
                    _sets.append("stock = ?")
                    _params.append(_new_stock)
                if _ov_active is not None and bool(_ov_active) != _new_active:
                    _sets.append("active = ?")
                    _params.append(1 if _new_active else 0)
                if _sets:
                    _sets.append("updated_by = ?")
                    _params.append(actor)
                    _sets.append("updated_at = ?")
                    _params.append(_now_iso())
                    _params.append(item["id"])
                    _sync_conn.execute(
                        f"UPDATE item_overrides SET {', '.join(_sets)} "
                        "WHERE item_id = ?",
                        _params,
                    )
                    _sync_conn.commit()
        except sqlite3.Error:
            pass
        finally:
            if _sync_conn is not None:
                _sync_conn.close()
        _reload_items()

    # If activate_at is in the future, force the override to inactive
    if item.get("activate_at"):
        try:
            _sched_dt = _dt.fromisoformat(item["activate_at"].replace("Z", "+00:00"))
            if _sched_dt > _now():
                admin_set_override(item["id"], active=False, stock=None,
                                   updated_by="system:schedule")
        except (ValueError, TypeError):
            pass

    if not is_new:
        _evict_item_from_carts(item["id"])
        if old_cooldown != item.get("cooldown"):
            _clear_item_cooldowns(item["id"])
        # If type changed away from 'auction', cancel any live auctions for it
        if old_type == "auction" and item.get("type") != "auction":
            if os.path.isfile(_SHOP_DB):
                try:
                    conn = sqlite3.connect(_SHOP_DB, timeout=5)
                    conn.row_factory = sqlite3.Row
                    active = conn.execute(
                        "SELECT auction_id FROM auctions "
                        "WHERE item_id = ? AND status = 'active'",
                        (item["id"],),
                    ).fetchall()
                    conn.close()
                    for row in active:
                        admin_cancel_auction(
                            row["auction_id"],
                            f"system:type-change:{actor}",
                        )
                except sqlite3.Error as exc:
                    print(
                        f"[ADMIN] Failed to cancel auctions after type change "
                        f"for {item['id']}: {exc}",
                        file=sys.stderr,
                    )
    _log_details = {"item_id": item["id"], "name": item.get("name"), "type": item.get("type")}
    if is_new:
        _log_details["item"] = dict(item)
    elif old_item is not None:
        _old_for_diff = _canonical_item_for_compare(old_item)
        _new_for_diff = _canonical_item_for_compare(item)
        _diff = {}
        for _k in sorted(set(_old_for_diff.keys()) | set(_new_for_diff.keys())):
            if _k == "id":
                continue
            _ov, _nv = _old_for_diff.get(_k), _new_for_diff.get(_k)
            if _ov != _nv:
                _diff[_k] = [_ov, _nv]
        if _diff:
            # Resolve creator_discord_id values to usernames
            if "creator_discord_id" in _diff:
                from shop.creator import _resolve_creator_username
                _cr_old, _cr_new = _diff["creator_discord_id"]
                _diff["creator_discord_id"] = [
                    _resolve_creator_username(_cr_old) if _cr_old else _cr_old,
                    _resolve_creator_username(_cr_new) if _cr_new else _cr_new,
                ]
            _log_details["changes"] = _diff
    _log_admin_action(
        actor,
        "item_created" if is_new else "item_edited",
        item["id"],
        _log_details,
    )
    return {"ok": True, "item": item}

def admin_delete_item(item_id: str, actor: str = "unknown") -> dict:
    with _json_write_lock:
        return _admin_delete_item(item_id, actor)


def _admin_delete_item(item_id: str, actor: str = "unknown") -> dict:
    """Remove an item from shop_items.json. Returns ``{"ok": True}`` or ``{"error": "..."}``"""
    _deleted_item = None
    with _json_write_lock:
        from shop.items import _load_json
        items = _load_json()
        _deleted_item = next((i for i in items if i.get("id") == item_id), None)
        new_items = [i for i in items if i.get("id") != item_id]
        if len(new_items) == len(items):
            return {"error": f"Item '{item_id}' not found in catalogue"}
        try:
            _atomic_write_json(_SHOP_ITEMS_JSON, new_items)
        except OSError as exc:
            return {"error": f"Failed to write catalogue: {exc}"}
    _reload_items()

    # Cancel any active auctions for this item
    if os.path.isfile(_SHOP_DB):
        try:
            conn = sqlite3.connect(_SHOP_DB, timeout=5)
            conn.row_factory = sqlite3.Row
            active = conn.execute(
                "SELECT auction_id FROM auctions WHERE item_id = ? AND status = 'active'",
                (item_id,),
            ).fetchall()
            conn.close()
            for row in active:
                admin_cancel_auction(row["auction_id"], "system:item-deleted")
        except sqlite3.Error as exc:
            print(f"[ADMIN] Failed to cancel auctions for deleted item {item_id}: {exc}",
                  file=sys.stderr)

    _evict_item_from_carts(item_id)
    _del_d = {"item_id": item_id}
    if _deleted_item:
        _del_d["name"] = _deleted_item.get("name")
        _del_d["type"] = _deleted_item.get("type")
    _log_admin_action(actor, "item_deleted", item_id, _del_d)
    return {"ok": True}

def admin_reorder_items(ordered_ids: list, actor: str = "unknown",
                       moved_id: str | None = None,
                       from_pos: int | None = None,
                       to_pos: int | None = None) -> dict:
    """Rewrite shop_items.json so items appear in the order given by *ordered_ids*.

    IDs not present in *ordered_ids* are appended at the end (preserving
    their original relative order).  Returns ``{"ok": True}`` or ``{"error": ...}``.
    """
    if not isinstance(ordered_ids, list) or not ordered_ids:
        return {"error": "ordered_ids must be a non-empty list"}

    with _json_write_lock:
        from shop.items import _load_json
        items = _load_json()
        by_id = {it["id"]: it for it in items if "id" in it}

        reordered = []
        seen: set = set()
        for oid in ordered_ids:
            oid = str(oid).strip()
            if oid in by_id and oid not in seen:
                reordered.append(by_id[oid])
                seen.add(oid)
        # append any items not mentioned
        for it in items:
            if it.get("id") not in seen:
                reordered.append(it)

        try:
            _atomic_write_json(_SHOP_ITEMS_JSON, reordered)
        except OSError as exc:
            return {"error": f"Failed to write catalogue: {exc}"}

    _reload_items()
    _log_details: dict = {}
    if moved_id:
        _moved_item = by_id.get(moved_id)
        _log_details["item_id"] = moved_id
        _log_details["item_name"] = _moved_item.get("name", moved_id) if _moved_item else moved_id
        if from_pos is not None:
            _log_details["from_pos"] = from_pos
        if to_pos is not None:
            _log_details["to_pos"] = to_pos
    _log_admin_action(
        actor, "items_reordered", moved_id,
        _log_details,
    )
    return {"ok": True}

def admin_start_auction(item_id: str, starter_name: str) -> dict:
    """Create a new active auction instance for an auction-type item."""
    # Use unfiltered lookup
    all_items = admin_list_all_items_unfiltered()
    item = next((it for it in all_items if it.get("id") == item_id), None)
    if not item:
        return {"error": f"Item '{item_id}' not found in catalogue"}
    if item.get("type") != "auction":
        return {"error": f"Item '{item_id}' is not an auction-type item"}
    if not item.get("active", False):
        return {"error": f"Item '{item_id}' is inactive"}

    now = _now()
    now_iso = now.isoformat()

    # Reject if an active auction already exists for this item
    if os.path.isfile(_SHOP_DB):
        try:
            chk = sqlite3.connect(_SHOP_DB, timeout=5)
            row = chk.execute(
                "SELECT auction_id FROM auctions WHERE item_id = ? AND status = 'active'",
                (item_id,),
            ).fetchone()
            chk.close()
            if row:
                return {"error": f"An active auction for '{item_id}' already exists"}
        except sqlite3.Error as exc:
            return {"error": f"Database error: {exc}"}

    # Compute ends_at
    dur_type = item.get("duration_type") or "fixed"
    if dur_type == "eoc_minus_2":
        from shop.bin import _get_cycle_id, _get_cycle_bounds
        cid = _get_cycle_id(now)
        _, cycle_end = _get_cycle_bounds(cid)
        ends_at = cycle_end - _td(days=2)
        if ends_at <= now:
            _, cycle_end = _get_cycle_bounds(cid + 1)
            ends_at = cycle_end - _td(days=2)
    else:
        ends_at = now + _td(hours=int(item.get("duration_hours") or 48))

    # Hard cap: never exceed cycle_end − 2 days
    from shop.bin import _get_cycle_id, _get_cycle_bounds
    cid = _get_cycle_id(now)
    _, cycle_end = _get_cycle_bounds(cid)
    max_ends = cycle_end - _td(days=2)
    if ends_at > max_ends:
        ends_at = max_ends
    if ends_at <= now:
        return {"error": "Cannot start auction: end of cycle − 2 days has already passed"}

    auction_id = str(_uuid_mod.uuid4())

    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}

    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "INSERT INTO auctions "
            "(auction_id, item_id, status, current_highest_bid, "
            " current_highest_bidder_uuid, ends_at, created_at, extended) "
            "VALUES (?, ?, 'active', 0, NULL, ?, ?, 0)",
            (auction_id, item_id, ends_at.isoformat(), now_iso),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Failed to create auction: {exc}"}

    _log_admin_action(
        starter_name, "auction_started", auction_id,
        {"auction_id": auction_id, "item_id": item_id, "ends_at": ends_at.isoformat()},
    )
    return {
        "ok": True,
        "auction_id": auction_id,
        "item_id": item_id,
        "ends_at": ends_at.isoformat(),
        "started_by": starter_name,
    }

def _ensure_changes_log_indexes(conn: sqlite3.Connection) -> None:
    """Idempotently create performance indexes for admin_get_changes_log."""
    for s in [
        "CREATE INDEX IF NOT EXISTS idx_sal_actor     ON shop_admin_log (actor)",
        "CREATE INDEX IF NOT EXISTS idx_sal_action    ON shop_admin_log (action)",
        "CREATE INDEX IF NOT EXISTS idx_sal_target_id ON shop_admin_log (target_id)",
    ]:
        try:
            conn.execute(s)
        except sqlite3.OperationalError:
            pass

def admin_get_changes_log(
    page: int = 1, per_page: int = 50,
    actor: str | None = None,
    action: str | None = None,
    target_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    """Paginated view of admin action log.  Uses LIMIT N+1 to avoid
    COUNT(*) scans; returns ``has_more`` instead of a total count."""
    offset = (page - 1) * per_page
    fetch  = per_page + 1
    if not os.path.isfile(_SHOP_DB):
        return {"rows": [], "has_more": False, "page": page, "per_page": per_page}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_admin_log_table(conn)
        _ensure_changes_log_indexes(conn)
        conn.row_factory = sqlite3.Row

        w = ["1=1"]
        p: list = []
        if actor:
            w.append("actor LIKE ?")
            p.append(f"%{actor}%")
        if action:
            w.append("action = ?")
            p.append(action)
        if target_id:
            w.append("target_id = ?")
            p.append(target_id)
        if date_from:
            w.append("timestamp >= ?")
            p.append(date_from)
        if date_to:
            w.append("timestamp <= ?")
            p.append(date_to)

        where = " AND ".join(w)
        total_count = conn.execute(
            f"SELECT COUNT(*) FROM shop_admin_log WHERE {where}", p
        ).fetchone()[0]
        raw = conn.execute(
            f"SELECT id, timestamp, actor, action, target_id, details "
            f"FROM shop_admin_log WHERE {where} "
            f"ORDER BY timestamp DESC LIMIT ? OFFSET ?",
            p + [fetch, offset],
        ).fetchall()
        conn.close()

        has_more = len(raw) > per_page
        result = []
        for r in raw[:per_page]:
            details = None
            if r["details"]:
                try:
                    details = json.loads(r["details"])
                except (json.JSONDecodeError, TypeError):
                    details = {}
            result.append({
                "id":        r["id"],
                "timestamp": r["timestamp"],
                "actor":     r["actor"],
                "action":    r["action"],
                "target_id": r["target_id"],
                "details":   details,
            })
        import math as _math
        total_pages = max(1, _math.ceil(total_count / per_page))
        return {"rows": result, "has_more": has_more, "page": page, "per_page": per_page,
                "total_count": total_count, "total_pages": total_pages}
    except sqlite3.Error as exc:
        return {"rows": [], "has_more": False, "page": page, "per_page": per_page,
                "total_count": 0, "total_pages": 1, "error": str(exc)}

def admin_get_users() -> list:
    """Return aggregated per-user shop activity, served from a 60-second cache."""
    now = _time.monotonic()
    with _users_cache_lock:
        if _users_cache["data"] is not None and (now - _users_cache["ts"]) < _USERS_CACHE_TTL:
            return _users_cache["data"]
    result = _admin_get_users_uncached()
    with _users_cache_lock:
        _users_cache["data"] = result
        _users_cache["ts"]   = _time.monotonic()
    return result


def _admin_get_users_uncached() -> list:
    """Heavy computation: aggregate per-user shop activity from raw DB rows."""
    if not os.path.isfile(_SHOP_DB):
        return []
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.row_factory = sqlite3.Row

        # Aggregate purchases per user
        p_rows = conn.execute("""
            SELECT uuid, username,
                   MIN(purchased_at) AS first_seen,
                   MAX(purchased_at) AS last_p,
                   SUM(ep_spent) AS ep_total,
                   SUM(clean_ep_spent) AS ep_clean,
                   SUM(dirty_ep_spent) AS ep_dirty,
                   COUNT(*) AS orders,
                   SUM(CASE WHEN status='fulfilled' THEN 1 ELSE 0 END) AS fulfilled,
                   SUM(CASE WHEN status='rejected'  THEN 1 ELSE 0 END) AS rejected,
                   SUM(CASE WHEN status='pending'   THEN 1 ELSE 0 END) AS pending_count
            FROM bin_purchases GROUP BY uuid
        """).fetchall()

        # Aggregate bids per user
        b_rows = conn.execute("""
            SELECT b.uuid, b.username,
                   MIN(b.placed_at) AS first_seen,
                   MAX(b.placed_at) AS last_b,
                   COUNT(*) AS total_bids,
                   SUM(CASE WHEN a.status='active' THEN 1 ELSE 0 END) AS active_bids,
                   COUNT(DISTINCT CASE WHEN b.is_winning=1 AND a.status='closed'
                         THEN b.auction_id END) AS winning_bids
            FROM bids b LEFT JOIN auctions a ON a.auction_id = b.auction_id
            GROUP BY b.uuid
        """).fetchall()

        # Aggregate donations per user
        d_rows = conn.execute("""
            SELECT uuid, username,
                   MIN(submitted_at) AS first_seen,
                   MAX(submitted_at) AS last_d,
                   COUNT(*) AS donations
            FROM donation_tickets GROUP BY uuid
        """).fetchall()

        # Recent activity — last 5 per user, all types combined
        act_rows = conn.execute("""
            SELECT uuid, 'purchase' AS type, item_id AS item,
                   ep_spent AS ep, status, purchased_at AS date
            FROM bin_purchases
            UNION ALL
            SELECT b.uuid, 'bid', COALESCE(a.item_id,'') AS item,
                   b.amount AS ep,
                   CASE WHEN a.status='active' THEN 'active'
                        WHEN b.is_winning=1 AND a.status='closed' THEN 'won'
                        ELSE 'outbid' END AS status,
                   b.placed_at AS date
            FROM bids b LEFT JOIN auctions a ON a.auction_id = b.auction_id
            UNION ALL
            SELECT uuid, 'donation', '' AS item,
                   dirty_ep_to_grant AS ep, status, submitted_at AS date
            FROM donation_tickets
            ORDER BY date DESC
        """).fetchall()

        # Cart contents per user
        cart_rows = conn.execute(
            "SELECT mc_uuid, item_id, quantity FROM cart_items"
        ).fetchall()

        conn.close()
    except sqlite3.Error:
        return []

    uuid_to_discord, uuid_to_username, uuid_to_latest_username, uuid_aliases = _load_player_identity_maps()

    guild_member_uuids, guild_member_usernames = _load_current_guild_members()


    # Raw EP totals from _POINTS_DB (all completed cycles)
    raw_ep_by_uuid: dict = {}
    raw_ep_username_by_uuid: dict = {}
    if os.path.isfile(_POINTS_DB):
        try:
            from shop.bin import _get_cycle_id
            target_cycle = _get_cycle_id(_now()) - 1
            pts = sqlite3.connect(_POINTS_DB, timeout=5)
            pts.row_factory = sqlite3.Row
            if target_cycle > 0:
                try:
                    rows = pts.execute(
                        """
                        SELECT uuid,
                               MAX(username) AS username,
                               COALESCE(SUM(CASE WHEN cycle_id = ? THEN clean_ep ELSE 0 END), 0) AS prev_clean,
                               COALESCE(SUM(CASE WHEN cycle_id = ? THEN dirty_ep ELSE 0 END), 0) AS prev_dirty,
                               COALESCE(SUM(CASE WHEN cycle_id = ? THEN points  ELSE 0 END), 0) AS prev_points,
                               COALESCE(SUM(CASE WHEN cycle_id < ? THEN points  ELSE 0 END), 0) AS older_points
                        FROM esi_points
                        WHERE cycle_id <= ?
                        GROUP BY uuid
                        """,
                        (target_cycle, target_cycle, target_cycle,
                         target_cycle, target_cycle),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = pts.execute(
                        """
                        SELECT uuid,
                               MAX(username) AS username,
                               COALESCE(SUM(clean_ep), 0) AS prev_clean,
                               COALESCE(SUM(dirty_ep), 0) AS prev_dirty,
                               COALESCE(SUM(points), 0)   AS prev_points,
                               0 AS older_points
                        FROM esi_points
                        GROUP BY uuid
                        """
                    ).fetchall()
            else:
                rows = []
            for r in rows:
                uuid = r["uuid"]
                if not uuid:
                    continue
                pc = r["prev_clean"] or 0
                pd = r["prev_dirty"] or 0
                pp = r["prev_points"] or 0
                op = r["older_points"] or 0
                # Fallback for previous cycle when clean/dirty not populated
                if pc == 0 and pd == 0 and pp > 0:
                    pc = pp  # treat as all clean
                # Only the previous cycle keeps clean EP
                rc = pc
                rd = pd + op
                raw_ep_by_uuid[uuid] = {"rc": rc, "rd": rd}
                if r["username"]:
                    raw_ep_username_by_uuid[uuid] = r["username"]
            pts.close()
        except sqlite3.Error:
            pass
    # Keep users-tab balances consistent with the live shop balance endpoint.
    from shop.ep_balance import fetch_ep_balance
    _balance_cache: dict = {}

    def _make_balance(uuid: str) -> dict:
        if not uuid:
            return {
                "clean_total": 0,
                "clean_reserved": 0,
                "clean_free": 0,
                "dirty_total": 0,
                "dirty_reserved": 0,
                "dirty_free": 0,
                "total": 0,
                "free": 0,
            }
        if uuid not in _balance_cache:
            _balance_cache[uuid] = fetch_ep_balance(uuid)
        b = _balance_cache[uuid]
        ct = int(b.get("clean_ep", 0) or 0)
        dt = int(b.get("dirty_ep", 0) or 0)
        cr = min(int(b.get("reserved_clean", 0) or 0), ct)
        dr = min(int(b.get("reserved_dirty", 0) or 0), dt)
        return {
            "clean_total":    ct,
            "clean_reserved": cr,
            "clean_free":     ct - cr,
            "dirty_total":    dt,
            "dirty_reserved": dr,
            "dirty_free":     dt - dr,
            "total":          ct + dt,
            "free":           (ct - cr) + (dt - dr),
        }

    # Enrich cart with item catalogue data
    try:
        from shop.items import _load_json as _shop_items_json, _load_overrides, _merge as _merge_items
        _items_map = {it["id"]: it for it in _merge_items(_shop_items_json(), _load_overrides()) if "id" in it}
    except Exception:
        _items_map = {}

    def _ep_type_label(item: dict) -> str:
        if not item.get("accepts_dirty_ep", True): return "clean"
        so = item.get("spend_order", "clean_first")
        if so == "dirty_only": return "dirty"
        if so == "clean_only": return "clean"
        return "mixed"

    cart_by_uuid: dict = {}
    for r in cart_rows:
        it = _items_map.get(r["item_id"], {})
        cart_by_uuid.setdefault(r["mc_uuid"], []).append({
            "item_id":    r["item_id"],
            "item_name":  it.get("name", r["item_id"]),
            "type":       it.get("type", "bin"),
            "quantity":   r["quantity"] or 1,
            "price_each": it.get("price") or 0,
            "ep_type":    _ep_type_label(it),
        })

    # Merge aggregates into per-uuid user dicts
    users: dict = {}

    def _get(uuid, username):
        u_norm = (uuid or "").strip().lower()
        if uuid not in users and u_norm in users:
            return users[u_norm]
        if uuid not in users:
            curr_name = uuid_to_latest_username.get(u_norm) or uuid_to_username.get(uuid) or uuid_to_username.get(u_norm) or username
            users[uuid] = {
                "uuid":        uuid,
                "username":    curr_name,
                "discord_id":  uuid_to_discord.get(uuid) or uuid_to_discord.get(u_norm),
                "ep_total":    0, "ep_clean": 0, "ep_dirty": 0,
                "balance":     _make_balance(uuid),
                "orders":      0, "fulfilled": 0, "rejected": 0, "pending_count": 0,
                "bids":        0, "active_bids": 0, "winning_bids": 0,
                "donations":   0,
                "first_seen":  None,
                "last_activity": None,
                "cart":        cart_by_uuid.get(uuid, []),
                "aliases":     list(uuid_aliases.get(u_norm, set())),
            }
        return users[uuid]

    def _mindate(a, b):
        if a is None: return b
        if b is None: return a
        return a if a < b else b

    def _maxdate(a, b):
        if a is None: return b
        if b is None: return a
        return a if a > b else b

    for r in p_rows:
        u = _get(r["uuid"], r["username"])
        u["ep_total"]      += r["ep_total"]      or 0
        u["ep_clean"]      += r["ep_clean"]      or 0
        u["ep_dirty"]      += r["ep_dirty"]      or 0
        u["orders"]        += r["orders"]        or 0
        u["fulfilled"]     += r["fulfilled"]     or 0
        u["rejected"]      += r["rejected"]      or 0
        u["pending_count"] += r["pending_count"] or 0
        u["first_seen"]    = _mindate(u["first_seen"],   r["first_seen"])
        u["last_activity"] = _maxdate(u["last_activity"], r["last_p"])

    for r in b_rows:
        u = _get(r["uuid"], r["username"])
        u["bids"]         += r["total_bids"]   or 0
        u["active_bids"]  += r["active_bids"]  or 0
        u["winning_bids"] += r["winning_bids"] or 0
        u["first_seen"]    = _mindate(u["first_seen"],   r["first_seen"])
        u["last_activity"] = _maxdate(u["last_activity"], r["last_b"])

    for r in d_rows:
        u = _get(r["uuid"], r["username"])
        u["donations"]    += r["donations"] or 0
        u["first_seen"]    = _mindate(u["first_seen"],   r["first_seen"])
        u["last_activity"] = _maxdate(u["last_activity"], r["last_d"])

    # Surface cart-only users (have a saved cart but no purchases/bids/donations yet)
    for mc_uuid in cart_by_uuid:
        if mc_uuid not in users:
            u_norm = mc_uuid.strip().lower()
            username = uuid_to_latest_username.get(u_norm) or uuid_to_username.get(mc_uuid, mc_uuid[:8] + "\u2026")
            _get(mc_uuid, username)

    # Surface EP-only users (earned EP in the points cycle but no shop activity yet)
    for mc_uuid, raw in raw_ep_by_uuid.items():
        if mc_uuid in users:
            continue
        if (raw.get("rc", 0) or 0) <= 0 and (raw.get("rd", 0) or 0) <= 0:
            continue
        u_norm = mc_uuid.strip().lower()
        username = (
            uuid_to_latest_username.get(u_norm)
            or uuid_to_username.get(mc_uuid)
            or raw_ep_username_by_uuid.get(mc_uuid)
            or (mc_uuid[:8] + "\u2026")
        )
        _get(mc_uuid, username)

    # Surface all current guild members so all members can be viewed/managed
    for uid_norm, curr_uname in uuid_to_latest_username.items():
        if uid_norm not in users:
            _get(uid_norm, curr_uname)

    # Keep only users who are current guild members
    if guild_member_uuids or guild_member_usernames:
        filtered_users: dict = {}
        for uid, user_data in users.items():
            uid_l = (uid or "").strip().lower()
            uname_l = (user_data.get("username") or "").strip().lower()
            if (uid_l and uid_l in guild_member_uuids) or (uname_l and uname_l in guild_member_usernames):
                filtered_users[uid] = user_data
        users = filtered_users

    # Attach recent activity
    recent_by_uuid: dict = {}
    for r in act_rows:
        uid = r["uuid"]
        lst = recent_by_uuid.setdefault(uid, [])
        if len(lst) < 5:
            lst.append({
                "type":   r["type"],
                "item":   r["item"]   or "",
                "ep":     r["ep"]     or 0,
                "status": r["status"] or "",
                "date":   r["date"]   or "",
            })

    for u in users.values():
        u["recent"] = recent_by_uuid.get(u["uuid"], [])

    # Attach shop ban status
    banned_uuids = _get_banned_uuids()
    for u in users.values():
        u["shop_banned"] = u["uuid"] in banned_uuids

    # Attach admin notes
    notes_by_uuid = _get_all_user_notes()
    for u in users.values():
        u["notes"] = notes_by_uuid.get(u["uuid"], [])

    # Attach purchase limits
    limits_map = _get_all_user_limits()
    for u in users.values():
        u["limits"] = limits_map.get(u["uuid"])

    return list(users.values())

def admin_set_shop_enabled(enabled: bool, actor: str = "unknown") -> dict:
    """Persist global shop enabled state and add an admin audit entry."""
    from shop.state import set_shop_enabled
    result = set_shop_enabled(bool(enabled), actor=actor)
    if result.get("ok"):
        _log_admin_action(
            actor,
            "shop_enabled" if enabled else "shop_disabled",
            None,
            {"shop_enabled": bool(enabled)},
        )
    return result

# Shop ban system
def _ensure_shop_bans_table(conn: sqlite3.Connection) -> None:
    """Create shop_bans if it doesn't exist (idempotent)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS shop_bans (
            uuid        TEXT PRIMARY KEY,
            discord_id  TEXT,
            username    TEXT NOT NULL DEFAULT '',
            reason      TEXT NOT NULL DEFAULT '',
            banned_by   TEXT NOT NULL DEFAULT '',
            banned_at   TEXT NOT NULL,
            unbanned_at TEXT
        )
    """)

def _get_banned_uuids() -> set:
    """Return the set of currently-banned UUIDs."""
    if not os.path.isfile(_SHOP_DB):
        return set()
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_shop_bans_table(conn)
        rows = conn.execute(
            "SELECT uuid FROM shop_bans WHERE unbanned_at IS NULL"
        ).fetchall()
        conn.close()
        return {r[0] for r in rows}
    except sqlite3.Error:
        return set()

def is_shop_banned(uuid: str, *, fail_closed: bool = False) -> bool:
    """Check if a player UUID is currently banned from the shop."""
    if not uuid or not os.path.isfile(_SHOP_DB):
        return fail_closed
    conn = None
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_shop_bans_table(conn)
        row = conn.execute(
            "SELECT 1 FROM shop_bans WHERE uuid = ? AND unbanned_at IS NULL",
            (uuid,),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return fail_closed
    finally:
        if conn is not None:
            conn.close()

def admin_ban_user(uuid: str, reason: str, actor: str) -> dict:
    """Ban a user from the shop. Sends a DM card notification."""
    if not reason:
        return {"error": "Reason is required"}
    if not uuid:
        return {"error": "UUID is required"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}

    now_iso = _now_iso()
    # Resolve username + discord_id
    matches = _cfg_load_json(_USERNAME_MATCHES_JSON) or {}
    discord_id = None
    username = uuid[:8] + "\u2026"
    for did, entry in matches.items():
        if isinstance(entry, dict) and entry.get("uuid") == uuid:
            discord_id = did
            username = entry.get("username") or username
            break

    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_shop_bans_table(conn)

        # Check if already banned
        existing = conn.execute(
            "SELECT unbanned_at FROM shop_bans WHERE uuid = ?",
            (uuid,),
        ).fetchone()
        if existing and existing[0] is None:
            conn.close()
            return {"error": "User is already banned"}

        if existing:
            # Re-ban: update the existing row
            conn.execute(
                "UPDATE shop_bans SET discord_id = ?, username = ?, reason = ?, "
                "banned_by = ?, banned_at = ?, unbanned_at = NULL WHERE uuid = ?",
                (discord_id, username, reason, actor, now_iso, uuid),
            )
        else:
            conn.execute(
                "INSERT INTO shop_bans (uuid, discord_id, username, reason, banned_by, banned_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (uuid, discord_id, username, reason, actor, now_iso),
            )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}

    # DM the user
    if discord_id:
        _dm_card_in_background(
            discord_id, "shop_banned", "Shop Access", 0,
            fields=[
                ("REASON", reason[:50]),
                ("BY", actor[:30]),
                ("STATUS", "Banned"),
            ],
            fallback_text=f"You have been banned from the ESI shop by {actor}. Reason: {reason}",
        )

    _log_admin_action(
        actor, "user_shop_banned", uuid,
        {"uuid": uuid, "username": username, "reason": reason},
    )
    _invalidate_users_cache()

    # Automatically revoke creator status if user has creator flag (without DM)
    if discord_id:
        try:
            from shop.creator import is_creator as _is_creator_check, revoke_creator_flag as _revoke_creator_flag
            if _is_creator_check(discord_id):
                _revoke_creator_flag(discord_id, f"system:banned_by_{actor}", username, notify=False)
        except Exception:
            pass

    return {"ok": True, "uuid": uuid, "banned_at": now_iso}

def admin_unban_user(uuid: str, actor: str) -> dict:
    """Unban a user from the shop. Sends a DM card notification."""
    if not uuid:
        return {"error": "UUID is required"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}

    now_iso = _now_iso()

    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_shop_bans_table(conn)
        row = conn.execute(
            "SELECT discord_id, username FROM shop_bans WHERE uuid = ? AND unbanned_at IS NULL",
            (uuid,),
        ).fetchone()
        if not row:
            conn.close()
            return {"error": "User is not banned"}
        discord_id = row[0]
        username = row[1] or uuid[:8]

        conn.execute(
            "UPDATE shop_bans SET unbanned_at = ? WHERE uuid = ? AND unbanned_at IS NULL",
            (now_iso, uuid),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}

    # DM the user
    if discord_id:
        _dm_card_in_background(
            discord_id, "shop_unbanned", "Shop Access", 0,
            fields=[
                ("REASON", "Access restored"),
                ("BY", actor[:30]),
                ("STATUS", "Restored"),
            ],
            fallback_text=f"Your ESI shop access has been restored by {actor}.",
        )

    _log_admin_action(
        actor, "user_shop_unbanned", uuid,
        {"uuid": uuid, "username": username},
    )
    _invalidate_users_cache()
    return {"ok": True, "uuid": uuid, "unbanned_at": now_iso}

# User purchase limits
def _ensure_user_limits_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_limits (
            uuid                    TEXT PRIMARY KEY,
            max_ep_per_cycle        INTEGER,
            max_purchases_per_cycle INTEGER
        )
    """)

def get_user_limits(uuid: str) -> dict | None:
    """Return limits for a user, or None if no limits set."""
    if not uuid or not os.path.isfile(_SHOP_DB):
        return None
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_user_limits_table(conn)
        row = conn.execute(
            "SELECT max_ep_per_cycle, max_purchases_per_cycle FROM user_limits WHERE uuid = ?",
            (uuid,),
        ).fetchone()
        conn.close()
        if not row:
            return None
        return {"max_ep_per_cycle": row[0], "max_purchases_per_cycle": row[1]}
    except sqlite3.Error:
        return None

def set_user_limits(uuid: str, max_ep: int | None, max_purchases: int | None, actor: str) -> dict:
    """Set purchase limits for a user. None = no limit."""
    if not uuid:
        return {"error": "UUID is required"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    # Treat 0 and negative as "no limit"
    if max_ep is not None and max_ep <= 0:
        max_ep = None
    if max_purchases is not None and max_purchases <= 0:
        max_purchases = None
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_user_limits_table(conn)
        if max_ep is None and max_purchases is None:
            conn.execute("DELETE FROM user_limits WHERE uuid = ?", (uuid,))
        else:
            conn.execute(
                "INSERT INTO user_limits (uuid, max_ep_per_cycle, max_purchases_per_cycle) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(uuid) DO UPDATE SET "
                "max_ep_per_cycle = excluded.max_ep_per_cycle, "
                "max_purchases_per_cycle = excluded.max_purchases_per_cycle",
                (uuid, max_ep, max_purchases),
            )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    _log_admin_action(actor, "user_limits_changed", uuid, {
        "uuid": uuid, "max_ep_per_cycle": max_ep, "max_purchases_per_cycle": max_purchases,
    })
    _invalidate_users_cache()
    return {"ok": True, "max_ep_per_cycle": max_ep, "max_purchases_per_cycle": max_purchases}

def _get_all_user_limits() -> dict:
    """Return {uuid: {max_ep_per_cycle, max_purchases_per_cycle}} for all users with limits."""
    if not os.path.isfile(_SHOP_DB):
        return {}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_user_limits_table(conn)
        rows = conn.execute(
            "SELECT uuid, max_ep_per_cycle, max_purchases_per_cycle FROM user_limits"
        ).fetchall()
        conn.close()
        return {r[0]: {"max_ep_per_cycle": r[1], "max_purchases_per_cycle": r[2]} for r in rows}
    except sqlite3.Error:
        return {}

# User notes system (internal admin-only notes)
def _ensure_user_notes_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_notes (
            id         TEXT PRIMARY KEY,
            uuid       TEXT NOT NULL,
            note       TEXT NOT NULL,
            actor      TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_notes_uuid ON user_notes (uuid)"
    )

def get_user_notes(uuid: str) -> list:
    """Return all notes for a user, newest first."""
    if not uuid or not os.path.isfile(_SHOP_DB):
        return []
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_user_notes_table(conn)
        rows = conn.execute(
            "SELECT id, note, actor, created_at FROM user_notes "
            "WHERE uuid = ? ORDER BY created_at DESC",
            (uuid,),
        ).fetchall()
        conn.close()
        return [{"id": r[0], "note": r[1], "actor": r[2], "created_at": r[3]} for r in rows]
    except sqlite3.Error:
        return []

def add_user_note(uuid: str, note: str, actor: str) -> dict:
    """Add an internal note to a user."""
    if not uuid:
        return {"error": "UUID is required"}
    note = (note or "").strip()[:200]
    if not note:
        return {"error": "Note cannot be empty"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    now_iso = _now_iso()
    note_id = str(_uuid_mod.uuid4())
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_user_notes_table(conn)
        conn.execute(
            "INSERT INTO user_notes (id, uuid, note, actor, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (note_id, uuid, note, actor, now_iso),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    _invalidate_users_cache()
    return {"ok": True, "id": note_id, "note": note, "actor": actor, "created_at": now_iso}

def delete_user_note(note_id: str) -> dict:
    """Delete a note by ID."""
    if not note_id or not os.path.isfile(_SHOP_DB):
        return {"error": "Note not found"}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_user_notes_table(conn)
        cur = conn.execute("DELETE FROM user_notes WHERE id = ?", (note_id,))
        conn.commit()
        conn.close()
        if cur.rowcount == 0:
            return {"error": "Note not found"}
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    _invalidate_users_cache()
    return {"ok": True}

def _get_all_user_notes() -> dict:
    """Return {uuid: [notes]} for all users. Used by admin_get_users."""
    if not os.path.isfile(_SHOP_DB):
        return {}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_user_notes_table(conn)
        rows = conn.execute(
            "SELECT id, uuid, note, actor, created_at FROM user_notes "
            "ORDER BY created_at DESC"
        ).fetchall()
        conn.close()
        result: dict = {}
        for r in rows:
            result.setdefault(r[1], []).append(
                {"id": r[0], "note": r[2], "actor": r[3], "created_at": r[4]}
            )
        return result
    except sqlite3.Error:
        return {}

# EP adjustment system
def admin_adjust_ep(
    uuid: str,
    amount: int,
    ep_type: str,
    reason: str,
    actor: str,
    *,
    notify: bool = True,
    adjustment_id: str | None = None,
) -> dict:
    """Grant or deduct EP for a user. amount can be positive (grant) or negative (deduct)."""
    if not uuid:
        return {"error": "UUID is required"}
    if not amount:
        return {"error": "Amount must be non-zero"}
    if ep_type not in ("clean", "dirty"):
        return {"error": "ep_type must be 'clean' or 'dirty'"}
    if not reason:
        return {"error": "Reason is required"}
    if abs(amount) > 100000:
        return {"error": "Amount cannot exceed 100,000"}
    # Overdraft check: cannot deduct more than the user's current balance
    if amount < 0:
        from shop.ep_balance import fetch_ep_balance
        bal = fetch_ep_balance(uuid)
        available = bal.get("clean_ep", 0) if ep_type == "clean" else bal.get("dirty_ep", 0)
        if abs(amount) > available:
            return {"error": f"Cannot deduct {abs(amount)} {ep_type} EP — user only has {available}"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    now_iso = _now_iso()
    adj_id = adjustment_id or str(_uuid_mod.uuid4())
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        from shop.ep_balance import _ensure_ep_adjustments_table
        _ensure_ep_adjustments_table(conn)
        existing = conn.execute(
            "SELECT id, created_at FROM ep_adjustments WHERE id = ?",
            (adj_id,),
        ).fetchone()
        if existing:
            conn.close()
            return {
                "ok": True, "id": existing[0], "uuid": uuid, "amount": amount,
                "ep_type": ep_type, "created_at": existing[1], "idempotent": True,
            }
        conn.execute(
            "INSERT INTO ep_adjustments (id, uuid, amount, ep_type, reason, actor, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (adj_id, uuid, amount, ep_type, reason, actor, now_iso),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}

    # Resolve discord_id for DM
    matches = _cfg_load_json(_USERNAME_MATCHES_JSON) or {}
    discord_id = None
    username = uuid[:8] + "\u2026"
    for did, entry in matches.items():
        if isinstance(entry, dict) and entry.get("uuid") == uuid:
            discord_id = did
            username = entry.get("username") or username
            break

    # DM notification
    if notify and discord_id:
        sign = "+" if amount > 0 else ""
        card_type = "ep_granted" if amount > 0 else "ep_deducted"
        _dm_card_in_background(
            discord_id, card_type,
            "EP Adjustment", 0,
            fields=[
                ("REASON", reason[:50]),
                ("AMOUNT", f"{sign}{amount:,} {ep_type.title()} EP"),
                ("BY", actor[:30]),
            ],
            fallback_text=f"Your EP balance has been adjusted by {actor}: {sign}{amount} {ep_type} EP. Reason: {reason}",
        )

    _log_admin_action(
        actor, "ep_adjusted", uuid,
        {"uuid": uuid, "username": username, "amount": amount,
         "ep_type": ep_type, "reason": reason},
    )
    _invalidate_users_cache()
    return {"ok": True, "id": adj_id, "uuid": uuid, "amount": amount,
            "ep_type": ep_type, "created_at": now_iso}


# Admin panel ban system (separate from shop bans)
def _ensure_admin_bans_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS admin_bans (
            discord_id  TEXT PRIMARY KEY,
            username    TEXT NOT NULL DEFAULT '',
            reason      TEXT NOT NULL DEFAULT '',
            banned_by   TEXT NOT NULL DEFAULT '',
            banned_at   TEXT NOT NULL,
            unbanned_at TEXT
        )
    """)

def _get_admin_banned_ids() -> set:
    if not os.path.isfile(_SHOP_DB):
        return set()
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_admin_bans_table(conn)
        rows = conn.execute(
            "SELECT discord_id FROM admin_bans WHERE unbanned_at IS NULL"
        ).fetchall()
        conn.close()
        return {r[0] for r in rows}
    except sqlite3.Error:
        return set()

def is_admin_banned(discord_id: str) -> bool:
    if not discord_id or not os.path.isfile(_SHOP_DB):
        return False
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_admin_bans_table(conn)
        row = conn.execute(
            "SELECT 1 FROM admin_bans WHERE discord_id = ? AND unbanned_at IS NULL",
            (discord_id,),
        ).fetchone()
        conn.close()
        return row is not None
    except sqlite3.Error:
        return False

def admin_ban_admin(discord_id: str, username: str, reason: str, actor: str) -> dict:
    """Ban a user from the manage shop panel."""
    if not reason:
        return {"error": "Reason is required"}
    if not discord_id:
        return {"error": "Discord ID is required"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    now_iso = _now_iso()
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_admin_bans_table(conn)
        existing = conn.execute(
            "SELECT unbanned_at FROM admin_bans WHERE discord_id = ?",
            (discord_id,),
        ).fetchone()
        if existing and existing[0] is None:
            conn.close()
            return {"error": "User is already banned from admin"}
        if existing:
            conn.execute(
                "UPDATE admin_bans SET username = ?, reason = ?, banned_by = ?, "
                "banned_at = ?, unbanned_at = NULL WHERE discord_id = ?",
                (username, reason, actor, now_iso, discord_id),
            )
        else:
            conn.execute(
                "INSERT INTO admin_bans (discord_id, username, reason, banned_by, banned_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (discord_id, username, reason, actor, now_iso),
            )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    _dm_card_in_background(
        discord_id, "shop_banned", "Manage Shop Access", 0,
        fields=[
            ("REASON", reason[:50]),
            ("BY", actor[:30]),
            ("STATUS", "Admin Banned"),
        ],
        fallback_text=f"You have been banned from the ESI manage shop by {actor}. Reason: {reason}",
    )
    _log_admin_action(
        actor, "user_admin_banned", discord_id,
        {"discord_id": discord_id, "username": username, "reason": reason},
    )
    _invalidate_users_cache()
    return {"ok": True, "discord_id": discord_id, "banned_at": now_iso}

def admin_unban_admin(discord_id: str, actor: str) -> dict:
    """Unban a user from the manage shop panel."""
    if not discord_id:
        return {"error": "Discord ID is required"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    now_iso = _now_iso()
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_admin_bans_table(conn)
        row = conn.execute(
            "SELECT username FROM admin_bans WHERE discord_id = ? AND unbanned_at IS NULL",
            (discord_id,),
        ).fetchone()
        if not row:
            conn.close()
            return {"error": "User is not admin-banned"}
        username = row[0] or discord_id
        conn.execute(
            "UPDATE admin_bans SET unbanned_at = ? WHERE discord_id = ? AND unbanned_at IS NULL",
            (now_iso, discord_id),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    _dm_card_in_background(
        discord_id, "shop_unbanned", "Manage Shop Access", 0,
        fields=[
            ("REASON", "Admin access restored"),
            ("BY", actor[:30]),
            ("STATUS", "Restored"),
        ],
        fallback_text=f"Your ESI manage shop access has been restored by {actor}.",
    )
    _log_admin_action(
        actor, "user_admin_unbanned", discord_id,
        {"discord_id": discord_id, "username": username},
    )
    _invalidate_users_cache()
    return {"ok": True, "discord_id": discord_id, "unbanned_at": now_iso}

def admin_get_raw_config() -> list | dict:
    """Return the raw shop_items.json content."""
    if not os.path.isfile(_SHOP_ITEMS_JSON):
        return []
    try:
        with open(_SHOP_ITEMS_JSON, encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return []

# Privilege escalation approval system

def _ensure_privilege_tables(conn: sqlite3.Connection) -> None:
    """Create privilege approval tables (idempotent)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS approved_privilege_levels (
            discord_id     TEXT PRIMARY KEY,
            approved_level INTEGER NOT NULL DEFAULT 0,
            updated_at     TEXT NOT NULL,
            updated_by     TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS privilege_approvals (
            id              TEXT PRIMARY KEY,
            discord_id      TEXT NOT NULL,
            username        TEXT NOT NULL DEFAULT '',
            requested_level INTEGER NOT NULL,
            previous_level  INTEGER NOT NULL DEFAULT 0,
            status          TEXT NOT NULL DEFAULT 'pending',
            created_at      TEXT NOT NULL,
            resolved_at     TEXT,
            resolved_by     TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS shop_admin_permission_overrides (
            discord_id      TEXT PRIMARY KEY,
            username        TEXT NOT NULL DEFAULT '',
            override_level  INTEGER NOT NULL,
            updated_at      TEXT NOT NULL,
            updated_by      TEXT
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pa_discord ON privilege_approvals (discord_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pa_status ON privilege_approvals (status)"
    )


def get_approved_privilege_level(discord_id: str) -> int:
    """Return the owner-approved privilege level for a user.

    0 = not approved, 1 = chief, 2 = parliament.
    """
    if not discord_id or not os.path.isfile(_SHOP_DB):
        return 0
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        row = conn.execute(
            "SELECT approved_level FROM approved_privilege_levels WHERE discord_id = ?",
            (discord_id,),
        ).fetchone()
        conn.close()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def get_approved_privilege_levels() -> dict:
    """Return {discord_id: approved_level} for all owner-approved privilege rows."""
    if not os.path.isfile(_SHOP_DB):
        return {}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        rows = conn.execute(
            "SELECT discord_id, approved_level FROM approved_privilege_levels"
        ).fetchall()
        conn.close()
        result = {}
        for r in rows:
            if not r or not r[0]:
                continue
            try:
                result[str(r[0])] = max(0, min(2, int(r[1])))
            except (TypeError, ValueError):
                result[str(r[0])] = 0
        return result
    except sqlite3.Error:
        return {}


def get_shop_admin_permission_override(discord_id: str) -> int | None:
    """Return an explicit shop-admin permission override, if one exists.

    None means "use the user's default Discord/OWNER-derived level".
    0 = no shop-admin access, 1 = chief, 2 = parliament.
    """
    if not discord_id or not os.path.isfile(_SHOP_DB):
        return None
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        row = conn.execute(
            "SELECT override_level FROM shop_admin_permission_overrides WHERE discord_id = ?",
            (discord_id,),
        ).fetchone()
        conn.close()
        return int(row[0]) if row else None
    except sqlite3.Error:
        return None


def get_shop_admin_permission_overrides() -> dict:
    """Return {discord_id: override_level} for all explicit permission overrides."""
    if not os.path.isfile(_SHOP_DB):
        return {}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        rows = conn.execute(
            "SELECT discord_id, override_level FROM shop_admin_permission_overrides"
        ).fetchall()
        conn.close()
        return {str(r[0]): int(r[1]) for r in rows if r and r[0]}
    except sqlite3.Error:
        return {}


def set_shop_admin_permission_override(
    discord_id: str,
    username: str,
    override_level: int,
    actor: str,
) -> dict:
    """Set an explicit shop-admin permission override for a user."""
    if not discord_id:
        return {"error": "Discord ID is required"}
    try:
        level = int(override_level)
    except (TypeError, ValueError):
        return {"error": "Permission level must be an integer"}
    if level < 0 or level > 2:
        return {"error": "Permission level must be between 0 and 2"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    now_iso = _now_iso()
    username = (username or "").strip()[:80]
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        conn.execute(
            "INSERT INTO shop_admin_permission_overrides "
            "(discord_id, username, override_level, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET "
            "  username = excluded.username, "
            "  override_level = excluded.override_level, "
            "  updated_at = excluded.updated_at, "
            "  updated_by = excluded.updated_by",
            (discord_id, username, level, now_iso, actor),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    _log_admin_action(
        actor,
        "shop_permission_level_set",
        discord_id,
        {"discord_id": discord_id, "username": username, "level": level},
    )
    _invalidate_users_cache()
    return {
        "ok": True,
        "discord_id": discord_id,
        "username": username,
        "override_level": level,
        "updated_at": now_iso,
    }


def reset_shop_admin_permission_override(discord_id: str, username: str, actor: str) -> dict:
    """Clear an explicit shop-admin permission override."""
    if not discord_id:
        return {"error": "Discord ID is required"}
    if not os.path.isfile(_SHOP_DB):
        return {"error": "Shop database unavailable"}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        conn.execute(
            "DELETE FROM shop_admin_permission_overrides WHERE discord_id = ?",
            (discord_id,),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    username = (username or "").strip()[:80]
    _log_admin_action(
        actor,
        "shop_permission_level_reset",
        discord_id,
        {"discord_id": discord_id, "username": username},
    )
    _invalidate_users_cache()
    return {"ok": True, "discord_id": discord_id, "reset": True}


def ensure_privilege_approval(
    discord_id: str, username: str,
    requested_level: int, previous_level: int,
) -> dict | None:
    """Create a pending privilege approval if one doesn't already exist.

    Returns the approval dict, or None if a pending one already exists.
    """
    if not discord_id or not os.path.isfile(_SHOP_DB):
        return None
    now_iso = _now_iso()
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        # Check for an existing pending approval at this level or higher
        existing = conn.execute(
            "SELECT id FROM privilege_approvals "
            "WHERE discord_id = ? AND status = 'pending' AND requested_level >= ?",
            (discord_id, requested_level),
        ).fetchone()
        if existing:
            conn.close()
            return None  # already pending
        # Cancel any lower pending approval (e.g. chief pending but now needs parliament)
        conn.execute(
            "UPDATE privilege_approvals SET status = 'superseded', resolved_at = ? "
            "WHERE discord_id = ? AND status = 'pending' AND requested_level < ?",
            (now_iso, discord_id, requested_level),
        )
        approval_id = str(_uuid_mod.uuid4())
        conn.execute(
            "INSERT INTO privilege_approvals "
            "(id, discord_id, username, requested_level, previous_level, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'pending', ?)",
            (approval_id, discord_id, username, requested_level, previous_level, now_iso),
        )
        conn.commit()
        conn.close()
        _log_admin_action(
            "system", "privilege_approval_created", discord_id,
            {"discord_id": discord_id, "username": username,
             "requested_level": requested_level, "previous_level": previous_level},
        )
        return {
            "id": approval_id, "discord_id": discord_id,
            "username": username, "requested_level": requested_level,
            "previous_level": previous_level, "status": "pending",
            "created_at": now_iso,
        }
    except sqlite3.Error:
        return None

def get_pending_privilege_approval_for_user(discord_id: str) -> dict | None:
    """Return the highest pending privilege approval for a specific user."""
    if not discord_id or not os.path.isfile(_SHOP_DB):
        return None
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, discord_id, username, requested_level, previous_level, "
            "       status, created_at "
            "FROM privilege_approvals "
            "WHERE discord_id = ? AND status = 'pending' "
            "ORDER BY requested_level DESC, created_at DESC "
            "LIMIT 1",
            (discord_id,),
        ).fetchone()
        conn.close()
        return dict(row) if row else None
    except sqlite3.Error:
        return None


def get_pending_privilege_approvals() -> list:
    """Return all pending privilege approvals (for the owner's queue view)."""
    if not os.path.isfile(_SHOP_DB):
        return []
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, discord_id, username, requested_level, previous_level, "
            "       status, created_at "
            "FROM privilege_approvals WHERE status = 'pending' "
            "ORDER BY created_at ASC"
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []


def approve_privilege(approval_id: str, actor: str) -> dict:
    """Approve a privilege escalation request."""
    if not approval_id or not os.path.isfile(_SHOP_DB):
        return {"error": "Approval not found"}
    now_iso = _now_iso()
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM privilege_approvals WHERE id = ? AND status = 'pending'",
            (approval_id,),
        ).fetchone()
        if not row:
            conn.close()
            return {"error": "Approval not found or already resolved"}
        discord_id = row["discord_id"]
        requested_level = row["requested_level"]
        username = row["username"]
        conn.execute(
            "UPDATE privilege_approvals SET status = 'approved', "
            "resolved_at = ?, resolved_by = ? WHERE id = ?",
            (now_iso, actor, approval_id),
        )
        conn.execute(
            "INSERT INTO approved_privilege_levels (discord_id, approved_level, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET "
            "  approved_level = excluded.approved_level, "
            "  updated_at = excluded.updated_at, "
            "  updated_by = excluded.updated_by",
            (discord_id, requested_level, now_iso, actor),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    level_name = "Parliament" if requested_level >= 2 else "Chief"
    _log_admin_action(
        actor, "privilege_approved", discord_id,
        {"discord_id": discord_id, "username": username,
         "level": requested_level, "level_name": level_name},
    )
    return {"ok": True, "approval_id": approval_id, "discord_id": discord_id,
            "level": requested_level, "level_name": level_name}


def reject_privilege(approval_id: str, actor: str) -> dict:
    """Reject a privilege escalation request."""
    if not approval_id or not os.path.isfile(_SHOP_DB):
        return {"error": "Approval not found"}
    now_iso = _now_iso()
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_privilege_tables(conn)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM privilege_approvals WHERE id = ? AND status = 'pending'",
            (approval_id,),
        ).fetchone()
        if not row:
            conn.close()
            return {"error": "Approval not found or already resolved"}
        discord_id = row["discord_id"]
        username = row["username"]
        requested_level = row["requested_level"]
        conn.execute(
            "UPDATE privilege_approvals SET status = 'rejected', "
            "resolved_at = ?, resolved_by = ? WHERE id = ?",
            (now_iso, actor, approval_id),
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"error": f"Database error: {exc}"}
    level_name = "Parliament" if requested_level >= 2 else "Chief"
    _log_admin_action(
        actor, "privilege_rejected", discord_id,
        {"discord_id": discord_id, "username": username,
         "level": requested_level, "level_name": level_name},
    )
    return {"ok": True, "approval_id": approval_id, "discord_id": discord_id}
