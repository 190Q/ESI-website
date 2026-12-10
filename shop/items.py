import json
import os
import re
import sqlite3
import sys
import threading
import time as _time

from config import _SHOP_ITEMS_JSON, _SHOP_DB


_items_lock = threading.Lock()
_items_by_id: dict = {}          # item_id -> merged item dict
_items_list: list = []           # ordered list (same order as JSON)
_loaded    = False
_loaded_at: float = 0.0          # epoch seconds of last successful reload

# Maximum age of the in-memory cache before a background reload is forced
_CACHE_TTL: float = 60.0         # seconds

# Valid guild ranks for visible_to_ranks (lowercased)
_GUILD_RANKS = {
    "emperor", "archduke", "grand duke", "duke", "count",
    "viscount", "knight", "squire",
}
# Pseudo-rank for guests / logged-in users with no guild rank role
_RANKLESS = "rankless"

# Pattern for cycle-based durations like "3c" or "1c"
_CYCLE_RE = re.compile(r"^(\d+)c$", re.IGNORECASE)

def parse_duration(value) -> dict | None:
    """Parse a cooldown / subscription_duration value.

    Returns one of:
      - None                                -> no duration
      - {"type": "days",         "value": N}
      - {"type": "end_of_cycle"}
      - {"type": "cycles",       "value": N}
    """
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return {"type": "days", "value": int(value)}
    if isinstance(value, str):
        v = value.strip().lower()
        if v == "end_of_cycle":
            return {"type": "end_of_cycle"}
        m = _CYCLE_RE.match(v)
        if m:
            return {"type": "cycles", "value": int(m.group(1))}
        # Try plain numeric string
        try:
            return {"type": "days", "value": int(v)}
        except ValueError:
            pass
    return None

def _load_json() -> list:
    """Read and parse the JSON item catalogue from disk."""
    if not os.path.isfile(_SHOP_ITEMS_JSON):
        print(
            f"[SHOP] Item catalogue not found: {_SHOP_ITEMS_JSON}",
            file=sys.stderr,
        )
        return []
    try:
        with open(_SHOP_ITEMS_JSON, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, list):
            print(
                f"[SHOP] Expected JSON array in {_SHOP_ITEMS_JSON}, "
                f"got {type(data).__name__}",
                file=sys.stderr,
            )
            return []
        return data
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[SHOP] Failed to load {_SHOP_ITEMS_JSON}: {exc}", file=sys.stderr)
        return []

def _load_overrides() -> dict:
    """Read item_overrides from shop.db.

    Returns a dict of {item_id: {"active": ..., "stock": ...}}.
    Only non-NULL columns are included so the merge step can distinguish
    "no override" from "explicitly set to a value".
    """
    if not os.path.isfile(_SHOP_DB):
        return {}
    try:
        conn = sqlite3.connect(_SHOP_DB, timeout=5)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT item_id, active, stock FROM item_overrides"
        ).fetchall()
        conn.close()
    except sqlite3.Error as exc:
        print(f"[SHOP] Failed to read overrides from {_SHOP_DB}: {exc}", file=sys.stderr)
        return {}

    overrides: dict = {}
    for row in rows:
        entry: dict = {}
        if row["active"] is not None:
            entry["active"] = bool(row["active"])
        if row["stock"] is not None:
            entry["stock"] = row["stock"]
        if entry:
            overrides[row["item_id"]] = entry
    return overrides

def _merge(items: list, overrides: dict) -> list:
    """Apply DB overrides on top of JSON defaults.

    Returns a new list of item dicts (the originals are not mutated).
    """
    merged = []
    for item in items:
        item = dict(item)                     # shallow copy
        ov = overrides.get(item.get("id"))
        if ov:
            if "active" in ov:
                item["active"] = ov["active"]
            if "stock" in ov:
                item["stock"] = ov["stock"]
        merged.append(item)
    return merged

def reload() -> None:
    """(Re)load the full item catalogue from JSON + DB.

    Called automatically on first access, after any admin write, and
    whenever the cache is older than _CACHE_TTL seconds.
    """
    global _items_by_id, _items_list, _loaded, _loaded_at

    items = _load_json()
    overrides = _load_overrides()
    merged = _merge(items, overrides)

    by_id = {item["id"]: item for item in merged if "id" in item}

    with _items_lock:
        _items_by_id = by_id
        _items_list = merged
        _loaded    = True
        _loaded_at = _time.monotonic()


def _ensure_loaded() -> None:
    if not _loaded or (_time.monotonic() - _loaded_at) > _CACHE_TTL:
        reload()

def _has_valid_creator(item: dict) -> bool:
    """Return True if the item has no creator or its assigned creator is active and eligible."""
    c_did = (item.get("creator_discord_id") or "").strip()
    if not c_did:
        return True
    try:
        from shop.creator import is_creator
        return is_creator(c_did)
    except Exception:
        return False

def _is_item_creator(item: dict, discord_id: str) -> bool:
    return bool(discord_id and item.get("creator_discord_id") == discord_id)

