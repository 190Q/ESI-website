import importlib
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest import mock

import pytest

from shop import api_keys, items
from shop import bin as shop_bin


@pytest.fixture
def key_store(tmp_path, monkeypatch):
    monkeypatch.setattr(api_keys, "_API_KEY_DB", str(tmp_path / "keys.db"))
    key_id, token = api_keys.create_key("123456789012345678", "test", int(time.time()) + 3600)
    return key_id, token


def test_key_lifecycle_and_storage(key_store):
    key_id, token = key_store
    now = int(time.time())
    with closing(sqlite3.connect(api_keys._API_KEY_DB)) as conn:
        row = conn.execute("SELECT token_hash FROM api_keys WHERE id = ?", (key_id,)).fetchone()
    assert token.encode() not in row[0]
    assert token not in json.dumps(api_keys.list_keys())
    assert api_keys.authenticate(token, now)[0] == "123456789012345678"
    assert api_keys.authenticate(token + "x", now) == (None, 0)
    assert api_keys.update_key(key_id, suspended_until=now + 60)
    assert api_keys.authenticate(token, now) == (None, 0)
    assert api_keys.update_key(key_id, suspended_until=None)
    assert api_keys.authenticate(token, now)[0] == "123456789012345678"
    assert api_keys.authenticate(token, now + 3601) == (None, 0)
    assert api_keys.update_key(key_id, revoke=True)
    assert api_keys.authenticate(token, now) == (None, 0)
    assert not api_keys.update_key(key_id, suspended_until=None)


def test_per_key_and_global_limits_are_atomic(key_store):
    key_id, token = key_store
    now = int(time.time())
    api_keys.update_key(key_id, rate_limit=2)
    api_keys.set_limits(global_rate=20)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: api_keys.authenticate(token, now), range(8)))
    assert sum(discord_id is not None for discord_id, _ in results) == 2
    assert sum(retry > 0 for _, retry in results) == 6

    _, other = api_keys.create_key("234567890123456789", "", now + 3600)
    api_keys.set_limits(global_rate=2)
    assert api_keys.authenticate(other, now)[1] > 0
    assert api_keys.authenticate(other, now + 60)[0] == "234567890123456789"


@pytest.fixture
def route_app(key_store, monkeypatch):
    with mock.patch("threading.Thread.start"), mock.patch.dict("sys.modules", {"analytics": None}):
        routes = importlib.import_module("routes")
    routes.app.config["TESTING"] = True
    routes._RATE_LIMIT_STORE.clear()
    monkeypatch.setattr(routes, "DEV_MODE", True)
    monkeypatch.setattr(routes, "DISCORD_TOKEN", "test-bot-token")
    monkeypatch.setattr(routes, "DISCORD_GUILD_ID", "test-guild")
    monkeypatch.setattr(routes, "is_guild_member", lambda roles: "guild-role" in roles)
    monkeypatch.setattr(routes, "resolve_uuid_for_user", lambda did: ("uuid-" + did, "Player"))
    monkeypatch.setattr(routes, "is_shop_banned", lambda uuid, **kwargs: False)
    monkeypatch.setattr(routes, "is_admin_banned", lambda did: False)
    monkeypatch.setattr(routes, "_is_owner_user", lambda user: False)
    monkeypatch.setattr(routes, "_is_shop_enabled", lambda: True)
    monkeypatch.setattr(routes, "_track_server", lambda *args, **kwargs: None)
    member = mock.Mock(ok=True, status_code=200)
    member.json.return_value = {
        "roles": ["guild-role"], "user": {"id": "123456789012345678", "username": "Player"},
    }
    monkeypatch.setattr(routes.requests, "get", mock.Mock(return_value=member))
    return routes, member, {"Authorization": "Bearer " + key_store[1]}


def test_shop_key_access_is_bound_and_never_creates_a_session(route_app, monkeypatch):
    routes, member, headers = route_app
    purchase = mock.Mock(return_value={"purchase_id": "purchase"})
    monkeypatch.setattr(routes, "execute_bin_purchase", purchase)
    client = routes.app.test_client()
    response = client.post("/api/shop/bin/purchase", headers=headers, json={"item_id": "colour"})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert "Set-Cookie" not in response.headers
    assert purchase.call_args.kwargs["discord_id"] == "123456789012345678"
    assert client.get("/auth/session").get_json()["loggedIn"] is False
    assert client.get("/api/admin/shop/items", headers=headers).status_code == 403
    assert client.get("/api/shop/creator/my-items", headers=headers).status_code == 403
    assert client.get("/auth/session", headers=headers).status_code == 403
    assert client.post("/api/shop/bin/purchase", json={"item_id": "colour"}).status_code == 401
    assert member.json.called
    with client.session_transaction() as session:
        session["user"] = {"id": "other-user", "roles": list(routes._SHOP_ADMIN)}
    assert client.get("/api/admin/shop/items", headers=headers).status_code == 403


