import os
import sqlite3
import sys
import uuid as _uuid_mod
from datetime import datetime as _dt, timezone as _tz, timedelta as _td

from config import _SHOP_DB, _CLIENT_CONFIG
from shop.ep_balance import resolve_uuid_for_user, fetch_ep_balance, resolve_spend, InsufficientFunds
from shop.items import get_items, get_item, parse_duration, reload as _reload_items, _is_item_creator
from shop.leaderboard import get_user_cycle_position
from shop import renewals


_CYCLE_ANCHOR = _dt(2026, 4, 21, 16, 0, 0, tzinfo=_tz.utc)
_CYCLE_DURATION = _td(weeks=2)


def _get_cycle_id(dt=None):
    if dt is None:
        dt = _dt.now(_tz.utc)
    return int((dt - _CYCLE_ANCHOR) / _CYCLE_DURATION) + 1

def _get_cycle_bounds(cycle_id):
    start = _CYCLE_ANCHOR + _CYCLE_DURATION * (cycle_id - 1)
    return start, start + _CYCLE_DURATION

# Build a role-ID -> rank-name lookup from the client config at import time.
_RANK_ROLE_MAP: dict[str, str] = {
    r["id"]: r["name"].lower()
    for r in _CLIENT_CONFIG["rankRoles"]
}

def build_user_tags(user_roles: list) -> set[str]:
    """Derive the lowercased guild-rank tag set from a user's Discord role IDs."""
    role_set = set(str(r) for r in (user_roles or []))
    tags: set[str] = set()
    for rid, name in _RANK_ROLE_MAP.items():
        if rid in role_set:
            tags.add(name)
    return tags

def is_guild_member(user_roles: list) -> bool:
    """Return True if the user holds at least one guild rank role."""
    return bool(build_user_tags(user_roles))

def _cooldown_expires_at(purchased_at_iso: str, duration) -> _dt | None:
    """Compute the expiration datetime for a cooldown.

    *duration* is the raw value from the item's ``cooldown`` field.
    Returns ``None`` if no cooldown applies, or a tz-aware UTC datetime.
    """
    parsed = parse_duration(duration)
    if parsed is None:
        return None

    purchased_at = _dt.fromisoformat(purchased_at_iso)
    if purchased_at.tzinfo is None:
        purchased_at = purchased_at.replace(tzinfo=_tz.utc)

    if parsed["type"] == "days":
        return purchased_at + _td(days=parsed["value"])

    if parsed["type"] == "end_of_cycle":
        cycle_at_purchase = _get_cycle_id(purchased_at)
        _, cycle_end = _get_cycle_bounds(cycle_at_purchase)
        return cycle_end

    if parsed["type"] == "cycles":
        cycle_at_purchase = _get_cycle_id(purchased_at)
        target_cycle = cycle_at_purchase + parsed["value"]
        target_start, _ = _get_cycle_bounds(target_cycle)
        return target_start

    return None

def check_cooldown(uuid: str, item: dict) -> dict:
    """Check whether *uuid* is on cooldown for *item*.

    Returns ``{"on_cooldown": bool, "cooldown_ends_at": str|None}``.
    """
    duration = item.get("cooldown")
    if parse_duration(duration) is None:
        return {"on_cooldown": False, "cooldown_ends_at": None}

    if not os.path.isfile(_SHOP_DB):
        return {"on_cooldown": False, "cooldown_ends_at": None}

    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        row = conn.execute(
            "SELECT last_purchased_at FROM cooldowns WHERE uuid = ? AND item_id = ?",
            (uuid, item["id"]),
        ).fetchone()
        conn.close()
    except sqlite3.Error:
        return {"on_cooldown": False, "cooldown_ends_at": None}

    if not row:
        return {"on_cooldown": False, "cooldown_ends_at": None}

    expires = _cooldown_expires_at(row[0], duration)
    if expires is None:
        return {"on_cooldown": False, "cooldown_ends_at": None}

    now = _dt.now(_tz.utc)
    if now >= expires:
        return {"on_cooldown": False, "cooldown_ends_at": None}

    return {"on_cooldown": True, "cooldown_ends_at": expires.isoformat()}

