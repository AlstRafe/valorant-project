"""経済計算（/economy）: ゲームのルールどおりの受け取りと、アドレスだけに持つ入力。"""

import os
import unittest
from unittest import mock

from helpers import make_app

from valtracker import economy


class EconomyRulesTest(unittest.TestCase):
    def test_loss_bonus_grows_and_resets_on_a_win(self):
        found = economy.plan("LLLLW", "", "attack")
        self.assertEqual([row["mine"] for row in found["rounds"]], [1900, 2400, 2900, 2900, 3000])
        self.assertEqual([row["theirs"] for row in found["rounds"]], [3000, 3000, 3000, 3000, 1900])
        self.assertEqual(found["next"]["if_lost"], (1900, 2200), "after a win the next loss is the first again")
        self.assertEqual(found["next"]["they_if_lost"], (2400, 2400), "their streak goes on (they defend)")

    def test_a_plant_pays_the_attackers_win_or_lose(self):
        found = economy.plan("LW", "11", "attack")
        self.assertEqual(found["rounds"][0]["mine"], 1900 + 300)
        self.assertEqual(found["rounds"][1]["mine"], 3000 + 300)
        self.assertEqual(found["rounds"][1]["theirs"], 1900, "defenders get nothing for a plant")
        defending = economy.plan("L", "1", "defend")
        self.assertEqual((defending["rounds"][0]["mine"], defending["rounds"][0]["theirs"]), (1900, 3300))

    def test_halves_and_overtime(self):
        self.assertEqual(economy.side_of(12, "attack"), "attack")
        self.assertEqual(economy.side_of(13, "attack"), "defend")
        self.assertEqual([economy.side_of(n, "attack") for n in (25, 26, 27)], ["attack", "defend", "attack"])
        found = economy.plan("L" * 12, "", "attack")
        self.assertEqual(found["rounds"][-1]["reset"], 800)
        self.assertEqual((found["next"]["number"], found["next"]["starts"], found["next"]["side"]), (13, 800, "defend"))
        self.assertEqual(found["next"]["if_lost"][0], 1900, "the first half's streak is not carried over")
        tied = economy.plan("W" * 12 + "L" * 12, "", "attack")
        self.assertFalse(tied["over"])
        self.assertEqual((tied["next"]["starts"], tied["next"]["last"]), (5000, True))

    def test_when_the_match_is_over(self):
        self.assertTrue(economy.over("W" * 13))
        self.assertFalse(economy.over("W" * 12 + "L" * 12))
        self.assertFalse(economy.over("W" * 12 + "L" * 12 + "W"))
        self.assertTrue(economy.over("W" * 12 + "L" * 12 + "WW"))
        found = economy.plan("W" * 15, "", "attack")
        self.assertEqual((found["score"], found["over"], found["next"]), ((13, 0), True, None))

    def test_bad_input_is_an_empty_match(self):
        for results in ("WXL", "w", "W" * 41):
            found = economy.plan(results, "", "sideways")
            self.assertEqual((found["rounds"], found["next"]["number"]), ([], 1), results)
        self.assertFalse(economy.plan("W", "2", "attack")["rounds"][0]["planted"], "unreadable plants: none")


class EconomyPageTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app, _, _ = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")

    def go(self, query: str) -> str:
        answer = self.client.get("/economy?" + query)
        self.assertEqual(answer.status_code, 303, query)
        return answer.headers["Location"]

    def test_adding_rounds(self):
        self.assertEqual(self.go("side=defend&add=L"), "/economy?side=defend&r=L#eco-title")
        self.assertEqual(self.go("side=attack&r=L&add=W&planted=1"), "/economy?side=attack&r=LW&p=01#eco-title")
        self.assertEqual(self.go("side=attack&r=LW&p=01&undo=1"), "/economy?side=attack&r=L#eco-title")
        self.assertEqual(self.go("side=attack&r=L&undo=1"), "/economy?side=attack#eco-title")
        self.assertEqual(
            self.go("side=attack&r=" + "W" * 13 + "&add=W"), "/economy?side=attack&r=" + "W" * 13 + "#eco-title"
        )

    def test_the_page(self):
        text = self.client.get("/economy?side=attack&r=LLL&p=001").get_data(as_text=True)
        self.assertIn("4 ラウンド目（攻撃）の結果", text)
        self.assertIn("3,200", text, "third loss with a plant")
        self.assertIn("3 連敗", text)
        self.assertIn('aria-current="page"', text.split('href="/tools"')[1][:40], "under the Tools tab")
        empty = self.client.get("/economy?r=<b>").get_data(as_text=True)
        self.assertIn("1 ラウンド目（攻撃）の結果", empty)
        self.client.set_cookie("lang", "en-GB")
        self.assertIn("lost 3 in a row", self.client.get("/economy?r=LLL").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
