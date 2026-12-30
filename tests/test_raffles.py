import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

import config
from shop import admin, creator, cycle_announcement, items, orders, raffle
from shop import bin as shop_bin


@pytest.fixture
def raffle_shop(tmp_path, monkeypatch):
    db = str(tmp_path / "shop.db")
    catalogue = tmp_path / "items.json"
    original = {
        "id": "prize", "name": "Prize", "type": "bin", "active": True,
        "price": 10, "stock": 20, "max_quantity": 10,
        "accepts_dirty_ep": False, "spend_order": "clean_only",
    }
    catalogue.write_text(json.dumps([original]), encoding="utf-8")
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("""
            CREATE TABLE bin_purchases (
                purchase_id TEXT PRIMARY KEY, item_id TEXT, uuid TEXT, username TEXT,
                ep_spent INTEGER, clean_ep_spent INTEGER, dirty_ep_spent INTEGER,
                status TEXT, fulfillment_note TEXT, chief_note TEXT, purchased_at TEXT,
                resolved_at TEXT
            );
            CREATE TABLE item_overrides (
                item_id TEXT PRIMARY KEY, active INTEGER, stock INTEGER,
                updated_by TEXT, updated_at TEXT
            );
            CREATE TABLE cooldowns (
                uuid TEXT, item_id TEXT, last_purchased_at TEXT, PRIMARY KEY (uuid, item_id)
            );
            CREATE TABLE donation_tickets (
                ticket_id TEXT, uuid TEXT, username TEXT, le_amount INTEGER,
                dirty_ep_to_grant INTEGER, status TEXT, submitted_at TEXT, resolved_at TEXT,
                chief_note TEXT
            );
            CREATE TABLE auctions (auction_id TEXT, item_id TEXT, status TEXT);
            CREATE TABLE bids (
                bid_id TEXT, auction_id TEXT, uuid TEXT, amount INTEGER, clean_ep_used INTEGER,
                dirty_ep_used INTEGER, is_winning INTEGER, placed_at TEXT
            );
        """)
    for module in (shop_bin, admin, items, orders, raffle, cycle_announcement):
        monkeypatch.setattr(module, "_SHOP_DB", db)
    for module in (config, items, admin):
        monkeypatch.setattr(module, "_SHOP_ITEMS_JSON", str(catalogue))
    monkeypatch.setattr(items, "_sync_creator_status", lambda: None)
    monkeypatch.setattr(shop_bin, "resolve_uuid_for_user", lambda did: (did, did.title()))
    monkeypatch.setattr(orders, "resolve_uuid_for_user", lambda did: (did, did.title()))
    monkeypatch.setattr(shop_bin, "build_user_tags", lambda roles: {"squire"})
    monkeypatch.setattr(shop_bin, "get_user_cycle_position", lambda uid: 1)
    monkeypatch.setattr(shop_bin, "fetch_ep_balance", lambda uid: {
        "spendable_clean": 1000, "spendable_dirty": 0,
    })
    monkeypatch.setattr(shop_bin, "resolve_spend", lambda uid, amount, order: {
        "clean_to_spend": amount, "dirty_to_spend": 0,
    })
    monkeypatch.setattr(admin, "_log_admin_action", lambda *args: None)
    monkeypatch.setattr(admin, "_invalidate_users_cache", lambda: None)
    monkeypatch.setattr(admin, "_resolve_discord_id_for_uuid", lambda uid: None)
    monkeypatch.setattr(admin, "_cfg_load_json", lambda path: {})
    items.reload()
    yield db, catalogue, original
    monkeypatch.setattr(items, "_loaded", False)


