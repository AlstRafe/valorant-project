"""読んだ試合からのランク分布（spread.py）。だれの試合を読むかは test_walk.py。"""

import unittest
from unittest import mock

from valtracker import spread

#: 本当の人数（ランク -> 人数）: 真ん中が多い
TRUE = {number: count for number, count in enumerate((4, 9, 18, 30, 44, 55, 60, 56, 42, 28, 15, 7, 3, 1), 3)}


def meetings(seeds: dict[int, float]) -> dict[tuple[int, int], float]:
    """TRUE の人たちが 3 つ上下までのランクと会うとき、ランクごとに ``seeds`` 人のコンペの試合を読んだら見える組。"""
    met = {(a, b): TRUE[a] * TRUE[b] / (1 + abs(a - b)) for a in TRUE for b in TRUE if abs(a - b) <= 3}
    around = {a: sum(count for (via, _), count in met.items() if via == a) for a in TRUE}
    people = {a: around[a] for a in TRUE}  # 会う数の多いランクほど、試合にもその分いる
    return {(a, b): seeds.get(a, 0) * count / people[a] for (a, b), count in met.items()}


def truth() -> dict[int, float]:
    met = {a: sum(TRUE[a] * TRUE[b] / (1 + abs(a - b)) for b in TRUE if abs(a - b) <= 3) for a in TRUE}
    return {tier: count / sum(met.values()) for tier, count in met.items()}


class SharesTest(unittest.TestCase):
    def assert_true_spread(self, found: dict[int, float], places: float = 0.01):
        self.assertAlmostEqual(sum(found.values()), 1)
        for tier, share in truth().items():
            self.assertAlmostEqual(found[tier], share, delta=places, msg=tier)

    def test_whose_matches_were_read_does_not_matter(self):
        with mock.patch.object(spread, "NEIGHBOURS", 0):
            even = spread.shares(meetings(dict.fromkeys(TRUE, 1000)))
            high = spread.shares(meetings({tier: 10 * 3 ** (tier - 3) for tier in TRUE}))
            some = spread.shares(meetings({5: 500, 8: 40, 11: 900, 14: 3000}))
        self.assert_true_spread(even, 0.001)
        self.assert_true_spread(high, 0.001)
        self.assertEqual(set(some), set(range(3, 17)), "ranks met only as the others are there too")
        self.assertGreater(some[9], 5 * some[14], "3,000 looked at up there, but few are up there")

    def test_a_little_is_enough_to_join_the_ranks(self):
        """2 つの離れたかたまりしか読んでいなくても、間がつながって答えが決まる。"""
        found = spread.shares({(5, 5): 90, (5, 6): 40, (6, 5): 40, (20, 21): 60, (21, 20): 30})
        self.assertAlmostEqual(sum(found.values()), 1)
        self.assertEqual(set(found), {5, 6, 20, 21})
        self.assertTrue(all(share > 0 for share in found.values()))

    def test_nothing_from_nothing(self):
        self.assertEqual(spread.shares({}), {})
        self.assertEqual(spread.shares({(5, 5): 0}), {})


class PeopleTest(unittest.TestCase):
    def test_who_plays_twice_as_often_counts_once(self):
        """12 の人は毎日、18 の人は 1 日 2 回遊ぶ: 試合に出た数が同じなら、18 の人は半分しかいない。"""
        found = spread.people({12: 0.5, 18: 0.5}, {12: (40, 40.0), 18: (40, 20.0)})
        self.assertAlmostEqual(found[12], 2 / 3)
        self.assertAlmostEqual(found[18], 1 / 3)

    def test_a_smooth_line_through_the_ranks(self):
        """1 つのランクの平均がたまたま大きくても、隣のランクと違いすぎる数にはしない。"""
        rests = {tier: (50, 50.0 * (3 if tier == 15 else 1)) for tier in range(10, 21)}
        found = spread.people(dict.fromkeys(range(10, 21), 1 / 11), rests)
        self.assertLess(max(found.values()) / min(found.values()), 1.1)

    def test_nothing_known_of_how_often_they_play(self):
        self.assertEqual(spread.people({12: 0.5, 18: 0.5}, {}), {12: 0.5, 18: 0.5})
        self.assertEqual(spread.people({12: 0.5, 18: 0.5}, {12: (3, 6.0)}), {12: 0.5, 18: 0.5})
        self.assertEqual(spread.people({}, {12: (3, 6.0)}), {})


if __name__ == "__main__":
    unittest.main()