def _is_visible(item: dict, tags: set | None,
                user_position: int | None = None) -> bool:
    """Check whether a user with *tags* is allowed to see *item*.

    *tags* is a **lowercased** set of the user's guild rank tags, e.g.
    {"knight"}.  None means anonymous / not a guild member.

    *user_position* is the user's 1-indexed leaderboard position in the
    previous cycle, or None if unknown / not ranked.
    """
    if not _has_valid_creator(item):
        return False

    # Rank-based visibility
    allowed = item.get("visible_to_ranks")
    if allowed is not None:
        includes: set = set()
        excludes: set = set()
        for entry in allowed:
            e = str(entry or "").strip().lower()
            if not e:
                continue
            if e.startswith("!"):
                excludes.add(e[1:])
            else:
                includes.add(e)

        if tags is None:
            # Guests / non-guild members match the pseudo-rank "rankless"
            if _RANKLESS in excludes:
                return False
            if includes and _RANKLESS not in includes:
                return False
        else:
            # Any exclude match -> blocked
            if excludes & tags:
                return False
            # If there are explicit includes, user must match at least one
            if includes and not (includes & tags):
                return False

    # Top-N visibility
    top_n = item.get("visible_to_top_n")
    if top_n is not None and isinstance(top_n, int) and top_n > 0:
        if user_position is None or user_position > top_n:
            return False

    return True

def _resolve_multi_quantity(item: dict) -> dict:
    """Inject allow_multi_quantity into an item dict (mutates a copy).

    Rules:
    - Only meaningful for bin items.
    - max_quantity must be a positive integer AND cooldown must be
      None for multi-quantity to be enabled.
    - If either condition is unmet at the item level, variants are checked:
      if ANY variant has a valid max_quantity and no cooldown (variant-
      level overrides item-level), allow_multi_quantity is True and
      the item-level max_quantity is set to the highest qualifying
      variant value as a fallback for contexts that lack variant info.
    """
    item = dict(item)
    variants = item.get("variants")
    if item.get("type") == "bin" and isinstance(variants, list) and len(variants) == 1:
        variant = variants[0]
        if isinstance(variant, dict):
            if item.get("stock") is None and variant.get("stock") is not None:
                item["stock"] = variant["stock"]
            item["variants"] = [{**variant, "stock": item.get("stock")}]
            for key in ("price", "max_quantity", "accepts_dirty_ep", "spend_order", "cooldown"):
                if key in variant and (key != "cooldown" or variant[key] is not None):
                    item[key] = variant[key]
            item["active"] = bool(item.get("active")) and variant.get("active", True)
    raw_mq = item.get("max_quantity")
    has_cooldown = parse_duration(item.get("cooldown")) is not None
    valid_mq = (
        isinstance(raw_mq, int)
        and not isinstance(raw_mq, bool)
        and raw_mq > 0
        and not has_cooldown
    )

    # Check variants: enable multi-quantity if any variant qualifies
    if not valid_mq:
        variants = item.get("variants")
        if isinstance(variants, list):
            best_variant_mq = None
            for v in variants:
                v_mq = v.get("max_quantity")
                # Variant inherits cooldown from item if not overridden
                v_cd_raw = (
                    v.get("cooldown")
                    if v.get("cooldown") is not None
                    else item.get("cooldown")
                )
                if (
                    isinstance(v_mq, int)
                    and not isinstance(v_mq, bool)
                    and v_mq > 0
                    and parse_duration(v_cd_raw) is None
                ):
                    if best_variant_mq is None or v_mq > best_variant_mq:
                        best_variant_mq = v_mq
            if best_variant_mq is not None:
                valid_mq = True
                raw_mq = best_variant_mq

    item["allow_multi_quantity"] = valid_mq
    item["max_quantity"] = raw_mq if valid_mq else None
    return item


def get_items(tags: set | None = None,
              user_position: int | None = None,
              include_blocked: bool = False,
              discord_id: str = "") -> list:
    """Return every catalogue item visible to a user with tags."""
    _ensure_loaded()
    with _items_lock:
        result = []
        for item in _items_list:
            visible = _is_visible(item, tags, user_position)
            own_item = _is_item_creator(item, discord_id)
            if not visible:
                if not include_blocked and not own_item:
                    continue
                if not _has_valid_creator(item):
                    continue
            out = _resolve_multi_quantity(item)
            if not visible:
                out["visibility_blocked"] = True
            if own_item:
                out["is_own_item"] = True
            result.append(out)
        return result

def get_item_unfiltered(item_id: str) -> dict | None:
    """Look up a single item by ID with no visibility check."""
    _ensure_loaded()
    with _items_lock:
        item = _items_by_id.get(item_id)
    if item is None:
        return None
    return _resolve_multi_quantity(item)


def get_item(item_id: str, tags: set | None = None,
             user_position: int | None = None) -> dict | None:
    """Look up a single item by ID, respecting visibility."""
    _ensure_loaded()
    with _items_lock:
        item = _items_by_id.get(item_id)
    if item is None:
        return None
    if not _is_visible(item, tags, user_position):
        return None
    return _resolve_multi_quantity(item)
