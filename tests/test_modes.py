"""ラウンド制でないモードの試合: HenrikDev の実際の形（modes.py）で、ページが意味のない数字を出さない。"""

import csv
import io
import json
import re
import unittest

import modes
from helpers import make_app

from valtracker import heatmap, insights, pdmatch, rounds, stats
from valtracker.henrik import slim_match

VISITOR = {"homepage.visitor": True}
UUID = re.compile(r"[0-9a-f]{8}-aaaa-5bbb-8ccc-dddddddddddd")


def words(html: str) -> str:
    """ページの文だけ（タグと、横に続く空白を除く）。"""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


class KindTest(unittest.TestCase):
    def setUp(self):
        self.solo = slim_match(modes.deathmatches()[1])
        self.team = slim_match(modes.team_deathmatches()[0])
        self.small = slim_match(modes.skirmishes()[0])

    def test_kinds(self):
        self.assertEqual(
            [stats.kind(match) for match in (self.solo, self.team, self.small)], ["solo", "points", "rounds"]
        )

    def test_a_mode_nobody_told_us_about(self):
        """カスタムや新しいモード: キュー ID ではなく、記録の形で見分ける。"""
        for match, wanted in ((self.solo, "solo"), (self.team, "points"), (self.small, "rounds")):
            for queue in ({"id": "custom", "mode_type": "Standard"}, {"id": "brandnew", "mode_type": "New"}, None):
                with self.subTest(wanted=wanted, queue=queue):
                    other = dict(match, metadata=dict(match["metadata"], queue=queue))
                    self.assertEqual(stats.kind(other), wanted)

    def test_a_deathmatch_is_a_ranking(self):
        me = stats.find_player(self.solo, "puuid-me")
        self.assertEqual(stats.rounds_played(self.solo), 0)
        self.assertEqual(
            stats.team_result(self.solo, me["team_id"]), {"won": None, "us": 0, "them": 0, "rounds": False}
        )
        self.assertEqual(stats.placing(self.solo, me), {"place": 5, "of": 12, "mvp": ""})
        self.assertEqual(stats.advanced(self.solo, me), {})
        self.assertFalse(stats.measured(self.solo))

    def test_a_team_deathmatch_counts_kills(self):
        me = stats.find_player(self.team, "puuid-me")
        self.assertEqual(stats.rounds_played(self.team), 0)
        self.assertEqual(stats.team_result(self.team, "Red"), {"won": True, "us": 100, "them": 66, "rounds": False})
        self.assertEqual(stats.placing(self.team, me), {"place": 3, "of": 10, "mvp": ""})
        self.assertTrue(stats.measured(self.team))

    def test_points_written_only_for_ones_own_team(self):
        for team in self.team["teams"]:
            team["rounds"] = {"won": team["rounds"]["won"], "lost": 0}
        self.assertEqual(stats.team_result(self.team, "Blue"), {"won": False, "us": 66, "them": 100, "rounds": False})

    def test_a_skirmish_has_rounds_but_no_hits(self):
        me = stats.find_player(self.small, "puuid-me")
        self.assertEqual(stats.rounds_played(self.small), 19)
        self.assertEqual(stats.placing(self.small, me)["mvp"], "match")
        self.assertFalse(stats.measured(self.small))
        lobby = stats.lobby(self.small, me, 19)
        self.assertEqual((lobby["adr"], lobby["hs"]), (None, None))
        self.assertIsNotNone(lobby["kast"])

    def test_places_without_first_deaths(self):
        found = heatmap.points(self.solo, 0)
        self.assertTrue(found)
        self.assertEqual({(spot["round"], spot["first"], spot["side"]) for spot in found}, {(0, False, "")})

    def test_riots_own_record(self):
        """PD の記録: デスマッチはチーム無し、点数のモードはチームの numPoints。"""
        teams = [
            {"teamId": "Red", "won": True, "roundsPlayed": 1, "roundsWon": 1, "numPoints": 100},
            {"teamId": "Blue", "won": False, "roundsPlayed": 1, "roundsWon": 0, "numPoints": 66},
        ]
        for queue, wanted in (("hurm", (True, 100, 66)), ("ggteam", (True, 100, 66)), ("deathmatch", (None, 0, 0))):
            info = {"matchId": modes.DEATHMATCH, "queueID": queue, "gameStartMillis": 1762400000000}
            match = pdmatch.to_v4({"matchInfo": info, "teams": teams, "players": []}, "ap", {})
            with self.subTest(queue=queue):
                result = stats.team_result(match, "Red")
                self.assertEqual((result["won"], result["us"], result["them"]), wanted)
                self.assertFalse(result["rounds"])

    def test_the_digest_keeps_the_kills(self):
        self.assertLess(
            max(sum(player["stats"]["kills"] for player in m["players"]) for m in modes.every()), rounds.MAX_KILLS
        )
        self.assertEqual(len(self.solo["digest"]["kills"]), sum(p["stats"]["kills"] for p in self.solo["players"]))


