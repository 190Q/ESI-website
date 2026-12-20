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

    def test_quest_rewards_survive_metric_masks_without_extra_le(self):
        with sync_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).is_file():
                self.skipTest("Playwright Chromium is not installed")
            try:
                browser = playwright.chromium.launch()
            except PlaywrightError as exc:
                self.skipTest(f"Playwright Chromium cannot start: {exc}")
            try:
                page = browser.new_page()

                def route(request):
                    if urlparse(request.request.url).path == "/api/frontend/metric-masks":
                        request.fulfill(content_type="application/json", body=json.dumps({
                            "by_username": {"player": {"questsDone": True}},
                        }))
                    else:
                        self.route(request)

                page.route("**/*", route)
                page.goto("http://modals.test/")
                page.wait_for_function("window.FrontendMetricMasks != null")
                result = page.evaluate("""async () => {
                    const masks = window.FrontendMetricMasks;
                    await masks.ready;
                    const history = [
                        {reason: 'Event', points_gained: 5, is_dirty: 0},
                        {reason: 'Quest', points_gained: 5, is_dirty: 1},
                        {reason: 'Quest reward: Test', points_gained: 40, is_dirty: 1, source: 'quest_reward'},
                        {reason: 'Quest LE converted: Test', points_gained: 60, is_dirty: 0, source: 'quest_reward'},
                    ];
                    const section = {points: 110, history};
                    const board = {players: [{username: 'Player', points: 110, metric_points: {questsDone: 5}}]};
                    const guild = masks.applyGuildPointsDataForDisplay({
                        current_cycle: board, previous_cycle: board, both: board,
                    });
                    const player = masks.applyPlayerPointsDataForDisplay({
                        username: 'Player', guild_rank: 'chief',
                        current_cycle: section, previous_cycle: section, both: section,
                    });
                    return {guild: guild.current_cycle.players[0], player: player.current_cycle};
                }""")
                self.assertEqual(result["guild"]["points"], 105)
                self.assertEqual(
                    (result["player"]["points"], result["player"]["clean_ep"],
                     result["player"]["dirty_ep"], result["player"]["le"]),
                    (105, 65, 40, 0.5),
                )
                self.assertEqual(len(result["player"]["history"]), 3)
            finally:
                browser.close()

    def test_player_points_modal_uses_profile_rank_for_ep_classification(self):
        with sync_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).is_file():
                self.skipTest("Playwright Chromium is not installed")
            try:
                browser = playwright.chromium.launch()
            except PlaywrightError as exc:
                self.skipTest(f"Playwright Chromium cannot start: {exc}")
            try:
                page = browser.new_page(viewport={"width": 1200, "height": 850})

                def route(request):
                    path = urlparse(request.request.url).path
                    if path == "/api/guild/aspects":
                        data = {"members": {}}
                    elif path in ("/api/player/Rastrelly", "/api/player/Captain"):
                        name = path.rsplit("/", 1)[-1]
                        data = {
                            "username": name, "uuid": name, "characters": {},
                            "guild": {"name": "Empire of Sindria", "prefix": "ESI",
                                      "rank": "Chief" if name == "Rastrelly" else "Captain"},
                        }
                    elif path in ("/api/player/Rastrelly/points", "/api/player/Captain/points"):
                        name = path.split("/")[3]
                        stored_dirty = int(name == "Captain")
                        history = [
                            {"reason": "War", "points_gained": 3, "is_dirty": stored_dirty},
                            {"reason": "Guild Raid", "points_gained": 10, "is_dirty": stored_dirty},
                            {"reason": "Quest: Test", "points_gained": 4, "is_dirty": stored_dirty},
                            {"reason": "Event", "points_gained": 5, "is_dirty": 0},
                            {"reason": "Quest reward: Test", "points_gained": 7, "is_dirty": 1,
                             "source": "quest_reward"},
                            {"reason": "Quest LE converted: Test", "points_gained": 20, "is_dirty": 0,
                             "source": "quest_reward"},
                        ]
                        section = {"label": "Cycle", "history": history}
                        data = {
                            "available": True, "found": True, "username": name, "uuid": name,
                            "guild_rank": "captain" if name == "Rastrelly" else "chief",
                            "current_cycle": section, "previous_cycle": section, "both": section,
                        }
                    else:
                        self.route(request)
                        return
                    request.fulfill(content_type="application/json", body=json.dumps(data))

                page.route("**/*", route)
                page.goto("http://modals.test/")
                page.wait_for_function("window.lookupPlayer != null && window.FrontendMetricMasks != null")
                for name, totals, dirty_count, hr_note in (
                    ("Rastrelly", "25 CEP / 24 DEP", 4, True),
                    ("Captain", "42 CEP / 7 DEP", 1, False),
                ):
                    page.locator("#playerInput").fill(name)
                    page.locator("#searchPlayerBtn").click()
                    page.wait_for_function(
                        "name => document.querySelector('#playerName')?.textContent === name", arg=name,
                    )
                    page.locator("#playerEsiPointsCard").click()
                    popup = page.locator("#playerEsiPointsPopup.open")
                    page.wait_for_function(
                        "([name, totals]) => document.querySelector('#playerEsiPointsPopup.open')"
                        "?.textContent.includes('ESI Points for ' + name) && "
                        "document.querySelector('#playerEsiPointsPopup.open')?.textContent.includes(totals)",
                        arg=[name, totals],
                    )
                    for tab in ("current", "previous", "both"):
                        popup.locator(f'[data-tab="{tab}"]').click()
                        self.assertIn(totals, popup.locator(".esi-points-section-totals").inner_text())
                        self.assertEqual(popup.locator(".esi-points-reason span").count(), dirty_count)
                        self.assertEqual("HR rank:" in popup.inner_text(), hr_note)
                    popup.locator("#playerEsiPointsClose").click()
            finally:
                browser.close()

    def test_guild_points_leaderboard_uses_guild_ranks(self):
        ranks = ("owner", "chief", "strategist", "captain", "recruiter", "recruit")
        members = {
            rank: {rank + "Name": {"uuid": "uuid-" + rank, "role": "player"}}
            for rank in ranks
        }
        players = [
            {
                "uuid": "UUID-" + rank if rank != "chief" else None,
                "username": "OldOwnerName" if rank == "owner" else rank.upper() + "NAME",
                "rank": "captain" if rank == "strategist" else "player",
                "points": 100 - i,
            }
            for i, rank in enumerate(ranks)
        ]
        players.extend([
            {"username": "SnapshotOnly", "rank": "Captain", "points": 10},
            {"username": "Unknown", "rank": "player", "points": 5},
        ])
        board = {"players": players, "total_points": sum(p["points"] for p in players)}
        responses = {
            "/api/guild/prefix/ESI": {"name": "Empire of Sindria", "prefix": "ESI", "members": members},
            "/api/guild/points": {
                "available": True, "current_cycle": board, "previous_cycle": board, "both": board,
            },
        }

        with sync_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).is_file():
                self.skipTest("Playwright Chromium is not installed")
            try:
                browser = playwright.chromium.launch()
            except PlaywrightError as exc:
                self.skipTest(f"Playwright Chromium cannot start: {exc}")
            try:
                page = browser.new_page(viewport={"width": 1200, "height": 850})

                def route(request):
                    path = urlparse(request.request.url).path
                    if path in responses:
                        request.fulfill(content_type="application/json", body=json.dumps(responses[path]))
                    else:
                        self.route(request)

                page.route("**/*", route)
                page.goto("http://modals.test/")
                page.wait_for_function(
                    "Array.from(document.scripts).some(s => s.src.endsWith('/js/bot.js'))"
                )
                page.locator('[data-panel="guild"]').click()
                page.locator("#esiPointsCard").click()
                popup = page.locator("#esiPointsPopup.open")

                for tab in ("current", "previous", "both"):
                    popup.locator(f'[data-tab="{tab}"]').click()
                    for player, rank in zip(players, ranks):
                        row = popup.locator(".owed-aspects-row").filter(has=page.locator(
                            f'[data-username="{player["username"]}"]'
                        ))
                        badge = row.locator(f".guild-rank-{rank}")
                        self.assertEqual(badge.count(), 1)
                        self.assertEqual(badge.text_content(), rank.capitalize())
                    self.assertEqual(
                        popup.locator('.owed-aspects-row:has([data-username="SnapshotOnly"]) .guild-rank-captain').count(),
                        1,
                    )
                    self.assertEqual(
                        popup.locator('.owed-aspects-row:has([data-username="Unknown"]) .guild-rank-badge').count(),
                        0,
                    )
            finally:
                browser.close()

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