def test_key_browse_uses_the_same_visibility_and_no_admin_expansion(route_app, monkeypatch):
    routes, member, headers = route_app
    role = next(iter(routes._SHOP_ADMIN))
    member.json.return_value["roles"] = ["guild-role", role]
    catalogue = [
        {"id": "visible", "name": "Visible", "type": "bin", "active": True, "price": 1},
        {"id": "hidden", "name": "Hidden", "type": "bin", "active": True, "price": 1,
         "visible_to_ranks": ["knight"]},
    ]
    monkeypatch.setattr(items, "_items_list", catalogue)
    monkeypatch.setattr(items, "_items_by_id", {item["id"]: item for item in catalogue})
    monkeypatch.setattr(items, "_loaded", True)
    monkeypatch.setattr(items, "_loaded_at", time.monotonic())
    monkeypatch.setattr(items, "_has_valid_creator", lambda item: True)
    monkeypatch.setattr(shop_bin, "build_user_tags", lambda roles: {"squire"})
    monkeypatch.setattr(shop_bin, "resolve_uuid_for_user", lambda did: ("uuid", "Player"))
    monkeypatch.setattr(shop_bin, "get_user_cycle_position", lambda uuid: 10)
    monkeypatch.setattr(shop_bin, "fetch_ep_balance", lambda uuid: {})
    api = routes.app.test_client()
    result = api.get("/api/shop/bin", headers=headers).get_json()
    assert [item["id"] for item in result["items"]] == ["visible"]
    assert result["can_interact"] is True

    browser = routes.app.test_client()
    with browser.session_transaction() as session:
        session["user"] = {"id": "123456789012345678", "roles": ["guild-role"]}
    browser_items = browser.get("/api/shop/bin").get_json()["items"]
    assert [item["id"] for item in browser_items] == [item["id"] for item in result["items"]]


def test_membership_bans_and_maintenance_fail_closed(route_app, monkeypatch):
    routes, member, headers = route_app
    client = routes.app.test_client()
    member.json.return_value["roles"] = []
    assert client.get("/api/shop/bin", headers=headers).status_code == 403
    member.json.return_value["roles"] = ["guild-role"]
    member.ok = False
    member.status_code = 503
    assert client.get("/api/shop/bin", headers=headers).status_code == 503
    member.ok = True
    member.status_code = 200
    monkeypatch.setattr(routes, "is_shop_banned", lambda uuid, **kwargs: True)
    assert client.post("/api/shop/bin/purchase", headers=headers, json={"item_id": "colour"}).status_code == 403
    monkeypatch.setattr(routes, "is_shop_banned", lambda uuid, **kwargs: False)
    monkeypatch.setattr(routes, "_is_shop_enabled", lambda: False)
    assert client.post("/api/shop/bin/purchase", headers=headers, json={"item_id": "colour"}).status_code == 503


def test_cli_writes_secret_only_to_private_file(tmp_path, monkeypatch, capsys):
    from scripts import shop_api_keys

    monkeypatch.setattr(api_keys, "_API_KEY_DB", str(tmp_path / "keys.db"))
    output = tmp_path / "secret"
    args = mock.Mock(discord_id="123456789012345678", label="test", days=1, rate=None, output=str(output))
    shop_api_keys._create(args)
    token = output.read_text(encoding="ascii").strip()
    assert token not in capsys.readouterr().out
    assert api_keys.authenticate(token)[0] == "123456789012345678"
    with pytest.raises(FileExistsError):
        shop_api_keys._create(args)