def list_bin_items(user_roles: list, discord_id: str,
                   is_shop_admin: bool = False) -> dict:
    """Return the full bin-item listing for a logged-in user.

    Includes per-item cooldown status and the user's EP balance.
    If *is_shop_admin* is True, returns ALL items (including ones the
    user normally can't see) with ``visibility_blocked=True`` on
    restricted ones.
    """
    tags = build_user_tags(user_roles)
    # No guild rank tags = public/anonymous visibility rules
    if not tags:
        tags = None
    mc_uuid, mc_username = resolve_uuid_for_user(discord_id) if discord_id else (None, None)
    user_position = get_user_cycle_position(mc_uuid) if mc_uuid else None
    all_items = get_items(tags=tags, user_position=user_position,
                          include_blocked=is_shop_admin, discord_id=discord_id)
    bin_items = [i for i in all_items if i.get("type") in ("bin", "donate")]
    balance = fetch_ep_balance(mc_uuid) if mc_uuid else {
        "spendable_clean": 0, "spendable_dirty": 0,
        "clean_ep": 0, "dirty_ep": 0, "total_ep": 0,
        "reserved_clean": 0, "reserved_dirty": 0,
    }

    enriched = []
    from shop.creator import item_seller_name
    seller_names = {}
    for item in bin_items:
        cd = check_cooldown(mc_uuid, item) if mc_uuid else {
            "on_cooldown": False, "cooldown_ends_at": None,
        }
        enriched.append({**item, **cd, "seller_name": item_seller_name(item, seller_names)})

    # Full item order (all types) so the frontend can interleave auctions
    item_order = [i["id"] for i in all_items if "id" in i]

    current_cycle = _get_cycle_id()
    _, cycle_end = _get_cycle_bounds(current_cycle)

    return {
        "items": enriched,
        "item_order": item_order,
        "balance": balance,
        "uuid": mc_uuid,
        "username": mc_username,
        "linked": mc_uuid is not None,
        "current_cycle_id": current_cycle,
        "cycle_ends_at": cycle_end.isoformat(),
    }

def _ensure_quantity_column(conn: sqlite3.Connection) -> None:
    """Add quantity column to bin_purchases if it doesn't exist (idempotent)."""
    try:
        conn.execute("ALTER TABLE bin_purchases ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1")
    except sqlite3.OperationalError:
        pass  # already exists


def _ensure_variant_name_column(conn: sqlite3.Connection) -> None:
    """Add variant_name column to bin_purchases if it doesn't exist (idempotent)."""
    try:
        conn.execute("ALTER TABLE bin_purchases ADD COLUMN variant_name TEXT NOT NULL DEFAULT ''")
    except sqlite3.OperationalError:
        pass  # already exists


class PurchaseError(Exception):
    """Non-fatal purchase rejection with an HTTP status code."""
    def __init__(self, message: str, status: int = 400):
        self.message = message
        self.status = status
        super().__init__(message)


def _notify_creator_of_sale(
    item: dict,
    buyer_discord_id: str,
    buyer_username: str,
    quantity: int,
    ep_spent: int,
) -> None:
    """DM the item's creator when one of their items is bought directly.

    Only fires for direct (non-auction) bin/cart purchases of an item that
    a creator owns. No-ops when the item has no creator owner or when the
    buyer is the creator themselves. Best-effort: never raises into the
    purchase flow.
    """
    try:
        creator_did = item.get("creator_discord_id")
        if not creator_did or creator_did == buyer_discord_id:
            return
        from shop.auction import _dm_card_in_background
        item_name = item.get("name") or item.get("id") or "Item"
        buyer = buyer_username or "A member"
        _dm_card_in_background(
            creator_did, "creator_item_sold", item_name, ep_spent,
            amount_label="sale value",
            fields=[
                ("BUYER", buyer[:30]),
                ("QUANTITY", str(quantity)),
                ("EP SPENT", f"{ep_spent:,} EP"),
                ("STATUS", "Awaiting fulfillment"),
            ],
            fallback_text=(
                f"{buyer} bought {quantity}x {item_name} for {ep_spent:,} EP. "
                f"It's awaiting fulfillment in your creator studio."
            ),
        )
    except Exception as exc:
        print(f"[SHOP] Creator sale notification failed: {exc}", file=sys.stderr)

