import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(sync_playwright, "Playwright is not installed")
class CreatorShopBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        if not Path(cls.playwright.chromium.executable_path).is_file():
            cls.playwright.stop()
            raise unittest.SkipTest("Playwright Chromium is not installed")
        try:
            cls.browser = cls.playwright.chromium.launch()
        except PlaywrightError as exc:
            cls.playwright.stop()
            raise unittest.SkipTest(f"Playwright Chromium cannot start: {exc}") from exc

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        now = datetime.now(UTC)
        self.end = (now + timedelta(hours=12)).isoformat()
        self.start = (now - timedelta(hours=1)).isoformat()
        self.calls = []
        self.admin_settings = {}
        self.shop_enabled = True
        self.cart = [{"item_id": "normal-bin", "quantity": 1}]
        self.bids = [{"bid_id": "b1", "username": "Bidder", "amount": 15,
                      "placed_at": self.start, "is_winning": True}]
        self.creator_items = [
            {"id": "live", "name": "Live auction", "type": "auction", "active": True,
             "active_auction_id": "a1"},
            {"id": "new", "name": "New auction", "type": "auction", "active": True},
        ]
        self.bin_items = [
            {"id": "own-bin", "name": "Own item", "type": "bin", "price": 10,
             "active": True, "is_own_item": True, "visibility_blocked": True},
            {"id": "normal-bin", "name": "Other item", "type": "bin", "price": 10,
             "active": True},
        ]
        self.auctions = [
            {"auction_id": "a1", "item_id": "live", "item_name": "Own auction",
             "status": "active", "active": True, "is_own_item": True,
             "visibility_blocked": True, "ends_at": self.end, "starting_bid": 1,
             "min_increment": 1, "current_highest_bid": 15},
            {"auction_id": "a2", "item_id": "restricted", "item_name": "Restricted auction",
             "status": "active", "active": True, "visibility_blocked": True,
             "ends_at": self.end, "starting_bid": 1, "min_increment": 1,
             "current_highest_bid": 15},
        ]
        self.page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", self._route)
        self.page.goto("http://shop.test/")
        for css in ("shop.css", "shop-admin.css", "creator-studio.css"):
            self.page.add_style_tag(path=ROOT / "css" / css)
        self.page.add_script_tag(content="""
            window.state = {loggedIn: true};
            window.isGuildMember = function () { return true; };
            window.isShopBanned = function () { return false; };
            window.hasCreatorAccess = function () { return true; };
            window.hasShopAdmin = function () { return true; };
            window.hasParliamentPlus = function () { return true; };
            window.showToast = function () {};
        """)
        for script in ("shop.js", "shop-admin.js", "creator-studio.js"):
            self.page.add_script_tag(path=ROOT / "js" / script)

    def _route(self, route):
        request = route.request
        path = urlparse(request.url).path
        self.calls.append((request.method, path))
        if path == "/":
            route.fulfill(content_type="text/html", body=(
                "<html><body><section id='panel-shop'></section>"
                "<section id='panel-shop-admin'></section>"
                "<section id='panel-creator-studio'></section></body></html>"
            ))
            return
        access = {"logged_in": True, "is_guild_member": True, "can_interact": True}
        balance = {"spendable_clean": 100, "spendable_dirty": 0, "total_ep": 100}
        if path == "/api/shop/creator/my-items":
            data = {"items": self.creator_items, "requests": [],
                    "admin_maintenance_settings": self.admin_settings}
        elif path in ("/api/shop/creator/auctions/a1/detail", "/api/admin/shop/auctions/a1/detail"):
            data = {"ok": True, "auction_id": "a1", "item_id": "live",
                    "status": "active", "created_at": self.start, "ends_at": self.end,
                    "current_highest_bid": 15, "bid_count": len(self.bids),
                    "bidder_count": len(self.bids), "recent_bids": self.bids}
        elif path == "/api/shop/creator/auctions/a1/bids/b1/remove":
            self.bids = []
            data = {"ok": True}
        elif path == "/api/shop/creator/auctions/a1/extend":
            data = {"ok": True, "new_ends_at": self.end, "new_extended_hours": 1}
        elif path == "/api/shop/creator/auctions/a1/close":
            self.creator_items[0].pop("active_auction_id", None)
            data = {"ok": True}
        elif path == "/api/shop/creator/auctions/start":
            self.creator_items[1]["active_auction_id"] = "a2"
            data = {"ok": True}
        elif path == "/api/admin/shop/state":
            data = {"shop_enabled": True, "is_parliament": True}
        elif path == "/api/admin/shop/creators":
            data = {"creators": [{"discord_id": "active-creator", "username": "Active Creator"}]}
        elif path == "/api/admin/shop/items":
            data = self.creator_items
        elif path.startswith("/api/admin/shop/items/") and request.method == "PUT":
            item_id = path.rsplit("/", 1)[-1]
            item = next(item for item in self.creator_items if item["id"] == item_id)
            item.update(request.post_data_json)
            creator_id = request.post_data_json.get("creator_discord_id")
            item["creator_discord_id"] = creator_id
            item["creator_valid"] = creator_id != "inactive-creator" if creator_id else None
            item["creator_orphaned"] = creator_id == "inactive-creator"
            item["creator_username"] = (
                "Former Creator" if creator_id == "inactive-creator"
                else "Active Creator" if creator_id else None
            )
            data = {"ok": True, "item": item}
        elif path.endswith("/override") and path.startswith("/api/admin/shop/items/"):
            data = {"ok": True}
        elif path == "/api/admin/shop/bids/b1/remove":
            self.bids = []
            data = {"ok": True}
        elif path == "/api/admin/shop/auctions/a1/extend":
            data = {"ok": True, "new_ends_at": self.end, "new_extended_hours": 1}
        elif path == "/api/shop/state":
            data = {**access, "shop_enabled": self.shop_enabled,
                    "maintenance_settings": {"shop_visible": True, "show_items": True}}
        elif path == "/api/shop/bin":
            data = {**access, "shop_enabled": self.shop_enabled, "items": self.bin_items,
                    "item_order": ["own-bin", "normal-bin", "live", "restricted"],
                    "balance": balance}
        elif path == "/api/shop/auctions":
            data = {**access, "shop_enabled": self.shop_enabled, "auctions": self.auctions,
                    "uuid": "viewer", "balance": balance}
        elif path == "/api/shop/cart":
            if request.method == "PUT":
                self.cart = request.post_data_json["items"]
            data = {"ok": True, "items": self.cart}
        else:
            data = {"ok": True}
        route.fulfill(content_type="application/json", body=json.dumps(data))

    def test_creator_can_manage_and_start_auctions(self):
        page = self.page
        page.locator("#panel-shop-admin").evaluate("""el => {
            el.innerHTML = '<div style="display:none"><input id="amHoursInput">' +
                '<button id="amInc"></button><button id="amApply"></button>' +
                '<button id="amCancel"></button><button id="saOverlayClose"></button>' +
                '<textarea id="amRemoveReason"></textarea><button id="amRemoveConfirm"></button></div>';
        }""")
        page.locator("#panel-creator-studio").evaluate("(el) => el.classList.add('active')")
        page.locator("[data-cs-manage-auction='a1']").click()
        page.get_by_text("Bidder", exact=True).wait_for()
        page.locator("[data-remove-bid='b1']").click()
        page.locator("#csOverlay #amRemoveReason").fill("Test reason")
        page.locator("#csOverlay #amRemoveConfirm").click()
        page.get_by_text("No bids yet.", exact=True).wait_for()
        page.locator("#csModal #amInc").click()
        page.locator("#csModal #amApply").click()
        page.wait_for_function("document.querySelector('#csModal #amHoursInput').value === '1'")
        page.locator("#csModal #amCancel").click()
        page.locator("#csModal #amCancelConfirm").click()
        page.locator("[data-cs-start-auction='live']").wait_for()
        page.locator("[data-cs-start-auction='new']").click()
        page.locator("#csStartConfirm").click()
        page.locator("[data-cs-manage-auction='a2']").wait_for()
        self.assertIn(("POST", "/api/shop/creator/auctions/a1/bids/b1/remove"), self.calls)
        self.assertIn(("POST", "/api/shop/creator/auctions/a1/extend"), self.calls)
        self.assertIn(("POST", "/api/shop/creator/auctions/a1/close"), self.calls)
        self.assertIn(("POST", "/api/shop/creator/auctions/start"), self.calls)
        self.assertEqual(self.errors, [])

    def test_manager_auction_controls_keep_using_manager_endpoints(self):
        page = self.page
        page.locator("#panel-shop-admin").evaluate("(el) => el.classList.add('active')")
        page.locator("[data-manage-auction='a1']").click()
        page.locator("#saModal [data-remove-bid='b1']").click()
        page.locator("#saOverlay #amRemoveConfirm").click()
        page.get_by_text("No bids yet.", exact=True).wait_for()
        page.locator("#saModal #amInc").click()
        page.locator("#saModal #amApply").click()
        page.wait_for_function("document.querySelector('#saModal #amHoursInput').value === '1'")
        self.assertIn(("POST", "/api/admin/shop/bids/b1/remove"), self.calls)
        self.assertIn(("POST", "/api/admin/shop/auctions/a1/extend"), self.calls)
        self.assertEqual(self.errors, [])

    def test_read_only_modal_and_mobile_layout(self):
        page = self.page
        self.admin_settings = {"allow_item_edit": False}
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#panel-creator-studio").evaluate("(el) => el.classList.add('active')")
        manage = page.locator("[data-cs-manage-auction='a1']")
        manage.wait_for()
        bounds = manage.bounding_box()
        self.assertGreaterEqual(bounds["x"], 0)
        self.assertLessEqual(bounds["x"] + bounds["width"], 390)
        self.assertEqual(page.locator("[data-cs-start-auction]").count(), 0)
        manage.click()
        page.get_by_text("Bidder", exact=True).wait_for()
        self.assertEqual(page.locator("#amCancel, #amInc, [data-remove-bid]").count(), 0)
        self.assertEqual(self.errors, [])

    def test_own_and_restricted_items_and_existing_cart(self):
        page = self.page
        page.locator("#panel-shop").evaluate("(el) => el.classList.add('active')")
        page.locator(".shop-card[data-item-id='own-bin']").click()
        self.assertTrue(page.locator("#shopDetailAdd").is_disabled())
        self.assertEqual(page.locator("#shopDetailAdd").inner_text(), "Your Item")
        page.locator("#shopModal .modal-close").click()
        page.locator(".shop-card[data-auction-id='a1']").click()
        self.assertEqual(page.locator("#shopModal button:disabled").inner_text(), "Your Item")
        page.locator("#shopModal .modal-close").click()
        page.locator(".shop-card[data-auction-id='a2']").click()
        self.assertEqual(page.locator("#shopModal button:disabled").inner_text(), "Restricted")
        page.locator("#shopModal .modal-close").click()
        page.wait_for_function("document.querySelector('#shopCartBadge').textContent === '1'")
        page.locator("#shopCartBtn").click()
        self.assertIn("Other item", page.locator("#shopModal").inner_text())
        self.bin_items[1]["is_own_item"] = True
        page.evaluate("window.dispatchEvent(new CustomEvent('shop:items-updated'))")
        page.get_by_text("Your cart is empty.", exact=True).wait_for()
        page.wait_for_function("document.querySelector('#shopCartBadge').textContent === '0'")
        page.wait_for_timeout(1800)
        self.assertEqual(self.cart, [], self.calls)
        self.assertEqual(self.errors, [])

    def test_seller_appears_between_description_and_price(self):
        self.bin_items[1].update(description="Item details", seller_name="ShopCreator")
        self.auctions[0].update(item_description="Auction details", seller_name="AuctionCreator")
        page = self.page
        page.locator("#panel-shop").evaluate("el => el.classList.add('active')")
        for selector, description, seller, price in (
            ("[data-item-id='normal-bin']", "Item details", "ShopCreator", "10 EP"),
            ("[data-auction-id='a1']", "Auction details", "AuctionCreator", "15 EP"),
        ):
            card = page.locator(".shop-card" + selector)
            card.click()
            modal = page.locator("#shopModal")
            for contents in (card.inner_text(), modal.inner_text()):
                attribution = "Sold by " + seller
                self.assertLess(contents.index(description), contents.index(attribution))
                self.assertLess(contents.index(attribution), contents.index(price))
            modal.locator(".modal-close").click()
        self.assertEqual(self.errors, [])

    def test_shop_description_follows_selected_variant(self):
        long_variant = "Deluxe <Edition> " + "x" * 150
        self.bin_items[1].update(
            description="Default details",
            variants=[
                {"name": "Standard", "price": 10},
                {"label": long_variant, "price": 20, "description": "Deluxe details\nSecond line"},
            ],
        )
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#panel-shop").evaluate("(el) => el.classList.add('active')")
        card = page.locator(".shop-card[data-item-id='normal-bin']")
        self.assertEqual(card.locator(".shop-card-desc").inner_text(), "Default details")
        card.click()
        description = page.locator("#shopModal .detail-full-desc")
        selected_variant = page.locator("#shopModal .shop-modal-title + .detail-selected-variant")
        self.assertEqual(selected_variant.inner_text(), "Selected variant: Standard")
        self.assertEqual(description.inner_text(), "Default details")
        page.locator("#shopDetailVariant").select_option("1")
        self.assertEqual(selected_variant.inner_text(), "Selected variant: " + long_variant)
        self.assertTrue(selected_variant.evaluate("el => el.scrollWidth <= el.clientWidth"))
        self.assertEqual(description.inner_text(), "Deluxe details\nSecond line")
        page.locator("#shopDetailVariant").select_option("0")
        self.assertEqual(selected_variant.inner_text(), "Selected variant: Standard")
        self.assertEqual(description.inner_text(), "Default details")
        page.locator("#shopModal .modal-close").click()
        page.locator(".shop-card[data-item-id='own-bin']").click()
        self.assertEqual(page.locator("#shopModal .detail-selected-variant").count(), 0)
        self.assertEqual(self.errors, [])

    def test_variant_description_editors_send_updates_and_clears(self):
        self.creator_items.append({
            "id": "normal-bin", "name": "Other item", "type": "bin", "active": True,
            "category": "misc", "description": "Shared description", "price": 10,
            "variants": [{"label": "Variant 1", "price": 10, "description": "**Old**"}],
        })
        page = self.page
        page.locator("#panel-creator-studio").evaluate("(el) => el.classList.add('active')")
        page.locator("[data-cs-edit='normal-bin']").click()
        page.locator("#csVarTabs [data-vidx='0']").click()
        self.assertEqual(page.locator("#csVD_0").input_value(), "**Old**")
        page.locator("#csVD_0").fill("")
        with page.expect_request("**/api/shop/creator/request-item") as request:
            page.locator("#csFSubmit").click()
        change = request.value.post_data_json["changes"]["variants"][0]
        self.assertEqual(change["description"], "")
        page.locator("#csFSubmit").wait_for(state="hidden")

        page.locator("#panel-shop-admin").evaluate("(el) => el.classList.add('active')")
        page.locator("[data-edit-item='normal-bin']").click()
        page.locator("#ieVariantTabs [data-variant-idx='0']").click()
        self.assertEqual(page.locator("#ieVarDesc_0").input_value(), "**Old**")
        page.locator("#ieVarDesc_0").fill("**New**")
        with page.expect_request("**/api/admin/shop/items/normal-bin") as request:
            page.locator("#ieSubmit").click()
        self.assertEqual(request.value.post_data_json["variants"][0]["description"], "**New**")
        self.assertEqual(self.errors, [])

    def test_inactive_creator_can_be_removed_reassigned_or_reenabled(self):
        self.creator_items.extend([
            {
                "id": "orphan-none", "name": "Unassign creator", "type": "bin",
                "active": True, "price": 10, "creator_discord_id": "inactive-creator",
                "creator_valid": False, "creator_orphaned": True,
                "creator_username": "Former Creator",
            },
            {
                "id": "orphan-reassign", "name": "Reassign creator", "type": "bin",
                "active": True, "price": 10, "creator_discord_id": "inactive-creator",
                "creator_valid": False, "creator_orphaned": True,
                "creator_username": "Former Creator",
            },
            {
                "id": "orphan-reactivate", "name": "Reactivate item", "type": "bin",
                "active": False, "price": 10, "creator_discord_id": "inactive-creator",
                "creator_valid": False, "creator_orphaned": True,
                "creator_username": "Former Creator",
            },
        ])
        page = self.page
        page.locator("#panel-shop-admin").evaluate("(el) => el.classList.add('active')")

        page.locator("[data-edit-item='orphan-none']").click()
        page.wait_for_function(
            "Array.from(document.querySelector('#ieCreator').options).some(o => o.value === 'inactive-creator')"
        )
        self.assertFalse(page.locator("#ieSubmit").is_visible())
        page.locator("#ieCreator").select_option("")
        self.assertTrue(page.locator("#ieSubmit").is_visible())
        with page.expect_request("**/api/admin/shop/items/orphan-none") as request:
            page.locator("#ieSubmit").click()
        self.assertIsNone(request.value.post_data_json["creator_discord_id"])

        page.locator("[data-edit-item='orphan-reassign']").click()
        page.wait_for_function(
            "Array.from(document.querySelector('#ieCreator').options).some(o => o.value === 'inactive-creator')"
        )
        page.locator("#ieCreator").select_option("active-creator")
        self.assertTrue(page.locator("#ieSubmit").is_visible())
        with page.expect_request("**/api/admin/shop/items/orphan-reassign") as request:
            page.locator("#ieSubmit").click()
        self.assertEqual(request.value.post_data_json["creator_discord_id"], "active-creator")

        page.locator("[data-toggle-id='orphan-reactivate'] input").check()
        page.locator("[data-item-id='orphan-reactivate'] .sa-pill--creator-orphaned").wait_for()
        page.locator("[data-edit-item='orphan-reactivate']").click()
        page.wait_for_function(
            "Array.from(document.querySelector('#ieCreator').options).some(o => o.value === 'inactive-creator')"
        )
        self.assertEqual(page.locator("#ieCreator").input_value(), "inactive-creator")
        self.assertIn(
            "Inactive / Removed",
            page.locator("#ieCreator option:checked").inner_text(),
        )
        self.assertEqual(self.errors, [])

    def test_owned_saved_items_are_removed_without_writing_during_maintenance(self):
        self.shop_enabled = False
        self.cart = [{"item_id": "own-bin", "quantity": 1}]
        page = self.page
        page.locator("#panel-shop").evaluate("(el) => el.classList.add('active')")
        page.locator(".shop-card[data-item-id='own-bin']").wait_for()
        page.wait_for_timeout(900)
        self.assertEqual(page.locator("#shopCartBadge").inner_text(), "0")
        self.assertNotIn(("PUT", "/api/shop/cart"), self.calls)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
