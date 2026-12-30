"""裏の収集がだれの試合を読むか（walk.py と activity.Collector）と、そこから出すランク分布。"""

import random
import tempfile
import unittest
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from valtracker import walk
from valtracker.activity import BANDS, COUNT_SECONDS, EVENLY, RANK_DAYS, STICK_SECONDS, Activity, Collector, band
from valtracker.henrik import HenrikError

NOON = int(datetime(2026, 11, 4, 12, tzinfo=UTC).timestamp())
#: 数えている途中の道から始める
STEADY = walk.YOUNG


def match(number, players: list[tuple[str, int]], queue: str = "competitive", region: str = "ap", hours: float = 1):
    started = datetime.fromtimestamp(NOON - hours * 3600, UTC).isoformat().replace("+00:00", "Z")
    return {
        "metadata": {
            "match_id": f"{region}{number}",
            "region": region,
            "cluster": {"kr": "Seoul", "eu": "London"}.get(region, "Tokyo"),
            "queue": {"id": queue},
            "started_at": started,
            "game_length_in_ms": 1800 * 1000,
        },
        "players": [{"puuid": who, "tier": {"id": tier}} for who, tier in players],
    }


class WalkTest(unittest.TestCase):
    def setUp(self):
        random.seed(7)

    def test_down_from_the_top_before_it_counts(self):
        way = walk.Walk(walk.GENTLE)
        self.assertEqual(way.pick(), "", "nobody yet: starts from somebody the collector knows")
        self.assertEqual(way.arrive(26, [["m1", [["a", 27], ["b", 24], ["c", 26]]]]), 0)
        self.assertEqual({way.pick() for _ in range(40)}, {"b"}, "only down")
        self.assertEqual(way.arrive(24, [["m1", [["a", 27], ["d", 25]]]]), 0)
        self.assertEqual({way.pick() for _ in range(40)}, {"a", "d"}, "nobody is lower here")
        self.assertEqual(way.steps, -walk.YOUNG)
        for _ in range(walk.YOUNG):
            self.assertEqual(way.arrive(walk.MIDDLE, [["m2", [["e", 14]]]]), 0, "still warming up")
        self.assertEqual(way.arrive(walk.MIDDLE, [["m2", [["e", 14]]]]), 1)
        self.assertEqual(way.arrive(22, [["m2", [["e", 22]]]]), 1, "now it goes where it goes")

    def test_seldom_to_where_many_are(self):
        """20 の人から: 20 の人へ移るくじはいつも当たり、4 倍引かれにくい 12 の人へは 4 回に 1 回。"""
        way = walk.Walk({12: 1.0, 20: 4.0}, STEADY)
        others = [["low", 12], ["same", 20]]
        weight = way.arrive(20, [["m1", others]])
        self.assertAlmostEqual(weight, 1 / (1 - 0.375), msg="3 draws of 8 miss, and she is drawn again")
        drawn = Counter(way.pick() for _ in range(4000))
        self.assertAlmostEqual(drawn["same"] / drawn["low"], 4, delta=0.5)
        self.assertEqual(way.arrive(12, [["m1", [["a", 12], ["b", 20]]]]), 1, "up it always goes")

    def test_on_and_not_back(self):
        """来たのと違う試合から先に引く。外れたときだけ、来た試合へ戻ることがある。"""
        way = walk.Walk({12: 1.0, 20: 4.0}, STEADY)
        way.arrive(12, [["m1", [["a", 12]]]])
        self.assertEqual((way.pick(), way.via), ("a", "m1"))
        self.assertEqual(way.arrive(12, [["m1", [["b", 12]]], ["m2", [["c", 12]]]]), 1)
        self.assertEqual({way.pick() for _ in range(40)}, {"c"}, "m1 is where it came from")
        self.assertEqual(way.via, "m2")
        weight = way.arrive(20, [["m2", [["d", 12]]], ["m3", [["e", 12]]]])
        self.assertAlmostEqual(weight, 4, msg="every draw misses 3 times of 4")
        drawn = Counter(way.pick() for _ in range(4000))
        self.assertAlmostEqual(
            drawn["e"] / drawn["d"], 4 / 3, delta=0.15, msg="m3 is drawn first, then m2, then m3 ..."
        )

    def test_somebody_without_matches_is_forgotten(self):
        way = walk.Walk(walk.GENTLE, STEADY)
        way.arrive(12, [["m1", [["a", 12]]], ["m2", [["a", 12], ["b", 12]]]])
        way.drop("a")
        self.assertEqual(way.near, [["m2", [["b", 12]]]])
        self.assertEqual(way.steps, STEADY + 1)
        way.drop("b")
        self.assertEqual((way.near, way.steps), ([], -walk.YOUNG), "nobody left: from the start")

    def test_goes_on_after_a_restart(self):
        way = walk.Walk(walk.GENTLE, STEADY)
        way.arrive(12, [["m1", [["a", 12], ["b", 13]]]])
        way.pick()
        again = walk.Walk.load(walk.GENTLE, way.dump())
        self.assertEqual((again.steps, again.tier, again.via, again.near), (way.steps, 12, "m1", way.near))
        for broken in (
            "",
            "{}",
            "[1]",
            "null",
            '[1,2,"m",[["m",[["a",12]]]]]',
            '[1,12,"m",[["m",[]]]]',
            '[1,12,"m",3]',
        ):
            self.assertEqual(walk.Walk.load(walk.GENTLE, broken).pick(), "", broken)

    def test_the_bands_are_seen_evenly(self):
        """TYPICAL のとおりに人がいれば、EVENLY ではどのランク帯にも同じだけ行く: 人の数 × 引かれやすさが等しい。"""
        visits = Counter()
        for tier, share in walk.TYPICAL.items():
            visits[band(tier)] += share * EVENLY[tier]
        self.assertEqual(set(visits), {name for name, _, _ in BANDS})
        self.assertAlmostEqual(max(visits.values()), min(visits.values()))
        self.assertAlmostEqual(sum(walk.TYPICAL.values()), 100, delta=1)


