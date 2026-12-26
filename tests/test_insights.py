"""分析ページの数値（insights.py）と、ページ・書き出し（analysis.py）。"""

import json
import os
import unittest
from datetime import UTC, datetime
from unittest import mock

from helpers import make_app

from valtracker import insights

VISITOR = {"homepage.visitor": True}


def row(
    number: int,
    won,
    map_name: str = "Ascent",
    agent: str = "Jett",
    kills: int = 15,
    head: int = 10,
    body: int = 30,
    leg: int = 5,
    **extra,
) -> dict:
    found = {
        "id": f"m{number}",
        "region": "ap",
        "started": datetime(2026, 12, 1, tzinfo=UTC),
        "when": f"day {number}",
        "map": {"name": map_name, "image": None},
        "agent_id": agent.lower(),
        "agent_name": agent,
        "agent_icon": None,
        "queue_id": "competitive",
        "result": {"won": won, "us": 13 if won else 7, "them": 7 if won else 13, "rounds": True},
        "rr": 20 if won else -15,
        "rounds": 20,
        "standard": True,
        "line": {
            "kills": kills,
            "deaths": 12,
            "assists": 4,
            "kd": round(kills / 12, 2),
            "acs": 200 + kills,
            "adr": 140,
            "hs": 20,
            "kast": 70,
            "dd": 5,
            "fk": 2,
            "fd": 2,
            "headshots": head,
            "bodyshots": body,
            "legshots": leg,
            "shots": head + body + leg,
            "econ": 60 + number,
        },
        "adv": {},
        "mates": [],
    }
    found.update(extra)
    return found


class GridTest(unittest.TestCase):
    def test_agents_by_maps(self):
        rows = [row(1, True), row(2, False), row(3, True, "Bind"), row(4, True, "Bind", "Sova")]
        found = insights.grid(rows)
        self.assertEqual(found["maps"], ["Ascent", "Bind"])
        jett = found["agents"][0]
        self.assertEqual((jett["name"], jett["games"]), ("Jett", 3))
        self.assertEqual(jett["cells"][0]["win_rate"], 50)
        self.assertEqual(jett["cells"][1]["win_rate"], 100)
        self.assertIsNone(found["agents"][1]["cells"][0], "Sova never played Ascent")

    def test_too_few(self):
        self.assertIsNone(insights.grid([row(1, True), row(2, False)]))
        self.assertIsNone(insights.grid([row(1, None), row(2, None), row(3, None)]), "draws only")


class ForecastTest(unittest.TestCase):
    def test_few_matches_lean_to_the_overall_rate(self):
        rows = [row(n, True, "Bind") for n in range(2)] + [row(n, n % 2 == 0, "Ascent") for n in range(2, 22)]
        found = {item["name"]: item for item in insights.forecast(rows)}
        self.assertEqual(found["Bind"]["win_rate"], 100)
        self.assertLess(found["Bind"]["chance"], 80, "two wins are not a sure thing")
        self.assertGreater(found["Bind"]["chance"], found["Ascent"]["chance"])
        self.assertEqual((found["Bind"]["sure"], found["Ascent"]["sure"]), ("low", "high"))
        self.assertEqual(insights.forecast([]), [])


class TrendTest(unittest.TestCase):
    def test_hit_locations_oldest_first(self):
        rows = [row(n, True, head=20 if n < 3 else 5) for n in range(6)]  # 新しい順: 新しい試合ほど頭が多い
        found = insights.aim_trend(rows)
        self.assertEqual(found["games"], 6)
        self.assertEqual(found["points"][0]["head"], round(100 * 5 / 40))
        self.assertEqual(found["points"][-1]["head"], round(100 * 20 / 55))
        self.assertGreater(found["change"], 0)
        self.assertTrue(found["path"]["head"].startswith("M"))
        self.assertIsNone(insights.aim_trend(rows[:2]))

    def test_many_matches_are_averaged(self):
        found = insights.aim_trend([row(n, True) for n in range(200)])
        self.assertLessEqual(len(found["points"]), insights.TREND_POINTS)