def execute_cart_checkout(
    discord_id: str,
    user_roles: list,
    cart_items: list,
    *,
    renewal: sqlite3.Row | None = None,
    renewal_preview: bool = False,
) -> list:
    """Validate and atomically process a multi-item cart checkout.

    Returns a list of per-line result dicts on success.
    Raises ``PurchaseError`` or ``InsufficientFunds`` on any failure.
    """
    now = _dt.now(_tz.utc)
    now_iso = now.isoformat()

    # resolve user
    mc_uuid, mc_username = resolve_uuid_for_user(discord_id)
    if not mc_uuid or (renewal is not None and mc_uuid != renewal["uuid"]):
        raise PurchaseError("No linked Minecraft account", 400)

    if not cart_items:
        raise PurchaseError("Cart is empty", 400)

    from shop.admin import get_user_limits as _get_limits
    _limits = _get_limits(mc_uuid)

    # check for duplicate item_ids
    seen_ids: set = set()
    for entry in cart_items:
        iid = entry.get("item_id", "")
        if iid in seen_ids:
            raise PurchaseError(f"Duplicate item_id in cart: {iid}", 400)
        seen_ids.add(iid)

    tags = build_user_tags(user_roles)
    user_position = get_user_cycle_position(mc_uuid) if mc_uuid else None

    # validate every item and build resolved line list
    lines = []  # [{item, qty, price_per_unit, spend_order, ack_clean, ack_dirty, variant_index, variant}]
    for entry in cart_items:
        item_id = (entry.get("item_id") or "").strip()
        qty = int(entry.get("quantity", 1))
        ack = entry.get("acknowledged_spend") or {}
        ack_clean = int(ack.get("clean_ep", 0)) if isinstance(ack, dict) else 0
        ack_dirty = int(ack.get("dirty_ep", 0)) if isinstance(ack, dict) else 0
        variant_index = entry.get("variant_index")  # None for non-variant items

        if qty < 1:
            raise PurchaseError(f"Invalid quantity for {item_id!r}: must be >= 1", 400)

        item = get_item(item_id, tags=tags, user_position=user_position)
        if item is None:
            raise PurchaseError(f"Item {item_id!r} not found or not visible to your rank", 404)
        if _is_item_creator(item, discord_id):
            raise PurchaseError("You cannot purchase your own item", 403)
        if item.get("type") != "bin":
            raise PurchaseError(f"Item {item_id!r} is not a bin item", 400)
        if not item.get("active", False):
            raise PurchaseError(f"Item {item_id!r} is currently not available", 400)

        # Resolve variant if specified
        variant = None
        variants = item.get("variants") or []
        if variant_index is not None:
            if not isinstance(variants, list) or variant_index < 0 or variant_index >= len(variants):
                raise PurchaseError(f"Item {item_id!r}: invalid variant_index {variant_index}", 400)
            variant = variants[variant_index]
            if not variant.get("active", True):
                raise PurchaseError(f"Item {item_id!r}: selected variant is not available", 400)
        elif len(variants) > 1:
            raise PurchaseError(f"Item {item_id!r}: variant_index is required for multi-variant items", 400)

        # Use variant properties when present, fall back to item-level
        effective = variant if variant else item
        price = effective.get("price") if variant else item.get("price")
        # Only reject missing, boolean, or negative prices.
        if not isinstance(price, (int, float)) or isinstance(price, bool) or price < 0:
            raise PurchaseError(f"Item {item_id!r} has no valid price", 400)
        if isinstance(price, float) and price != int(price):
            raise PurchaseError(f"Item {item_id!r} has a non-integer price; contact an admin", 400)
        price = int(price)
        opt_in = entry.get("auto_renew", False)
        if not isinstance(opt_in, bool):
            raise PurchaseError("auto_renew must be a boolean")
        if (opt_in or renewal is not None) and item.get("auto_renew_enabled") is not True:
            raise PurchaseError("Auto-renew is unavailable for this item", 409)
        variant_name = ((variant.get("name") or variant.get("label") or "").strip()
                        if variant is not None else "")
        if opt_in and (type(entry.get("renewal_price")) is not int or entry["renewal_price"] != price * qty):
            raise PurchaseError("The renewal price changed. Please review checkout again.", 409)
        if renewal is not None and (
            item_id != renewal["item_id"] or qty != renewal["quantity"]
            or variant_index != renewal["variant_index"] or price * qty != renewal["price"]
            or item.get("name", "") != renewal["item_name"]
            or (item.get("creator_discord_id") or "") != renewal["creator_id"]
            or variant_name != renewal["variant_name"]
        ):
            raise PurchaseError("The renewal terms changed", 409)

        # multi-quantity check (use variant max_quantity if present)
        eff_max_qty = effective.get("max_quantity") if variant else item.get("max_quantity")
        if variant:
            # Per-variant: variant qualifies if it has max_quantity and no cooldown
            v_cd_raw = (
                variant.get("cooldown")
                if variant.get("cooldown") is not None
                else item.get("cooldown")
            )
            eff_allow_multi = (
                isinstance(eff_max_qty, int)
                and not isinstance(eff_max_qty, bool)
                and eff_max_qty > 0
                and parse_duration(v_cd_raw) is None
            )
        else:
            eff_allow_multi = item.get("allow_multi_quantity", False)
        if qty > 1:
            if not eff_allow_multi:
                raise PurchaseError(
                    f"Item {item_id!r} does not support multi-quantity purchase", 400
                )
            max_q = eff_max_qty or 1
            if qty > max_q:
                raise PurchaseError(
                    f"Item {item_id!r}: quantity {qty} exceeds max_quantity {max_q}", 400
                )

        # cooldown check (use variant cooldown if present)
        eff_cooldown_item = dict(item)
        if variant and variant.get("cooldown") is not None:
            eff_cooldown_item["cooldown"] = variant["cooldown"]
        cd = check_cooldown(mc_uuid, eff_cooldown_item)
        if cd["on_cooldown"]:
            raise PurchaseError(
                f"Item {item_id!r}: you are on cooldown until {cd['cooldown_ends_at']}",
                409,
            )

        # EP spend order (use variant if present)
        spend_order = effective.get("spend_order", "clean_first")
        accepts_dirty = effective.get("accepts_dirty_ep", False)
        if not accepts_dirty and spend_order not in ("clean_only", "clean_first"):
            spend_order = "clean_only"

        lines.append({
            "item": item,
            "item_id": item_id,
            "qty": qty,
            "price_per_unit": price,
            "line_total": price * qty,
            "spend_order": spend_order,
            "ack_clean": ack_clean,
            "ack_dirty": ack_dirty,
            "variant_index": variant_index,
            "variant": variant,
            "variant_name": variant_name,
            "auto_renew": opt_in,
        })

    if not os.path.isfile(_SHOP_DB):
        raise PurchaseError("Shop database unavailable", 503)

    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    results = []
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _ensure_quantity_column(conn)
        _ensure_variant_name_column(conn)
        if renewal is not None or any(ln["auto_renew"] for ln in lines):
            renewals.ensure_table(conn)
        conn.execute("BEGIN IMMEDIATE")

        if renewal is not None and not conn.execute("""
            SELECT 1 FROM bin_renewals r JOIN bin_purchases p ON p.purchase_id = r.purchase_id
            WHERE r.discord_id = ? AND r.item_id = ? AND r.purchase_id = ? AND r.next_at = ?
            AND (r.next_at > ?) = ? AND p.status = 'fulfilled'
        """, (discord_id, renewal["item_id"], renewal["purchase_id"], renewal["next_at"],
              now_iso, renewal_preview)).fetchone():
            raise PurchaseError("This renewal is no longer due", 409)

        if _limits:
            cycle_start, _ = _get_cycle_bounds(_get_cycle_id(now))
            count, spent = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(ep_spent), 0) FROM bin_purchases "
                "WHERE uuid = ? AND status IN ('pending', 'fulfilled') AND purchased_at >= ?",
                (mc_uuid, cycle_start.isoformat()),
            ).fetchone()
            max_purchases = _limits.get("max_purchases_per_cycle")
            if max_purchases is not None and count + len(lines) > max_purchases:
                raise PurchaseError(f"Purchase limit reached: {count}/{max_purchases} purchases this cycle", 403)
            max_ep = _limits.get("max_ep_per_cycle")
            if max_ep is not None and spent + sum(ln["line_total"] for ln in lines) > max_ep:
                raise PurchaseError(f"EP spend limit reached: {spent}/{max_ep} EP this cycle", 403)

        # EP balance check (inside write lock to prevent TOCTOU double-spend)
        _bal = fetch_ep_balance(mc_uuid)
        _avail_clean: int = max(0, _bal.get("spendable_clean", 0))
        _avail_dirty:  int = max(0, _bal.get("spendable_dirty",  0))

        for ln in lines:
            lp = ln["line_total"]
            so = ln["spend_order"]
            if so == "clean_only":
                lc = min(_avail_clean, lp); ld = 0
            elif so == "dirty_only":
                lc = 0; ld = min(_avail_dirty, lp)
            elif so == "dirty_first":
                ld = min(_avail_dirty, lp); lc = min(_avail_clean, lp - ld)
            else:  # clean_first (default)
                lc = min(_avail_clean, lp); ld = min(_avail_dirty, lp - lc)
            if lc + ld < lp:
                conn.rollback()
                raise InsufficientFunds(lp, lc + ld)
            ln["line_clean"] = lc
            ln["line_dirty"] = ld
            _avail_clean -= lc
            _avail_dirty  -= ld

        cart_total = sum(ln["line_total"] for ln in lines)
        server_clean = sum(ln["line_clean"] for ln in lines)
        server_dirty  = sum(ln["line_dirty"]  for ln in lines)

        # anti-tamper: verify summed acknowledged spend
        total_ack_clean = sum(ln["ack_clean"] for ln in lines)
        total_ack_dirty = sum(ln["ack_dirty"] for ln in lines)
        if (total_ack_clean or total_ack_dirty) and (
            total_ack_clean != server_clean or total_ack_dirty != server_dirty
        ):
            conn.rollback()
            raise PurchaseError(
                f"Spend mismatch: server computed {server_clean} clean + {server_dirty} dirty, "
                f"but client sent {total_ack_clean} clean + {total_ack_dirty} dirty",
                409,
            )

        # stock check for all items (atomic, inside the write lock)
        live_stocks: dict = {}  # item_id -> live_stock (None if unlimited)
        for ln in lines:
            item_id = ln["item_id"]
            vi = ln["variant_index"]
            variant = ln["variant"]

            if variant is not None:
                # For variant purchases, check variant-level stock from JSON
                v_stock = variant.get("stock")
                if v_stock is not None:
                    if v_stock < ln["qty"]:
                        conn.rollback()
                        raise PurchaseError(
                            f"Item {item_id!r} variant has insufficient stock: need {ln['qty']}, available {max(0, v_stock)}",
                            409,
                        )
                live_stocks[item_id] = v_stock  # None means unlimited
            else:
                json_stock = ln["item"].get("stock")
                if json_stock is not None:
                    row = conn.execute(
                        "SELECT stock FROM item_overrides WHERE item_id = ?", (item_id,),
                    ).fetchone()
                    live_stock = row[0] if (row and row[0] is not None) else json_stock
                    if live_stock < ln["qty"]:
                        conn.rollback()
                        avail = max(0, live_stock)
                        raise PurchaseError(
                            f"Item {item_id!r} has insufficient stock: need {ln['qty']}, available {avail}",
                            409,
                        )
                    live_stocks[item_id] = live_stock
                else:
                    live_stocks[item_id] = None


        if renewal_preview:
            return []

        # Collect variant stock decrements to apply to JSON after DB commit
        _variant_json_updates = []  # [(item_id, variant_index, new_variant_stock)]

        for ln in lines:
            item = ln["item"]
            item_id = ln["item_id"]
            qty = ln["qty"]
            vi = ln["variant_index"]
            variant = ln["variant"]
            status = "pending"
            purchase_id = str(_uuid_mod.uuid4())

            # stock decrement
            live_stock = live_stocks[item_id]
            if variant is not None and live_stock is not None:
                # Variant purchase: decrement variant stock in JSON, recompute top-level
                new_v_stock = live_stock - qty
                _variant_json_updates.append((item_id, vi, new_v_stock))
                variants = item.get("variants") or []
                new_total = 0
                has_infinite = False
                for idx, v in enumerate(variants):
                    vs = v.get("stock")
                    if idx == vi:
                        vs = new_v_stock
                    if vs is None:
                        has_infinite = True
                        break
                    new_total += vs
                top_stock = None if has_infinite else new_total
                if top_stock is not None:
                    conn.execute(
                        "INSERT INTO item_overrides (item_id, stock, updated_by, updated_at) "
                        "VALUES (?, ?, 'system:cart', ?) "
                        "ON CONFLICT(item_id) DO UPDATE SET "
                        "  stock = ?, updated_by = 'system:cart', updated_at = ?",
                        (item_id, top_stock, now_iso, top_stock, now_iso),
                    )
            elif live_stock is not None:
                new_stock = live_stock - qty
                conn.execute(
                    "INSERT INTO item_overrides (item_id, stock, updated_by, updated_at) "
                    "VALUES (?, ?, 'system:cart', ?) "
                    "ON CONFLICT(item_id) DO UPDATE SET "
                    "  stock = ?, updated_by = 'system:cart', updated_at = ?",
                    (item_id, new_stock, now_iso, new_stock, now_iso),
                )

            # insert purchase row
            conn.execute(
                "INSERT INTO bin_purchases "
                "(purchase_id, item_id, uuid, username, ep_spent, clean_ep_spent, "
                " dirty_ep_spent, status, fulfillment_note, purchased_at, resolved_at, quantity, variant_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    purchase_id, item_id, mc_uuid, mc_username or "",
                    ln["line_total"], ln["line_clean"], ln["line_dirty"],
                    status, item.get("fulfillment_note"),
                    now_iso, None,
                    qty, ln["variant_name"],
                ),
            )

            if ln["auto_renew"]:
                enrolled = conn.execute("""
                    INSERT INTO bin_renewals (discord_id, uuid, item_id, item_name, creator_id,
                        variant_index, variant_name, quantity, price, purchase_id, next_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (discord_id, item_id) DO NOTHING
                """, (discord_id, mc_uuid, item_id, item.get("name", ""),
                      item.get("creator_discord_id") or "", vi, ln["variant_name"], qty,
                      ln["line_total"], purchase_id, (now + renewals.INTERVAL).isoformat()))
                if not enrolled.rowcount:
                    raise PurchaseError("This item already auto-renews. Manage it in My orders.", 409)
            if renewal is not None:
                conn.execute("""
                    UPDATE bin_renewals SET purchase_id = ?, next_at = ?
                    WHERE discord_id = ? AND item_id = ?
                """, (purchase_id, renewals.next_date(renewal["next_at"], now), discord_id, item_id))

            # cooldown (only applicable when qty == 1 — enforced earlier by allow_multi_quantity)
            eff_cooldown = variant.get("cooldown") if variant and variant.get("cooldown") is not None else item.get("cooldown")
            if parse_duration(eff_cooldown) is not None:
                conn.execute(
                    "INSERT INTO cooldowns (uuid, item_id, last_purchased_at) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(uuid, item_id) DO UPDATE SET last_purchased_at = ?",
                    (mc_uuid, item_id, now_iso, now_iso),
                )

            results.append({
                "purchase_id":      purchase_id,
                "item_id":          item_id,
                "item_name":        item.get("name", ""),
                "quantity":         qty,
                "ep_spent":         ln["line_total"],
                "clean_ep_spent":   ln["line_clean"],
                "dirty_ep_spent":   ln["line_dirty"],
                "status":           status,
                "fulfillment_note": item.get("fulfillment_note"),
                "purchased_at":     now_iso,
            })

        conn.commit()
    except PurchaseError:
        raise
    except InsufficientFunds:
        raise
    except Exception as exc:
        conn.rollback()
        print(f"[SHOP] Cart transaction failed: {exc}", file=sys.stderr)
        raise PurchaseError("Internal error processing cart", 500)
    finally:
        conn.close()

    # Apply variant stock decrements to JSON (best-effort, DB is authority)
    if _variant_json_updates:
        try:
            from shop.admin import _json_write_lock, _atomic_write_json
            from shop.items import _load_json
            from config import _SHOP_ITEMS_JSON
            with _json_write_lock:
                _json_items = _load_json()
                for _upd_item_id, _upd_vi, _upd_new_stock in _variant_json_updates:
                    for _ji, _jit in enumerate(_json_items):
                        if _jit.get("id") == _upd_item_id:
                            _jvars = _jit.get("variants")
                            if isinstance(_jvars, list) and _upd_vi < len(_jvars):
                                _json_items[_ji] = dict(_jit)
                                _json_items[_ji]["variants"] = [dict(v) for v in _jvars]
                                _json_items[_ji]["variants"][_upd_vi]["stock"] = _upd_new_stock
                                # Recompute top-level stock
                                _all_stocks = [v.get("stock") for v in _json_items[_ji]["variants"]]
                                if any(s is None for s in _all_stocks):
                                    _json_items[_ji]["stock"] = None
                                else:
                                    _json_items[_ji]["stock"] = sum(_all_stocks)
                            break
                _atomic_write_json(_SHOP_ITEMS_JSON, _json_items)
        except Exception:
            pass  # best-effort; DB override is the authority

    _reload_items()

    # Notify each item's creator (if any) of the direct sale.
    for ln in lines:
        _notify_creator_of_sale(
            ln["item"], discord_id, mc_username or "",
            ln["qty"], ln["line_total"],
        )

    return results


