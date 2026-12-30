"""HenrikDev の試合の答えから使う部分だけを読む（answers.py）: 出るものは全部を読んだときと同じで、前に読んだ試合は
読み直さない。書くもの（store.squeeze）は前の形（zlib）も読める。"""

import copy
import json
import pickle
import random
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "ui"))

import played
from helpers import fixture

from valtracker import answers, archive, henrik, rounds, store, util
from valtracker.henrik import Henrik, HenrikError

AGENTS = {name: f"agent-{name.lower()}" for name in ("Jett", "Omen", "Killjoy", "Sage", "Raze", "Sova", "Viper")}
WEAPONS = {name: f"weapon-{name.lower()}" for name in ("Vandal", "Phantom", "Operator", "Sheriff", "Classic", "Ghost")}
PLACE = {
    "uuid": "map-1",
    "displayName": "Ascent",
    "callouts": [
        {"superRegionName": area, "regionName": name, "location": {"x": x, "y": y}}
        for area, name, x, y in (("A", "Main", 5000, -5000), ("B", "Site", -3000, 2000), ("Mid", "Top", 100, 100))
    ],
}


def made(number: int, **how) -> dict:
    """作りものの 1 試合まるごと（HenrikDev v4 の形）。"""
    pick = random.Random(number)
    match_id = f"00000000-0000-4000-8000-{number:012d}"
    return played.match(pick, match_id, 1_780_000_000 + number * 7200, PLACE, AGENTS, WEAPONS, **how)


def body(data) -> bytes:
    return json.dumps({"status": 200, "data": data}).encode()


class ReadingTest(unittest.TestCase):
    def setUp(self):
        if not answers.DECODERS:
            self.skipTest("msgspec is not installed")

    def same(self, data) -> None:
        found = answers.parts(body(data))
        self.assertIsNotNone(found)
        whole = json.loads(body(data))["data"]
        self.assertEqual([henrik.slim_match(answers.whole(part)) for part in found], henrik._slim_matches(whole))
        one = answers.parts(body(data[0]), many=False)
        self.assertEqual([henrik.slim_match(answers.whole(part)) for part in one], henrik._slim_matches(whole[:1]))

    def test_the_same_as_reading_everything(self):
        self.same([made(number, won=number % 2 == 0, queue=queue) for number, queue in enumerate(rounds.HALF)])
        self.same(json.loads(fixture("henrik_matches.json"))["data"])

    def test_missing_and_odd_values(self):
        match = made(1)
        match["kills"][0] |= {"killer": None, "assistants": None, "weapon": None, "player_locations": None}
        match["kills"][1] |= {"location": "nowhere", "round": "x", "time_in_round_in_ms": None}
        match["rounds"][0] |= {"plant": None, "defuse": None, "stats": None, "winning_team": 5}
        match["rounds"][1]["stats"][0] |= {"economy": None, "stats": None}
        del match["rounds"][2]["result"], match["teams"]
        self.same([match, made(2)])

    def test_another_form_is_read_whole(self):
        old = made(3)
        for kill in old["kills"]:  # v2 の名前
            kill["killer_puuid"], kill["kill_time_in_round"] = (
                kill.pop("killer")["puuid"],
                kill.pop("time_in_round_in_ms"),
            )
        text = made(4)
        text["kills"][0]["killer"], text["rounds"][0]["stats"] = "puuid-me", {"x": 1}
        with mock.patch("builtins.print") as said:
            answers._said.clear()
            self.same([old, text, made(5)])
        self.assertEqual(said.call_count, 2, "kills and rounds, said once each")

    def test_not_matches(self):
        for answer in (
            body(None),
            body([]),
            body("x"),
            body([{"metadata": "x"}]),
            b"<html>busy</html>",
            b'{"data": [',
            b"",
        ):
            self.assertIsNone(answers.parts(answer), answer[:40])
            self.assertIsNone(answers.parts(answer, many=False), answer[:40])
        self.assertIsNone(answers.parts(body(made(5))), "one match where a list was asked for")


