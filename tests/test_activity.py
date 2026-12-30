"""サーバーの混み具合（activity.py）、ゲームのキュー設定（queues.py）とそのページ、感度の換算、
カウントダウン（アクトの終わり、デイリーストア）。"""

import json
import os
import re
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from helpers import fixture, make_app

from valtracker import queues
from valtracker.activity import ENOUGH, FEW, REGIONS, Activity, Collector

VISITOR = {"homepage.visitor": True}
#: 2026-11-04 12:00 UTC（日本時間 21:00）
NOON = int(datetime(2026, 11, 4, 12, tzinfo=UTC).timestamp())


def match(number: int, started: int, queue: str = "competitive", cluster: str = "Tokyo", tier: int = 16, length=1800):
    return {
        "metadata": {
            "match_id": f"m{number}",
            "region": "ap",
            "cluster": cluster,
            "queue": {"id": queue},
            "started_at": datetime.fromtimestamp(started, UTC).isoformat().replace("+00:00", "Z"),
            "game_length_in_ms": length * 1000,
        },
        "players": [{"puuid": f"p{number}-{i}", "tier": {"id": tier}} for i in range(10)],
    }


class ActivityTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOON + 3600
        self.activity = Activity(Path(folder.name), clock=lambda: self.now)
        self.addCleanup(self.activity.close)

    def test_agents_picked_and_their_wins(self):
        jett, sova = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
        games = []
        for number in range(8):
            game = match(number, NOON - number * 3600, tier=8 if number < 6 else 22)
            game["metadata"]["map"] = {"id": "7EAECC1B-4337-BBF6-6AB9-04B8F06B3319", "name": "Ascent"}
            for place, player in enumerate(game["players"]):
                player["team_id"] = "Red" if place < 5 else "Blue"
                player["agent"] = {"id": jett if place in (0, 5) else sova if place == 1 else f"x{place}"}
            game["teams"] = [{"team_id": "Red", "won": number % 4 != 0}, {"team_id": "Blue", "won": number % 4 == 0}]
            games.append(game)
        draw = match(99, NOON)
        draw["teams"] = [{"team_id": "Red", "won": False}, {"team_id": "Blue", "won": False}]
        self.activity.seen([*games, draw])
        found = self.activity.agents()
        self.assertEqual(found["matches"], 8, "a draw is left out")
        by = {item["agent"]: item for item in found["agents"]}
        self.assertEqual(by[jett]["picks"], 16, "both teams' Jett")
        self.assertEqual(by[jett]["pick"], 100.0)
        self.assertEqual(by[jett]["win"], 50.0, "a mirror wins once a match")
        self.assertEqual(by[sova]["picks"], 8)
        self.assertEqual(by[sova]["pick"], 50.0)
        self.assertEqual(by[sova]["win"], 75.0)
        self.assertEqual(found["maps"], {"7eaecc1b-4337-bbf6-6ab9-04b8f06b3319": 8})
        self.assertEqual(self.activity.agents(band_name="ascendant")["matches"], 2)
        self.assertEqual(self.activity.agents(map_id="nowhere")["matches"], 0)
        self.assertEqual(self.activity.agents("unrated")["matches"], 0)

    def test_a_match_is_kept_once(self):
        self.assertEqual(self.activity.seen([match(1, NOON)]), 1)
        self.assertEqual(self.activity.seen([match(1, NOON)]), 0)
        self.assertEqual(self.activity.seen([{"metadata": {}}, "x", None]), 0)
        self.assertEqual(self.activity.count(), 1)

    def test_waits_between_one_players_matches(self):
        # 30 分の試合、次まで 4 分、2 時間の休み。間に別キューのデスマッチ
        listed = [
            match(1, NOON),
            match(2, NOON + 1800 + 240),
            match(3, NOON + 4 * 3600),
            match(4, NOON + 7200, "deathmatch"),
        ]
        self.activity.seen(listed, "me")
        rows = self.activity._connect().execute("SELECT before, after, seconds FROM gaps").fetchall()
        self.assertEqual(rows, [("m1", "m2", 240)])
        self.activity.seen(listed)  # 誰の一覧か無い: 待ち時間は無し
        self.assertEqual(self.activity._connect().execute("SELECT COUNT(*) FROM gaps").fetchone()[0], 1)

    def test_the_same_list_again_is_not_counted_again(self):
        listed = [match(1, NOON), match(2, NOON + 1800 + 240)]
        self.assertEqual([self.activity.seen([one]) for one in listed], [1, 1])
        self.assertEqual(self.activity.seen(listed, "me"), 0, "both known, but not yet as one player's")
        self.assertEqual(self.activity._connect().execute("SELECT seconds FROM gaps").fetchall(), [(240,)])
        with mock.patch.object(self.activity, "_connect", side_effect=AssertionError("written again")):
            self.assertEqual(self.activity.seen(listed, "me"), 0)
            self.assertEqual(self.activity.seen(listed), 0)
        self.assertEqual(self.activity.seen([*listed, match(3, NOON + 7200)], "me"), 1)

    def test_a_match_that_could_not_be_written_is_tried_again(self):
        with mock.patch.object(self.activity, "_connect", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(self.activity.seen([match(1, NOON)]), 0)
        self.assertEqual(self.activity.seen([match(1, NOON)]), 1)

    def test_servers_by_hour_in_the_visitors_time(self):
        listed = [match(i, NOON + i * 60) for i in range(ENOUGH)] + [match(100, NOON - 6 * 3600, cluster="Hong Kong")]
        self.activity.seen(listed)
        found = self.activity.servers("ap", 9)
        self.assertEqual([server["name"] for server in found["servers"]], ["Tokyo", "Hong Kong"])
        tokyo, hong_kong = found["servers"]
        self.assertEqual(tokyo["matches"], ENOUGH)
        self.assertEqual(tokyo["hours"][21], 100.0, "12:00 UTC is 21:00 in Japan")
        self.assertEqual(found["hour_now"], 22)
        self.assertEqual(tokyo["level"], "quiet", "none at 22:00")
        self.assertEqual(tokyo["peak"], 21)
        self.assertEqual(self.activity.servers("ap", 0)["servers"][0]["hours"][12], 100.0)
        self.assertEqual(self.activity.servers("eu", 0)["servers"], [])
        # 1 試合では傾向にならない: 混む・空く時間は出さない
        self.assertEqual((hong_kong["level"], hong_kong["peak"], hong_kong["quiet"]), ("few", None, None))

    def test_a_match_counts_where_its_server_is(self):
        """HenrikDev は中南米とブラジルの試合も "na" と書く: その 2 つのページはいつも空で、アジア太平洋の一覧には
        アメリカのサーバーが 1 試合だけで並んでいた（2026-12-26）。"""

        def there(number, cluster, region="na"):
            game = match(number, NOON - number * 3600, cluster=cluster)
            game["metadata"]["region"] = region
            return game

        self.activity.seen(
            [
                there(1, "Santiago"),
                there(2, "Sao Paulo"),
                there(3, "US West (Oregon)"),
                there(4, "US Central (Georgia)", "ap"),
                there(5, "Tokyo", "ap"),
                there(6, "Atlantis", "ap"),
            ]
        )
        found = {region: {item["name"] for item in self.activity.servers(region)["servers"]} for region in REGIONS}
        self.assertEqual(
            found,
            {
                "ap": {"Tokyo", "Atlantis"},
                "kr": set(),
                "eu": set(),
                "na": {"US West (Oregon)", "US Central (Georgia)"},
                "latam": {"Santiago"},
                "br": {"Sao Paulo"},
            },
        )

    def test_rows_from_before_the_list_of_servers(self):
        first = [match(1, NOON, cluster="Santiago"), match(2, NOON + 1800 + 240, cluster="Santiago")]
        self.activity.seen(first, "me")
        db = self.activity._connect()
        db.execute("UPDATE matches SET region = 'na'")
        db.execute("UPDATE gaps SET region = 'na'")
        db.execute("DELETE FROM facts WHERE key = 'homes'")
        db.commit()
        self.activity.close()
        later = Activity(self.activity.path.parent, clock=lambda: self.now)
        self.addCleanup(later.close)
        db = later._connect()
        for table in ("matches", "gaps"):
            self.assertEqual(db.execute(f"SELECT DISTINCT region FROM {table}").fetchall(), [("latam",)], table)

    def test_modes_without_a_name_and_with_two(self):
        """名前の分からないモードの行は出さない。HenrikDev の 2 つの書き方は 1 つのモードに。"""
        listed = [match(i, NOON - i * 3600, "") for i in range(FEW)]
        listed += [match(50 + i, NOON - i * 3600, "skirmish_2v2") for i in range(FEW - 1)]
        listed += [match(70, NOON - 90, "skirmish2v2")]
        self.activity.seen(listed)
        lengths = self.activity.servers("ap")["lengths"]
        self.assertEqual([(item["queue"], item["samples"]) for item in lengths], [("skirmish2v2", FEW)])

    def test_busy_at_its_usual_hour(self):
        self.now = NOON + 600
        self.activity.seen([match(i, NOON - 86400 * (i % 3) + i) for i in range(ENOUGH)])
        self.assertEqual(self.activity.servers("ap", 9)["servers"][0]["level"], "busy")

    def test_how_long_a_match_lasts(self):
        listed = [match(i, NOON - i * 3600, length=1800 + i * 60) for i in range(FEW)]
        listed += [match(100 + i, NOON - i * 3600, "deathmatch", length=540) for i in range(FEW - 1)]
        self.activity.seen(listed)
        lengths = self.activity.servers("ap", 9)["lengths"]
        self.assertEqual(lengths, [{"queue": "competitive", "seconds": 1950, "samples": FEW}], "too few deathmatches")

    def test_waits_need_a_few_samples(self):
        listed = []
        for i in range(FEW):
            start = NOON - 86400 * i
            listed += [match(2 * i, start, tier=25), match(2 * i + 1, start + 1800 + 120 + i)]
        self.activity.seen(listed, "me")
        waits = self.activity.servers("ap", 9)["waits"]
        self.assertEqual(
            {(item["queue"], item["band"]) for item in waits}, {("competitive", ""), ("competitive", "plat-diamond")}
        )
        self.assertEqual(waits[0]["samples"], FEW)
        self.assertEqual(waits[0]["seconds"], 122)

    def test_quiet_hours_go_round_midnight(self):
        from valtracker.activity import quiet_hours

        day = [5.0] * 24
        day[23] = day[0] = day[1] = 0.5
        self.assertEqual(quiet_hours(day), (23, 2))
        self.assertIsNone(quiet_hours([100 / 24] * 24), "no hour stands out")

    def test_old_rows_go(self):
        self.activity.seen([match(1, NOON - 40 * 86400)])
        self.assertEqual(self.activity.count(), 0, "older than KEEP_DAYS: dropped at once")

    def test_a_broken_file_does_not_break_pages(self):
        self.activity._db = mock.Mock()
        self.activity._db.execute.side_effect = __import__("sqlite3").OperationalError("disk I/O error")
        self.activity._db.executemany.side_effect = __import__("sqlite3").OperationalError("disk I/O error")
        self.assertEqual(self.activity.seen([match(1, NOON)]), 0)
        self.assertEqual(self.activity.servers("ap")["servers"], [])
        self.activity._db = None


class StreakTest(unittest.TestCase):
    def test_streak(self):
        from valtracker.views import _streak

        def rows(*results, standard=True):
            return [{"result": {"won": won}, "standard": standard} for won in results]

        self.assertEqual(_streak(rows(True, True, True, False)), {"won": True, "count": 3})
        self.assertEqual(_streak(rows(False, False)), {"won": False, "count": 2})
        self.assertIsNone(_streak(rows(True, False, True)), "one is not a streak")
        self.assertIsNone(_streak(rows(None, True, True)), "a draw ends it")
        self.assertIsNone(_streak(rows(True, True, standard=False)), "deathmatch and the like are left out")


class SharedTest(unittest.TestCase):
    """PC アプリはサイトの数字を出す（アプリ自身のファイルには持ち主が開いたものしか無い）。"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.activity = Activity(Path(folder.name), clock=lambda: NOON + 3600)
        self.addCleanup(self.activity.close)
        self.asked = []

    def test_the_sites_numbers_and_the_apps_own_without_them(self):
        answers = {
            "ranks": {"lines": 500, "tiers": {"15": 300, "21": 200}},
            "yardstick": [{"acs": [100, 200.5], "bogus": [1]}, 400, "plat-diamond"],
            "agents": {"matches": 9, "agents": [], "maps": {}},
        }

        def shared(kind, params):
            self.asked.append((kind, params))
            return answers.get(kind)

        self.activity.shared = shared
        self.assertEqual(self.activity.ranks("ap"), {"lines": 500, "tiers": {15: 300, 21: 200}})
        self.assertEqual(self.activity.yardstick(16), ({"acs": [100.0, 200.5]}, 400, "plat-diamond"))
        self.assertEqual(self.activity.agents("competitive")["matches"], 9)
        self.activity.ranks("ap")
        self.assertEqual([kind for kind, _ in self.asked].count("ranks"), 1, "kept a while")
        # サイトが答えない: アプリ自身の数字を出し、しばらくサイトには聞かない
        self.assertEqual(self.activity.servers("ap")["matches"], 0)
        self.activity.servers("ap")
        self.assertEqual([kind for kind, _ in self.asked].count("servers"), 1)

    def test_a_broken_answer_is_no_answer(self):
        self.activity.shared = lambda kind, params: ["nonsense"]
        self.assertEqual(self.activity.ranks("ap"), {"lines": 0, "tiers": {}})
        self.activity.shared = mock.Mock(side_effect=OSError("no network"))
        self.assertEqual(self.activity.yardstick(16), ({}, 0, ""))


class CollectorTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.activity = Activity(Path(folder.name), clock=lambda: NOON + 3600)
        self.addCleanup(self.activity.close)
        self.henrik = mock.Mock()
        self.henrik.key.return_value = "HDEV-x"
        self.henrik.matches_by_puuid.side_effect = lambda region, puuid: [match(1, NOON), match(2, NOON + 2000)]
        self.henrik.leaderboard.return_value = {
            "players": [{"puuid": "top", "hidden": False}, {"puuid": "", "hidden": True}]
        }

    def test_starts_from_a_leaderboard(self):
        collector = Collector(self.activity, self.henrik, 0)
        self.assertEqual(collector.once(), 2)
        self.assertEqual(self.henrik.matches_by_puuid.call_args.args[1], "top")
        self.assertIn("top", collector.looked)

    def test_then_the_players_it_has_seen_fewest_of(self):
        collector = Collector(self.activity, self.henrik, 0)
        self.activity.seen([match(5, NOON, tier=25)])
        self.activity.candidates.append(("ap", "low", 5))
        collector.looked.update(f"p5-{i}" for i in range(9))
        region, puuid = collector.pick()
        self.assertEqual((region, puuid), ("ap", "low"), "no low rank looked at yet")

    def test_now_and_then_a_region_not_looked_at_yet(self):
        collector = Collector(self.activity, self.henrik, 0)
        collector.regions = {"ap": 9, "kr": 3, "eu": 3, "na": 3, "latam": 3}
        self.activity.candidates.append(("ap", "someone", 16))
        with mock.patch("valtracker.activity.random.random", return_value=0.05):
            collector.once()
        self.assertEqual(self.henrik.leaderboard.call_args.args[0], "br", "the region looked at least")
        self.assertEqual(collector.regions["br"], 1)

    def test_does_nothing_without_a_key(self):
        self.henrik.key.return_value = ""
        self.assertEqual(Collector(self.activity, self.henrik, 0).once(), 0)
        self.henrik.matches_by_puuid.assert_not_called()

    def test_off_with_zero_seconds(self):
        collector = Collector(self.activity, self.henrik, 0)
        collector.start()
        self.assertFalse(collector._started)


CONFIG = json.loads(fixture("riot_pd.json"))["customgameconfigs"]


class QueuesTest(unittest.TestCase):
    def test_settings(self):
        found = queues.settings(CONFIG, {"ascent": {"displayName": "アセント", "listViewIcon": "x.png"}})
        self.assertEqual(
            [queue["id"] for queue in found["queues"]], ["competitive", "unrated"], "the game's order, no disabled"
        )
        competitive = found["queues"][0]
        self.assertEqual(
            [item["name"] for item in competitive["maps"]], ["Duality", "アセント"], "weight 0 is not played"
        )
        self.assertEqual(competitive["invalid"], [4])
        rules = found["competitive"]
        self.assertEqual(rules["ceilings"][14], 16)
        self.assertNotIn(0, rules["ceilings"])
        self.assertEqual((rules["high_tier"], rules["high_size"], rules["bypass"]), (24, 3, True))

    def test_one_premier(self):
        """プレミアは試合の種類ごとに別のキューで来る: 1 つのモードとして、マップは合わせて出す。"""
        kinds = {"premier-seasonmatch": ["Ascent:1"], "premier-tournament": ["Ascent:1", "Duality:1"]}
        five = {"Enabled": True, "MinPartySize": 5, "MaxPartySize": 5}
        config = {"Queues": [five | {"QueueID": key, "MapWeights": maps} for key, maps in kinds.items()]}
        found = queues.settings(config, {})["queues"]
        self.assertEqual([(queue["id"], queue["party"]) for queue in found], [("premier", (5, 5))])
        self.assertEqual([item["name"] for item in found[0]["maps"]], ["Ascent", "Duality"])

    def test_check(self):
        rules = queues.settings(CONFIG, {})["competitive"]
        self.assertEqual(queues.check([14, 16], rules)["why"], "gap_ok")
        self.assertEqual(queues.check([14, 17], rules)["why"], "gap")
        self.assertEqual(queues.check([14, 17], rules)["values"], {"low": 14, "high": 17, "top": 16})
        self.assertEqual(queues.check([3, 3, 3, 3], rules)["why"], "size", "4 is not allowed")
        self.assertEqual(queues.check([24, 24, 24, 24, 24][:4], rules)["why"], "size")
        self.assertEqual(queues.check([24, 25, 24], rules)["ok"], True)
        self.assertEqual(queues.check([24, 25, 24, 26, 3], rules)["why"], "full")
        self.assertEqual(queues.check([0, 20], rules)["why"], "unranked")
        self.assertEqual(queues.check([20], rules)["ok"], None)
        strict = rules | {"bypass": False, "invalid": []}
        self.assertEqual(queues.check([24, 24, 24, 24], strict)["why"], "high")
        self.assertEqual(queues.check([3, 3, 3, 3, 27], strict)["why"], "high")


class PagesTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app, self.fetch, self.folder = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        # 集計は直近 14 日だけ: 時計を試合の日（fixtures の 2026-11-04）に止める。実際の今日だと、
        # 試合が古くなった日（2026-11-18）からテストが落ちていた
        self.app.config["VAL_ACTIVITY"].clock = lambda: NOON + 3600
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")

    def page(self, path: str, status: int = 200, **kwargs) -> str:
        answer = self.client.get(path, **kwargs)
        self.assertEqual(answer.status_code, status, path)
        return answer.get_data(as_text=True)

    def sign_in_to_riot(self):
        page = self.client.get("/settings").get_data(as_text=True)
        token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        self.client.post("/settings", data={"csrf": token, "do": "riot", "riot": "ssid-1"})

    def test_agent_stats_page(self):
        text = self.page("/agents/stats", environ_base=VISITOR)
        self.assertIn("集計できる試合がまだ足りません", text)
        self.page("/p/Player/JP1?full=1")  # プレイヤーページはその人の試合と、誰が何を使ったかを残す
        text = self.page("/agents/stats", environ_base=VISITOR)
        self.assertIn("ジェット", text)
        self.assertIn("2 試合の集計", text)
        self.assertIn("100.0%", text, "Jett on both teams of both matches")
        self.assertIn("アセント", text, "the maps played")
        self.assertIn("—", text, "too few for a win rate")
        self.assertIn("ジェット", self.page("/agents/stats?map=7eaecc1b-4337-bbf6-6ab9-04b8f06b3319&sort=win"))
        self.assertIn("2 試合の集計", self.page("/agents/stats?map=nowhere&queue=nonsense&band=nonsense"))
        self.assertIn('href="/agents/stats"', self.page("/agents", environ_base=VISITOR))

    def test_tools_lead_to_the_new_pages(self):
        text = self.page("/tools", environ_base=VISITOR)
        for path in ("/servers", "/queues", "/sensitivity"):
            self.assertIn(f'href="{path}"', text)
        self.assertIn('id="china"', text)
        self.assertIn('href="https://wgval.cloud/public"', text, "mainland names are looked up elsewhere")
        self.assertIn('href="/tools#china"', self.page("/"))
        self.assertIn('href="/tools#china"', self.page("/help"))

    def test_servers_from_the_matches_seen(self):
        text = self.page("/servers")
        self.assertIn("この地域のデータがまだ足りません", text)
        self.assertIn("Riot は接続人数や待ち時間を公開していません", text)
        self.page("/p/Player/JP1?full=1")  # プレイヤーページはその人の試合を残す
        text = self.page("/servers?region=ap")
        self.assertIn("東京", text)
        self.assertNotIn('class="hours"', text, "two matches make no chart")
        self.assertNotIn("現在の時間帯: ", text)
        self.assertIn("日本時間", text)
        self.assertIn("データ不足", text, "a few matches: no busy hours yet")
        self.assertNotIn("いちばん混む", text)
        self.client.set_cookie("lang", "en-GB")
        self.assertIn("Tokyo", self.page("/servers?region=ap"))
        self.assertIn("UTC", self.page("/servers?region=ap"))
        # 訪問者自身の時計（ページのスクリプトが cookie に入れる。UTC からの分）
        self.client.set_cookie("tz", "-300")
        text = self.page("/servers?region=ap")
        self.assertIn("your time (UTC−5)", text)
        self.assertIn('data-offset="-300"', text)
        self.client.set_cookie("tz", "330")
        self.assertIn("your time (UTC+5:30)", self.page("/servers?region=ap"))
        for wrong in ("abc", "7", "9999"):
            self.client.set_cookie("tz", wrong)
            self.assertIn('data-offset="0"', self.page("/servers?region=ap"), wrong)
        self.client.set_cookie("lang", "ja")
        self.client.set_cookie("tz", "540")
        self.assertIn("時刻は日本時間。", self.page("/servers?region=ap"), "the same as the language's: its name")

    def test_player_rows_show_their_server_and_today(self):
        text = self.page("/p/Player/JP1?full=1")
        self.assertIn("東京", text)
        self.assertIn("ACT III", text, "the act and the time left in it")

    def test_a_pasted_profile_address_finds_the_player(self):
        for pasted in (
            "https://tracker.gg/valorant/profile/riot/Tester%23JP1/overview",
            "https://haruxera.duckdns.org/val/p/Tester/JP1?mode=competitive",
        ):
            answer = self.client.get("/search", query_string={"q": pasted})
            self.assertEqual(answer.status_code, 303, pasted)
            self.assertTrue(answer.headers["Location"].endswith("/p/Tester/JP1"), pasted)

    def test_today_on_a_players_page(self):
        from valtracker import views

        class Then(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 11, 4, 23, 30, tzinfo=tz)

        with mock.patch.object(views, "datetime", Then):
            text = self.page("/p/Tester/JP1?full=1")
        today = text.split("今日</dt>")[1].split("</dd>")[0]
        self.assertIn("2 試合", today)
        self.assertRegex(today, r"\d 勝 \d 敗")
        self.assertIn(" RR", today, "the RR of today's matches")

    def test_player_page_extras(self):
        text = self.page("/p/Tester/JP1?full=1")
        self.assertIn('data-copy="Tester#JP1"', text, "the Riot ID to copy for a friend request")
        self.assertIn('<meta name="description" content="Tester#JP1 のランク', text)
        self.assertIn('<meta property="og:description" content="Tester#JP1 のランク', text)

    def test_top_page_leads_a_first_visit_on(self):
        text = self.page("/")
        for path in ("/leaderboard", "/servers", "/queues", "/crosshair", "/sensitivity"):
            self.assertIn(f'href="{path}"', text.split('class="index"')[1].split("</div>")[0])

    def test_agents_by_role(self):
        text = self.page("/agents")
        self.assertIn("ジェット", text)
        self.assertIn("ソーヴァ", text)
        self.assertIn('href="/agents?role=dbe8757e-9e92-4ed4-b39f-9dfc589691d4"', text)
        text = self.page("/agents?role=dbe8757e-9e92-4ed4-b39f-9dfc589691d4")
        grid = text.split('class="agent-grid"')[1]
        self.assertIn("ジェット", grid)
        self.assertNotIn("ソーヴァ", grid)
        self.assertIn("ソーヴァ", self.page("/agents?role=nothing").split('class="agent-grid"')[1])

    def test_queues_for_visitors_without_riot(self):
        text = self.page("/queues", 200, environ_base=VISITOR)
        self.assertIn("ゲームの設定を取得できません", text)
        self.assertNotIn("/settings", text.split("<main")[1])

    def test_queues_and_party_check(self):
        self.sign_in_to_riot()
        text = self.page("/queues", environ_base=VISITOR)
        self.assertIn("アセント", text)
        self.assertIn("Duality", text)
        competitive = text.split('class="pool"')[1]
        self.assertNotIn("Bonsai", competitive, "weight 0: not played in competitive")
        self.assertIn("Bonsai", text.split('class="pool"')[2])
        self.assertIn("4 人は不可", text)
        text = self.page("/queues?rank=14&rank=17&rank=", environ_base=VISITOR)
        self.assertIn('class="verdict no"', text)
        text = self.page("/queues?rank=14&rank=16", environ_base=VISITOR)
        self.assertIn('class="verdict ok"', text)
        text = self.page("/queues?rank=24&rank=24&rank=24&rank=25&rank=x", environ_base=VISITOR)
        self.assertIn("4 人パーティー", text)
        calls = self.app.riot.pd_calls()
        self.page("/queues", environ_base=VISITOR)
        self.assertEqual(self.app.riot.pd_calls(), calls, "kept for a while")

    def test_sensitivity(self):
        self.assertNotIn("同じ振り向き", self.page("/sensitivity"))
        text = self.page("/sensitivity?game=valorant&sens=0.35&dpi=800&new_dpi=1600")
        self.assertIn("46.7 cm", text)  # 360 * 2.54 / (800 * 0.35 * 0.07)
        self.assertIn("1.1136", text, "CS2: 0.35 * 0.07 / 0.022")
        self.assertIn("0.175", text, "twice the DPI, half the sensitivity")
        self.assertIn("280.0", text, "eDPI")
        text = self.page("/sensitivity?game=cs2&sens=1.1136&dpi=800")
        self.assertIn("0.35", text)
        self.page("/sensitivity?sens=abc&dpi=800", 400)
        self.page("/sensitivity?sens=1&dpi=10", 400)
        self.assertIn("VALORANT", self.page("/sensitivity?game=nothing"))

    def test_shop_tells_when_the_daily_store_changes(self):
        text = self.page("/shop", environ_base=VISITOR)
        self.assertIn("次のストア更新", text)
        self.assertIn("9:00", text)

    def test_leaderboard_tells_when_the_act_ends(self):
        self.assertIn("ACT III 終了まであと", self.page("/leaderboard"))


if __name__ == "__main__":
    unittest.main()
