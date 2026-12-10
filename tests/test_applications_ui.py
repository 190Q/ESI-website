import json
import mimetypes
import unittest
from pathlib import Path
from urllib.parse import urlparse

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"


@unittest.skipUnless(sync_playwright, "Playwright is not installed")
@unittest.skipUnless((DIST / "index.html").is_file(), "Build the frontend first")
class ApplicationsBrowserTests(unittest.TestCase):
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
        self.user = {"id": "123", "username": "Alice", "roles": ["viscount", "citizen"]}
        self.logged_in = True
        self.applications = []
        self.creator = {"is_creator": False, "has_application": False}
        self.conflict = False
        self.posts = []
        self.errors = []
        self.config = {
            "rankRoles": [
                {"id": "count", "name": "Count", "desc": "Count role",
                 "promotion": {"method": "apply", "formType": "count"}},
                {"id": "viscount", "name": "Viscount"},
                {"id": "knight", "name": "Knight"},
            ],
            "echelonRoles": [{"id": "pride", "name": "Pride", "desc": "Event team", "applyForm": "pride"}],
            "citizenRole": {"id": "citizen", "name": "Citizen"},
            "applicationForms": {
                "count": {"title": "Count Application", "requireRank": "viscount",
                          "requirements": ["Interest in economy"], "questions": ["Why Count?"]},
                "pride": {"title": "Pride Application", "requireCitizen": True,
                          "requirements": ["Citizen"], "questions": ["Why Pride?"]},
            },
        }
        self.page = self.browser.new_page(viewport={"width": 1200, "height": 850})
        self.addCleanup(self.page.close)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", self.route)

    def route(self, route):
        request = route.request
        path = urlparse(request.url).path
        if path in ("/", "/applications", "/player"):
            route.fulfill(path=DIST / "index.html", content_type="text/html")
            return
        if path.startswith("/assets/"):
            file = DIST / path.lstrip("/")
        else:
            file = ROOT / path.lstrip("/")
        if path.startswith(("/assets/", "/js/", "/css/", "/images/", "/public/")) and file.is_file():
            route.fulfill(path=file, content_type=mimetypes.guess_type(str(file))[0] or "application/octet-stream")
            return
        if path in ("/auth/session", "/auth/refresh"):
            response = {"loggedIn": self.logged_in, "user": self.user if self.logged_in else None}
        elif path == "/auth/logout":
            self.logged_in = False
            response = {"ok": True}
        elif path == "/api/config":
            response = self.config
        elif path == "/api/applications" and request.method == "GET":
            response = {"applications": self.applications}
        elif path == "/api/applications" and request.method == "POST":
            body = request.post_data_json
            self.posts.append((path, body))
            self.applications.append({
                "id": str(len(self.applications)), "type": body["type"], "status": "pending",
                "title": self.config["applicationForms"][body["type"]]["title"],
                "questions": self.config["applicationForms"][body["type"]]["questions"],
                "answers": body["answers"], "submitted_at": "2026-01-02T12:00:00Z",
            })
            if self.conflict:
                route.fulfill(status=409, content_type="application/json",
                              body=json.dumps({"error": "Application already pending"}))
                return
            response = {"ok": True}
        elif path == "/api/shop/creator-apply/status":
            response = self.creator
        elif path == "/api/shop/creator-apply":
            self.posts.append((path, request.post_data_json))
            self.creator = {"is_creator": False, "has_application": True,
                            "application": {"status": "pending", "submitted_at": "2026-01-02T12:00:00Z"}}
            response = {"ok": True}
        elif path == "/api/me/shop-stats":
            response = {"linked": True, "recent": []}
        else:
            response = {}
        route.fulfill(content_type="application/json", body=json.dumps(response))

    def open_page(self):
        self.page.goto("http://applications.test/applications")
        self.page.wait_for_function("window.ESIApplications && window.ESIApplications.isPending('count') === false")
        self.page.locator("[data-application-type=count]:not([disabled])").wait_for()

    def test_cached_user_prepaints_management_without_old_permissions(self):
        self.page.add_init_script("""
            localStorage.setItem('esi_user', JSON.stringify({id: '123', username: 'Alice', roles: []}));
            localStorage.setItem('esi_nav_cache', JSON.stringify({manage: false}));
        """)
        self.page.route("**/js/app.js*", lambda route: route.fulfill(content_type="text/javascript", body=""))
        self.page.goto("http://applications.test/applications")
        self.page.locator("#applicationsNavItem").wait_for(state="visible")
        self.assertTrue(self.page.locator("#manageSection").is_visible())
        self.assertFalse(self.page.locator("[data-panel=inactivity]").is_visible())
        self.assertFalse(self.page.locator("[data-panel=promotions]").is_visible())

    def test_page_modal_and_cleanup_use_exact_type(self):
        page = self.page
        self.open_page()
        self.assertTrue(page.locator("[data-panel=applications]").is_visible())
        self.assertIn("no pending applications", page.locator("#panel-applications").inner_text())
        page.locator("[data-application-type=count]").click()
        page.locator("#applicationQuestion0").fill("Count answer")
        page.locator(".applications-submit").click()
        self.assertEqual(self.posts, [])
        page.locator(".applications-submit").click()
        page.locator(".applications-pending-card").wait_for()
        self.assertEqual(self.posts[-1][1], {"type": "count", "answers": ["Count answer"]})
        self.assertTrue(page.locator("[data-application-type=count]").is_disabled())
        self.assertTrue(page.locator("[data-application-type=pride]").is_enabled())

        page.locator("#loginBtn").click()
        page.locator("#accountRankTree [data-form-type=count]").wait_for()
        self.assertTrue(page.locator("#accountRankTree [data-form-type=count]").is_disabled())
        page.locator("[data-acctab=echelon]").click()
        page.locator(".echelon-apply-btn").click()
        page.locator("#applyQ0").fill("Pride answer")
        page.locator("#accountApplySubmit").click()
        page.locator("#accountApplySubmit").click()
        page.wait_for_function("window.ESIApplications.isPending('pride') === true")
        page.locator("#accountModalClose").click()
        page.locator(".applications-pending-card").nth(1).wait_for()
        self.assertTrue(page.locator("[data-application-type=pride]").is_disabled())

        self.applications = [app for app in self.applications if app["type"] != "count"]
        page.locator("#loginBtn").click()
        page.locator("[data-acctab=ranks]").click()
        page.locator("#accountRankTree [data-form-type=count]:not([disabled])").wait_for()
        page.locator("#accountModalClose").click()
        page.locator("[data-application-type=count]:not([disabled])").wait_for()
        page.locator("[data-panel=player]").click()
        page.locator("[data-panel=applications]").click()
        page.locator("[data-application-type=count]:not([disabled])").wait_for()
        page.go_back()
        page.wait_for_function("document.querySelector('#panel-player').classList.contains('active')")
        page.go_forward()
        page.locator("[data-application-type=count]:not([disabled])").wait_for()
        page.locator("#loginBtn").click()
        page.locator("[data-acctab=ranks]").click()
        page.locator("#accountRankTree [data-form-type=count]:not([disabled])").wait_for()
        self.assertEqual(self.errors, [])

    def test_conflict_refreshes_both_surfaces(self):
        self.open_page()
        self.conflict = True
        page = self.page
        page.locator("[data-application-type=count]").click()
        page.locator("#applicationQuestion0").fill("Answer")
        page.locator(".applications-submit").click()
        page.locator(".applications-submit").click()
        page.wait_for_function("window.ESIApplications.isPending('count') === true")
        self.assertTrue(page.locator(".applications-submit").is_disabled())
        page.locator(".applications-back").click()
        self.assertTrue(page.locator("[data-application-type=count]").is_disabled())
        self.assertTrue(page.locator("[data-application-type=pride]").is_enabled())
        page.locator("#loginBtn").click()
        page.locator("#accountRankTree [data-form-type=count]:disabled").wait_for()
        self.applications = []
        page.locator("#accountModalClose").click()
        page.locator("#loginBtn").click()
        page.locator("#accountRankTree [data-form-type=count]:not([disabled])").click()
        page.locator("#applyQ0").fill("Modal answer")
        page.locator("#accountApplySubmit").click()
        page.locator("#accountApplySubmit").click()
        page.wait_for_function("window.ESIApplications.isPending('count') === true")
        self.assertTrue(page.locator("#accountApplySubmit").is_disabled())
        page.locator("#accountApplyBack").click()
        page.locator("#accountRankTree [data-form-type=count]:disabled").wait_for()
        page.locator("#accountModalClose").click()
        self.assertTrue(page.locator("[data-application-type=count]").is_disabled())
        self.assertEqual(self.errors, [])

    def test_creator_and_delivery_attention_on_mobile(self):
        self.applications = [{
            "id": "failed", "type": "pride", "title": "Pride Application", "status": "pending",
            "delivery_status": "needs_review", "questions": ["Question"], "answers": ["<safe>"],
            "submitted_at": "2026-01-02T12:00:00Z",
        }]
        self.page.set_viewport_size({"width": 375, "height": 800})
        self.open_page()
        page = self.page
        self.assertTrue(page.locator(".applications-contact").is_visible())
        page.locator(".applications-answers summary").click()
        self.assertIn("<safe>", page.locator(".applications-answers").inner_text())
        self.assertEqual(page.locator(".applications-answers safe").count(), 0)
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 375)
        page.locator("[data-application-type=creator]").click()
        page.locator("#applicationQuestion0").fill("I would like to create")
        page.locator("#applicationQuestion1").fill("Shop items")
        page.locator(".applications-submit").click()
        page.locator(".applications-submit").click()
        page.wait_for_function("window.ESIApplications.creatorBlocked()")
        page.get_by_text("Creator Application", exact=True).first.wait_for()
        self.assertEqual(self.posts[-1][0], "/api/shop/creator-apply")
        self.assertTrue(page.locator("[data-application-type=creator]").is_disabled())
        page.locator("#loginBtn").click()
        page.locator("[data-acctab=shop]").click()
        page.locator(".creator-card--pending").wait_for()
        page.locator("#accountModalClose").click()
        self.creator = {"is_creator": False, "has_application": True,
                        "application": {"status": "rejected"}, "cooldown_ends_at": "2099-01-02T12:00:00Z"}
        page.locator(".applications-refresh").click()
        page.get_by_text("Reapply after", exact=False).wait_for()
        self.assertTrue(page.locator("[data-application-type=creator]").is_disabled())
        self.creator["cooldown_ends_at"] = "2000-01-02T12:00:00Z"
        page.locator(".applications-refresh").click()
        page.locator("[data-application-type=creator]:not([disabled])").wait_for()
        page.locator("#loginBtn").click()
        page.locator("[data-acctab=shop]").click()
        page.locator("#creatorApplyBtn").click()
        page.locator("#creatorQ1").fill("Another reason")
        page.locator("#creatorQ2").fill("More items")
        page.locator("#creatorFormSubmit").click()
        page.locator(".creator-card--pending").wait_for()
        page.locator("#accountModalClose").click()
        page.locator("[data-application-type=creator]:disabled").wait_for()
        self.assertEqual(self.posts[-1][1], {"answers": ["Another reason", "More items"]})
        self.assertEqual(self.errors, [])

    def test_signed_out_gate_and_logout_clear_details(self):
        self.applications = [{
            "id": "one", "type": "pride", "title": "Pride Application", "status": "pending",
            "questions": ["Question"], "answers": ["Private answer"], "submitted_at": "2026-01-02T12:00:00Z",
        }]
        self.open_page()
        self.page.locator("#loginBtn").click()
        self.page.locator("#logoutBtn").click()
        self.page.locator("#authGateLoginBtn").wait_for()
        self.assertNotIn("Private answer", self.page.locator("#panel-applications").inner_text())
        self.assertFalse(self.page.locator("[data-panel=applications]").is_visible())
        self.logged_in = True
        self.page.reload()
        self.page.locator("[data-application-type=count]:not([disabled])").wait_for()
        self.assertTrue(self.page.locator("[data-panel=applications]").is_visible())
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