class MatchesTest(unittest.TestCase):
    """Henrik を通して: 一覧、1 試合、コレクター用。"""

    def setUp(self):
        self.listed = [made(number) for number in range(3, 0, -1)]
        self.henrik = Henrik(lambda: "key", self.fetch)
        self.answer = None

    def fetch(self, url: str, headers: dict):
        if self.answer is not None:
            return self.answer
        if "/v4/match/" in url:
            return 200, body(next(match for match in self.listed if match["metadata"]["match_id"] in url))
        return 200, body([] if "start=10" in url else self.listed)

    def read(self, name: str = "Tester") -> tuple[list, int]:
        """その人の一覧（期限切れにしてから）と、ダイジェストを作った試合の数。"""
        for key in self.henrik.cache.keys():
            if key[0] == "matches":
                self.henrik.cache.drop(key)
        with mock.patch.object(rounds, "digest", wraps=rounds.digest) as digest:
            return self.henrik.matches("ap", name, "JP1"), digest.call_count

    def test_only_new_matches_are_read(self):
        first, counted = self.read()
        self.assertEqual(counted, 3)
        self.assertEqual(self.read(), (first, 0))
        self.listed.insert(0, made(4))
        found, counted = self.read()
        self.assertEqual((len(found), counted), (4, 1))
        self.assertEqual(found, henrik._slim_matches(copy.deepcopy(self.listed)), "the same as reading all of them")
        self.assertEqual(self.read("Friend"), (found, 0), "a friend's list holds the same matches")

    def test_a_match_still_being_played_is_read_again(self):
        self.listed[0]["metadata"]["is_completed"] = False
        self.read()
        self.listed[0]["metadata"]["is_completed"] = True
        found, counted = self.read()
        self.assertEqual(counted, 1)
        self.assertTrue(found[0]["metadata"]["is_completed"])

    def test_matches_kept_by_an_earlier_version_are_read_again(self):
        self.read()
        with mock.patch.object(henrik, "SLIM", henrik.SLIM + 1):
            self.assertEqual(self.read()[1], 3)

    def test_everything_works_without_msgspec(self):
        with_it = self.read()[0], self.henrik.matches_by_puuid("ap", "puuid-me", 2, "competitive")
        self.henrik = Henrik(lambda: "key", self.fetch)
        with mock.patch.object(answers, "DECODERS", {}), mock.patch.object(util, "msgspec", None):
            self.assertEqual(
                (self.read()[0], self.henrik.matches_by_puuid("ap", "puuid-me", 2, "competitive")), with_it
            )
            self.assertEqual(util.read_json(util.write_json({"a": [1, "あ"]})), {"a": [1, "あ"]})

    def test_one_match(self):
        match_id = self.listed[0]["metadata"]["match_id"]
        self.assertEqual(self.henrik.match("ap", match_id), henrik.slim_match(copy.deepcopy(self.listed[0])))

    def test_broken_answers_say_so(self):
        for answer, kind in ((b"<html>", "down"), (body(None), "notfound"), (body({"x": 1}), "down"), (b"[1]", "down")):
            self.answer = 200, answer
            with self.assertRaises(HenrikError) as caught:
                self.read()
            self.assertEqual(caught.exception.kind, kind, answer)


class KeptFormTest(unittest.TestCase):
    def test_what_was_written_before_is_still_read(self):
        value = [{"metadata": {"match_id": "m1"}, "players": ["あ"]}]
        self.assertEqual(store._unpack(zlib.compress(pickle.dumps(value), 6)), value)
        self.assertEqual(store._unpack(store._pack(value)), value)
        old = zlib.compress(json.dumps(value[0], separators=(",", ":")).encode(), 6)
        self.assertEqual(archive._unpack(old), value[0])
        self.assertEqual(archive._unpack(archive._pack(value[0])), value[0])
        for broken in (
            b"",
            b"x",
            old[:9],
            archive._pack(value[0])[:9],
            store.squeeze(b"{"),
            store.squeeze(b"[1]"),
            None,
        ):
            self.assertEqual(archive._unpack(broken), {}, broken)

    def test_json_both_ways(self):
        for value in ({"a": [1, 2.5, None, True, "あ\u2028"]}, [], "x", {"big": 10**30}, {"lone": "\ud800"}):
            self.assertEqual(util.read_json(util.write_json(value)), value)
        self.assertNotEqual(util.read_json(b"[NaN]"), [0], "json reads what msgspec refuses")
        for broken in (b"", b"{", b"\xff"):
            with self.assertRaises(ValueError):
                util.read_json(broken)


class AfterThePageTest(unittest.TestCase):
    def test_writing_waits_for_the_page_but_not_when_closing(self):
        with tempfile.TemporaryDirectory() as folder:
            kept = store.Kept(8, 2, (), clock=time.time)
            kept.open(Path(folder) / "kept.sqlite")
            kept.behind = True
            with mock.patch.object(store, "AFTER_PAGE", 30):
                kept.put(("account", "a"), ({"n": 1}, 5.0), store.KEEP_SECONDS)
                time.sleep(0.1)
                self.assertEqual(kept._jobs.unfinished_tasks, 1, "the page goes out first")
                started = time.monotonic()
                kept.close()
            self.assertLess(time.monotonic() - started, 5)
            again = store.Kept(8, 2, (), clock=time.time)
            again.open(Path(folder) / "kept.sqlite")
            self.assertEqual(again.get(("account", "a")), ({"n": 1}, 5.0))
            again.close()


if __name__ == "__main__":
    unittest.main()
