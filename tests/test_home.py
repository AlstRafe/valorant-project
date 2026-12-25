"""トップページのデータ盤（home.py）: 集計があるものだけ、待たずに出す。サイト一覧（Hangar）の枠の中身も。"""

import unittest
from unittest import mock

from helpers import make_app

from valtracker import home

JETT, SOVA = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


BY_LOW = {low: name for name, low, _ in home.BANDS}


def picked(agent: str, win: float, pick: float = 40.0, picks: int = 300) -> dict:
    return {"agent": agent, "picks": picks, "pick": pick, "win": win}


class HomeTest(unittest.TestCase):
    def setUp(self):
        self.app, _, _ = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.activity = self.app.config["VAL_ACTIVITY"]
        self.client = self.app.test_client()

    def known(self, agents: list[dict]):
        """エージェントの集計だけがある（マップとランク帯はまだ）。"""
        found = {"matches": 1234, "agents": agents, "maps": {}}
        return (
            mock.patch.object(self.activity, "ready", lambda key: key == ("picked", "competitive")),
            mock.patch.object(self.activity, "agents", lambda *_: found),
        )

    def test_nothing_counted_yet_still_searches(self):
        with mock.patch.object(self.activity, "ready", lambda key: False):
            page = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="q"', page)
        self.assertNotIn("desk-board", page)
        self.assertNotIn("map-board", page)

    def test_saved_players_are_in_before_the_page_is_drawn(self):
        """一覧のすぐ下で people.js を読む。app.js（defer）から入れると、前に来た人のページが描かれたあとで下へ動く。"""
        page = self.client.get("/").get_data(as_text=True)
        lists, after = page.split('id="recent"', 1)
        self.assertIn('<template id="person">', lists)
        self.assertRegex(after, r'^[^<]*</ul>\n</section>\n</div>\n<script src="[^"]*js/people\.js[^"]*"></script>')
        self.assertEqual(page.count("js/people.js"), 1)
        help_page = self.client.get("/help").get_data(as_text=True)
        self.assertRegex(help_page, r'js/people\.js[^"]*" defer></script>\n<script src="[^"]*js/app\.js')

    def test_the_agents_who_win_come_first(self):
        ready, agents = self.known([picked(SOVA, 48.1), picked(JETT, 53.4), picked("0" * 36, 99.0)])
        with ready, agents:
            page = self.client.get("/").get_data(as_text=True)
        board = page.split('class="desk-board"')[1].split("</section>")[0]
        self.assertLess(board.index(JETT), board.index(SOVA))
        self.assertNotIn("99.0", board, "an agent the game does not name is left out")
        self.assertIn("1,234 試合", page)

    def test_rarely_picked_agents_do_not_lead(self):
        ready, agents = self.known([picked(SOVA, 60.0, pick=1.0), picked(JETT, 51.0)])
        with ready, agents, self.app.test_request_context("/"):
            home.g.lang = "ja"
            rows = home.board()["agents"]["rows"]
        self.assertEqual([row["uuid"] for row in rows], [JETT])

    def test_a_band_without_its_name_is_left_out(self):
        stick = {stat: [1, 2, 3] for stat in home.BAND_STATS}
        content = self.app.config["VAL_CONTENT"]
        with (
            mock.patch.object(self.activity, "ready", lambda key: False),
            mock.patch.object(self.activity, "sticks_ready", lambda: True),
            mock.patch.object(self.activity, "yardstick", lambda low: (stick, 9999, BY_LOW[low])),
        ):
            with mock.patch.object(content, "tiers", lambda *_, **__: {}):
                self.assertNotIn("bands-title", self.client.get("/").get_data(as_text=True))
            page = self.client.get("/").get_data(as_text=True)
        self.assertIn("bands-title", page, "asked again, not kept without the names")

    def test_the_bay_in_the_site_list(self):
        preview = home.preview(self.app)
        with mock.patch.object(self.activity, "ready", lambda key: False):
            self.assertEqual(preview("ja"), {})
        ready, agents = self.known([picked(JETT, 53.4), picked(SOVA, 48.1)])
        with ready, agents:
            said = {lang: preview(lang) for lang in ("ja", "en-GB")}
        self.assertEqual(said["ja"]["title"], "いま強いエージェント")
        self.assertEqual(said["en-GB"]["title"], "Agents winning now")
        self.assertEqual(said["ja"]["items"][0][1:], [f"/agents/{JETT}", "53.4%"])

    def test_the_picture_is_only_of_known_agents(self):
        self.assertEqual(self.client.get(f"/art/{'0' * 8}-0000-4000-8000-{'0' * 12}.webp").status_code, 404)

    def test_what_is_next_never_fails(self):
        page = self.client.get("/home/next")
        self.assertEqual(page.status_code, 200)
        self.assertIn("max-age", page.headers["Cache-Control"])


if __name__ == "__main__":
    unittest.main()