class EconomyTest(unittest.TestCase):
    def test_buys_of_a_match(self):
        match = {
            "players": [{"team_id": "Red"}, {"team_id": "Red"}, {"team_id": "Blue"}],
            "digest": {
                "rounds": [
                    {"w": "Red", "l": {"Red": 1600, "Blue": 1600}},
                    {"w": "Blue", "l": {"Red": 1000, "Blue": 9000}},
                    {"w": "Red", "l": {"Red": 9000, "Blue": 3000}},
                ]
            },
        }
        found = insights.buys(match, {"team_id": "Red"}, 12)
        self.assertEqual(found, {"pistol": [1, 1], "eco": [0, 1], "full": [1, 1]})
        self.assertEqual(insights.buys({}, {"team_id": "Red"}, 12), {})

    def test_history(self):
        rows = [row(n, True, buys={"eco": [1, 4], "full": [6, 8]}) for n in range(3)]
        found = insights.economy(rows)
        kinds = {item["kind"]: item for item in found["kinds"]}
        self.assertEqual((kinds["eco"]["won"], kinds["eco"]["played"], kinds["eco"]["rate"]), (3, 12, 25))
        self.assertEqual(found["trend"]["games"], 3)
        self.assertEqual(found["trend"]["latest"], 60, "oldest first: the last point is the newest match (m0)")
        self.assertIsNone(insights.economy([row(1, True, line={"econ": None})]))


class AbilityTest(unittest.TestCase):
    def test_casts_from_every_shape(self):
        self.assertEqual(
            insights.casts({"ability_casts": {"grenade": 3, "ability1": 2}}), {"Grenade": 3, "Ability1": 2}
        )
        self.assertEqual(insights.casts({"ability_casts": {"c_cast": 1, "x_cast": 2}}), {"Grenade": 1, "Ultimate": 2})
        self.assertEqual(insights.casts({"ability_casts": {"q": 4}}), {"Ability1": 4})
        self.assertEqual(insights.casts({"ability_casts": {"q": 0}}), {}, "never used: nothing to show")
        self.assertEqual(insights.casts({"ability_casts": "broken"}), {})

    def test_per_round_by_agent(self):
        rows = [row(n, True, casts={"Grenade": 10, "Ultimate": 2}) for n in range(2)] + [row(9, True)]
        found = insights.abilities(rows)
        self.assertEqual(len(found), 1)
        slots = {slot["slot"]: slot for slot in found[0]["slots"]}
        self.assertEqual(slots["Grenade"]["per_round"], 0.5)
        self.assertEqual((slots["Ultimate"]["total"], slots["Ultimate"]["key"]), (4, "X"))


class HighlightTest(unittest.TestCase):
    def test_aces_clutches_and_big_games(self):
        rows = [
            row(1, True, adv={"mk": [3, 1, 1, 1], "clutch_best": 2}),
            row(2, True, kills=31, adv={"clutch_best": 3}),
            row(3, False),
        ]
        found = insights.highlights(rows)
        self.assertEqual([item["row"]["id"] for item in found], ["m1", "m2"])
        self.assertEqual(found[0]["kinds"], [("ace", 1), ("4k", 1)])
        self.assertEqual(found[1]["kinds"], [("clutch", 3), ("kills", 31)])


class ChemistryTest(unittest.TestCase):
    def test_winning_together_scores_high(self):
        friend = {"puuid": "p-f", "name": "Friend", "tag": "JP1"}
        hidden = {"puuid": "p-h", "name": "", "tag": ""}
        rows = [row(n, True, mates=[friend, hidden]) for n in range(4)]
        rows += [row(n, False) for n in range(4, 10)]
        found = insights.chemistry(rows)
        self.assertEqual([item["name"] for item in found], ["Friend"], "nameless (hidden) players are left out")
        self.assertEqual((found[0]["win_rate"], found[0]["apart_rate"], found[0]["games"]), (100, 0, 4))
        self.assertGreater(found[0]["score"], 70)

    def test_one_match_apart_says_little(self):
        """11 試合いっしょで、いない試合が 1 つだけ（負け）: その 1 敗のために 82 点になっていた（2026-12-26）。"""
        friend = {"puuid": "x", "name": "Friend", "tag": "1"}
        rows = [row(number, number % 2 == 0, mates=[friend]) for number in range(11)] + [row(20, False)]
        self.assertLess(insights.chemistry(rows)[0]["score"], 60)

    def test_one_match_is_not_enough(self):
        rows = [row(1, True, mates=[{"puuid": "x", "name": "Once", "tag": "1"}]), row(2, False)]
        self.assertEqual(insights.chemistry(rows), [])


