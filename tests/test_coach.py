"""戦績ページの「次の試合の目標」（coach.py）: 何を選び、目標をどこに置き、できた回数をどう数えるか。"""

import unittest
from datetime import UTC, datetime, timedelta

from helpers import make_app

from valtracker import coach

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)


def row(number: int, won=True, gap_hours: float = 3, **line) -> dict:
    """新しいほうから ``number`` 番目の試合（20 ラウンド、35 分）。"""
    return {
        "started": NOW - timedelta(hours=gap_hours * number),
        "length": 35 * 60_000,
        "rounds": 20,
        "standard": True,
        "result": {"won": won, "rounds": True},
        "side": {"atk": [6, 10], "def": [6, 10]},
        "line": {"hs": 20, "kd": 1.0, "acs": 200, "adr": 130, "kast": 70, "fk": 2, "fd": 2} | line,
        "lobby": {"hs": 25},
    }


def against(key: str, mine: float, lobby: float) -> dict:
    """stats._versus_lobby の 1 行。"""
    score = (mine - lobby) / lobby * (-1 if key == "fd" else 1)
    return {"key": key, "mine": mine, "lobby": lobby, "score": score, "worse": score < -0.05, "better": score > 0.05}


class CoachTest(unittest.TestCase):
    def points(self, rows, lobby=(), heat=(), **summary) -> list[dict]:
        return coach.points(rows, {"lobby": list(lobby)} | summary, list(heat))

    def test_the_goal_is_halfway_and_counted_from_the_last_matches(self):
        rows = [row(0, hs=24), row(1, hs=10), row(2, hs=23), row(3), row(4), row(5, hs=90)]
        found = self.points(rows, [against("hs", 18, 26)])[0]
        self.assertEqual(found["goal"], ("HS率 {goal}% 以上", {"goal": 22}))
        self.assertEqual((found["hit"], found["of"]), (2, 5), "only the last five")
        self.assertEqual(found["met"], [True, False, True, False, False])
        self.assertEqual(found["big"], "18%")
        self.assertFalse(found["ahead"])

    def test_first_deaths_count_down(self):
        rows = [row(0, fd=1), *(row(n, fd=4) for n in range(1, 6))]
        found = self.points(rows, [against("fd", 0.2, 0.1)])[0]
        self.assertEqual(found["goal"], ("ファーストデス {goal} 回以下", {"goal": 3}))
        self.assertEqual(found["hit"], 1)
        self.assertEqual(found["big"], "20%", "said as the share of rounds")

    def test_one_number_about_winning_duels_is_enough(self):
        rows = [row(n) for n in range(6)]
        found = self.points(rows, [against("kd", 0.7, 1.0), against("acs", 150, 210), against("hs", 15, 25)])
        self.assertEqual(len({"kd", "acs", "adr"} & {item["key"] for item in found}), 1)
        self.assertIn("hs", [item["key"] for item in found])

    def test_kinds_are_mixed_and_three_at_most(self):
        rows = [row(n) for n in range(8)]
        lobby = [against("hs", 15, 25), against("acs", 150, 210), against("kast", 60, 72)]
        heat = [{"name": "アセント", "worst": {"name": "A メイン", "kills": 1, "deaths": 7}}]
        found = self.points(rows, lobby, heat, sides={"atk_rate": 38, "def_rate": 55})
        self.assertEqual(len(found), 3)
        self.assertEqual(found[1]["key"], "atk")
        self.assertEqual(found[1]["what"], ("攻撃側のラウンド勝率。防衛側は {other}", {"other": "55%"}))

    def test_a_place_to_stop_dying(self):
        heat = [
            {"name": "ヘイヴン", "worst": {"name": "C ロング", "kills": 3, "deaths": 5}},
            {"name": "アセント", "worst": {"name": "A メイン", "kills": 1, "deaths": 7}},
        ]
        found = self.points([row(0)], heat=heat)
        self.assertEqual(found[0]["goal"][1], {"map": "アセント", "place": "A メイン"})
        self.assertEqual((found[0]["big"], found[0]["of"], found[0]["to"]), ("7", 0, "heat-title"))
        self.assertEqual(self.points([row(0)], heat=heat[:1]), [], "two more deaths than kills is nothing yet")

    def test_better_than_the_lobby_is_asked_for_a_little_more(self):
        rows = [row(n) for n in range(6)]
        found = self.points(rows, [against("hs", 30, 22), against("kast", 75, 72)])
        self.assertTrue(all(item["ahead"] for item in found))
        self.assertEqual([item["key"] for item in found], ["kast", "hs"], "the closest to the lobby first")
        self.assertEqual(found[1]["goal"][1], {"goal": 33})

    def test_playing_on_and_playing_angry(self):
        nth = [{"win_rate": 60}, {"win_rate": 50}, {"win_rate": 20}, {"win_rate": None}]
        # 新しい順: 2 試合続けた回、4 試合続けた回
        starts = [0, 1, 10, 11, 12, 13]
        rows = [row(n, gap_hours=1) | {"started": NOW - timedelta(hours=hours)} for n, hours in enumerate(starts)]
        found = self.points(rows, habits={"drop": 3, "nth": nth, "win_rate": 52, "tilt": False})[0]
        self.assertEqual((found["big"], found["goal"][1]), ("20%", {"count": 3}))
        self.assertEqual(found["met"], [True, False])
        after = {"loss": {"win_rate": 25}, "win": {"win_rate": 60}}
        rows = [row(0), row(1, won=False), row(2, won=False)]
        rows[1]["started"] = rows[0]["started"] - timedelta(minutes=37)  # 負けて 2 分で次へ
        found = self.points(rows, habits={"drop": 0, "tilt": True, "after": after})[0]
        self.assertEqual((found["key"], found["met"]), ("tilt", [False, True]))

    def test_too_little_to_say_anything(self):
        self.assertEqual(self.points([row(0)], [against("hs", 10, 30)]), [])
        self.assertEqual(coach.points([], {}, []), [])

    def test_on_the_page(self):
        app, _, _ = make_app()
        self.addCleanup(app._test_folder.cleanup)
        client = app.test_client()
        page = client.get("/p/Tester/JP1?full=1").get_data(as_text=True)
        self.assertIn('id="coach-title">次の試合の目標</h2>', page)
        self.assertNotIn("coach-title", client.get("/p/Tester/JP1?full=1&span=all").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
