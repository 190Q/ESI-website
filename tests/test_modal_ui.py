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
class ModalBrowserTests(unittest.TestCase):
    def route(self, route):
        path = urlparse(route.request.url).path
        if path in ("/", "/player"):
            route.fulfill(path=DIST / "index.html", content_type="text/html")
            return
        file = (DIST if path.startswith("/assets/") else ROOT) / path.lstrip("/")
        if path.startswith(("/assets/", "/js/", "/css/", "/images/", "/public/")) and file.is_file():
            route.fulfill(path=file, content_type=mimetypes.guess_type(str(file))[0] or "application/octet-stream")
            return
        route.fulfill(content_type="application/json", body="{}")

    def test_modal_backdrops_and_scrolling(self):
        with sync_playwright() as playwright:
            browsers = [playwright.firefox, playwright.chromium]
            browsers = [browser for browser in browsers if Path(browser.executable_path).is_file()]
            if not browsers:
                self.skipTest("Playwright browsers are not installed")

            for browser_type in browsers:
                with self.subTest(browser=browser_type.name):
                    try:
                        browser = browser_type.launch()
                    except PlaywrightError as exc:
                        self.skipTest(f"Playwright {browser_type.name} cannot start: {exc}")
                    try:
                        page = browser.new_page(viewport={"width": 1200, "height": 850})
                        page.route("**/*", self.route)
                        page.goto("http://modals.test/player")
                        page.wait_for_function("window.Popup && window.esiSettings")

                        page.locator("#settingsBtn").click()
                        settings = page.locator("#settingsModalBackdrop.open")
                        settings.wait_for()
                        self.assertEqual(settings.evaluate("el => getComputedStyle(el).backdropFilter"), "none")
                        settings_body = page.locator(".settings-body")
                        settings_body.hover()
                        page.mouse.wheel(0, 600)
                        page.wait_for_function("document.querySelector('.settings-body').scrollTop > 0")
                        page.locator("#settingsModalClose").click()
                        settings.wait_for(state="hidden")

                        page.locator("#helpBtn").click()
                        support = page.locator("#modalBackdrop.open")
                        support.wait_for()
                        self.assertEqual(support.evaluate("el => getComputedStyle(el).backdropFilter"), "none")
                        page.locator("#openQnaBtn").click()
                        page.locator(".support-qna-body").hover()
                        page.mouse.wheel(0, 600)
                        page.wait_for_function("document.querySelector('.support-qna-body').scrollTop > 0")
                        page.locator("#qnaBack").click()
                        page.locator("#modalClose").click()
                        support.wait_for(state="hidden")

                        for class_name in ("owed-aspects-overlay", "gh-modal-overlay"):
                            backdrop_filter = page.evaluate("""className => {
                                const overlay = document.createElement('div');
                                overlay.className = className + ' open';
                                document.body.appendChild(overlay);
                                const value = getComputedStyle(overlay).backdropFilter;
                                overlay.remove();
                                return value;
                            }""", class_name)
                            self.assertEqual(backdrop_filter, "none")
                    finally:
                        browser.close()