def test_raffle_conversion_draw_and_announcement(raffle_shop, monkeypatch):
    db, catalogue, original = raffle_shop
    old_order = shop_bin.execute_bin_purchase("alice", [], "prize")
    converted = {**items.get_item_unfiltered("prize"), "type": "raffle", "winner_count": 2}
    result = admin.admin_write_item("prize", converted, False)
    assert result["ok"]
    assert result["item"]["id"] == "prize"
    assert result["item"]["stock"] == 19

    alice = shop_bin.execute_cart_checkout("alice", [], [{"item_id": "prize", "quantity": 5}])[0]
    bob = shop_bin.execute_bin_purchase("bob", [], "prize")
    assert alice["purchase_kind"] == bob["purchase_kind"] == "raffle_entry"
    assert alice["status"] == bob["status"] == "fulfilled"
    assert len(admin.admin_get_queue()["purchases"]) == 1
    assert "Contact an admin" in orders.request_refund("alice", alice["purchase_id"], "Changed my mind")["error"]
    assert "cannot be changed" in admin.admin_write_item(
        "prize", {**converted, "winner_count": 3}, False,
    )["error"]

    cycle_id = shop_bin._get_cycle_id()
    _, end = shop_bin._get_cycle_bounds(cycle_id)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM raffle_entries").fetchone()[0] == 2
        assert conn.execute(
            "SELECT 1 FROM raffle_entries WHERE purchase_id = ?", (old_order["purchase_id"],),
        ).fetchone() is None

    totals = []

    class Draw:
        def randrange(self, total):
            totals.append(total)
            if total == 6:
                return 0 if alice["purchase_id"] < bob["purchase_id"] else 1
            return 0

    monkeypatch.setattr(raffle.random, "SystemRandom", Draw)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: raffle.draw_due_raffles(end + timedelta(seconds=1)), range(2)))
    assert totals == [6, 1]
    with closing(sqlite3.connect(db)) as conn:
        assert set(conn.execute("SELECT uuid FROM raffle_winners").fetchall()) == {("alice",), ("bob",)}
        prize_orders = conn.execute(
            "SELECT p.uuid, p.status, p.ep_spent FROM bin_purchases p "
            "JOIN raffle_winners w ON w.prize_purchase_id = p.purchase_id",
        ).fetchall()
        assert sorted(prize_orders) == [("alice", "pending", 0), ("bob", "pending", 0)]
        admin._ensure_user_limits_table(conn)
        conn.execute("INSERT INTO user_limits (uuid, max_purchases_per_cycle) VALUES ('alice', 1)")
        shop_bin._check_purchase_limits(conn, "alice", 1, 0, end + timedelta(seconds=1))
    queue = admin.admin_get_queue()["purchases"]
    assert sum(p.get("purchase_kind") == "raffle_prize" for p in queue) == 2
    alice_history = orders.get_order_history("alice")["purchases"]
    assert any(p.get("raffle_won") for p in alice_history)
    assert any(p.get("purchase_kind") == "raffle_prize" for p in alice_history)

    monkeypatch.setattr(cycle_announcement, "_uuid_to_discord_map", lambda: {"alice": "1", "bob": "2"})
    monkeypatch.setattr(cycle_announcement, "_fetch_cycle_points_rows", lambda cycle: [])
    monkeypatch.setattr(cycle_announcement, "_fetch_cycle_auction_winners", lambda *args: [])
    monkeypatch.setattr(cycle_announcement, "_fetch_cycle_winning_auctions", lambda *args: [])
    monkeypatch.setattr(cycle_announcement, "_fetch_cycle_created_items", lambda *args: [])
    message, stats = cycle_announcement._build_cycle_message(cycle_id, {
        "ep_emoji": "EP", "citizen_role_id": "3", "flame_role_id": "4",
        "shop_url": "https://example.com",
    })
    assert "Raffle Winners" in message and "**Prize**" in message
    assert "<@1>" in message and "<@2>" in message
    assert stats["raffle_winner_count"] == 2
    monkeypatch.setattr(cycle_announcement, "_resolve_cycle_announcement_target", lambda env: ("dev", {
        "ep_emoji": "EP", "citizen_role_id": "3", "flame_role_id": "4",
        "shop_url": "https://example.com", "announcement_channel_id": "5",
    }))
    preview = cycle_announcement.send_cycle_end_announcement(cycle_id, respect_sent=False, dry_run=True)
    assert preview["ok"] and preview["raffle_winner_count"] == 2
    assert "<@1>" in preview["announcement_text"] and "<@2>" in preview["announcement_text"]
    assert totals == [6, 1]