class Region:
    """架空の地域: 人には見えない実力があり、ランクはそこから少しずれている。試合は実力の近い人どうし。上の人ほどよく遊ぶ。"""

    def __init__(self, people: int = 3000, matches: int = 9000):
        rnd = random.Random(3)
        skill = sorted(rnd.gauss(12, 4.5) for _ in range(people))
        self.tiers = [min(24, max(3, round(level + rnd.gauss(0, 1.2)))) for level in skill]
        often = [rnd.expovariate(1) * 1.08**level for level in skill]
        self.played: list[list[int]] = [[] for _ in range(people)]
        self.matches = []
        for number, host in enumerate(rnd.choices(range(people), often, k=matches)):
            near = range(max(0, host - people // 8), min(people, host + people // 8))
            players = list({host, *rnd.choices(near, [often[who] for who in near], k=9)})
            self.matches.append((players, rnd.uniform(1, 14 * 24)))
            for who in players:
                self.played[who].append(number)
        for own in self.played:
            own.sort(key=lambda number: self.matches[number][1])

    def shares(self, weigh) -> float:
        """プラチナ 1 以上の人の割合。``weigh``: 1 人を何人分に数えるか。"""
        counts = Counter()
        for tier, own in zip(self.tiers, self.played, strict=True):
            counts[tier >= 15] += weigh(own)
        return counts[True] / counts.total()

    def read(self, region: str, puuid: str, size: int, queue: str) -> list:
        found = []
        for number in self.played[int(puuid)][:size]:
            players, hours = self.matches[number]
            found.append(match(number, [(str(who), self.tiers[who]) for who in players], queue, region, hours))
        return found


class CollectorTest(unittest.TestCase):
    def setUp(self):
        random.seed(7)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOON
        self.activity = Activity(Path(folder.name), clock=lambda: self.now)
        self.addCleanup(self.activity.close)
        self.henrik = mock.Mock()
        self.henrik.key.return_value = "HDEV-x"
        self.henrik.matches_by_puuid.side_effect = lambda region, puuid, size, queue: [
            match(1, [(puuid, 13), ("a", 12), ("b", 14), ("c", 0)], region=region),
            match(2, [(puuid, 12), ("d", 12)], region=region, hours=30),
        ]
        self.henrik.leaderboard.return_value = {
            "players": [{"puuid": "top", "hidden": False}, {"puuid": "", "hidden": True}]
        }

    def rows(self, table: str) -> list[tuple]:
        return self.activity._connect().execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3, 4").fetchall()

    def steady(self, region: str, tier: int = 13, who: str = "me") -> None:
        """数えている途中の道: 次は ``who``。"""
        self.activity._connect().execute(
            "INSERT OR REPLACE INTO walks VALUES (?, ?)",
            (region, walk.Walk(walk.GENTLE, STEADY, tier, "m0", [["m0", [[who, tier]]]]).dump()),
        )

    def test_starts_from_a_leaderboard_and_goes_on_from_match_to_match(self):
        collector = Collector(self.activity, self.henrik, 0)
        with mock.patch("valtracker.activity.READ_PEOPLE", 1), mock.patch("valtracker.activity.REGIONS", ("kr",)):
            self.assertEqual(collector.once(), 2)
            self.assertEqual(self.henrik.matches_by_puuid.call_args.args, ("kr", "top", 2, "competitive"))
            for _ in range(walk.YOUNG + 5):
                collector.once()
        asked = [call.args[1] for call in self.henrik.matches_by_puuid.call_args_list[1:]]
        self.assertEqual(set(asked), {"a", "b", "d"}, "who was in the matches; without a rank, never")
        self.assertEqual(self.henrik.leaderboard.call_count, 1)
        self.assertEqual(sum(row[3] for row in self.rows("walk_people")), 6, "the first ones do not count")

    def test_every_region_in_turn(self):
        collector = Collector(self.activity, self.henrik, 0)
        for _ in range(4):
            collector.once()
        self.assertEqual(collector.regions, dict.fromkeys(("ap", "kr", "eu", "na", "latam", "br"), 2))

    def test_whom_a_player_met(self):
        self.steady("ap")
        way = self.activity.walk_of("ap", walk.GENTLE)
        games = self.henrik.matches_by_puuid("ap", way.pick(), 2, "competitive")
        others = [match(3, [("me", 20), ("x", 20)], "unrated"), match(4, [("me", 20), ("x", 20)], region="kr"), {}]
        self.assertTrue(self.activity.walked("ap", way, "me", [*others, *games], []))
        ((region, day, tier, people, weight, rest),) = self.rows("walk_people")
        self.assertEqual((region, day, tier, people), ("ap", NOON // 86400, 13, 1), "the rank in the latest match")
        self.assertAlmostEqual(rest / weight, 30 / 24 / 2, places=3, msg="two matches in 30 hours")
        pairs = {row[2:4]: row[4] / weight for row in self.rows("walk_pairs")}
        self.assertEqual(set(pairs), {(13, 12), (13, 14), (12, 12)}, "ranks as they were; no other queue or region")
        self.assertAlmostEqual(pairs[13, 12], 0.25)
        self.assertAlmostEqual(pairs[12, 12], 0.5, msg="each match counts the same, however many were in it")
        self.assertEqual(self.activity.walk_of("ap", walk.GENTLE).near[0][0], "ap1")

    def test_somebody_who_plays_no_competitive_is_passed_over(self):
        self.steady("ap", who="gone")
        self.henrik.matches_by_puuid.side_effect = HenrikError("notfound")
        collector = Collector(self.activity, self.henrik, 0)
        with mock.patch("valtracker.activity.READ_PEOPLE", 1), mock.patch("valtracker.activity.REGIONS", ("ap",)):
            self.assertEqual(collector.once(), 0)
        self.assertEqual(self.activity.walk_of("ap", walk.GENTLE).near, [])
        self.assertEqual(self.rows("walk_people"), [])

    def test_too_many_calls_waits_for_the_next_time(self):
        self.steady("ap")
        self.henrik.matches_by_puuid.side_effect = HenrikError("busy")
        collector = Collector(self.activity, self.henrik, 0)
        with mock.patch("valtracker.activity.REGIONS", ("ap",)):
            self.assertEqual(collector.once(), 0)
        self.assertEqual(self.henrik.matches_by_puuid.call_count, 1, "no more calls this time")
        self.assertEqual(self.activity.walk_of("ap", walk.GENTLE).pick(), "me", "still to be read")

    def test_only_the_first_goes_into_the_other_numbers(self):
        self.henrik.matches_by_puuid.side_effect = lambda region, puuid, size, queue: [
            match(f"{region}-{puuid}", [(puuid, 13), ("a", 12)], region=region)
        ]
        self.assertEqual(Collector(self.activity, self.henrik, 0).once(), 1)
        self.assertEqual(self.henrik.matches_by_puuid.call_count, 3)
        self.assertEqual(self.activity.count(), 1)

    def test_does_nothing_without_a_key(self):
        self.henrik.key.return_value = ""
        self.assertEqual(Collector(self.activity, self.henrik, 0).once(), 0)
        self.henrik.matches_by_puuid.assert_not_called()

    def test_off_with_zero_seconds(self):
        collector = Collector(self.activity, self.henrik, 0)
        collector.start()
        self.assertFalse(collector._started)

    def test_the_spread_is_that_of_the_people(self):
        """架空の地域を歩かせる: 読んだ人のランクをそのまま数えても、試合に出た数でも違う答えになる所で、本当の割合が出る。"""
        made = Region()
        self.henrik.matches_by_puuid.side_effect = made.read
        best = [str(who) for who in range(len(made.tiers)) if made.tiers[who] >= 23 and made.played[who]]
        self.henrik.leaderboard.return_value = {"players": [{"puuid": who, "hidden": False} for who in best]}
        collector = Collector(self.activity, self.henrik, 0)
        with mock.patch("valtracker.activity.REGIONS", ("ap", "kr")), mock.patch("valtracker.activity.WALKED", 1000):
            self.assertEqual(
                self.activity.ranks("ap"), {"lines": 0, "tiers": {}, "read": 0}, "not until there is enough"
            )
            for _ in range(1000):
                collector.once()
            self.activity._summary.clear()
            found = self.activity.ranks("ap")
        true, plays = made.shares(bool), made.shares(len)
        self.assertGreater(plays, true + 0.08, "the higher the rank, the more they play")
        self.assertGreater(found["lines"], 1200)
        above = sum(count for tier, count in found["tiers"].items() if tier >= 15) / sum(found["tiers"].values())
        self.assertAlmostEqual(above, true, delta=0.05)
        self.assertAlmostEqual(sum(found["tiers"].values()), found["lines"])

    def test_the_count_moves_on_while_there_is_not_enough(self):
        """サイト（behind）でも、集まるまでの「いま N 人分」が半日前のままにならず、集まれば分布がすぐ出る。"""
        self.steady("ap")
        self.activity.behind = True
        collector = Collector(self.activity, self.henrik, 0)

        def ranks() -> dict:
            self.activity.ranks("ap")
            self.activity.wait_rebuilt()
            return self.activity.ranks("ap")

        with mock.patch("valtracker.activity.REGIONS", ("ap",)), mock.patch("valtracker.activity.WALKED", 5):
            with mock.patch("valtracker.activity.QUICK_SECONDS", 0):  # 遅い VM: 新しい試合だけでは数え直さない
                self.assertEqual(ranks()["read"], 0)
                collector.once()
                self.assertEqual(ranks()["read"], 0, "kept a while")
                self.now += COUNT_SECONDS
                self.assertEqual(ranks(), {"lines": 0, "tiers": {}, "read": 3})
                collector.once()
                self.now += COUNT_SECONDS
                self.assertEqual(ranks()["lines"], 6, "enough: shown at once")
                collector.once()
                self.now += COUNT_SECONDS
                self.assertEqual(ranks()["lines"], 6, "then kept for half a day")
                self.now += STICK_SECONDS
                self.assertEqual(ranks()["lines"], 9)

    def test_old_days_are_dropped(self):
        self.steady("ap")
        collector = Collector(self.activity, self.henrik, 0)
        with mock.patch("valtracker.activity.REGIONS", ("ap",)), mock.patch("valtracker.activity.WALKED", 3):
            collector.once()
            self.assertEqual(self.activity.ranks("ap")["lines"], 3)
            self.assertEqual(self.activity.ranks("na"), {"lines": 0, "tiers": {}, "read": 3})
            self.now += (RANK_DAYS + 1) * 86400
            self.activity._summary.clear()
            self.assertEqual(self.activity.ranks("ap"), {"lines": 0, "tiers": {}, "read": 0})
            self.activity._pruned = 0
            self.activity.seen([match(9, [("x", 12)], hours=-24 * RANK_DAYS)])
        self.assertEqual((self.rows("walk_people"), self.rows("walk_pairs")), ([], []))


if __name__ == "__main__":
    unittest.main()
