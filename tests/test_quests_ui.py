import json
import logging
import mimetypes
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(sync_playwright, "Playwright is not installed")
class QuestBrowserTests(unittest.TestCase):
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
        self.calls = []
        self.errors = []
        self.admin_state = None
        self.admin_users = None
        self.approvals = []
        self.queue = None
        self.live_uploads = False
        self.board_claims = []
        self.log_entries = []
        self.quest = {
            "id": "first", "title": "First quest", "description": "Complete a task",
            "cadence": "weekly", "status": "draft", "verification": "proof",
            "base_ep": 40, "le_amount": 4, "quest_points": 1,
            "allow_ep_alternative": True, "tags": ["existing"],
        }
        self.extra_quests = []
        now = datetime.now(timezone.utc)
        self.cycle_ends = {
            "weekly": (now + timedelta(days=3)).isoformat(),
            "monthly": (now + timedelta(days=20)).isoformat(),
        }
        self.page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        self.addCleanup(self.page.close)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", self.route)
        self.page.goto("http://quests.test/")
        for css in ("themes.css", "fonts.css", "base.css", "quests.css", "shop.css", "shop-admin.css"):
            self.page.add_style_tag(path=ROOT / "css" / css)
        self.page.add_script_tag(content="""
            window.state = {loggedIn: true, user: {id: '123'}};
            window.hasQuestManageAccess = () => true;
            window.showToast = () => {};
            window.questDraws = [];
            const fillText = CanvasRenderingContext2D.prototype.fillText;
            CanvasRenderingContext2D.prototype.fillText = function (text, ...args) {
                if (this.canvas.hasAttribute('data-quest-art')) {
                    window.questDraws.push({text, font: this.font});
                }
                return fillText.call(this, text, ...args);
            };
        """)
        for script in ("custom-select.js", "quest-art.js", "quests-admin.js"):
            self.page.add_script_tag(path=ROOT / "js" / script)
        self.page.locator("#panel-quests-admin").evaluate("el => el.classList.add('active')")
        self.page.locator("#qaCreateBtn").wait_for()

    def route(self, route):
        request = route.request
        path = urlparse(request.url).path
        if path == "/":
            route.fulfill(content_type="text/html", body="<html><head></head><body><section id='panel-quests-admin'></section></body></html>")
            return
        if path == "/images/questboard.png":
            route.fulfill(content_type="image/png", body=(ROOT / "images" / "questboard.png").read_bytes())
            return
        if urlparse(request.url).hostname == "cdn.discordapp.com" and path == "/attachments/proof.png":
            route.fulfill(content_type="image/png", body=(ROOT / "images" / "questboard.png").read_bytes())
            return
        if path == "/css/fonts/minecraft.css":
            route.fulfill(content_type="text/css", body=(ROOT / "css" / "fonts" / "minecraft.css").read_text())
            return
        if path in ("/public/fonts/Monocraft-Regular.ttf", "/public/fonts/Monocraft-Bold.ttf"):
            route.fulfill(content_type="font/ttf", body=(ROOT / path.lstrip("/")).read_bytes())
            return
        if path == "/api/upload":
            self.calls.append((request.method, path, None))
            route.fulfill(content_type="application/json", body=json.dumps({"url": "/uploads/0123456789abcdef_proof.png"}))
            return
        if path.startswith("/uploads/"):
            if self.live_uploads:
                route.continue_()
                return
            if path.endswith(("_missing.png", "_missing.pdf")):
                route.fulfill(status=404, body="Not found")
            elif path.lower().endswith(".pdf"):
                route.fulfill(content_type="application/pdf", body=b"%PDF-1.4\n%%EOF")
            else:
                route.fulfill(content_type="image/png", body=(ROOT / "images" / "questboard.png").read_bytes())
            return
        if path.startswith("/api/"):
            data = request.post_data_json if request.method in ("POST", "PUT") else None
            self.calls.append((request.method, path, data))
            if path == "/api/admin/quests/state" and request.method == "GET":
                response = self.admin_state or {"ok": True}
            elif path == "/api/admin/quests/users" and self.admin_users is not None:
                response = {"users": self.admin_users}
            elif path == "/api/admin/quests" and request.method == "GET":
                response = {"quests": [self.quest] + self.extra_quests, "metrics": [
                    {"key": "wars", "label": "Wars"},
                    {"key": "guild_raids_notg", "label": "Guild raids: NOTG"},
                    {"key": "guild_raids_wtp", "label": "Guild raids: WTP"},
                ]}
            elif path == "/api/admin/quests/queue":
                response = self.queue or {"pending_claims": [{"id": "claim", "username": "Alice", "quest_title": "First quest",
                                                "base_ep": 0, "le_amount": 4, "reward_choice": "ep_le",
                                                "proof_url": "/uploads/0123456789abcdef_proof.png"}],
                            "le_tickets": [{"id": "ticket", "username": "Bob", "quest_title": "First quest", "le_amount": 4}],
                            "privilege_approvals": self.approvals}
            elif path == "/api/admin/quests/players":
                response = {"players": [{"uuid": "player-a", "username": "Alice", "discord_id": "123", "quest_points": 50,
                                         "badge": "Gold", "claims": 1, "pending": 1, "history": []},
                                        {"uuid": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "username": "Bob",
                                         "quest_points": 3},
                                        {"uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "username": "",
                                         "quest_points": 2}]}
            elif path == "/api/admin/quests/logs":
                response = {"logs": self.log_entries}
            elif path == "/api/quests/me":
                response = {"linked": True, "cycle_ends_at": self.cycle_ends,
                            "claims": self.board_claims,
                            "quests": [dict(quest, status="active", is_open=True)
                                       for quest in [self.quest] + self.extra_quests]}
            else:
                if path == "/api/admin/quests/first/status":
                    self.quest["status"] = data["status"]
                response = {"ok": True}
            route.fulfill(content_type="application/json", body=json.dumps(response))
            return
        route.abort()

    def test_logs_show_readable_targets_and_details(self):
        self.log_entries = [
            {"timestamp": "2026-12-14T12:00:00Z", "actor": "Manager", "action": "claim_rewarded",
             "target_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "target_name": "Alice <Player>",
             "display_details": {"quest": "Dragon hunt", "base_ep": 40, "quest_points": 1}},
            {"timestamp": "2026-12-14T12:00:00Z", "actor": "Manager", "action": "quest_updated",
             "target_id": "quest-id", "target_name": "Dragon hunt",
             "display_details": {"changes": {"description": {"before": "Old", "after": "New"}}}},
            {"timestamp": "2026-12-14T12:00:00Z", "actor": "Manager", "action": "quest_settings_updated",
             "target_name": "Quest board", "display_details": {"board": {"show_claims": False}}},
        ]
        page = self.page
        page.locator("[data-qa-tab=logs]").click()
        page.locator("#qaLogSearch").click()
        rows = page.locator(".qa-log-table .sa-row:not(.sa-header)")
        rows.first.locator("[data-label=Target]").wait_for()
        self.assertEqual(rows.nth(0).locator("[data-label=Target]").inner_text(), "Alice <Player>")
        self.assertIn("Quest: Dragon hunt", rows.nth(0).locator("[data-label=Details]").inner_text())
        self.assertIn("Description: Old → New", rows.nth(1).locator("[data-label=Details]").inner_text())
        self.assertIn("Show Claims: No", rows.nth(2).locator("[data-label=Details]").inner_text())
        self.assertNotIn("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", rows.first.inner_text())
        self.assertNotIn("[object Object]", page.locator(".qa-log-table").inner_text())
        self.assertEqual(self.errors, [])

    def test_automatic_proof_opens_on_player_panel(self):
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        self.addCleanup(page.close)

        def route(route):
            path = urlparse(route.request.url).path
            if path == "/player/Bob":
                route.fulfill(content_type="text/html", body=(ROOT / "index.html").read_text(encoding="utf-8"))
                return
            if path.startswith(("/api/", "/auth/")):
                if path == "/api/admin/quests/claims/tracked-claim/proof":
                    data = {"username": "Bob", "quest_title": "Tracked <quest>", "progress_metric_label": "Wars",
                            "progress_delta": 4, "progress_target": 3, "progress_start": 10, "progress_end": 14}
                elif path == "/api/player/Bob":
                    data = {"username": "Bob", "uuid": "player-b", "guild": {"prefix": "ESI"},
                            "globalData": {"wars": 14}, "characters": {}}
                elif path == "/api/guild/activity":
                    data = {"members": {"bob": {"data": [1, 2], "wars": [1, 4]}}}
                elif path in ("/auth/session", "/auth/refresh"):
                    data = {"loggedIn": True, "user": {"id": "123", "roles": []}}
                else:
                    data = {}
                route.fulfill(content_type="application/json", body=json.dumps(data))
                return
            file = ROOT / path.lstrip("/")
            if path.startswith(("/assets/", "/js/", "/css/", "/public/", "/images/")) and file.is_file():
                route.fulfill(content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream",
                              body=file.read_bytes())
                return
            route.abort()

        page.route("**/*", route)
        page.goto("http://quests.test/player/Bob?quest_proof=tracked-claim&metrics=wars&range=7#playerQuestProof")
        proof = page.locator("#playerQuestProof")
        proof.wait_for()
        page.wait_for_function("document.querySelector('#playerQuestProof')?.textContent.includes('Wars: 4 / 3')")
        self.assertIn("Tracked <quest>", proof.inner_text())
        self.assertEqual(proof.locator("quest").count(), 0)
        page.wait_for_function("document.querySelector('#graphMetricRows select')?.value === 'wars'")
        self.assertEqual(page.locator("#graphDaysRange").input_value(), "7")
        page.locator("#graphDaysRange").evaluate("""el => {
            el.value = '10'; el.dispatchEvent(new Event('input', {bubbles: true}));
        }""")
        self.assertEqual(parse_qs(urlparse(page.url).query)["quest_proof"], ["tracked-claim"])
        page.reload()
        page.wait_for_function("document.querySelector('#playerQuestProof')?.textContent.includes('Wars: 4 / 3')")
        page.locator("#playerInput").fill("Alice")
        page.locator("#searchPlayerBtn").click()
        self.assertEqual(page.locator("#playerQuestProof").count(), 0)

    def test_queue_proof_and_reasoned_denials(self):
        page = self.page
        self.admin_state = {"can_manage": True, "can_toggle": True, "level": 3,
                            "settings": {"enabled": True}, "effective_admin_settings": {}}
        self.queue = {
            "pending_claims": [
                {"id": "claim", "username": "Alice", "quest_title": "Manual",
                 "proof_note": "Evidence <safe>", "reward_error": "Reward failed"},
                {"id": "tracked-claim", "username": "Bob", "quest_title": "Tracked",
                 "progress_metric_key": "wars", "progress_metric_label": "Wars",
                 "progress_start": 10, "progress_end": 14, "progress_delta": 4,
                 "progress_target": 3, "progress_started_at": datetime.now(timezone.utc).isoformat()},
            ],
            "le_tickets": [{"id": "ticket", "claim_id": "tracked-paid", "username": "Bob", "quest_title": "Tracked",
                            "le_amount": 4, "progress_metric_key": "wars", "progress_metric_label": "Wars",
                            "progress_start": 10, "progress_end": 14, "progress_delta": 4,
                            "progress_target": 3, "progress_started_at": datetime.now(timezone.utc).isoformat()}],
            "privilege_approvals": [{"id": "approval", "username": "Carol", "discord_id": "456",
                                     "requested_level": 1, "previous_level": 0}],
        }
        page.evaluate("window.questsAdminOnLogin()")
        page.locator("#qaMaintenance").wait_for()
        page.locator("[data-qa-tab=queue]").click()
        page.wait_for_function("document.querySelectorAll('.sa-q-card').length === 4")
        manual = page.locator(".sa-q-card").filter(has_text="Manual")
        tracked = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="tracked-claim"]'))
        payout = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-paid="ticket"]'))
        self.assertIn("Evidence <safe>", manual.inner_text())
        self.assertEqual(manual.locator("safe").count(), 0)
        self.assertEqual(payout.locator(".qa-proof").count(), 0)
        self.assertIn("4 LE", payout.inner_text())
        self.assertIn("Wars", tracked.inner_text())
        self.assertIn("4 / 3 (from 10 to 14)", tracked.inner_text())
        link = tracked.locator(".qa-proof a")
        url = urlparse(link.get_attribute("href"))
        self.assertEqual(url.path, "/player/Bob")
        self.assertEqual(parse_qs(url.query)["metrics"], ["wars"])
        self.assertEqual(parse_qs(url.query)["quest_proof"], ["tracked-claim"])
        self.assertEqual(url.fragment, "playerQuestProof")

        manual.locator("[data-qa-reject]").click()
        self.assertIn("will not undo", page.locator("#qaDenyForm").inner_text())
        page.locator("#qaDenyReason").fill("Insufficient proof")
        with page.expect_response(lambda response: response.url.endswith("/claims/claim/review")):
            page.locator("#qaDenyForm [type=submit]").click()
        self.assertTrue(any(path == "/api/admin/quests/claims/claim/review" and
                            data == {"action": "reject", "reason": "Insufficient proof"}
                            for _, path, data in self.calls))
        page.locator("[data-qa-permission-decision=reject]").click()
        page.locator("#qaDenyReason").fill("Not ready")
        with page.expect_response(lambda response: response.url.endswith("/privilege-approvals/approval/reject")):
            page.locator("#qaDenyForm [type=submit]").click()
        self.assertTrue(any(path == "/api/admin/quests/privilege-approvals/approval/reject" and
                            data == {"reason": "Not ready"} for _, path, data in self.calls))
        self.assertEqual(self.errors, [])

    def test_hr_can_view_quests_and_mark_only_le_rewards_paid(self):
        self.admin_state = {
            "can_manage": True, "level": 0, "le_only": True, "settings": {"enabled": True},
            "effective_admin_settings": {
                "allow_quest_edit": False, "show_logs_tab": False, "show_users_tab": False,
            },
        }
        self.queue = {
            "pending_claims": [],
            "le_tickets": [{"id": "ticket", "username": "Bob", "quest_title": "First quest", "le_amount": 4}],
        }
        page = self.page
        page.evaluate("window.questsAdminOnLogin()")
        page.locator("#qaCreateBtn").wait_for(state="hidden")
        self.assertTrue(page.locator("[data-qa-quest-row=first]").is_visible())
        self.assertEqual(page.locator("[data-qa-edit], [data-qa-delete]").count(), 0)
        self.assertEqual(page.locator("[data-qa-status=first]").count(), 0)
        self.assertEqual(page.locator("[data-qa-quest-row=first] [data-label=Status]").inner_text(), "Draft")
        page.locator("[data-qa-view=first]").click()
        self.assertEqual(page.locator("#qaDescription").input_value(), "Complete a task")
        self.assertIsNotNone(page.locator("#qaDescription").get_attribute("readonly"))
        self.assertTrue(page.locator("#qaCadence + .cs-trigger").is_disabled())
        self.assertEqual(page.locator("#qaQuestForm [type=submit], [data-qa-override]").count(), 0)
        page.locator("[data-qa-modal-close]").first.click()
        self.assertTrue(page.locator("[data-qa-tab=logs]").is_hidden())
        self.assertTrue(page.locator("[data-qa-tab=users]").is_hidden())
        page.locator("[data-qa-tab=queue]").click()
        page.locator("[data-qa-paid=ticket]").wait_for()
        self.assertEqual(page.locator("[data-qa-filter]").count(), 1)
        self.assertEqual(page.locator("[data-qa-reject], [data-qa-approve]").count(), 0)
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator("[data-qa-paid=ticket]").click()
        self.assertFalse(any(path.endswith("/le-tickets/ticket/paid") for _, path, _ in self.calls))
        page.once("dialog", lambda dialog: dialog.accept("Collected"))
        with page.expect_response(lambda response: response.url.endswith("/le-tickets/ticket/paid")):
            page.locator("[data-qa-paid=ticket]").click()
        self.assertTrue(any(path.endswith("/le-tickets/ticket/paid") and data == {"note": "Collected"}
                            for _, path, data in self.calls))
        self.assertEqual(self.errors, [])

    def test_hr_permissions_show_default_and_allow_removal(self):
        self.admin_state = {"can_manage": True, "level": 3, "settings": {"enabled": True},
                            "effective_admin_settings": {}}
        self.admin_users = [{"uuid": "discord:456", "discord_id": "456", "username": "Duke",
                             "rank_level": 0, "default_rank_level": 0, "hr_role": True, "hr_access": True}]
        page = self.page
        page.evaluate("window.questsAdminOnLogin()")
        page.locator("[data-qa-tab=users]").click()
        page.locator("[data-qa-permissions='discord:456']").wait_for()
        self.assertEqual(page.locator("[data-qa-player='discord:456'] [data-label=Privileges]").inner_text(), "HR")
        page.locator("[data-qa-permissions='discord:456']").click()
        self.assertEqual(page.locator("#qaPermCurrent").inner_text(), "HR")
        self.assertIn("View quests and manage LE payouts", page.locator("[data-qa-perm-level='0.5']").inner_text())
        page.locator("[data-qa-perm-level='0']").click()
        page.locator("#qaSavePermission").click()
        self.admin_users[0].update(hr_access=False, permission_override_level=0)
        with page.expect_response(lambda response: response.url.endswith("/users/456/permissions")):
            page.locator("#qaPermConfirm").click()
        self.assertTrue(any(path.endswith("/users/456/permissions") and data == {"level": 0}
                            for _, path, data in self.calls if data))
        page.wait_for_function("""() =>
            document.querySelector('[data-qa-player="discord:456"] [data-label=Privileges]')?.textContent === 'Default'
        """)
        page.locator("[data-qa-permissions='discord:456']").click()
        page.locator("[data-qa-perm-level='0.5']").click()
        page.locator("#qaSavePermission").click()
        with page.expect_response(lambda response: response.url.endswith("/users/456/permissions")):
            page.locator("#qaPermConfirm").click()
        self.assertTrue(any(path.endswith("/users/456/permissions") and data == {"reset": True}
                            for _, path, data in self.calls if data))
        self.assertEqual(self.errors, [])

    def test_queue_previews_images_pdfs_and_external_links(self):
        self.queue = {
            "pending_claims": [
                {"id": "image-claim", "username": "Alice", "quest_title": "Image",
                 "proof_url": "/uploads/0123456789abcdef_proof.PNG", "proof_note": "Proof <note>"},
                {"id": "missing", "username": "Bob", "quest_title": "Missing",
                 "proof_url": "/uploads/0123456789abcdef_missing.png"},
                {"id": "link-claim", "username": "Carol", "quest_title": "Link",
                 "proof_url": "https://example.com/video"},
                {"id": "discord-claim", "username": "Eve", "quest_title": "Discord",
                 "proof_url": "https://cdn.discordapp.com/attachments/proof.png?token=signed"},
                {"id": "text-claim", "username": "Frank", "quest_title": "Unsupported",
                 "proof_url": "/uploads/0123456789abcdef_proof.txt"},
                {"id": "pdf-claim", "username": "David", "quest_title": "PDF",
                 "proof_url": "/uploads/0123456789abcdef_proof.pdf"},
                {"id": "missing-pdf-claim", "username": "Grace", "quest_title": "Missing PDF",
                 "proof_url": "/uploads/0123456789abcdef_missing.pdf"},
            ],
            "le_tickets": [
                {"id": "ticket", "claim_id": "paid-claim", "username": "Alice", "quest_title": "Image payout",
                 "le_amount": 4, "proof_url": "/uploads/0123456789abcdef_missing.png",
                 "proof_note": "Evidence should not appear"},
                {"id": "no-proof", "username": "Bob", "quest_title": "Payout without evidence", "le_amount": 4},
            ],
        }
        page = self.page
        page.evaluate("""() => {
            window.state.loggedIn = false; window.questsAdminOnLogin();
            window.state.loggedIn = true; window.questsAdminOnLogin();
        }""")
        page.locator("[data-qa-tab=queue]").click()
        image = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="image-claim"]'))
        preview = image.locator("[data-qa-proof-image]")
        preview.wait_for()
        page.wait_for_function("""() => {
            const image = document.querySelector('[data-qa-proof-image] img');
            return image && image.complete && image.naturalWidth > 0;
        }""")
        self.assertEqual(preview.locator("img").get_attribute("src"),
                         "/uploads/0123456789abcdef_proof.PNG")
        self.assertEqual(image.get_by_text("Open proof").get_attribute("href"),
                         "/uploads/0123456789abcdef_proof.PNG")
        self.assertIn("Proof <note>", image.inner_text())
        self.assertEqual(image.locator("note").count(), 0)
        self.assertTrue(image.locator("[data-qa-approve]").is_visible())
        preview.click()
        modal = page.locator(".qa-proof-modal")
        self.assertTrue(modal.is_visible())
        self.assertEqual(modal.locator("img").get_attribute("src"),
                         "/uploads/0123456789abcdef_proof.PNG")
        modal.locator("[data-qa-proof-zoom]").click()
        self.assertIn("qa-proof-modal--zoomed", modal.get_attribute("class"))
        page.keyboard.press("Escape")
        self.assertTrue(preview.evaluate("el => document.activeElement === el"))
        with page.expect_response(lambda response: response.url.endswith("/claims/image-claim/review")):
            image.locator("[data-qa-approve]").click()
        self.assertTrue(any(path == "/api/admin/quests/claims/image-claim/review" and
                            data == {"action": "approve"} for _, path, data in self.calls))

        pdf = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="pdf-claim"]'))
        self.assertEqual(pdf.locator("iframe").get_attribute("src"),
                         "/uploads/0123456789abcdef_proof.pdf")
        self.assertEqual(pdf.get_by_text("Open proof").get_attribute("href"),
                         "/uploads/0123456789abcdef_proof.pdf")
        self.assertTrue(pdf.locator("[data-qa-approve]").is_visible())
        missing = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="missing"]'))
        missing.locator(".qa-proof-image-error").wait_for(state="visible")
        self.assertEqual(missing.locator(".qa-proof-image-error").inner_text(),
                         "Could not load the image. The file may be missing.")
        self.assertIn("Submitted proof\nCould not load the image.", missing.locator(".qa-proof-media").inner_text())
        self.assertTrue(missing.get_by_text("Open proof").is_hidden())
        missing_pdf = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="missing-pdf-claim"]'))
        missing_pdf.locator(".qa-proof-pdf-error").wait_for(state="visible")
        self.assertEqual(missing_pdf.locator(".qa-proof-pdf-error").inner_text(),
                         "Could not load the PDF. The file may be missing.")
        self.assertTrue(missing_pdf.locator("iframe").is_hidden())
        self.assertTrue(missing_pdf.get_by_text("Open proof").is_hidden())
        for ticket_id in ("ticket", "no-proof"):
            payout = page.locator(".sa-q-card").filter(has=page.locator(f'[data-qa-paid="{ticket_id}"]'))
            self.assertEqual(payout.locator(".qa-proof").count(), 0)
            self.assertNotIn("proof", payout.inner_text().lower())
            self.assertIn("4 LE", payout.inner_text())
        unsupported = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="text-claim"]'))
        self.assertIn("This proof file type cannot be displayed.", unsupported.inner_text())
        self.assertEqual(unsupported.locator(".qa-proof a").count(), 0)
        self.assertEqual(page.get_by_text("Download original").count(), 0)
        link = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="link-claim"]')).locator(".qa-proof a")
        self.assertEqual(link.get_attribute("href"), "https://example.com/video")
        discord = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="discord-claim"]'))
        self.assertEqual(discord.locator("img").get_attribute("src"),
                         "https://cdn.discordapp.com/attachments/proof.png?token=signed")
        discord.locator("[data-qa-proof-image]").click()
        self.assertTrue(page.locator(".qa-proof-modal").is_visible())
        page.keyboard.press("Escape")
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(page.locator("#qaContent").evaluate("el => el.scrollWidth <= el.clientWidth"))
        self.assertEqual(self.errors, [])

    def test_queue_arranges_multiple_proof_images(self):
        urls = [f"/uploads/{index:016x}_proof.png" for index in range(1, 4)]
        self.queue = {
            "pending_claims": [
                {"id": "three", "username": "Alice", "quest_title": "Three images",
                 "proof_url": urls[0], "proof_files": urls},
                {"id": "two", "username": "Bob", "quest_title": "Two images",
                 "proof_files": urls[:2]},
                {"id": "missing-multiple", "username": "Carol", "quest_title": "Missing image",
                 "proof_files": [urls[0], "/uploads/0123456789abcdef_missing.png", urls[2]]},
            ],
            "le_tickets": [],
        }
        page = self.page
        page.evaluate("""() => {
            window.state.loggedIn = false; window.questsAdminOnLogin();
            window.state.loggedIn = true; window.questsAdminOnLogin();
        }""")
        page.locator("[data-qa-tab=queue]").click()
        three = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="three"]'))
        gallery = three.locator(".qa-proof-image-gallery--3")
        self.assertEqual(gallery.locator("[data-qa-proof-image]").count(), 3)
        self.assertTrue(gallery.evaluate("""gallery => {
            const [first, second, third] = Array.from(gallery.children, el => el.getBoundingClientRect());
            return first.left < second.left && Math.abs(first.top - second.top) < 1 &&
                Math.abs(second.left - third.left) < 1 && second.bottom <= third.top &&
                Math.abs(first.bottom - third.bottom) < 1;
        }"""))
        third = gallery.locator("[data-qa-proof-image]").nth(2)
        third.click()
        self.assertEqual(page.locator(".qa-proof-modal img").get_attribute("src"), urls[2])
        page.keyboard.press("Escape")
        self.assertTrue(third.evaluate("el => document.activeElement === el"))
        two = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="two"]'))
        self.assertEqual(two.locator(".qa-proof-image-gallery--2 [data-qa-proof-image]").count(), 2)
        missing = page.locator(".sa-q-card").filter(has=page.locator('[data-qa-approve="missing-multiple"]'))
        missing.locator(".qa-proof-image-error").nth(1).wait_for(state="visible")
        self.assertTrue(missing.locator('[data-qa-proof-link="1"]').is_hidden())
        self.assertTrue(missing.locator('[data-qa-proof-link="0"]').is_visible())
        self.assertTrue(missing.locator('[data-qa-proof-link="2"]').is_visible())
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(gallery.evaluate("el => el.getBoundingClientRect().right <= innerWidth"))
        self.assertTrue(page.locator("#qaContent").evaluate("el => el.scrollWidth <= el.clientWidth"))
        self.assertEqual(self.errors, [])

    def test_proof_images_load_from_real_gateway(self):
        from werkzeug.serving import make_server
        with patch.object(logging, "FileHandler", return_value=logging.NullHandler()):
            import main
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(main, "_UPLOAD_DIR", directory), \
             patch.object(main, "_HAS_BAN", False), \
             patch.object(main, "_record_request", None), \
             patch.object(main, "_ensure_session_cookie", None):
            image_name = "0123456789abcdef_proof.png"
            (Path(directory) / image_name).write_bytes((ROOT / "images" / "questboard.png").read_bytes())
            server = make_server("127.0.0.1", 0, main.app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.live_uploads = True
                self.queue = {
                    "pending_claims": [{"id": "claim", "username": "Alice", "quest_title": "Image",
                                        "proof_url": "/uploads/" + image_name}],
                    "le_tickets": [],
                }
                page = self.page
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                page.add_script_tag(content="""
                    window.state = {loggedIn: true, user: {id: '123'}};
                    window.hasQuestManageAccess = () => true;
                    window.showToast = () => {};
                """)
                for script in ("custom-select.js", "quest-art.js", "quests-admin.js"):
                    page.add_script_tag(path=ROOT / "js" / script)
                page.locator("#panel-quests-admin").evaluate("el => el.classList.add('active')")
                page.locator("[data-qa-tab=queue]").click()
                page.wait_for_function("""() => {
                    const image = document.querySelector('[data-qa-proof-image] img');
                    return image && image.complete && image.naturalWidth > 0;
                }""")
                with page.expect_popup() as opened:
                    page.get_by_text("Open proof").click()
                proof = opened.value
                proof.wait_for_load_state()
                self.assertEqual(proof.evaluate("document.contentType"), "image/png")
                self.assertTrue(proof.url.endswith("/uploads/" + image_name))
                proof.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_denied_claim_reason_is_visible_to_player(self):
        self.board_claims = [{"quest_id": "first", "status": "rejected", "rejection_reason": "Missing <proof>"}]
        self.page.evaluate("""() => {
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        self.page.add_script_tag(path=ROOT / "js" / "quests.js")
        self.page.locator("[data-quest-view=first]").click()
        modal = self.page.locator(".quest-art-modal")
        self.assertIn("Last claim denied: Missing <proof>", modal.inner_text())
        self.assertEqual(modal.locator("proof").count(), 0)
        self.assertEqual(self.errors, [])

    def test_tracked_claim_explains_staff_review(self):
        self.quest.update(verification="tracked", metric_key="wars", metric_label="Wars", metric_target=3,
                          progress={"available": True, "complete": True, "current": 4, "target": 3, "ratio": 1},
                          can_claim=True)
        self.page.evaluate("""() => {
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        self.page.add_script_tag(path=ROOT / "js" / "quests.js")
        self.page.locator("[data-quest-view=first]").click()
        self.assertIn("Submit your claim for staff review", self.page.locator(".quest-art-modal").inner_text())
        self.page.locator("#questDetailsClaim").click()
        self.assertIn("submitted for staff review", self.page.locator("#questClaimForm").inner_text())
        self.assertNotIn("rewarded immediately", self.page.locator("#questClaimForm").inner_text())
        self.assertEqual(self.errors, [])

    def test_editor_queue_players_and_override(self):
        page = self.page
        self.assertEqual(page.locator("#qaTabs .shop-tab").all_text_contents(), ["Quests", "Queue2", "Logs", "Users"])
        page.locator("[data-qa-status=first] + .cs-trigger").click()
        page.locator(".cs-dropdown--open .cs-option").filter(has_text="Active").click()
        page.wait_for_function("document.querySelector('[data-qa-status=first]').value === 'active'")
        self.assertTrue(any(path == "/api/admin/quests/first/status" and data["status"] == "active"
                            for method, path, data in self.calls))
        page.locator("[data-qa-edit='first']").click()
        page.locator("[data-qa-override='first']").click()
        page.locator("#qaOverrideDiscord").fill("123")
        page.locator("#qaOverrideReason").fill("Reason")
        page.locator("#qaOverrideForm [type=submit]").click()
        page.locator("#qaCreateBtn").wait_for()
        self.assertTrue(any(path == "/api/admin/quests/override" and data["quest_id"] == "first"
                            for method, path, data in self.calls))

        page.locator("#qaCreateBtn").click()
        page.locator("#qaTitle").fill("New quest")
        page.locator("#qaTags").fill("testing")
        page.locator("#qaTags").press("Enter")
        self.assertEqual(page.locator(".ie-tag-pill").count(), 1)
        page.locator("#qaMetric + .cs-trigger").click()
        page.locator(".cs-dropdown--open .cs-option").filter(has_text="Guild raids: WTP").click()
        page.locator("#qa-metric_target").fill("3")
        page.locator("[name=once_only] + .settings-toggle-track").click()
        page.locator("#qaQuestForm [type=submit]").click()
        page.locator("#qaCreateBtn").wait_for()
        created = [data for method, path, data in self.calls if method == "POST" and path == "/api/admin/quests"][-1]
        self.assertEqual((created["tags"], created["metric_key"], created["metric_target"]),
                         (["testing"], "guild_raids_wtp", "3"))
        self.assertTrue(created["once_only"])
        self.assertTrue({"id", "status", "verification", "ep_per_le", "image_url"}.isdisjoint(created))

        page.locator("[data-qa-tab=queue]").click()
        self.assertIn("4 LE", page.locator(".sa-q-card").first.inner_text())
        self.assertNotIn("0 EP", page.locator(".sa-q-card").first.inner_text())
        self.assertEqual(page.locator(".qa-proof a").get_attribute("href"), "/uploads/0123456789abcdef_proof.png")
        page.locator("[data-qa-filter=rewards]").click()
        self.assertEqual(page.locator(".sa-q-card").count(), 1)
        self.assertIn("Bob", page.locator(".sa-q-card").inner_text())
        page.locator("[data-qa-tab=users]").click()
        self.assertEqual(page.locator("[data-qa-player^=aaaaaaaa] .su-tag").inner_text(), "aaaaaaaa…")
        self.assertEqual(page.locator("[data-qa-player^=bbbbbbbb] .su-username").inner_text(), "bbbbbbbb…")
        self.assertEqual(page.locator("[data-qa-player^=bbbbbbbb] .su-tag").count(), 0)
        page.locator("#qaPlayerSearch").fill("Alice")
        self.assertEqual(page.locator(".su-username").inner_text(), "Alice")
        self.assertEqual(page.locator(".su-tag").inner_text(), "123")
        self.assertEqual(page.locator("[data-qa-player=player-a] [data-label=Badge]").inner_text(), "Gold")
        page.locator("[data-qa-player=player-a]").click()
        self.assertTrue(page.locator(".su-drawer").is_visible())
        self.assertEqual(self.errors, [])

    def test_quest_editor_only_saves_changes(self):
        page = self.page
        page.locator("[data-qa-edit=first]").click()
        save = page.locator("#qaQuestForm [type=submit]")
        self.assertTrue(save.is_hidden())
        page.locator("#qaQuestForm").evaluate("""form => {
            form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
        }""")
        self.assertFalse(any(method == "PUT" and path == "/api/admin/quests/first"
                             for method, path, _ in self.calls))

        page.locator("#qaTitle").fill("Changed quest")
        self.assertTrue(save.is_visible())
        page.locator("#qaTitle").fill("First quest")
        self.assertTrue(save.is_hidden())

        page.locator("[name=once_only] + .settings-toggle-track").click()
        self.assertTrue(save.is_visible())
        page.locator("[name=once_only] + .settings-toggle-track").click()
        self.assertTrue(save.is_hidden())

        page.locator("#qaMetric + .cs-trigger").click()
        page.locator(".cs-dropdown--open .cs-option").filter(has_text="Wars").click()
        self.assertTrue(save.is_visible())
        page.locator("#qa-metric_target").fill("3")
        page.locator("#qaMetric + .cs-trigger").click()
        page.locator(".cs-dropdown--open .cs-option").filter(has_text="None").click()
        self.assertTrue(save.is_hidden())

        rank = page.locator("[data-qa-rank=knight]")
        rank.click()
        self.assertTrue(save.is_visible())
        rank.click()
        rank.click()
        self.assertTrue(save.is_hidden())

        page.locator(".ie-tag-x").click()
        self.assertTrue(save.is_visible())
        page.locator("#qaTags").fill("existing")
        page.locator("#qaTags").press("Enter")
        self.assertTrue(save.is_hidden())
        page.locator("#qaTags").fill("extra")
        page.locator("#qaTags").press("Enter")
        self.assertTrue(save.is_visible())
        page.locator(".ie-tag-x").last.click()
        self.assertTrue(save.is_hidden())

        page.locator("#qaTitle").fill("Changed quest")
        page.route("**/api/admin/quests/first",
                   lambda route: route.fulfill(status=400, json={"error": "Save failed"}))
        with page.expect_response(lambda response: response.url.endswith("/api/admin/quests/first") and
                                  response.status == 400):
            save.click()
        page.wait_for_function("!document.querySelector('#qaQuestForm [type=submit]').disabled")
        self.assertTrue(save.is_visible())
        page.locator("#qaTitle").fill("First quest")
        self.assertTrue(save.is_hidden())
        page.unroute("**/api/admin/quests/first")
        page.locator("#qaTitle").fill("Changed quest")
        with page.expect_response(lambda response: response.url.endswith("/api/admin/quests/first") and
                                  response.request.method == "PUT"):
            save.click()
        saved = [data for method, path, data in self.calls
                 if method == "PUT" and path == "/api/admin/quests/first"][-1]
        self.assertEqual(saved["title"], "Changed quest")
        self.assertEqual(saved["tags"], ["existing"])
        page.locator("#qaCreateBtn").click()
        self.assertTrue(page.locator("#qaQuestForm [type=submit]").is_visible())
        self.assertEqual(self.errors, [])

    def test_quest_visibility_editor(self):
        self.quest.update(visible_to_ranks=["knight", "!squire"],
                          joined_from="2026-01-01", joined_to="2026-01-31")
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        with page.expect_response(lambda response: response.url.endswith("/api/admin/quests") and
                                  response.request.method == "GET"):
            page.locator("[data-qa-status=first]").evaluate("""el => {
                el.value = 'active'; el.dispatchEvent(new Event('change', {bubbles: true}));
            }""")
        page.locator("[data-qa-quest-row=first]:not(.sa-row--inactive)").wait_for()
        page.locator("[data-qa-edit=first]").click()
        self.assertEqual(page.locator("[data-qa-rank]").count(), 8)
        self.assertEqual(page.locator("[data-qa-rank=rankless]").count(), 0)
        self.assertEqual(page.locator("[data-qa-rank=knight]").get_attribute("data-state"), "1")
        self.assertEqual(page.locator("[data-qa-rank=squire]").get_attribute("data-state"), "-1")
        self.assertEqual(page.locator("#qaJoinedFrom").input_value(), "2026-01-01")
        self.assertEqual(page.locator("#qaJoinedTo").input_value(), "2026-01-31")
        for selector in ("#qaJoinedFrom", "#qaJoinedTo"):
            field = page.locator(selector)
            field.scroll_into_view_if_needed()
            bounds = field.bounding_box()
            self.assertGreaterEqual(bounds["x"], 0)
            self.assertLessEqual(bounds["x"] + bounds["width"], 390)
        page.locator("[data-qa-rank=squire]").click()
        page.locator("[data-qa-rank=viscount]").click()
        page.locator("[data-qa-rank=viscount]").click()
        page.locator("#qaJoinedTo").fill("2026-02-01")
        page.locator("#qaQuestForm [type=submit]").click()
        page.locator("#qaCreateBtn").wait_for()
        saved = [data for method, path, data in self.calls
                 if method == "PUT" and path == "/api/admin/quests/first"][-1]
        self.assertEqual(saved["visible_to_ranks"], ["!viscount", "knight"])
        self.assertEqual((saved["joined_from"], saved["joined_to"]), ("2026-01-01", "2026-02-01"))
        self.assertEqual(self.errors, [])

    def test_background_badge_permissions_and_maintenance(self):
        page = self.page
        self.admin_state = {"can_manage": True, "can_toggle": True, "level": 3,
                            "settings": {"enabled": True, "board": {}, "admin": {}},
                            "effective_admin_settings": {}}
        self.approvals = [{"id": "approval", "discord_id": "456", "username": "Bob",
                           "requested_level": 1, "previous_level": 0}]
        self.admin_users = [{"uuid": "discord:456", "discord_id": "456", "username": "Bob",
                             "rank_level": 0, "default_rank_level": 0}]
        page.evaluate("""() => {
            const nav = document.createElement('a');
            nav.dataset.panel = 'quests-admin';
            document.body.appendChild(nav);
            document.querySelector('#panel-quests-admin').classList.remove('active');
        }""")
        previous = sum(path == "/api/admin/quests" for _, path, _ in self.calls)
        page.evaluate("window.preloadQuestAdminBadge()")
        page.wait_for_function("document.querySelector('[data-panel=quests-admin] .nav-upcoming-badge')?.textContent === '3'")
        self.assertEqual(sum(path == "/api/admin/quests" for _, path, _ in self.calls), previous)
        page.locator("#panel-quests-admin").evaluate("el => el.classList.add('active')")
        page.locator("#qaMaintenance").wait_for()
        page.locator("[data-qa-tab=queue]").click()
        page.locator("[data-qa-filter=permissions]").click()
        page.locator("[data-qa-permission-decision=approve]").click()
        page.wait_for_function("""() => performance.getEntriesByType('resource').some(
            entry => entry.name.includes('/privilege-approvals/approval/approve'))""")
        page.locator("[data-qa-tab=users]").click()
        page.locator("[data-qa-permissions='discord:456']").click()
        self.assertEqual(page.locator(".su-perm-chip").count(), 3)
        page.locator("[data-qa-perm-level='1']").click()
        page.locator("#qaSavePermission").click()
        page.locator("#qaPermConfirm").click()
        page.wait_for_function("""() => performance.getEntriesByType('resource').some(
            entry => entry.name.includes('/users/456/permissions'))""")
        page.locator("[data-qa-manage='discord:456']").click()
        page.locator("[data-qa-ban=board]").click()
        page.locator("#qaBanReason").fill("Reason")
        page.locator("#qaBanConfirm").click()
        page.wait_for_function("""() => performance.getEntriesByType('resource').some(
            entry => entry.name.includes('/users/456/ban'))""")
        self.assertTrue(any(path == "/api/admin/quests/users/456/permissions" and data["level"] == 1
                            for method, path, data in self.calls if data))
        self.assertTrue(any(path == "/api/admin/quests/users/456/ban" and data["scope"] == "board"
                            for method, path, data in self.calls if data))
        page.locator("#qaMaintenance").click()
        self.assertTrue(page.locator("#qaSaveMaintenance").is_hidden())
        page.locator("[data-qa-maint-tab=admin]").click()
        page.locator("[data-qa-setting='admin:show_users_tab'] + .settings-toggle-track").click()
        self.assertFalse(page.locator("[data-qa-setting='admin:allow_user_edit']").is_checked())
        self.assertTrue(page.locator("#qaSaveMaintenance").is_visible())
        page.locator("[data-qa-setting='admin:allow_user_edit'] + .settings-toggle-track").click()
        self.assertTrue(page.locator("[data-qa-setting='admin:show_users_tab']").is_checked())
        self.assertTrue(page.locator("#qaSaveMaintenance").is_hidden())
        page.locator("[data-qa-setting='admin:show_queue_tab'] + .settings-toggle-track").click()
        page.locator("[data-qa-audience='admin:quest_managers']").click()
        for width, height in ((1200, 850), (390, 600), (320, 480)):
            page.set_viewport_size({"width": width, "height": height})
            page.locator("[data-qa-maint-tab=admin]").click()
            self.assertTrue(page.locator(".sa-maint-modal").evaluate("""modal => {
                const rect = modal.getBoundingClientRect();
                const save = modal.querySelector('#qaSaveMaintenance').getBoundingClientRect();
                return rect.top >= 0 && rect.bottom <= innerHeight &&
                    rect.left >= 0 && rect.right <= innerWidth &&
                    save.top >= 0 && save.bottom <= innerHeight;
            }"""))
            scroll = page.locator(".sa-maint-settings-scroll")
            scroll.evaluate("el => el.scrollTop = el.scrollHeight")
            page.locator("[data-qa-setting='admin:allow_user_edit']").scroll_into_view_if_needed()
            dimensions = page.locator("[data-qa-setting='admin:allow_user_edit']").evaluate("""el => {
                const rect = el.parentElement.getBoundingClientRect();
                const body = el.closest('.sa-maint-settings-body');
                const scroll = (getComputedStyle(body).overflowY === 'auto'
                    ? body : el.closest('.sa-maint-settings-scroll')).getBoundingClientRect();
                return {top: rect.top, bottom: rect.bottom, scrollTop: scroll.top, scrollBottom: scroll.bottom};
            }""")
            self.assertTrue(dimensions["top"] >= dimensions["scrollTop"] - 1 and
                            dimensions["bottom"] <= dimensions["scrollBottom"] + 1, dimensions)
        page.locator("[data-qa-maint-tab=board]").click()
        page.locator("[data-qa-setting='board:show_claims'] + .settings-toggle-track").click()
        with page.expect_response(lambda response: response.url.endswith("/api/admin/quests/state") and
                                  response.request.method == "POST"):
            page.locator("#qaSaveMaintenance").click()
        page.locator("#qaSaveMaintenance").wait_for(state="hidden")
        self.assertTrue(page.locator(".sa-maint-modal").is_visible())
        self.assertTrue(any(path == "/api/admin/quests/state" and data["board"]["show_claims"] is False and
                            data["admin"]["show_queue_tab"] is False and data["admin"]["allow_queue_actions"] is False and
                            data["admin"]["affected_user_types"] == ["quest_managers"]
                            for method, path, data in self.calls if method == "POST" and data))
        page.evaluate("window.state.loggedIn = false; window.questsAdminOnLogin()")
        self.assertEqual(page.locator("[data-panel=quests-admin] .nav-upcoming-badge").count(), 0)
        self.approvals = []
        self.admin_state = {"can_manage": True, "can_toggle": False, "level": 1,
                            "settings": {"enabled": False},
                            "effective_admin_settings": {"show_quests_tab": False, "show_users_tab": False,
                                                         "allow_queue_actions": False}}
        page.evaluate("window.state.loggedIn = true; window.questsAdminOnLogin()")
        page.locator("[data-qa-tab=queue]").wait_for()
        page.locator("[data-qa-filter=claims]").wait_for()
        self.assertTrue(page.locator("[data-qa-tab=quests]").is_hidden())
        self.assertTrue(page.locator("[data-qa-tab=users]").is_hidden())
        self.assertEqual(page.locator("[data-qa-approve], [data-qa-reject], [data-qa-paid]").count(), 0)
        self.assertEqual(self.errors, [])

    def test_users_loading_and_shop_style_filters(self):
        page = self.page
        self.admin_users = [
            {"uuid": "bob", "username": "Bob", "discord_id": "456", "aliases": ["FormerBob"],
             "quest_points": 30, "claims": 1, "pending": 1},
            {"uuid": "alice", "username": "Alice", "discord_id": "789", "quest_points": 5, "completed": 1},
        ]
        page.evaluate("""() => {
            const fetchUsers = window.fetch;
            window.fetch = function(input, options) {
                const url = typeof input === 'string' ? input : input.url;
                return fetchUsers.call(this, input, options).then(response =>
                    url === '/api/admin/quests/users'
                        ? new Promise(resolve => setTimeout(() => resolve(response), 900))
                        : response);
            };
        }""")
        page.locator("[data-qa-tab=users]").click()
        self.assertTrue(page.locator("#qaContent .shop-loading .loading-spinner").is_visible())
        self.assertNotIn("No users found", page.locator("#qaContent").inner_text())
        page.locator("#qaPlayerSearch").wait_for()
        self.assertEqual(page.locator(".su-username").all_text_contents(), ["Alice", "Bob"])
        self.assertEqual(page.locator("#qaPlayerSearch").get_attribute("placeholder"), "Search username…")
        page.locator("#qaPlayerSearch").fill("formerbob")
        self.assertEqual(page.locator(".su-username").inner_text(), "Bob")
        page.locator("#qaPlayerSearch").fill("")
        page.locator("#qaPlayerActivity").evaluate("""el => {
            el.value = 'completed'; el.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        self.assertEqual(page.locator(".su-username").inner_text(), "Alice")
        self.assertEqual(self.errors, [])

    def test_new_quests_appear_first_and_keep_their_existing_order(self):
        page = self.page
        self.quest["is_new"] = False
        self.extra_quests = [
            dict(self.quest, id="new-first", title="New first", is_new=True),
            dict(self.quest, id="old-second", title="Old second", cadence="monthly"),
            dict(self.quest, id="new-second", title="New second", cadence="monthly", is_new=True),
        ]
        page.evaluate("""() => {
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        page.locator("[data-quest-view=new-first]").wait_for()

        def order():
            return page.locator("#questBoardContent [data-quest-view]").evaluate_all(
                "buttons => buttons.map(button => button.dataset.questView)"
            )

        self.assertEqual(order(), ["new-first", "new-second", "first", "old-second"])
        page.locator("[data-quest-filter=weekly]").click()
        self.assertEqual(order(), ["new-first", "first"])
        page.locator("[data-quest-filter=all]").click()

        self.extra_quests[0]["is_new"] = False
        page.evaluate("window.loadQuestBoard()")
        page.wait_for_function(
            "document.querySelector('#questBoardContent [data-quest-view]')?.dataset.questView === 'new-second'"
        )
        self.assertEqual(order(), ["new-second", "first", "new-first", "old-second"])
        self.assertEqual(self.errors, [])

    def test_new_quest_ribbon_matches_shop_and_updates_on_refresh(self):
        page = self.page
        self.quest["is_new"] = True
        self.extra_quests.append(dict(self.quest, id="old", title="Older quest", is_new=False))
        page.evaluate("""() => {
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        ribbon = page.locator(".quest-card").first.locator(".shop-card-ribbon--stock")
        self.assertEqual(ribbon.inner_text(), "NEW")
        self.assertEqual(page.locator(".shop-card-ribbon").count(), 1)
        self.assertEqual(ribbon.evaluate("el => getComputedStyle(el).position"), "absolute")
        self.assertEqual(ribbon.evaluate("el => getComputedStyle(el).pointerEvents"), "none")
        for width in (1200, 390):
            page.set_viewport_size({"width": width, "height": 850})
            art = page.locator("[data-quest-view=first]")
            art.click(position={"x": art.bounding_box()["width"] - 15, "y": 15})
            page.locator("#questArtClose").click()

        self.quest["is_new"] = False
        page.evaluate("window.loadQuestBoard()")
        page.locator(".shop-card-ribbon").wait_for(state="detached")
        self.assertEqual(self.errors, [])

    def test_cycle_reset_refreshes_board_without_closing_claim(self):
        page = self.page
        self.quest.update(can_claim=True, all_ep_total=100)
        self.cycle_ends["weekly"] = (datetime.now(timezone.utc) + timedelta(seconds=4)).isoformat()
        page.evaluate("""() => {
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        page.locator("[data-quest-claim=first]").click()
        page.locator("#questProofNote").fill("Keep this proof")
        next_reset = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        self.cycle_ends["weekly"] = next_reset
        page.wait_for_function("""(nextReset) =>
            document.querySelector('#questSummary [data-quest-cycle-end]')?.dataset.questCycleEnd === nextReset
        """, arg=next_reset, timeout=12000)
        self.assertEqual(page.locator("#questProofNote").input_value(), "Keep this proof")
        self.assertGreaterEqual(sum(path == "/api/quests/me" for _, path, _ in self.calls), 2)
        self.assertEqual(self.errors, [])

    def test_tracking_refreshes_in_open_details_and_on_return(self):
        page = self.page
        self.quest.update(
            verification="tracked", metric_label="Wars", metric_target=100,
            can_claim=False, block_reason="Progress incomplete.",
            progress={"available": False, "current": 0, "target": 100, "ratio": 0, "complete": False},
        )
        page.evaluate("""() => {
            const timeout = window.setTimeout;
            window.setTimeout = function (callback, delay) {
                if (delay === 300000) window.questRefreshNow = callback;
                return timeout.apply(this, arguments);
            };
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        page.locator("[data-quest-view=first]").click()
        self.assertIn("Tracking data is not available yet.", page.locator(".quest-art-modal").inner_text())
        page.locator(".quest-art-preview summary").click()

        self.quest.update(can_claim=True, block_reason=None, progress={
            "available": True, "current": 110, "target": 100, "ratio": 1, "complete": True,
            "tracking_until": "2026-12-07T14:05:00+00:00",
        })
        page.wait_for_function("typeof window.questRefreshNow === 'function'")
        page.evaluate("window.questRefreshNow()")
        page.wait_for_function("document.querySelector('.quest-art-modal .quest-progress-head strong')?.textContent === '110 / 100'")
        self.assertIn("Showing tracking data up to 7 Dec 2026, 14:05 UTC.", page.locator(".quest-art-modal").inner_text())
        self.assertTrue(page.locator(".quest-art-preview").evaluate("el => el.open"))
        self.assertTrue(page.locator("#questDetailsClaim").is_visible())

        page.locator("#questArtClose").click()
        page.evaluate("document.querySelector('#panel-quests').classList.remove('active')")
        page.wait_for_timeout(50)
        self.quest["progress"]["current"] = 115
        page.evaluate("document.querySelector('#panel-quests').classList.add('active')")
        page.wait_for_function("document.querySelector('.quest-progress-head strong')?.textContent === '115 / 100'")
        page.locator("#questSearch").fill("First")
        page.locator("#questSearch").focus()
        self.quest["progress"]["current"] = 116
        page.evaluate("window.questRefreshNow()")
        page.wait_for_function("document.querySelector('.quest-progress-head strong')?.textContent === '116 / 100'")
        self.assertEqual(page.locator("#questSearch").input_value(), "First")
        self.assertTrue(page.locator("#questSearch").evaluate("el => document.activeElement === el"))
        self.assertEqual(self.errors, [])

    def test_public_board_shows_complete_artwork_with_readable_text(self):
        self.page.evaluate("""() => {
            window.state = {loggedIn: true};
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        self.page.add_script_tag(path=ROOT / "js" / "quests.js")
        self.page.wait_for_function("document.querySelector('#panel-quests .quest-card-image')?.naturalWidth === 700")
        self.assertEqual(self.page.locator(".quest-art-title").inner_text(), "First quest")
        self.assertEqual(self.page.locator(".quest-art-requirement").inner_text(), "Complete a task")
        self.assertNotIn("Proof required", self.page.locator(".quest-art-copy").inner_text())
        self.assertTrue(self.page.evaluate("""() => {
            const art = document.querySelector('.quest-art-button');
            const image = art.querySelector('img');
            const imageRect = image.getBoundingClientRect(), artRect = art.getBoundingClientRect();
            return image.naturalWidth === 700 && image.naturalHeight === 637 &&
                Math.abs(imageRect.width - artRect.width) < 1 &&
                Math.abs(imageRect.height - artRect.height) < 1 &&
                parseFloat(getComputedStyle(art.querySelector('.quest-art-requirement')).fontSize) >= 12;
        }"""))
        self.assertEqual(self.errors, [])

    def test_selecting_and_pasting_multiple_proof_images(self):
        page = self.page
        self.quest.update(can_claim=True)
        page.evaluate("""() => {
            window.showToast = (message, type) => { window.questToast = {message, type}; };
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        page.locator("[data-quest-claim=first]").click()
        page.locator("#questProofFile").set_input_files([
            {"name": "one.png", "mimeType": "image/png", "buffer": b"one"},
            {"name": "two.png", "mimeType": "image/png", "buffer": b"two"},
        ])
        page.evaluate("""() => {
            const clipboard = new DataTransfer();
            clipboard.items.add(new File(['three'], 'three.png', {type: 'image/png'}));
            document.body.dispatchEvent(new ClipboardEvent('paste', {
                clipboardData: clipboard, bubbles: true, cancelable: true
            }));
        }""")
        self.assertEqual(page.locator("[data-quest-remove-file]").count(), 3)
        page.locator("#questProofFile").set_input_files(
            {"name": "four.png", "mimeType": "image/png", "buffer": b"four"}
        )
        self.assertEqual(page.evaluate("window.questToast.message"), "Choose up to 3 proof images.")
        self.assertEqual(page.locator("[data-quest-remove-file]").count(), 3)
        page.get_by_role("button", name="Remove two.png").click()
        page.locator("#questProofFile").set_input_files(
            {"name": "four.png", "mimeType": "image/png", "buffer": b"four"}
        )
        self.assertEqual(page.locator("[data-quest-remove-file]").count(), 3)
        page.locator("#questProofUrl").fill("https://example.com/video")
        page.locator("#questProofNote").fill("Multiple images")
        uploads = []

        def upload(route):
            uploads.append(route.request.post_data_buffer)
            route.fulfill(content_type="application/json", body=json.dumps({
                "url": f"/uploads/{len(uploads):016x}_proof.png",
            }))

        page.route("**/api/upload", upload)
        page.locator("#questClaimForm [type=submit]").click()
        page.locator("#questClaimBackdrop.open").wait_for(state="hidden")
        self.assertEqual(len(uploads), 3)
        self.assertTrue(all(any(f'filename="{name}"'.encode() in body for body in uploads)
                            for name in ("one.png", "three.png", "four.png")))
        claim = next(data for _, path, data in self.calls if path == "/api/quests/first/claim")
        self.assertEqual(claim["proof_url"], "https://example.com/video")
        self.assertEqual(len(claim["proof_files"]), 3)
        self.assertEqual(claim["proof_note"], "Multiple images")
        self.assertEqual(self.errors, [])

    def test_pasted_proof_images_are_attached_and_submitted(self):
        page = self.page
        self.quest.update(can_claim=True)
        page.evaluate("""() => {
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        page.locator("[data-quest-claim=first]").click()
        page.locator("#questProofFile").set_input_files(
            {"name": "proof.pdf", "mimeType": "application/pdf", "buffer": b"original"}
        )
        paste_image = """({name, target}) => {
            const clipboard = new DataTransfer();
            clipboard.items.add(new File(['pasted image bytes'], name, {type: 'image/png'}));
            const event = new ClipboardEvent('paste', {clipboardData: clipboard, bubbles: true, cancelable: true});
            document.querySelector(target).dispatchEvent(event);
            return event.defaultPrevented;
        }"""
        self.assertTrue(page.evaluate(paste_image, {"name": "screenshot.png", "target": "body"}))
        self.assertEqual(page.locator("#questProofFileName").inner_text(), "screenshot.png")
        self.assertTrue(page.locator("#questProofNote").evaluate("""el => {
            const clipboard = new DataTransfer();
            clipboard.items.add('A proof note', 'text/plain');
            return el.dispatchEvent(new ClipboardEvent('paste', {
                clipboardData: clipboard, bubbles: true, cancelable: true
            }));
        }"""))
        self.assertEqual(page.locator("#questProofFileName").inner_text(), "screenshot.png")
        page.locator("#questProofFile").set_input_files(
            {"name": "replacement.pdf", "mimeType": "application/pdf", "buffer": b"replacement"}
        )
        self.assertEqual(page.locator("#questProofFileName").inner_text(), "replacement.pdf")
        self.assertTrue(page.evaluate(paste_image, {"name": "image", "target": "#questProofNote"}))
        self.assertEqual(page.locator("#questProofFileName").inner_text(), "pasted-image.png")
        page.locator("#questClaimCancel").click()
        page.locator("[data-quest-claim=first]").click()
        self.assertEqual(page.locator("#questProofFileName").inner_text(), "No file selected")
        self.assertTrue(page.evaluate(paste_image, {"name": "screenshot.png", "target": "#questProofNote"}))

        uploads = []

        def record_upload(route):
            uploads.append(route.request.post_data_buffer)
            route.fulfill(content_type="application/json", body=json.dumps({"url": "/uploads/0123456789abcdef_proof.png"}))

        page.route("**/api/upload", record_upload)
        page.locator("#questProofNote").fill("Pasted proof")
        page.locator("#questClaimForm [type=submit]").click()
        page.locator("#questClaimBackdrop.open").wait_for(state="hidden")
        self.assertEqual(len(uploads), 1)
        self.assertIn(b'filename="screenshot.png"', uploads[0])
        self.assertIn(b"pasted image bytes", uploads[0])
        self.assertTrue(any(path == "/api/quests/first/claim" and
                            data["proof_url"] == "/uploads/0123456789abcdef_proof.png" and
                            data["proof_note"] == "Pasted proof" for _, path, data in self.calls))
        self.assertEqual(self.errors, [])

    def test_proof_upload_with_spaces_and_non_json_error(self):
        page = self.page
        self.quest.update(can_claim=True)
        page.evaluate("""() => {
            window.showToast = (message, type) => { window.questToast = {message, type}; };
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        page.locator("[data-quest-claim=first]").click()
        page.locator("#questProofFile").set_input_files({
            "name": "Screenshot 2026-12-17 144701.jpeg",
            "mimeType": "image/jpeg",
            "buffer": b"x" * 1541763,
        })
        uploads = []

        def upload(route):
            uploads.append(route.request.post_data_buffer)
            if len(uploads) == 1:
                route.fulfill(status=413, content_type="text/html", body="<h1>Request too large</h1>")
            else:
                route.fulfill(content_type="application/json", body=json.dumps({
                    "url": "/uploads/0123456789abcdef_Screenshot_2026-12-17_144701.jpeg",
                }))

        page.route("**/api/upload", upload)
        page.locator("#questClaimForm [type=submit]").click()
        page.wait_for_function("window.questToast?.type === 'warn'")
        self.assertEqual(page.evaluate("window.questToast.message"), "Proof upload was rejected because it is too large.")
        self.assertTrue(page.locator("#questClaimForm [type=submit]").is_enabled())
        self.assertEqual(page.locator("#questProofFileName").inner_text(), "Screenshot 2026-12-17 144701.jpeg")
        self.assertFalse(any(path == "/api/quests/first/claim" for _, path, _ in self.calls))
        page.locator("#questClaimForm [type=submit]").click()
        page.locator("#questClaimBackdrop.open").wait_for(state="hidden")
        self.assertEqual(len(uploads), 2)
        self.assertIn(b'filename="Screenshot_2026-12-17_144701.jpeg"', uploads[0])
        self.assertIn(b'filename="Screenshot_2026-12-17_144701.jpeg"', uploads[1])
        self.assertTrue(any(path == "/api/quests/first/claim" and
                            data["proof_url"] == "/uploads/0123456789abcdef_Screenshot_2026-12-17_144701.jpeg"
                            for _, path, data in self.calls))
        self.assertEqual(self.errors, [])

    def test_board_filters_claim_controls_and_loading_shell(self):
        page = self.page
        self.quest.update(can_claim=True, all_ep_total=100,
                          ends_at=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat())
        long_description = ("A longer quest requirement. " * 18).strip()
        self.extra_quests.append(dict(self.quest, id="second", title="Second quest with a very long title",
                                      description=long_description, verification="tracked",
                                      cadence="monthly", tags=["other <category>"], ends_at=None, once_only=True,
                                      can_claim=False, block_reason="Progress incomplete.",
                                      metric_label="Wars <img>", metric_target=5,
                                      progress={"available": True, "current": 2, "target": 5,
                                                "ratio": 0.4, "complete": False,
                                                "tracking_since": "2026-12-07T14:10:00+00:00"}))
        self.extra_quests.extend([
            dict(self.quest, id="third", title="Third quest", cadence="static", ends_at=None,
                 can_claim=False, block_reason="Existing claim is pending.",
                 active_claim={"status": "pending", "created_at": "2026-12-09T14:00:00+00:00"}),
            dict(self.quest, id="fourth", title="Fourth quest", cadence="static", ends_at=None),
        ])
        page.evaluate("""() => {
            window.state = {loggedIn: false};
            window.esiSessionPending = true;
            window.questNow = Date.now();
            Date.now = () => window.questNow;
            const realInterval = window.setInterval;
            window.setInterval = (callback, delay) => {
                if (delay === 60000) window.questCountdownTick = callback;
                return realInterval(callback, delay);
            };
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        self.assertTrue(page.locator("#questBoardContent").is_visible())
        self.assertEqual(page.locator("#panel-quests .quest-access").count(), 0)
        page.evaluate("""() => {
            window.state = {loggedIn: true, user: {id: '123'}};
            window.esiSessionPending = false;
            window.questsOnLogin();
        }""")
        page.locator("[data-quest-view=first]").wait_for()
        self.assertEqual(page.locator(".quest-card").count(), 4)
        self.assertNotIn("Auto-tracked", page.locator("[data-quest-view=second] .quest-art-copy").inner_text())
        self.assertEqual(page.locator("[data-quest-view=second] .quest-art-requirement").evaluate(
            "el => getComputedStyle(el).webkitLineClamp"), "3")
        self.assertEqual(page.locator("#panel-quests .panel-header").count(), 0)
        cards = [page.locator(".quest-card").nth(index).bounding_box() for index in range(4)]
        self.assertGreaterEqual(cards[0]["width"], 265)
        self.assertLess(cards[0]["width"], 350)
        self.assertEqual(cards[0]["y"], cards[2]["y"])
        self.assertGreater(cards[3]["y"], cards[0]["y"])
        page.set_viewport_size({"width": 1425, "height": 850})
        cards = [page.locator(".quest-card").nth(index).bounding_box() for index in range(4)]
        self.assertEqual(cards[0]["y"], cards[3]["y"])
        self.assertTrue(page.locator(".quest-card").evaluate_all("""cards => cards.every(card => {
            const body = card.querySelector('.quest-card-body');
            const action = card.querySelector('.quest-card-action');
            const gap = card.getBoundingClientRect().bottom - action.getBoundingClientRect().bottom;
            return Math.abs(gap - parseFloat(getComputedStyle(body).paddingBottom) -
                parseFloat(getComputedStyle(card).borderBottomWidth)) < 1;
        })"""))
        self.assertEqual(page.locator(".quest-card h2, .quest-card .quest-reward, .quest-card .quest-tags").count(), 0)
        self.assertIn("Ends ", page.locator(".quest-card").first.locator(".quest-schedule").inner_text())
        countdowns = page.locator("#questSummary .bal-cycle-value")
        self.assertEqual(countdowns.count(), 2)
        self.assertEqual(countdowns.first.get_attribute("data-quest-cycle-end"), self.cycle_ends["weekly"])
        previous_countdown = countdowns.first.inner_text()
        page.evaluate("window.questNow += 60000; window.questCountdownTick()")
        self.assertNotEqual(countdowns.first.inner_text(), previous_countdown)
        page.locator("#questSearch").fill("No matching quest")
        empty = page.locator("#questBoardContent .shop-empty")
        self.assertEqual(empty.inner_text(), "No quests match these filters.")
        for width in (1425, 390):
            page.set_viewport_size({"width": width, "height": 850})
            empty_box = empty.bounding_box()
            content_box = page.locator("#questBoardContent").bounding_box()
            self.assertAlmostEqual(empty_box["x"] + empty_box["width"] / 2,
                                   content_box["x"] + content_box["width"] / 2, delta=1)
            self.assertEqual(empty.evaluate("el => getComputedStyle(el).textAlign"), "center")
        page.set_viewport_size({"width": 1425, "height": 850})
        page.locator("#questSearch").fill("Second")
        self.assertEqual(page.locator(".quest-card").count(), 1)
        self.assertIn("Second quest", page.locator("[data-quest-view=second]").get_attribute("aria-label"))
        self.assertTrue(page.locator("[data-quest-view=second] .quest-art-copy").evaluate("""el => {
            const bounds = el.getBoundingClientRect();
            const children = Array.from(el.children).map(child => child.getBoundingClientRect());
            return children.every((child, index) =>
                child.bottom <= bounds.bottom + 1 && (!index || child.top >= children[index - 1].bottom));
        }"""))
        page.set_viewport_size({"width": 240, "height": 844})
        self.assertTrue(page.locator("[data-quest-view=second] .quest-art-copy").evaluate("""el => {
            const bounds = el.getBoundingClientRect();
            const requirement = el.querySelector('.quest-art-requirement');
            const reward = el.querySelector('.quest-art-rewards').getBoundingClientRect();
            return parseFloat(getComputedStyle(requirement).fontSize) >= 12 &&
                getComputedStyle(requirement).webkitLineClamp === '2' && reward.bottom <= bounds.bottom + 1;
        }"""))
        page.locator("[data-quest-view=second]").click()
        self.assertEqual(page.locator(".quest-art-modal .quest-art-description").inner_text(), long_description)
        details = page.locator(".quest-art-modal")
        for text in ("In progress", "Progress incomplete.", "automatically", "2 / 5",
                     "All EP option", "100 EP", "Quest points", "Can only be completed once.",
                     "monthly cycle resets", "other <category>", "Wars <img>"):
            self.assertIn(text, details.inner_text())
        self.assertEqual(details.locator("img, category").count(), 0)
        self.assertIn("Tracking began 7 Dec 2026, 14:10 UTC; earlier progress is unavailable.", details.inner_text())
        self.assertEqual(page.locator("#questDetailsClaim").count(), 0)
        self.assertTrue(details.locator("canvas").is_hidden())
        details.locator("summary").click()
        self.assertTrue(details.locator("canvas").is_visible())
        page.locator("#questArtClose").click()
        page.set_viewport_size({"width": 1425, "height": 850})
        page.locator("#questSearch").fill("")
        page.locator("[data-quest-filter=monthly]").click()
        self.assertEqual(page.locator(".quest-card").count(), 1)
        page.locator("[data-quest-filter=all]").click()
        page.locator("[data-quest-view=third]").click()
        self.assertIn("pending", page.locator(".quest-art-modal").inner_text())
        self.assertIn("9 Dec 2026", page.locator(".quest-art-modal").inner_text())
        self.assertEqual(page.locator("#questDetailsClaim").count(), 0)
        page.locator("#questArtClose").click()
        page.locator("[data-quest-view=first]").click()
        self.assertEqual(page.locator(".quest-art-modal .quest-art-description").inner_text(), "Complete a task")
        self.assertIn("staff to review", page.locator(".quest-art-modal").inner_text())
        self.assertIn("Ends", page.locator(".quest-art-modal").inner_text())
        page.locator("#questDetailsClaim").click()
        self.assertEqual(page.locator(".quest-choice").count(), 2)
        self.assertTrue(page.locator("[name=rewardChoice][value=all_ep]").is_checked())
        page.locator("[name=rewardChoice][value=ep_le]").check()
        self.assertTrue(page.locator("[name=rewardChoice][value=ep_le]").is_checked())
        page.locator("#questClaimClose").click()
        page.locator("[data-quest-claim=first]").click()
        self.assertTrue(page.locator("[name=rewardChoice][value=all_ep]").is_checked())
        page.locator("#questProofFile").set_input_files(
            {"name": "proof.png", "mimeType": "image/png", "buffer": b"test"}
        )
        self.assertEqual(page.locator("#questProofFileName").inner_text(), "proof.png")
        self.assertEqual(page.locator("#questProofNote").evaluate("el => getComputedStyle(el).resize"), "vertical")
        page.locator("#questProofNote").fill("Unfinished proof")
        page.evaluate("window.loadQuestBoard()")
        page.wait_for_timeout(300)
        self.assertEqual(page.locator("#questProofNote").input_value(), "Unfinished proof")
        self.assertEqual(page.locator("#panel-quests .quest-access").count(), 0)
        page.locator("#questClaimForm [type=submit]").click()
        page.locator("#questClaimBackdrop.open").wait_for(state="hidden")
        self.assertTrue(any(path == "/api/quests/first/claim" and data["proof_url"] == "/uploads/0123456789abcdef_proof.png"
                            and data["reward_choice"] == "all_ep" for method, path, data in self.calls))
        page.set_viewport_size({"width": 390, "height": 844})
        art = page.locator("[data-quest-view=first]")
        self.assertAlmostEqual(art.locator("img").bounding_box()["width"], art.bounding_box()["width"], delta=1)
        self.assertGreaterEqual(float(art.locator(".quest-art-requirement").evaluate(
            "el => parseFloat(getComputedStyle(el).fontSize)")), 12)
        self.assertTrue(page.evaluate("""() => {
            const panel = document.querySelector('#panel-quests');
            return panel.scrollWidth <= panel.clientWidth;
        }"""))
        self.assertEqual(page.locator("#questSummary .bal-cycle-value:visible").count(), 2)
        page.locator("#questFilterToggle").click()
        self.assertEqual(page.locator("#questFilterToggle").get_attribute("aria-expanded"), "true")
        self.assertEqual(self.errors, [])

    def test_reorder_controls_and_log_filters(self):
        page = self.page
        page.locator("[data-qa-status=first] + .cs-trigger").wait_for()
        self.assertTrue(page.locator("[data-qa-quest-row=first]").evaluate("""row => {
            const cells = Array.from(row.children);
            return cells.length === 8 && cells.every(cell =>
                Math.abs(cell.getBoundingClientRect().top - cells[0].getBoundingClientRect().top) < 40);
        }"""))
        self.assertTrue(page.locator("[data-qa-quest-row=first]").evaluate("""row => {
            const cells = Array.from(row.children).map(cell => cell.getBoundingClientRect());
            return cells.every((cell, index) => !index || cells[index - 1].right <= cell.left + 1);
        }"""))
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(page.locator("[data-qa-quest-row=first]").evaluate("""row => {
            const cells = Array.from(row.children), bounds = row.getBoundingClientRect();
            return getComputedStyle(row).display === 'block' && cells.every(cell =>
                cell.getBoundingClientRect().left >= bounds.left &&
                cell.getBoundingClientRect().right <= bounds.right + 1);
        }"""))
        page.set_viewport_size({"width": 1200, "height": 850})
        self.extra_quests.append(dict(self.quest, id="second", title="Second quest"))
        page.locator("[data-qa-status=first]").evaluate("""el => {
            el.value = 'active';
            el.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        page.locator("[data-qa-quest-row=second]").wait_for()
        self.assertEqual(page.locator("[data-qa-move]").count(), 0)
        self.assertEqual(page.locator("[data-qa-quest-row=first] .sa-actions-cell button").all_text_contents(), ["Edit", "Delete"])
        page.locator("[data-qa-quest-row=second] .sa-grip").drag_to(page.locator("[data-qa-quest-row=first] .sa-grip"))
        page.wait_for_function("""() => performance.getEntriesByType('resource').some(
            entry => entry.name.includes('/api/admin/quests/reorder'))""")
        self.assertTrue(any(path == "/api/admin/quests/reorder" and data["ordered_ids"] == ["second", "first"]
                            for method, path, data in self.calls))
        page.locator("[data-qa-tab=logs]").click()
        page.locator("#qaLogView").evaluate("""el => {
            el.value = 'changes';
            el.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        page.wait_for_function("document.querySelector('#qaLogAction option[value=quests_reordered]')")
        page.locator("#qaLogActor").fill("Manager")
        page.locator("#qaLogSearch").click()
        self.assertEqual(self.errors, [])

    def test_artwork_fits_and_reacts_to_custom_appearance(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#qaCreateBtn").click()
        page.locator("#qaTitle").fill("A very long quest title " * 3)
        page.locator("#qaDescription").fill(("A requirement with words and line breaks.\n" * 12)[:500])
        page.wait_for_function("document.querySelector('.qa-art-preview').width === 700")
        self.assertTrue(page.evaluate("""() => {
            const faces = Array.from(document.fonts).filter(face => face.family === 'Monocraft');
            return faces.some(face => face.weight === '400' && face.status === 'loaded') &&
                   faces.some(face => face.weight === '700' && face.status === 'loaded') &&
                   window.questDraws.length > 0 &&
                   window.questDraws.every(draw => draw.font.includes('Monocraft'));
        }"""))
        self.assertFalse(page.evaluate("window.questDraws.some(draw => draw.text.includes('quest board'))"))
        self.assertFalse(page.evaluate("window.questDraws.some(draw => draw.text.includes('in this post'))"))
        self.assertTrue(page.locator("#qaStaticSchedule").is_hidden())
        page.locator("#qaCadence + .cs-trigger").click()
        page.locator(".cs-dropdown--open .cs-option").filter(has_text="Static").click()
        for selector in ("#qaStart", "#qaEnd"):
            bounds = page.locator(selector).bounding_box()
            self.assertGreaterEqual(bounds["x"], 0)
            self.assertLessEqual(bounds["x"] + bounds["width"], 390)
        self.load_background()
        self.assertTrue(page.evaluate("""() => {
            const canvas = document.querySelector('.qa-art-preview');
            const original = document.createElement('canvas');
            original.width = 700; original.height = 637;
            original.getContext('2d').drawImage(document.querySelector('#background-test'), 0, 0);
            const a = canvas.getContext('2d').getImageData(0, 0, 700, 637).data;
            const b = original.getContext('2d').getImageData(0, 0, 700, 637).data;
            const areas = [[180,105,340,42],[180,158,340,24],[190,183,320,131],
                           [180,327,340,24],[180,352,340,38]];
            let changed = 0;
            for (let y = 0; y < 637; y++) for (let x = 0; x < 700; x++) {
                const i = (y * 700 + x) * 4;
                if (a[i] === b[i] && a[i+1] === b[i+1] && a[i+2] === b[i+2] && a[i+3] === b[i+3]) continue;
                changed++;
                if (!areas.some(([left,top,width,height]) => x >= left && x < left + width && y >= top && y < top + height)) return false;
            }
            return changed > 0;
        }"""))
        previous = page.locator(".qa-art-preview").evaluate("el => el._questArtVersion")
        page.evaluate("""() => {
            document.documentElement.dataset.font = 'custom';
            const style = document.createElement('style');
            style.id = 'esi-custom-font-style';
            style.textContent = 'html[data-font="custom"] { --font-heading: monospace; --font-body: monospace; }';
            document.head.appendChild(style);
        }""")
        page.wait_for_function("(version) => document.querySelector('.qa-art-preview')._questArtVersion > version", arg=previous)
        page.wait_for_function("getComputedStyle(document.querySelector('.qa-art-preview')).getPropertyValue('--font-body').trim() === 'monospace'")
        page.wait_for_timeout(100)
        image_before = page.locator(".qa-art-preview").evaluate("el => el.toDataURL()")
        previous = page.locator(".qa-art-preview").evaluate("el => el._questArtVersion")
        page.evaluate("""() => {
            document.querySelector('#esi-custom-font-style').textContent =
                'html[data-font="custom"] { --font-heading: serif; --font-body: serif; }';
        }""")
        page.wait_for_function("(version) => document.querySelector('.qa-art-preview')._questArtVersion > version", arg=previous)
        page.wait_for_timeout(100)
        self.assertEqual(page.locator(".qa-art-preview").evaluate("el => el.toDataURL()"), image_before)
        previous = page.locator(".qa-art-preview").evaluate("el => el._questArtVersion")
        page.evaluate("""() => {
            const style = document.createElement('style');
            style.id = 'esi-custom-theme-style';
            style.textContent = 'html[data-font="custom"] { --green-deep: #850000; }';
            document.head.appendChild(style);
        }""")
        page.wait_for_function("(version) => document.querySelector('.qa-art-preview')._questArtVersion > version", arg=previous)
        page.wait_for_function("(image) => document.querySelector('.qa-art-preview').toDataURL() !== image", arg=image_before)
        self.assertEqual(self.errors, [])

    def test_zero_rewards_are_hidden_in_artwork_and_claims(self):
        page = self.page
        page.evaluate("""() => {
            window.state = {loggedIn: true};
            const panel = document.createElement('section');
            panel.id = 'panel-quests';
            panel.className = 'active';
            document.body.appendChild(panel);
        }""")
        self.quest.update(can_claim=True, all_ep_total=100, quest_points=0)
        page.add_script_tag(path=ROOT / "js" / "quests.js")
        for ep, le, expected in ((40, 4, "40 EP + 4 LE"), (0, 4, "4 LE"),
                                 (40, 0, "40 EP"), (0, 0, "No rewards")):
            with self.subTest(ep=ep, le=le):
                self.quest.update(base_ep=ep, le_amount=le, all_ep_total=ep + le * 15)
                page.evaluate("window.loadQuestBoard()")
                page.wait_for_function("""(text) =>
                    document.querySelector('#panel-quests .quest-art-rewards')?.textContent === text
                """, arg=expected.replace(" + ", " & "))
                page.locator("[data-quest-claim=first]").click()
                self.assertEqual(page.locator(".quest-choice strong").first.inner_text(), expected)
                selected = "all_ep" if le else "ep_le"
                self.assertTrue(page.locator(f"[name=rewardChoice][value={selected}]").is_checked())
                self.assertNotRegex(page.locator("#questClaimForm").inner_text(), r"\b0 (?:EP|LE)\b")
                page.locator("#questClaimClose").click()
                page.locator("[data-quest-view=first]").click()
                details = page.locator(".quest-art-modal")
                self.assertIn(expected, details.inner_text())
                self.assertEqual(details.locator(".quest-detail-item").filter(has_text="Quest points").locator("dd").inner_text(), "0")
                self.assertEqual("All EP option" in details.inner_text(), bool(le))
                self.assertEqual("LE is collected" in details.inner_text(), bool(le))
                page.locator("#questArtClose").click()
                page.evaluate("window.questDraws = []")
                page.evaluate("""(quest) => {
                    const canvas = document.createElement('canvas');
                    canvas.dataset.questArt = 'reward-test';
                    canvas.hidden = true;
                    document.body.appendChild(canvas);
                    window.QuestArt.render(canvas, quest);
                }""",
                    {"base_ep": ep, "le_amount": le, "title": "Test"})
                art_reward = "No rewards" if not ep and not le else ("4 LE" if not ep else "40 EP")
                page.wait_for_function("(text) => window.questDraws.some(draw => draw.text === text)", arg=art_reward)
                draws = page.evaluate("window.questDraws.map(draw => draw.text)")
                self.assertNotIn("0 EP", draws)
                self.assertNotIn("0 LE", draws)
                page.locator("[data-quest-art=reward-test]").evaluate("el => el.remove()")
                page.locator("[data-qa-status=first]").evaluate("""el => {
                    el.value = 'active';
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                }""")
                page.wait_for_function("(text) => document.querySelector('.qa-quest-table [data-label=Rewards]')?.textContent.startsWith(text)", arg=expected)
                page.locator("[data-qa-edit=first]").click()
                page.locator("[data-qa-override=first]").click()
                self.assertEqual(page.locator("#qaOverrideReward option").first.inner_text(), expected)
                self.assertEqual(page.locator("#qaOverrideReward option").count(), 2 if le else 1)
                page.locator("[data-qa-modal-close]").first.click()
        self.quest.update(base_ep=40, le_amount=4, all_ep_total=100, allow_ep_alternative=False)
        page.evaluate("window.loadQuestBoard()")
        page.wait_for_function("""() =>
            document.querySelector('#panel-quests .quest-art-rewards')?.textContent === '40 EP & 4 LE'
        """)
        page.locator("[data-quest-claim=first]").click()
        self.assertEqual(page.locator("[name=rewardChoice]").count(), 1)
        self.assertTrue(page.locator("[name=rewardChoice][value=ep_le]").is_checked())
        self.assertEqual(self.errors, [])

    def test_manage_quests_reload_keeps_the_same_panel_and_shell(self):
        page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        self.addCleanup(page.close)
        errors = []
        requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        user = {"id": "123", "username": "Manager", "roles": ["quest-role"]}
        session = {"loggedIn": True, "denied": False}

        def route(route):
            path = urlparse(route.request.url).path
            if path in ("/quests/manage", "/quests", "/shop/admin"):
                route.fulfill(content_type="text/html", body=(ROOT / "index.html").read_text(encoding="utf-8"))
                return
            if path.startswith("/api/") or path.startswith("/auth/"):
                requests.append(path)
                if path in ("/auth/session", "/auth/refresh"):
                    data = {"loggedIn": session["loggedIn"], "user": user}
                elif path == "/api/config":
                    data = {"permissions": {"questManageAccess": ["quest-role"]}}
                elif path == "/api/admin/quests/state" and session.get("owner"):
                    data = {"can_manage": True, "can_toggle": True, "level": 3,
                            "settings": {"enabled": True}, "effective_admin_settings": {}}
                elif path == "/api/admin/quests":
                    data = {"error": "Quest access denied"} if session["denied"] else {"quests": [self.quest], "metrics": []}
                elif path == "/api/admin/quests/queue":
                    data = {"pending_claims": [], "le_tickets": []}
                elif path == "/api/admin/quests/players":
                    data = {"players": []}
                elif path == "/api/admin/quests/logs":
                    data = {"logs": []}
                elif path == "/api/quests/me":
                    data = {"linked": True, "cycle_ends_at": self.cycle_ends,
                            "quests": [dict(self.quest, id=quest_id, status="active", is_open=True, can_claim=True)
                                       for quest_id in ("first", "second", "third", "fourth")]}
                else:
                    data = {}
                status = 403 if path == "/api/admin/quests" and session["denied"] else 200
                route.fulfill(status=status, content_type="application/json", body=json.dumps(data))
                return
            file = ROOT / path.lstrip("/")
            if path.startswith(("/assets/", "/js/", "/css/", "/public/", "/images/")) and file.is_file():
                content_type = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                route.fulfill(content_type=content_type, body=file.read_bytes())
                return
            route.abort()

        page.route("**/*", route)
        page.add_init_script("""(() => {
            if (!location.search.includes('uncached')) {
                localStorage.setItem('esi_user', JSON.stringify({
                    id: '123', username: 'Manager', roles: ['quest-role']
                }));
                localStorage.setItem('esi_nav_cache', JSON.stringify({questsAdmin: true, manage: true}));
            } else {
                localStorage.removeItem('esi_user');
            }
            const originalFetch = window.fetch;
            window.fetch = function (input, options) {
                const url = typeof input === 'string' ? input : input.url;
                const delay = url === '/api/config' ? 1200 :
                    (url === '/auth/session' || url === '/auth/refresh' ? 600 :
                    (location.search.includes('owner') && url === '/api/admin/quests/state' ? 1800 :
                    (url === '/api/admin/quests' ? 350 : 0)));
                return originalFetch.call(this, input, options).then(response =>
                    new Promise(resolve => setTimeout(() => resolve(response), delay)));
            };
            window.startupState = {publicActive: false, otherVisible: false, accessBox: false};
            window.publicGateDuringSession = false;
            window.questNavDuringSession = false;
            function sample() {
                const admin = document.querySelector('#panel-quests-admin');
                const publicPanel = document.querySelector('#panel-quests.active');
                const questNav = document.querySelector('#questsNavItem');
                if (window.esiSessionPending && questNav && getComputedStyle(questNav).display !== 'none') {
                    window.questNavDuringSession = true;
                }
                if (publicPanel && window.esiSessionPending && publicPanel.querySelector('.quest-access, .auth-gate')) {
                    window.publicGateDuringSession = true;
                }
                if (document.querySelector('#panel-quests.active')) window.startupState.publicActive = true;
                if (Array.from(document.querySelectorAll('.panel')).some(panel =>
                    panel !== admin && panel.getClientRects().length && getComputedStyle(panel).visibility !== 'hidden')) {
                    window.startupState.otherVisible = true;
                }
                if (admin && admin.classList.contains('active') && admin.querySelector('.quest-access, .auth-gate')) {
                    window.startupState.accessBox = true;
                }
                requestAnimationFrame(sample);
            }
            requestAnimationFrame(sample);
        })();""")
        page.goto("http://quests.test/quests/manage")
        page.locator("#qaCreateBtn").wait_for()
        page.wait_for_function("window.hasQuestManageAccess && window.hasQuestManageAccess()")
        page.wait_for_timeout(1000)
        self.assertEqual(page.evaluate("window.startupState"), {"publicActive": False, "otherVisible": False, "accessBox": False})
        self.assertEqual(page.locator(".panel.active").get_attribute("id"), "panel-quests-admin")
        self.assertNotIn("/api/quests/me", requests)
        self.assertEqual(requests.count("/api/admin/quests"), 1)
        page.set_viewport_size({"width": 1680, "height": 850})
        row = page.locator("[data-qa-quest-row=first]")
        self.assertEqual(row.evaluate("el => getComputedStyle(el).display"), "grid")
        self.assertTrue(row.evaluate("""row => {
            const cells = Array.from(row.children);
            return cells.every((cell, index) => {
                const bounds = cell.getBoundingClientRect();
                const next = cells[index + 1]?.getBoundingClientRect();
                return (!next || bounds.right <= next.left + 1) &&
                    Array.from(cell.children).every(child => child.getBoundingClientRect().right <= bounds.right + 1);
            });
        }"""))
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertEqual(row.evaluate("el => getComputedStyle(el).display"), "block")
        self.assertTrue(row.evaluate("""row => {
            const bounds = row.getBoundingClientRect();
            return Array.from(row.children).every(cell =>
                cell.getBoundingClientRect().left >= bounds.left && cell.getBoundingClientRect().right <= bounds.right + 1);
        }"""))
        page.set_viewport_size({"width": 1200, "height": 850})

        page.locator("#qaCreateBtn").click()
        page.locator("#qaTitle").fill("Unfinished edit")
        page.evaluate("""() => {
            window.initialQuestHeader = document.querySelector('#panel-quests-admin .panel-header');
            window.questsAdminOnLogin();
        }""")
        page.wait_for_timeout(100)
        self.assertEqual(page.locator("#qaTitle").input_value(), "Unfinished edit")
        self.assertTrue(page.evaluate("window.initialQuestHeader === document.querySelector('#panel-quests-admin .panel-header')"))
        page.locator("[data-qa-modal-close]").first.click()

        page.locator('[data-panel="quests"]').click()
        self.assertEqual(urlparse(page.url).path, "/quests")
        page.locator('[data-panel="quests-admin"]').click()
        self.assertEqual(urlparse(page.url).path, "/quests/manage")
        page.go_back()
        self.assertEqual(urlparse(page.url).path, "/quests")
        self.assertTrue(page.locator("#panel-quests").evaluate("el => el.classList.contains('active')"))
        page.go_back()
        self.assertEqual(urlparse(page.url).path, "/quests/manage")
        self.assertTrue(page.locator("#panel-quests-admin").evaluate("el => el.classList.contains('active')"))
        page.go_forward()
        self.assertEqual(urlparse(page.url).path, "/quests")
        self.assertTrue(page.locator("#panel-quests").evaluate("el => el.classList.contains('active')"))
        page.go_forward()
        self.assertEqual(urlparse(page.url).path, "/quests/manage")
        self.assertTrue(page.locator("#panel-quests-admin").evaluate("el => el.classList.contains('active')"))
        page.reload()
        page.locator("#qaCreateBtn").wait_for()
        page.wait_for_function("window.hasQuestManageAccess && window.hasQuestManageAccess()")
        self.assertEqual(page.evaluate("window.startupState"), {"publicActive": False, "otherVisible": False, "accessBox": False})

        page.goto("http://quests.test/quests/manage?tab=users&source=keep")
        page.locator("#qaPlayerSearch").wait_for()
        self.assertTrue(page.locator("[data-qa-tab=users]").evaluate("el => el.classList.contains('active')"))
        page.reload()
        page.locator("#qaPlayerSearch").wait_for()
        self.assertEqual(parse_qs(urlparse(page.url).query), {"tab": ["users"], "source": ["keep"]})
        page.locator("[data-qa-tab=queue]").click()
        self.assertEqual(parse_qs(urlparse(page.url).query), {"tab": ["queue"], "source": ["keep"]})
        page.locator('[data-panel="quests"]').click()
        page.go_back()
        page.locator("[data-qa-filter=claims]").wait_for()
        self.assertTrue(page.locator("[data-qa-tab=queue]").evaluate("el => el.classList.contains('active')"))

        page.evaluate("localStorage.removeItem('esi_user')")
        page.goto("http://quests.test/quests/manage?uncached")
        page.locator("#qaCreateBtn").wait_for()
        self.assertEqual(page.evaluate("window.startupState"), {"publicActive": False, "otherVisible": False, "accessBox": False})

        user["roles"] = []
        session["owner"] = True
        page.goto("http://quests.test/quests/manage?uncached&owner")
        page.locator("#qaMaintenance").wait_for()
        self.assertEqual(page.locator(".panel.active").get_attribute("id"), "panel-quests-admin")
        self.assertTrue(page.locator("#questsAdminNavItem").is_visible())
        self.assertEqual(page.evaluate("window.startupState"), {"publicActive": False, "otherVisible": False, "accessBox": False})
        page.set_viewport_size({"width": 320, "height": 480})
        page.locator("#qaMaintenance").click()
        page.locator("[data-qa-maint-tab=admin]").click()
        control = page.locator("[data-qa-setting='admin:allow_user_edit']")
        control.scroll_into_view_if_needed()
        self.assertTrue(control.evaluate("""el => {
            const rect = el.parentElement.getBoundingClientRect();
            const body = el.closest('.sa-maint-settings-body').getBoundingClientRect();
            return rect.top >= body.top - 1 && rect.bottom <= body.bottom + 1;
        }"""))
        page.locator("[data-qa-modal-close]").first.click()
        page.set_viewport_size({"width": 1200, "height": 850})
        user["roles"] = ["quest-role"]
        session["owner"] = False

        session["loggedIn"] = False
        page.evaluate("localStorage.removeItem('esi_user')")
        page.goto("http://quests.test/quests/manage?uncached")
        page.locator("#panel-quests-admin .auth-gate").wait_for()
        self.assertEqual(page.locator(".panel.active").get_attribute("id"), "panel-quests-admin")

        session.update(loggedIn=True, denied=True)
        page.goto("http://quests.test/quests/manage?uncached")
        page.locator("#qaContent .shop-empty").wait_for()
        self.assertIn("Quest access denied", page.locator("#qaContent").inner_text())
        self.assertTrue(page.locator("#qaTabs").is_visible())

        session.update(loggedIn=True, denied=False)
        page.goto("http://quests.test/quests?uncached")
        page.locator("#questSearch").wait_for()
        self.assertFalse(page.evaluate("window.publicGateDuringSession"))
        self.assertEqual(page.locator(".panel.active").get_attribute("id"), "panel-quests")
        self.assertTrue(page.locator("#questsNavItem").is_visible())
        self.assertEqual(page.locator("#panel-quests .quest-grid").evaluate("el => getComputedStyle(el).display"), "grid")
        page.wait_for_function("document.querySelector('#panel-quests .quest-card-image')?.naturalWidth === 700")
        self.assertGreaterEqual(page.locator("[data-quest-view=first]").bounding_box()["width"], 265)
        self.assertEqual(page.locator("#panel-quests .panel-header").count(), 0)
        for width, count in ((1680, 3), (1920, 4)):
            page.set_viewport_size({"width": width, "height": 850})
            page.wait_for_function("""(count) => {
                const cards = Array.from(document.querySelectorAll('#panel-quests .quest-card'));
                return cards.length >= count &&
                    cards[0].getBoundingClientRect().top === cards[count - 1].getBoundingClientRect().top;
            }""", arg=count)
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_function("""() => {
            const art = document.querySelector('[data-quest-view=first]');
            return art && getComputedStyle(document.querySelector('.content-area')).marginLeft === '0px' &&
                art.getBoundingClientRect().width > 300 &&
                Math.abs(art.querySelector('img').getBoundingClientRect().width - art.getBoundingClientRect().width) < 1;
        }""")
        self.assertTrue(page.evaluate("""() => {
            const panel = document.querySelector('#panel-quests');
            return panel.scrollWidth <= panel.clientWidth;
        }"""))
        self.assertEqual(page.locator("#questSummary .bal-cycle-value:visible").count(), 2)

        page.set_viewport_size({"width": 1200, "height": 850})
        session["loggedIn"] = False
        page.evaluate("document.querySelector('#logoutBtn').click()")
        page.wait_for_function("!window.state.loggedIn")
        self.assertTrue(page.locator("#questsNavItem").is_hidden())
        self.assertEqual(page.locator(".panel.active").get_attribute("id"), "panel-player")
        self.assertEqual(page.locator("#panel-quests").inner_html(), "")
        page.evaluate("window.switchToPanel('quests')")
        self.assertEqual(page.locator(".panel.active").get_attribute("id"), "panel-player")

        quest_requests = requests.count("/api/quests/me")
        page.goto("http://quests.test/quests?uncached")
        page.wait_for_function("window.esiSessionPending === false")
        self.assertTrue(page.locator("#questsNavItem").is_hidden())
        self.assertEqual(page.locator(".panel.active").get_attribute("id"), "panel-player")
        self.assertEqual(page.locator("#panel-quests .quest-access, #panel-quests .auth-gate").count(), 0)
        self.assertFalse(page.evaluate("window.questNavDuringSession"))
        self.assertFalse(page.evaluate("window.publicGateDuringSession"))
        self.assertEqual(requests.count("/api/quests/me"), quest_requests)

        page.goto("http://quests.test/quests")
        page.wait_for_function("window.esiSessionPending === false")
        self.assertTrue(page.locator("#questsNavItem").is_hidden())
        self.assertEqual(page.locator(".panel.active").get_attribute("id"), "panel-player")
        self.assertEqual(page.locator("#panel-quests .quest-access, #panel-quests .auth-gate").count(), 0)
        self.assertFalse(page.evaluate("window.questNavDuringSession"))
        self.assertEqual(requests.count("/api/quests/me"), quest_requests)
        self.assertEqual(errors, [])

    def load_background(self):
        self.page.evaluate("""() => {
            const img = document.createElement('img');
            img.id = 'background-test';
            img.src = '/images/questboard.png';
            document.body.appendChild(img);
        }""")
        self.page.wait_for_function("document.querySelector('#background-test').complete && document.querySelector('#background-test').naturalWidth > 0")


if __name__ == "__main__":
    unittest.main()