class PracticeTest(unittest.TestCase):
    def test_weakest_first(self):
        summary = {
            "lobby": [
                {"key": "hs", "worse": True, "score": -0.4, "label": "HS%", "mine_text": "12%", "lobby_text": "20%"},
                {"key": "kd", "worse": True, "score": -0.1, "label": "K/D", "mine_text": "0.9", "lobby_text": "1.0"},
                {"key": "acs", "worse": False, "score": 0.3},
            ],
            "sides": {"atk_rate": 35, "def_rate": 60},
            "clutch_tried": 10,
            "clutch_rate": 10,
        }
        found = insights.practice(summary, {"kinds": [{"kind": "eco", "played": 10, "rate": 5}]})
        self.assertEqual([item["key"] for item in found], ["hs", "atk", "clutch", "eco"])
        self.assertEqual((found[0]["mine"], found[0]["other"]), ("12%", "20%"))
        self.assertEqual(insights.practice({}, None), [])


class ExportTest(unittest.TestCase):
    def test_csv_is_safe_for_spreadsheets(self):
        text = insights.to_csv([row(1, True, map_name="=HYPERLINK(1)")])
        self.assertTrue(text.startswith("\ufeffmatch_id,started,"))
        self.assertIn("'=HYPERLINK(1)", text)
        self.assertIn(",win,13,7,20,15,12,4,", text)

    def test_json(self):
        found = json.loads(insights.to_json("Tester", "JP1", [row(1, False)]))
        self.assertEqual(found["player"], "Tester#JP1")
        self.assertEqual(found["matches"][0]["result"], "loss")


class PageTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.app, self.fetch, _ = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")

    def get(self, path: str, **environ):
        return self.client.get(path, environ_base=VISITOR | environ)

    def test_analysis_page(self):
        answer = self.get("/p/Tester/JP1/analysis")
        self.assertEqual(answer.status_code, 200)
        text = answer.get_data(as_text=True)
        self.assertIn("<h1>分析</h1>", text)
        self.assertIn("マップ別の勝率の見込み", text)
        self.assertIn('id="goals"', text)
        self.assertIn("/p/Tester/JP1/export.csv", text)
        self.assertEqual(answer.headers["X-Robots-Tag"], "noindex")
        player = self.get("/p/Tester/JP1?full=1").get_data(as_text=True)
        self.assertIn("/p/Tester/JP1/analysis", player, "linked from the player page")

    def test_export(self):
        answer = self.get("/p/Tester/JP1/export.csv")
        self.assertEqual(answer.status_code, 200)
        self.assertIn("text/csv", answer.headers["Content-Type"])
        self.assertIn("attachment", answer.headers["Content-Disposition"])
        self.assertIn("match_id", answer.get_data(as_text=True))
        found = json.loads(self.get("/p/Tester/JP1/export.json").get_data(as_text=True))
        self.assertTrue(found["matches"])
        self.assertEqual(self.get("/p/Tester/JP1/export.xml").status_code, 404)

    def test_crawlers_get_nothing(self):
        for path in ("/p/Tester/JP1/analysis", "/p/Tester/JP1/export.csv"):
            self.assertEqual(self.get(path, **{"homepage.client": "crawler"}).status_code, 404, path)


class RestTest(unittest.TestCase):
    def test_three_losses_today(self):
        from valtracker.views import _rest

        lost = {"result": {"won": False}}
        self.assertEqual(_rest({"won": False, "count": 3}, [lost, lost, lost]), 3)
        self.assertEqual(_rest({"won": False, "count": 4}, [lost, lost]), 0, "two of them were yesterday")
        self.assertEqual(_rest({"won": True, "count": 5}, [lost] * 5), 0)
        self.assertEqual(_rest(None, []), 0)


if __name__ == "__main__":
    unittest.main()
