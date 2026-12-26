"""偏った標本からのランク分布（spread.py）と、そのもとになる「どのランクの人がどのランクの人と会ったか」（activity.py）。"""

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from valtracker import spread
from valtracker.activity import WINDOW_DAYS, Activity

NOON = int(datetime(2026, 11, 4, 12, tzinfo=UTC).timestamp())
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


def match(number: int, tiers: list[int], queue: str = "competitive", region: str = "ap", day: int = 0) -> dict:
    """``tiers`` のプレイヤーの試合。最初の人が "seed"。"""
    started = datetime.fromtimestamp(NOON - day * 86400 - number * 60, UTC).isoformat().replace("+00:00", "Z")
    return {
        "metadata": {
            "match_id": f"{region}{number}",
            "region": region,
            "cluster": "Seoul" if region == "kr" else "Tokyo",
            "queue": {"id": queue},
            "started_at": started,
            "game_length_in_ms": 1800 * 1000,
        },
        "players": [
            {"puuid": "seed" if slot == 0 else f"p{number}-{slot}", "tier": {"id": tier}}
            for slot, tier in enumerate(tiers)
        ],
    }


class RanksTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOON + 3600
        self.activity = Activity(Path(folder.name), clock=lambda: self.now)
        self.addCleanup(self.activity.close)
        enough = mock.patch("valtracker.activity.BORROWED", 20)
        enough.start()
        self.addCleanup(enough.stop)

    def met(self) -> dict[tuple, int]:
        return {
            tuple(row[:3]): row[3]
            for row in self.activity._connect().execute("SELECT region, via, tier, lines FROM met_days")
        }

    def test_who_met_whom_is_counted_once(self):
        first = match(1, [12, 12, 13, 13, 11, 0])
        self.activity.seen([first, match(2, [12, 14], queue="unrated"), match(3, [0, 14, 15])], "seed")
        self.assertEqual(self.met(), {("ap", 12, 12): 1, ("ap", 12, 13): 2, ("ap", 12, 11): 1}, "the unranked are not")
        self.activity._done.clear()
        self.activity.seen([first], "p1-2")
        self.assertEqual(self.met()[("ap", 12, 13)], 2, "the same match, found again through another player")
        self.activity.seen([match(4, [20, 21])])
        self.activity.seen([match(5, [20, 21])], "somebody else")
        self.assertNotIn(("ap", 20, 21), self.met(), "nobody known whose match it was")

    def test_the_spread_is_of_the_people_not_of_the_matches_read(self):
        # 上のランクの人の試合ばかり読んだ: 24 の人は 23 の人と 1 対 4 で会い、23 の人は 24 の人と 1 対 9 でしか会わない
        high = [match(number, [24, 24, *[23] * 4]) for number in range(40)]
        low = [match(100 + number, [23, 24, *[23] * 9]) for number in range(4)]
        self.activity.seen(high + low, "seed")
        found = self.activity.ranks("ap")
        self.assertEqual(found["lines"], 40 * 5 + 4 * 10)
        self.assertAlmostEqual(sum(found["tiers"].values()), found["lines"], places=3)
        self.assertGreater(found["tiers"][23], 6 * found["tiers"][24], "read as they came, 24 would be nearly half")

    def test_a_region_with_few_matches_borrows_from_the_others(self):
        self.activity.seen([match(number, [12, 12, 13, 13, 14]) for number in range(20)], "seed")
        self.activity.seen([match(1, [12, 13, 13], region="kr")], "seed")
        self.assertEqual(self.activity.ranks("kr")["lines"], 2, "its own people")
        self.assertIn(14, self.activity.ranks("kr")["tiers"], "met only elsewhere")
        self.assertEqual(self.activity.ranks("na"), {"lines": 0, "tiers": {}})

    def test_nothing_until_there_is_enough(self):
        self.activity.seen([match(1, [12, 12, 13])], "seed")
        self.assertEqual(self.activity.ranks("ap"), {"lines": 0, "tiers": {}})

    def test_only_the_last_two_weeks(self):
        self.activity.seen([match(number, [12, 12, 13, 13]) for number in range(10)], "seed")
        self.activity.seen([match(50, [5, 6], day=WINDOW_DAYS + 1)], "seed")
        self.assertEqual(self.activity.ranks("ap")["lines"], 30)
        self.now += 40 * 86400
        self.activity._pruned = 0
        self.activity.seen([match(60, [9, 9], day=-40)], "seed")
        self.assertEqual(self.met(), {("ap", 9, 9): 1}, "old days are dropped")


if __name__ == "__main__":
    unittest.main()