class PagesTest(unittest.TestCase):
    def setUp(self):
        self.app, self.fetch, _ = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()

    def get(self, path: str, lang: str = "ja") -> str:
        self.client.set_cookie("lang", lang)
        answer = self.client.get(path, environ_base=VISITOR)
        self.assertEqual(answer.status_code, 200, path)
        return answer.get_data(as_text=True)

    def test_the_match_page_of_a_deathmatch(self):
        page = self.get(f"/m/ap/{modes.DEATHMATCH[:-1]}2?me=Tester%23JP1")
        text = words(page)
        self.assertEqual(page.count('<table class="board">'), 1, "one ranking")
        self.assertIsNone(UUID.search(page), "no team ids")
        for wrong in ("MVP", "ACS", "ADR", "KAST", "HS率", "DDΔ", "勝利", "敗北", "引き分け", "ラウンド"):
            self.assertNotIn(wrong, text)
        self.assertIn("5 位 12 人中", text)
        self.assertIn("1 位: Sakura（ソーヴァ、40/20/2）", text)
        self.assertIn("Tester: 12 人中 5 位", text)
        places = re.findall(r'<span class="nth">(\d+)</span>', page)
        self.assertEqual(places, [str(number) for number in range(1, 13)])
        self.assertIn("対面成績", text)
        self.assertNotIn(">FD<", page)

    def test_the_match_page_of_a_team_deathmatch(self):
        page = self.get(f"/m/ap/{modes.TEAM_DEATHMATCH}?me=Tester%23JP1")
        text = words(page)
        self.assertEqual(page.count('<table class="board">'), 2)
        self.assertRegex(text, r"100 – 66 勝利")
        self.assertRegex(text, r"レッド 100 勝利")
        self.assertRegex(text, r"ブルー 66 敗北")
        for wrong in ("MVP", "ACS", "ADR", "KAST", "DDΔ", "ラウンドの流れ", "ラウンドごと"):
            self.assertNotIn(wrong, text)
        self.assertIn("HS率", text)
        self.assertIn("最多キル: Sakura（ソーヴァ、30/16/5）", text)

    def test_the_match_page_of_a_skirmish(self):
        text = words(self.get(f"/m/ap/{modes.SKIRMISH}?me=Tester%23JP1"))
        self.assertRegex(text, r"10 – 9 勝利")
        for shown in ("ACS", "KAST", "マッチ MVP", "ラウンドの流れ"):
            self.assertIn(shown, text)
        for wrong in ("ADR", "HS率", "DDΔ"):
            self.assertNotIn(wrong, text)

    def test_the_list_of_deathmatches(self):
        for span in ("", "&span=all"):
            with self.subTest(span=span):
                page = self.get(f"/p/Tester/JP1?mode=deathmatch&full=1{span}")
                text = words(page)
                rows = re.findall(r'<li class="match (\w+)" data-outcome="(\w*)"', page)
                self.assertEqual(rows, [("win", ""), ("draw", ""), ("draw", "")])
                for place in ("1 位 12 人中", "5 位 12 人中", "2 位 12 人中"):
                    self.assertIn(place, text)
                summary = text[text.index("3 試合 平均キル") : text.index("武器別キル")]
                for wrong in ("MVP", "40–0", "勝利", "敗北", " 0%", "KAST", "勝率", "0 勝", "ADR", "ACS"):
                    self.assertNotIn(wrong, summary)
                self.assertRegex(text, r"平均順位 2\.7 1 位 1 回")
                self.assertRegex(text, r"平均キル 34\.3")
                self.assertRegex(text, r"順位（新しい順） 1 5 2")
                self.assertNotIn("試合が少ないので勝率は", text, "no win rate to leave out of the smurf guess")

    def test_the_list_of_team_deathmatches(self):
        page = self.get("/p/Tester/JP1?mode=teamdeathmatch&full=1")
        text = words(page)
        self.assertIn("100–66", text)
        self.assertRegex(page, r'<span class="mvp place"[^>]*>3 位</span>')
        summary = text[text.index("概要") :]
        for wrong in ("MVP", "KAST", "キル / ラウンド", "エース", "クラッチ"):
            self.assertNotIn(wrong, summary)
        self.assertRegex(summary, r"勝率 100%")

    def test_the_other_languages(self):
        for lang, place in (("en-GB", "#5 of 12"), ("ko", "12명 중 5위"), ("zh-TW", "12 人中第 5 名")):
            with self.subTest(lang=lang):
                self.assertIn(
                    f"Tester{'：' if lang == 'zh-TW' else ': '}{place}",
                    words(self.get(f"/m/ap/{modes.DEATHMATCH[:-1]}2?me=Tester%23JP1", lang)),
                )

    def test_the_standard_games_are_not_mixed_with_deathmatches(self):
        """全モードの一覧: まとめと、場所の絵とその目標は、通常の試合だけから。"""
        henrik = self.app.config["VAL_HENRIK"]
        real = henrik.matches
        henrik.matches = lambda *args, **kwargs: [slim_match(m) for m in modes.every()] + real(*args, **kwargs)
        text = words(self.get("/p/Tester/JP1?full=1"))
        self.assertIn("直近 2 試合", text)
        self.assertNotIn("平均順位", text)
        heat = text[text.index("キルとデスの場所") :] if "キルとデスの場所" in text else ""
        self.assertNotRegex(heat, r"(5\d|1\d\d) キル", "the deathmatches' kills would be over 100")

    def test_the_export(self):
        rows = list(csv.DictReader(io.StringIO(self.get("/p/Tester/JP1/export.csv?mode=deathmatch").lstrip("\ufeff"))))
        self.assertEqual([row["result"] for row in rows], ["#1", "#5", "#2"])
        for row in rows:
            self.assertEqual(
                {row[key] for key in ("score_us", "score_them", "acs", "adr", "hs", "kast", "rounds")}, {""}
            )
        found = json.loads(self.get("/p/Tester/JP1/export.json?mode=teamdeathmatch"))["matches"][0]
        self.assertEqual((found["result"], found["score_us"], found["acs"]), ("win", 100, None))
        self.assertGreater(found["hs"], 0)

    def test_the_analysis(self):
        page = self.get("/p/Tester/JP1/analysis?mode=deathmatch")
        self.assertNotIn("ハイライト", page, "40 kills are the usual end of a deathmatch")
        self.assertEqual(insights.highlights([]), [])


if __name__ == "__main__":
    unittest.main()