def test_privacy_export_and_erasure_include_keys(key_store, tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    gdpr_export = importlib.import_module("scripts.gdpr_export")
    gdpr_delete = importlib.import_module("scripts.gdpr_delete")
    user_db = str(tmp_path / "users.db")
    with closing(sqlite3.connect(user_db)) as conn:
        conn.executescript("""
            CREATE TABLE user_settings (discord_id TEXT, settings TEXT, updated_at REAL);
            CREATE TABLE remember_tokens (
                token TEXT, discord_id TEXT, user_data TEXT, created_at REAL, expires_at REAL
            );
        """)
        conn.row_factory = sqlite3.Row
        export = gdpr_export.build_export(conn, "123456789012345678")
    assert export["shop_api_keys"][0]["id"] == key_store[0]
    assert key_store[1] not in json.dumps(export)

    def connect():
        conn = sqlite3.connect(user_db)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(gdpr_delete, "connect_user_db", connect)
    monkeypatch.setattr(sys, "argv", ["gdpr_delete.py", "123456789012345678", "--yes", "--no-backup"])
    gdpr_delete.main()
    assert api_keys.authenticate(key_store[1]) == (None, 0)
    assert not api_keys.list_user_keys("123456789012345678")


def test_gateway_requires_trusted_https_and_caps_body(monkeypatch):
    with mock.patch("threading.Thread.start"):
        gateway = importlib.import_module("main")
    gateway.app.config["TESTING"] = True
    gateway._SHOP_KEY_ATTEMPTS.clear()
    monkeypatch.setattr(gateway, "DEV_MODE", False)
    monkeypatch.setattr(gateway, "_HAS_BAN", False)
    monkeypatch.setattr(gateway, "_record_analytics", lambda *args: None)
    analytics_cookie = mock.Mock()
    monkeypatch.setattr(gateway, "_ensure_session_cookie", analytics_cookie)
    monkeypatch.setattr(gateway, "_proxy_to_routes", lambda: gateway.jsonify({"ok": True}))
    client = gateway.app.test_client()
    headers = {"Authorization": "Bearer esi_shop_example", "X-Forwarded-Proto": "https"}
    response = client.get("/api/shop/bin", headers=headers, environ_base={"REMOTE_ADDR": "198.51.100.1"})
    assert response.status_code == 403
    headers["X-Forwarded-For"] = "203.0.113.1"
    response = client.get("/api/shop/bin", headers=headers, environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    response = client.post(
        "/api/shop/bin/purchase", headers=headers, data=b"x" * 16385,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert response.status_code == 413
    monkeypatch.setattr(
        gateway, "_get_wynnpiece_custom_link_definition",
        lambda path: {"target": "/api/shop/bin"} if path == "/custom" else None,
    )
    response = client.get("/custom", headers=headers, environ_base={"REMOTE_ADDR": "198.51.100.1"})
    assert response.status_code == 403
    analytics_cookie.assert_not_called()


@pytest.fixture
def purchase_db(tmp_path, monkeypatch):
    db = str(tmp_path / "shop.db")
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE bin_purchases (
                purchase_id TEXT, item_id TEXT, uuid TEXT, username TEXT, ep_spent INTEGER,
                clean_ep_spent INTEGER, dirty_ep_spent INTEGER, status TEXT,
                fulfillment_note TEXT, purchased_at TEXT, resolved_at TEXT
            );
            CREATE TABLE cooldowns (
                uuid TEXT, item_id TEXT, last_purchased_at TEXT, PRIMARY KEY (uuid, item_id)
            );
            CREATE TABLE item_overrides (item_id TEXT PRIMARY KEY, stock INTEGER, updated_by TEXT, updated_at TEXT);
            CREATE TABLE user_limits (uuid TEXT PRIMARY KEY, max_ep_per_cycle INTEGER, max_purchases_per_cycle INTEGER);
        """)
    monkeypatch.setattr(shop_bin, "_SHOP_DB", db)
    monkeypatch.setattr(shop_bin, "resolve_uuid_for_user", lambda did: ("uuid", "Player"))
    monkeypatch.setattr(shop_bin, "build_user_tags", lambda roles: {"squire"})
    monkeypatch.setattr(shop_bin, "get_user_cycle_position", lambda uuid: 1)
    monkeypatch.setattr(shop_bin, "resolve_spend", lambda *args: {"clean_to_spend": 10, "dirty_to_spend": 0})
    monkeypatch.setattr(shop_bin, "fetch_ep_balance", lambda uuid: {"spendable_clean": 100, "spendable_dirty": 0})
    monkeypatch.setattr(shop_bin, "_notify_creator_of_sale", lambda *args: None)
    monkeypatch.setattr(shop_bin, "_reload_items", lambda: None)
    return db


def test_purchase_cooldown_is_atomic(purchase_db, monkeypatch):
    item = {"id": "colour", "name": "Colour", "type": "bin", "active": True, "price": 10, "cooldown": 14}
    monkeypatch.setattr(shop_bin, "get_item", lambda *args, **kwargs: item)

    def buy(_):
        try:
            shop_bin.execute_bin_purchase("123456789012345678", [], "colour")
            return 200
        except shop_bin.PurchaseError as exc:
            return exc.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(buy, range(2)))
    assert sorted(results) == [200, 409]


def test_single_variant_uses_same_price_for_cart_and_direct_purchase(purchase_db, monkeypatch):
    item = {
        "id": "colour", "name": "Colour", "type": "bin", "active": True, "price": 1, "stock": 2,
        "variants": [{"name": "Red", "price": 15, "active": True, "stock": 2}],
    }
    monkeypatch.setattr(shop_bin, "get_item", lambda *args, **kwargs: item)
    listing = items._resolve_multi_quantity({**item, "stock": 1})
    assert listing["price"] == 15
    assert listing["variants"][0]["stock"] == 1
    assert item["variants"][0]["stock"] == 2
    assert items._resolve_multi_quantity({**item, "stock": None})["stock"] == 2
    with closing(sqlite3.connect(purchase_db)) as conn:
        conn.execute("INSERT INTO user_limits VALUES ('uuid', 10, NULL)")
        conn.commit()
    with pytest.raises(shop_bin.PurchaseError, match="EP spend limit"):
        shop_bin.execute_cart_checkout("123456789012345678", [], [{"item_id": "colour", "quantity": 1}])
    with pytest.raises(shop_bin.PurchaseError, match="EP spend limit"):
        shop_bin.execute_bin_purchase("123456789012345678", [], "colour")
    with closing(sqlite3.connect(purchase_db)) as conn:
        conn.execute("DELETE FROM user_limits")
        conn.commit()
    with pytest.raises(shop_bin.PurchaseError, match="Spend mismatch"):
        shop_bin.execute_bin_purchase("123456789012345678", [], "colour", 0, 0)
    result = shop_bin.execute_bin_purchase("123456789012345678", [], "colour", 15, 0)
    assert result["ep_spent"] == 15
    with closing(sqlite3.connect(purchase_db)) as conn:
        assert conn.execute("SELECT stock FROM item_overrides").fetchone()[0] == 1
    item["variants"][0]["active"] = False
    assert not items._resolve_multi_quantity(item)["active"]
    with pytest.raises(shop_bin.PurchaseError, match="variant is not available"):
        shop_bin.execute_cart_checkout("123456789012345678", [], [{"item_id": "colour"}])


def test_multi_variant_stock_is_not_oversold(purchase_db, tmp_path, monkeypatch):
    import config

    item = {
        "id": "colour", "name": "Colour", "type": "bin", "active": True, "price": 10,
        "variants": [
            {"name": "Red", "price": 10, "active": True, "stock": 1},
            {"name": "Blue", "price": 10, "active": True, "stock": 3},
        ],
    }
    catalogue = tmp_path / "items.json"
    catalogue.write_text(json.dumps([item]), encoding="utf-8")
    monkeypatch.setattr(config, "_SHOP_ITEMS_JSON", str(catalogue))
    monkeypatch.setattr(items, "_SHOP_ITEMS_JSON", str(catalogue))
    monkeypatch.setattr(shop_bin, "get_item", lambda *args, **kwargs: item)

    def buy(_):
        try:
            shop_bin.execute_cart_checkout(
                "123456789012345678", [], [{"item_id": "colour", "variant_index": 0}],
            )
            return 200
        except shop_bin.PurchaseError as exc:
            return exc.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(buy, range(2))) == [200, 409]
    assert json.loads(catalogue.read_text(encoding="utf-8"))[0]["variants"][0]["stock"] == 0
    with pytest.raises(shop_bin.PurchaseError, match="multiple variants"):
        shop_bin.execute_bin_purchase("123456789012345678", [], "colour")


def test_concurrent_donations_and_refunds_obey_pending_limits(purchase_db, monkeypatch):
    from shop import donate, orders

    monkeypatch.setattr(donate, "_SHOP_DB", purchase_db)
    monkeypatch.setattr(donate, "resolve_uuid_for_user", lambda did: ("uuid", "Player"))
    monkeypatch.setattr(orders, "_SHOP_DB", purchase_db)
    monkeypatch.setattr(orders, "resolve_uuid_for_user", lambda did: ("uuid", "Player"))
    with closing(sqlite3.connect(purchase_db)) as conn:
        conn.executescript("""
            CREATE TABLE donation_tickets (
                ticket_id TEXT, uuid TEXT, username TEXT, le_amount INTEGER,
                dirty_ep_to_grant INTEGER, status TEXT, submitted_at TEXT
            );
            ALTER TABLE bin_purchases ADD COLUMN chief_note TEXT;
            INSERT INTO bin_purchases (purchase_id, uuid, status) VALUES ('p1', 'uuid', 'fulfilled');
            INSERT INTO bin_purchases (purchase_id, uuid, status) VALUES ('p2', 'uuid', 'fulfilled');
        """)

    def donate_once(_):
        try:
            donate.submit_donation("123456789012345678", 1)
            return 200
        except shop_bin.PurchaseError as exc:
            return exc.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(donate_once, range(2))) == [200, 409]
        refunds = list(pool.map(lambda pid: orders.request_refund("123456789012345678", pid, "Reason"), ["p1", "p2"]))
    assert sum(bool(result.get("ok")) for result in refunds) == 1