def execute_bin_purchase(
    discord_id: str,
    user_roles: list,
    item_id: str,
    acknowledged_clean: int = 0,
    acknowledged_dirty: int = 0,
    *,
    auto_renew: bool = False,
    renewal_price: int | None = None,
) -> dict:
    """Validate and execute a bin purchase. Returns the purchase record.

    All validation (visibility, stock, cooldown, funds) is done server-side.
    If *acknowledged_clean* / *acknowledged_dirty* are provided, they are
    verified against the server-computed split as an anti-tamper check.
    Raises ``PurchaseError`` on any validation failure.
    Raises ``InsufficientFunds`` if the user can't afford it.
    """
    if not isinstance(auto_renew, bool):
        raise PurchaseError("auto_renew must be a boolean")
    if auto_renew:
        return execute_cart_checkout(discord_id, user_roles, [{
            "item_id": item_id,
            "auto_renew": True,
            "renewal_price": renewal_price,
            "acknowledged_spend": {"clean_ep": acknowledged_clean, "dirty_ep": acknowledged_dirty},
        }])[0]

    now = _dt.now(_tz.utc)
    now_iso = now.isoformat()

    # resolve user
    mc_uuid, mc_username = resolve_uuid_for_user(discord_id)
    if not mc_uuid:
        raise PurchaseError("No linked Minecraft account", 400)

    # resolve item (with visibility check)
    tags = build_user_tags(user_roles)
    user_position = get_user_cycle_position(mc_uuid) if mc_uuid else None
    item = get_item(item_id, tags=tags, user_position=user_position)
    if item is None:
        raise PurchaseError("Item not found or not visible to your rank", 404)
    if _is_item_creator(item, discord_id):
        raise PurchaseError("You cannot purchase your own item", 403)
    if item.get("type") != "bin":
        raise PurchaseError("Item is not a bin item", 400)
    if not item.get("active", False):
        raise PurchaseError("Item is currently not available", 400)

    price = item.get("price")
    # Only reject missing, boolean, or negative prices.
    if not isinstance(price, (int, float)) or isinstance(price, bool) or price < 0:
        raise PurchaseError("Item has no valid price", 400)
    if isinstance(price, float) and price != int(price):
        raise PurchaseError("Item has a non-integer price; contact an admin", 400)
    price = int(price)

    # Purchase limits check
    from shop.admin import get_user_limits as _get_limits
    _limits = _get_limits(mc_uuid)
    if _limits:
        _cycle_id = _get_cycle_id(now)
        _cycle_start, _ = _get_cycle_bounds(_cycle_id)
        _cycle_start_iso = _cycle_start.isoformat()
        try:
            _lconn = sqlite3.connect(_SHOP_DB, timeout=5)
            _lrow = _lconn.execute(
                "SELECT COUNT(*), COALESCE(SUM(ep_spent), 0) FROM bin_purchases "
                "WHERE uuid = ? AND status IN ('pending', 'fulfilled') AND purchased_at >= ?",
                (mc_uuid, _cycle_start_iso),
            ).fetchone()
            _lconn.close()
            _cycle_purchases = _lrow[0] if _lrow else 0
            _cycle_ep_spent = _lrow[1] if _lrow else 0
        except sqlite3.Error:
            _cycle_purchases = 0
            _cycle_ep_spent = 0
        _max_p = _limits.get("max_purchases_per_cycle")
        if _max_p is not None and _cycle_purchases >= _max_p:
            raise PurchaseError(
                f"Purchase limit reached: {_cycle_purchases}/{_max_p} purchases this cycle", 403)
        _max_ep = _limits.get("max_ep_per_cycle")
        if _max_ep is not None and (_cycle_ep_spent + price) > _max_ep:
            raise PurchaseError(
                f"EP spend limit reached: {_cycle_ep_spent}/{_max_ep} EP this cycle", 403)

    # cooldown check
    cd = check_cooldown(mc_uuid, item)
    if cd["on_cooldown"]:
        raise PurchaseError(
            f"You are on cooldown for this item until {cd['cooldown_ends_at']}",
            409,
        )

    # dirty EP eligibility
    spend_order = item.get("spend_order", "clean_first")
    if not item.get("accepts_dirty_ep", False) and spend_order not in ("clean_only", "clean_first"):
        spend_order = "clean_only"

    # stock check + decrement (atomic in a single transaction)
    purchase_id = str(_uuid_mod.uuid4())
    status = "pending"

    if not os.path.isfile(_SHOP_DB):
        raise PurchaseError("Shop database unavailable", 503)

    conn = sqlite3.connect(_SHOP_DB, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        # BEGIN IMMEDIATE gives us a write-lock immediately
        conn.execute("BEGIN IMMEDIATE")

        # EP spend split (inside write lock to prevent TOCTOU double-spend)
        split = resolve_spend(mc_uuid, price, spend_order)
        server_clean = split["clean_to_spend"]
        server_dirty = split["dirty_to_spend"]

        # anti-tamper: if client sent an acknowledged split, verify it matches
        if (acknowledged_clean or acknowledged_dirty) and (
            acknowledged_clean != server_clean or acknowledged_dirty != server_dirty
        ):
            conn.rollback()
            raise PurchaseError(
                f"Spend mismatch: server computed {server_clean} clean + {server_dirty} dirty, "
                f"but client sent {acknowledged_clean} clean + {acknowledged_dirty} dirty",
                409,
            )

        # Check limited stock
        json_stock = item.get("stock")  # from merged item (JSON + override)
        if json_stock is not None:
            # Re-read the live override to get the true current stock
            row = conn.execute(
                "SELECT stock FROM item_overrides WHERE item_id = ?",
                (item_id,),
            ).fetchone()
            if row and row[0] is not None:
                live_stock = row[0]
            else:
                live_stock = json_stock

            if live_stock <= 0:
                conn.rollback()
                raise PurchaseError("Item is out of stock", 409)

            # Upsert decrement
            conn.execute(
                "INSERT INTO item_overrides (item_id, stock, updated_by, updated_at) "
                "VALUES (?, ?, 'system:purchase', ?) "
                "ON CONFLICT(item_id) DO UPDATE SET "
                "  stock = CASE "
                "    WHEN item_overrides.stock IS NOT NULL THEN item_overrides.stock - 1 "
                "    ELSE ? - 1 "
                "  END, "
                "  updated_by = 'system:purchase', "
                "  updated_at = ?",
                (item_id, live_stock - 1, now_iso, json_stock, now_iso),
            )

        # Insert purchase row
        conn.execute(
            "INSERT INTO bin_purchases "
            "(purchase_id, item_id, uuid, username, ep_spent, clean_ep_spent, "
            " dirty_ep_spent, status, fulfillment_note, purchased_at, resolved_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                purchase_id, item_id, mc_uuid, mc_username or "",
                price, server_clean, server_dirty,
                status,
                item.get("fulfillment_note"),
                now_iso,
                None,
            ),
        )

        # Record cooldown
        if parse_duration(item.get("cooldown")) is not None:
            conn.execute(
                "INSERT INTO cooldowns (uuid, item_id, last_purchased_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(uuid, item_id) DO UPDATE SET last_purchased_at = ?",
                (mc_uuid, item_id, now_iso, now_iso),
            )

        conn.commit()
    except PurchaseError:
        raise
    except Exception as exc:
        conn.rollback()
        print(f"[SHOP] Purchase transaction failed: {exc}", file=sys.stderr)
        raise PurchaseError("Internal error processing purchase", 500)
    finally:
        conn.close()

    # Reload item cache so stock changes are reflected immediately
    _reload_items()

    # Notify the item's creator (if any) of the direct sale.
    _notify_creator_of_sale(item, discord_id, mc_username or "", 1, price)

    return {
        "purchase_id":      purchase_id,
        "item_id":          item_id,
        "item_name":        item.get("name", ""),
        "ep_spent":         price,
        "clean_ep_spent":   server_clean,
        "dirty_ep_spent":   server_dirty,
        "status":           status,
        "fulfillment_note": item.get("fulfillment_note"),
        "purchased_at":     now_iso,
    }