def test_single_variant_conversion_uses_remaining_stock(raffle_shop, monkeypatch):
    _, _, original = raffle_shop
    monkeypatch.setattr(creator, "get_all_creator_ids", lambda: set())
    assert admin.admin_write_item("prize", {
        **original, "variants": [{"name": "Blue", "price": 10, "stock": 20}],
    }, False)["ok"]
    stale = next(it for it in admin.admin_list_all_items_unfiltered() if it["id"] == "prize")
    shop_bin.execute_bin_purchase("alice", [], "prize")
    failed = admin.admin_write_item("prize", {
        **stale, "type": "raffle", "winner_count": 1,
        "_conversion_type": "bin", "_conversion_stocks": [20],
    }, False)
    assert "Refresh" in failed["error"]
    current = next(it for it in admin.admin_list_all_items_unfiltered() if it["id"] == "prize")
    assert current["stock"] == current["variants"][0]["stock"] == 19
    result = admin.admin_write_item("prize", {
        **current, "type": "raffle", "winner_count": 1,
        "_conversion_type": "bin", "_conversion_stocks": [19],
    }, False)
    assert result["ok"]
    assert result["item"]["stock"] == result["item"]["variants"][0]["stock"] == 19


def test_variant_stock_and_selection_survive_bin_conversion(raffle_shop):
    db, _, original = raffle_shop
    variants = [
        {"label": "First", "name": "Red", "price": 10, "stock": 12, "max_quantity": 10},
        {"label": "Second", "name": "Blue", "price": 10, "stock": 8, "max_quantity": 10},
    ]
    assert admin.admin_write_item("prize", {**original, "variants": variants}, False)["ok"]
    shop_bin.execute_cart_checkout("alice", [], [{"item_id": "prize", "quantity": 1, "variant_index": 1}])
    current = items.get_item_unfiltered("prize")
    assert current["stock"] == 19
    assert [v["stock"] for v in current["variants"]] == [12, 7]
    result = admin.admin_write_item("prize", {**current, "type": "raffle", "winner_count": 1}, False)
    assert result["ok"]
    assert result["item"]["stock"] == 19
    assert [v["stock"] for v in result["item"]["variants"]] == [12, 7]

    ticket = shop_bin.execute_cart_checkout("bob", [], [{"item_id": "prize", "quantity": 3, "variant_index": 1}])[0]
    current = items.get_item_unfiltered("prize")
    assert current["stock"] == 16
    assert [v["stock"] for v in current["variants"]] == [12, 4]
    current["variants"][1]["name"] = "Azure"
    assert admin.admin_write_item("prize", current, False)["ok"]
    assert admin.admin_refund_purchase(ticket["purchase_id"], "Refund", "Admin")["ok"]
    current = items.get_item_unfiltered("prize")
    assert current["stock"] == 19
    assert [v["stock"] for v in current["variants"]] == [12, 7]
    shop_bin.execute_cart_checkout("charlie", [], [{"item_id": "prize", "quantity": 1, "variant_index": 1}])
    _, end = shop_bin._get_cycle_bounds(shop_bin._get_cycle_id())
    raffle.draw_due_raffles(end + timedelta(seconds=1))
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT p.uuid, p.variant_name FROM raffle_winners w "
            "JOIN bin_purchases p ON p.purchase_id = w.prize_purchase_id"
        ).fetchone() == ("charlie", "Azure")


def test_creator_requests_cannot_change_raffle_settings(raffle_shop, monkeypatch):
    db, _, original = raffle_shop
    monkeypatch.setattr(creator, "_SHOP_DB", db)
    monkeypatch.setattr(creator, "_SHOP_ITEMS_JSON", str(raffle_shop[1]))
    monkeypatch.setattr(creator, "is_creator", lambda did: True)
    monkeypatch.setattr(creator, "resolve_uuid_for_user", lambda did: (did, did))
    monkeypatch.setattr(creator, "is_shop_banned", lambda uid: False)
    monkeypatch.setattr(creator, "_dm_card_in_background", lambda *args, **kwargs: None)
    monkeypatch.setattr(creator, "_log_admin_action", lambda *args: None)
    commissions = []
    monkeypatch.setattr(creator, "_grant_creator_commission", lambda *args: commissions.append(args))
    assert admin.admin_write_item(
        "prize", {**original, "creator_discord_id": "owner"}, False,
    )["ok"]
    request = creator.submit_item_request("owner", "prize", {"type": "auction"}, actor_name="Owner")
    assert request["ok"]
    current = items.get_item_unfiltered("prize")
    assert admin.admin_write_item("prize", {**current, "type": "raffle", "winner_count": 2}, False)["ok"]
    ticket = shop_bin.execute_bin_purchase("alice", [], "prize")
    assert commissions == [("owner", "prize", 10, ticket["purchase_id"])]
    assert "Manage Shop" in creator.approve_item_request(request["id"], "Admin")["error"]
    assert "Manage Shop" in creator.submit_item_request(
        "owner", "prize", {"winner_count": 3}, actor_name="Owner",
    )["error"]
    edit = creator.submit_item_request("owner", "prize", {"description": "Updated"}, actor_name="Owner")
    assert creator.approve_item_request(edit["id"], "Admin")["ok"]
    updated = items.get_item_unfiltered("prize")
    assert updated["type"] == "raffle" and updated["winner_count"] == 2
    assert updated["stock"] == 19
    edit = creator.submit_item_request("owner", "prize", {"variants": [{
        "label": "Variant 1", "name": "Blue", "price": 10, "stock": 19,
    }]}, actor_name="Owner")
    shop_bin.execute_bin_purchase("bob", [], "prize")
    assert creator.approve_item_request(edit["id"], "Admin")["ok"]
    updated = items.get_item_unfiltered("prize")
    assert updated["stock"] == updated["variants"][0]["stock"] == 18
    _, end = shop_bin._get_cycle_bounds(shop_bin._get_cycle_id())
    raffle.draw_due_raffles(end + timedelta(seconds=1))
    assert any(o.get("purchase_kind") == "raffle_prize" for o in creator.get_creator_orders("owner")["orders"])


def test_refunded_tickets_do_not_win_and_results_survive_catalogue_changes(raffle_shop):
    db, catalogue, original = raffle_shop
    result = admin.admin_write_item("prize", {**original, "type": "raffle", "winner_count": 1}, False)
    assert result["ok"]
    refunded = shop_bin.execute_bin_purchase("alice", [], "prize")
    surviving = shop_bin.execute_bin_purchase("bob", [], "prize")
    logs = admin.admin_get_logs(entry_type="purchase")["purchases"]
    assert any(p["purchase_id"] == refunded["purchase_id"] and p.get("raffle_ends_at") for p in logs)
    assert admin.admin_refund_purchase(refunded["purchase_id"], "Refund", "Admin")["ok"]
    assert "already" in admin.admin_cancel_purchase(refunded["purchase_id"], "Refund", "Admin")["error"]
    cycle_id = shop_bin._get_cycle_id()
    _, end = shop_bin._get_cycle_bounds(cycle_id)
    with pytest.raises(RuntimeError, match="not ready"):
        raffle.get_cycle_winners(cycle_id)
    assert admin.admin_delete_item("prize")["ok"]
    raffle.draw_due_raffles(end + timedelta(seconds=1))
    assert [(r["item_name"], r["uuid"]) for r in raffle.get_cycle_winners(cycle_id)] == [("Prize", "bob")]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT status FROM bin_purchases WHERE purchase_id = ?", (surviving["purchase_id"],),
        ).fetchone()[0] == "fulfilled"
