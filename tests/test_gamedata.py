"""ゲームのデータのページ: 武器（weapons.py）、マップ（maps.py）、エージェントの集計と構成（activity.py の
maps・comps・agent）、試合の経済（views._economy）。"""

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from helpers import make_app

from valtracker import content, maps, weapons
from valtracker.activity import COMPS_MIN, FEW, SUMMARY_SECONDS, WARM_REGIONS, Activity

VISITOR = {"homepage.visitor": True}
NOON = int(datetime(2026, 11, 4, 12, tzinfo=UTC).timestamp())
VANDAL = "9c82e19d-4575-0200-1a81-3eacf00cf872"
JUDGE = "ec845bf4-4f79-ddda-a3da-0db3774b2794"
KNIFE = "2f59173c-4bed-b6c3-2191-dea9b58be9c7"
ASCENT = "7eaecc1b-4337-bbf6-6ab9-04b8f06b3319"
DISTRICT = "690b3ed2-4dff-945b-8223-6da834e30d24"
JETT, SOVA = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
#: 5 体の構成（3 体はコンテンツに無い作りもの）
COMP = (
    JETT,
    SOVA,
    "33333333-3333-4333-8333-333333333331",
    "33333333-3333-4333-8333-333333333332",
    "33333333-3333-4333-8333-333333333333",
)
OTHER = tuple(f"44444444-4444-4444-8444-44444444444{n}" for n in range(5))


def game(
    number: int, started: int, won_red: bool = True, queue: str = "competitive", rounds: int = 20, tier: int = 16
) -> dict:
    """ラウンドのダイジェストつきの作りものの試合: Red が COMP、Blue が OTHER。前半 Red が攻撃。"""
    found = {
        "metadata": {
            "match_id": f"g{number}",
            "region": "ap",
            "cluster": "Tokyo",
            "queue": {"id": queue},
            "map": {"id": ASCENT.upper(), "name": "Ascent"},
            "started_at": datetime.fromtimestamp(started, UTC).isoformat(),
            "game_length_in_ms": 1_800_000,
        },
        "players": [
            {
                "puuid": f"p{number}-{place}",
                "team_id": "Red" if place < 5 else "Blue",
                "tier": {"id": tier},
                "agent": {"id": (COMP + OTHER)[place]},
            }
            for place in range(10)
        ],
        "teams": [{"team_id": "Red", "won": won_red}, {"team_id": "Blue", "won": not won_red}],
        # 攻撃側が 3 ラウンドに 2 回取る。A に 2 回、B に 1 回設置
        "digest": {
            "rounds": [
                {
                    "a": "Red" if index < rounds // 2 else "Blue",
                    "w": ("Red" if index < rounds // 2 else "Blue")
                    if index % 3
                    else ("Blue" if index < rounds // 2 else "Red"),
                    "s": "A" if index % 3 == 1 else "B" if index % 3 == 2 else "",
                }
                for index in range(rounds)
            ]
        },
    }
    return found


class WeaponMathTest(unittest.TestCase):
    def test_shots_and_time_to_kill(self):
        self.assertEqual(weapons.shots(150, 40), 4)
        self.assertEqual(weapons.shots(150, 160), 1)
        self.assertEqual(weapons.shots(100, 25), 4, "exactly enough is enough")
        self.assertEqual(weapons.shots(100, 0), 0)
        self.assertEqual(weapons.ttk(4, 9.75), 308)
        self.assertEqual(weapons.ttk(1, 9.75), 0, "the first shot is at once")
        self.assertIsNone(weapons.ttk(0, 9.75))
        self.assertIsNone(weapons.ttk(3, 0))

    def test_damage_is_the_games_own_number(self):
        """ゲームのストアは端数を切り捨てて出す（シェリフ 159 / 55 / 46）。ファイルの値は 159.5 / 55 / 46.75。"""
        sheriff = {"fireRate": 4, "ranges": [[0, 30, 159.5, 55, 46.75], [30, 50, 145.00001, 50, 42.499996]]}
        bands = weapons._bands({"stats": sheriff})
        self.assertEqual(bands[0]["damage"], {"head": "159", "body": "55", "leg": "46"})
        self.assertEqual(bands[1]["damage"], {"head": "145", "body": "50", "leg": "42"})
        self.assertEqual(weapons.damage_at({"stats": sheriff}, 10)["leg"], 46, "the comparison counts with it too")
        self.assertEqual(weapons._shown(33.999996), 34, "a whole number that lost its last digits in the file")


class GameWordsTest(unittest.TestCase):
    def test_the_games_sentences_are_set_like_the_sites_own(self):
        self.assertEqual(
            content.plain("<b>放つ</b>。 状態では、KAY/Oがダウンする。"), "放つ。状態では、KAY/O がダウンする。"
        )
        self.assertEqual(content.plain("在3秒內。 KAY/O會"), "在 3 秒內。KAY/O 會")
        self.assertEqual(content.plain("KAY/O. Fires 3 shots."), "KAY/O. Fires 3 shots.")
        self.assertEqual(content.plain("케이/오가 3초 동안. 다음"), "케이/오가 3초 동안. 다음")
        self.assertEqual(content.plain(None), "")


class GameDataPagesTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app, self.fetch, _ = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")

    def page(self, path: str, status: int = 200) -> str:
        answer = self.client.get(path, environ_base=VISITOR)
        self.assertEqual(answer.status_code, status, path)
        return answer.get_data(as_text=True)

    def seed(self, count: int = FEW + 2) -> None:
        now = self.app.config["VAL_ACTIVITY"].clock()
        self.app.config["VAL_ACTIVITY"].seen(
            [game(n, int(now) - 3600 * (n + 1), won_red=n % 4 != 0) for n in range(count)]
        )

    def test_the_weapon_list_by_kind_without_the_knife(self):
        text = self.page("/weapons")
        self.assertIn("サイドアーム", text)
        self.assertIn("ショットガン", text)
        self.assertIn(f'href="/weapons/{VANDAL}"', text)
        self.assertNotIn(f'href="/weapons/{KNIFE}"', text, "the knife has no numbers")
        self.assertIn("アーマー 150 に体 4 発", text)
        self.assertIn("TTK 308 ms", text)
        self.assertIn("×12", text, "a shotgun says its pellets")
        self.client.set_cookie("lang", "en-GB")
        self.assertIn("Shotguns", self.page("/weapons"))

    def test_a_weapon_page_with_ranges_shots_and_a_comparison(self):
        text = self.page(f"/weapons/{VANDAL}")
        self.assertIn("ヴァンダル", text)
        self.assertIn("2,900", text)
        self.assertIn("9.75", text, "the fire rate as the game has it")
        self.assertIn("0–50 m", text)
        self.assertIn("308 ms", text)
        self.assertIn("×1.25", text, "the zoom")
        self.assertIn(f"/skins?weapon={VANDAL}", text)
        self.assertNotIn('class="gun-vs"', text)
        text = self.page(f"/weapons/{VANDAL}?vs={JUDGE}")
        self.assertIn('class="board plain gun-vs"', text)
        self.assertIn("ジャッジ", text)
        self.assertIn('<td class="better">1,850</td>', text, "the cheaper one is better")
        classic = self.page("/weapons/29a0cfab-485b-f5d5-779a-b59f85e204a8")
        self.assertIn("30–50 m", classic, "every range")
        self.assertIn("セミオート", classic)
        self.page(f"/weapons/{KNIFE}", 404)
        self.page("/weapons/nothing", 404)

    def test_a_loadout_comparison_with_shields_and_ranges(self):
        text = self.page("/weapons/loadouts")
        self.assertIn("ロードアウト比較", text)
        self.assertNotIn("loadout-table", text, "nothing to compare yet")
        answer = self.client.get(f"/weapons/loadouts?a={VANDAL}&aa=50&b={JUDGE}&ba=0", environ_base=VISITOR)
        self.assertEqual(answer.headers.get("X-Robots-Tag"), "noindex")
        text = answer.get_data(as_text=True)
        self.assertIn("loadout-table", text)
        self.assertIn("3,900", text, "vandal 2,900 + heavy 1,000")
        self.assertIn("1,850", text, "the judge with no shields")
        self.assertIn("5 m", text)
        self.assertIn("45 m", text)
        self.assertIn('class="better"', text)
        self.assertIn(f"/weapons/loadouts?a={VANDAL}&amp;b={JUDGE}", self.page(f"/weapons/{VANDAL}?vs={JUDGE}"))
        broken = self.page(f"/weapons/loadouts?a={VANDAL}&aa=x&b=nothing&ba=999")
        self.assertNotIn("loadout-table", broken)
        self.client.set_cookie("lang", "en-GB")
        self.assertIn("Loadout comparison", self.page(f"/weapons/loadouts?a={VANDAL}&b={JUDGE}"))

    def test_a_duel_counts_shots_against_each_side_shields(self):
        rifle = {"cost": 2900, "stats": {"fireRate": 10, "ranges": [[0, 50, 160, 40, 34]]}}
        pistol = {"cost": 0, "stats": {"fireRate": 5, "ranges": [[0, 30, 78, 26, 22], [30, 50, 66, 22, 18.7]]}}
        with self.app.test_request_context():
            self.app.preprocess_request()
            rows = weapons.duel(rifle, 0, pistol, 50)
        self.assertEqual([row["distance"] for row in rows], list(weapons.DISTANCES))
        body = rows[0]["parts"][1]
        self.assertEqual(body["mine"], {"shots": 4, "ms": 300}, "150 health against 40")
        self.assertEqual(body["theirs"], {"shots": 4, "ms": 600}, "100 health against 26")
        self.assertEqual(body["faster"], "mine")
        self.assertEqual(weapons.damage_at(pistol, 35)["body"], 22, "the far band")
        self.assertEqual(weapons.damage_at(pistol, 80)["body"], 22, "past the last band")
        self.assertIsNone(weapons.damage_at({"stats": {}}, 5))

    def test_one_download_of_the_weapons_feeds_both_lists(self):
        self.page("/weapons")
        content = self.app.config["VAL_CONTENT"]
        self.assertTrue(content.weapons("ja"))
        asked = [url for url, _ in self.fetch.asked if "valorant-api.com/v1/weapons" in url]
        self.assertEqual(len(asked), 1, asked)

    def test_the_player_page_links_a_weapon_to_its_page(self):
        text = self.page("/p/Tester/JP1/part")
        self.assertIn(f'href="/weapons/{VANDAL}"', text)

    def test_maps_with_sites_only_and_their_numbers(self):
        text = self.page("/maps")
        self.assertIn(f'href="/maps/{ASCENT}"', text)
        self.assertNotIn(DISTRICT, text, "team deathmatch maps have no sites")
        self.assertNotIn("攻撃側", text, "no numbers before enough matches")
        self.page(f"/maps/{DISTRICT}", 404)
        self.page("/maps/nothing", 404)
        text = self.page(f"/maps/{ASCENT}")
        self.assertIn("集計できる試合がまだ足りません。", text)
        self.assertIn(">ツリー</text>", text, "callouts on the minimap")
        self.assertIn("メインエントランス", text)
        self.seed()
        self.assertIn("攻撃側 65.0%", self.page("/maps"))
        text = self.page(f"/maps/{ASCENT}")
        self.assertIn("65.0%", text)
        self.assertIn('<th scope="row">A</th>', text)
        self.assertIn("プール", self.page("/maps"))
        self.assertIn("<title>アセント · ピック率と勝率 · ", self.page(f"/agents/stats?map={ASCENT}"))

    def test_names_close_together_on_the_map(self):
        """近い所の名前は重ならない高さまで離し、離れている名前と横の位置はそのまま。"""
        near = [("ガレージ", 49.0, 61.6), ("ウィンドウ", 41.6, 63.0), ("リンク", 34.0, 65.0), ("ロング", 57.3, 17.6)]
        labels = [{"name": name, "x": x, "y": y, "kind": "c"} for name, x, y in near]
        maps._apart(labels)
        garage, window, link, far = labels
        self.assertGreaterEqual(window["y"] - garage["y"], maps.LINE - 0.02)
        self.assertGreaterEqual(link["y"] - window["y"], maps.LINE - 0.02)
        self.assertEqual(far["y"], 17.6)
        self.assertEqual([label["x"] for label in labels], [x for _, x, _ in near])
        self.assertLess(max(abs(label["y"] - y) for label, (_, _, y) in zip(labels, near, strict=True)), 2)

    def test_an_agent_page_with_its_numbers_and_comps(self):
        text = self.page(f"/agents/{JETT}")
        self.assertIn("集計できる試合がまだ足りません。", text)
        self.seed()
        text = self.page(f"/agents/{JETT}")
        self.assertIn("50.0%", text, "a pick in every match: half the teams")
        self.assertIn("75.0%", text, "Red won 3 of 4")
        self.assertIn(f'href="/maps/{ASCENT}"', text)
        self.assertIn("アセント", text)
        ranks = "全ランクをまとめた数字は"
        self.assertIn(ranks, text)
        self.assertIn(ranks, self.page("/agents/stats"))
        self.assertIn(ranks, self.page(f"/maps/{ASCENT}"))
        self.assertNotIn(ranks, self.page("/agents/stats?band=ascendant"), "one band is what it is")
        self.assertNotIn(ranks, self.page("/agents/stats?queue=unrated"))
        self.client.set_cookie("lang", "ko")
        self.assertIn("맵별", self.page(f"/agents/{JETT}"))

    def test_the_numbers_for_the_pc_app(self):
        self.seed()
        found = self.client.get("/numbers/maps").get_json()
        self.assertEqual(found["maps"][ASCENT]["atk"][1], 20 * (FEW + 2))
        found = self.client.get(f"/numbers/comps?map={ASCENT}").get_json()
        self.assertEqual(found["comps"][0]["agents"], sorted(COMP))
        found = self.client.get(f"/numbers/agent?agent={JETT}").get_json()
        self.assertEqual(found["picks"], FEW + 2)
        self.assertEqual(self.client.get("/numbers/comps?map=../x").status_code, 404)
        self.assertEqual(self.client.get("/numbers/agent").status_code, 404)
        self.assertEqual(self.client.get("/numbers/maps?queue=deathmatch").status_code, 404)

    def test_the_match_page_shows_the_economy(self):
        text = self.page("/m/ap/aaaaaaaa-0000-4000-8000-000000000001?me=Tester%23JP1")
        self.assertIn('id="eco-title"', text)
        self.assertIn("ピストル", text)
        self.assertIn("味方", text)
        text = self.page("/m/ap/aaaaaaaa-0000-4000-8000-000000000001")
        self.assertIn('class="economy plain-teams"', text, "red and blue without a player")

    def test_the_game_data_pages_light_their_tab(self):
        for path in ("/weapons", "/maps", f"/maps/{ASCENT}", f"/weapons/{VANDAL}"):
            text = self.page(path).replace("\n", "")
            # 広い画面には自分のタブ、狭い画面ではエージェントのタブ（.within は広い画面で印を消す）
            own = "/maps" if "maps" in path else "/weapons"
            self.assertIn(f'<a class="wide" href="{own}" aria-current="page">', text, path)
            self.assertIn('<a href="/agents" aria-current="page" class="within">', text, path)
        self.assertIn('<a href="/tools" aria-current="page">', self.page("/ranks").replace("\n", ""))


class SidesAndCompsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOON + 3600
        self.activity = Activity(Path(folder.name), clock=lambda: self.now)
        self.addCleanup(self.activity.close)

    def test_attack_wins_and_plants_by_site(self):
        self.activity.seen([game(1, NOON), game(2, NOON - 60)])
        found = self.activity.maps()
        self.assertEqual(found["matches"], 2)
        ascent = found["maps"][ASCENT]
        self.assertEqual(ascent["atk"], [26, 40])
        self.assertEqual(ascent["sites"]["A"][0], 14)
        self.assertEqual(ascent["sites"]["B"][0], 12)
        self.assertEqual(self.activity.maps("unrated")["matches"], 0)

    def test_a_match_without_rounds_counts_later_with_them(self):
        bare = game(3, NOON)
        bare.pop("digest")
        self.activity.seen([bare])
        self.assertEqual(self.activity.maps()["matches"], 0)
        self.activity.seen([game(3, NOON)])
        self.assertEqual(self.activity.maps()["matches"], 1, "the same match read again with its rounds")
        short = game(4, NOON, rounds=3)
        self.activity.seen([short])
        self.assertEqual(self.activity.maps()["matches"], 1, "a remake is not a match")

    def test_comps_need_five_agents_and_a_few_games(self):
        self.activity.seen([game(1, NOON, won_red=True)])
        self.assertEqual(self.activity.comps()["comps"], [], f"one game is not a comp (needs {COMPS_MIN})")
        self.activity.seen([game(2, NOON - 60, won_red=False)])
        found = self.activity.comps()
        self.assertEqual(found["teams"], 4)
        listed = {tuple(item["agents"]): item for item in found["comps"]}
        self.assertEqual(listed[tuple(sorted(COMP))]["win"], 50.0)
        self.assertEqual(len(self.activity.comps(agent=JETT)["comps"]), 1)
        self.assertEqual(self.activity.comps(map_id="elsewhere")["comps"], [])
        broken = game(5, NOON)
        broken["players"] = broken["players"][:4] + broken["players"][5:]
        self.activity.seen([broken])
        self.assertEqual(self.activity.comps()["teams"], 5, "a team of four is no comp")

    def test_one_agent_by_map_and_rank_band(self):
        self.activity.seen([game(n, NOON - n * 60, won_red=n != 0) for n in range(4)])
        found = self.activity.agent(JETT)
        self.assertEqual((found["matches"], found["picks"], found["wins"]), (4, 4, 3))
        self.assertEqual(found["maps"][ASCENT], [4, 3, 4])
        self.assertEqual(found["bands"]["plat-diamond"], [4, 3, 4])
        self.assertEqual(self.activity.agent("nobody")["picks"], 0)

    def test_all_ranks_together_follow_how_many_people_are_in_each(self):
        """上のランクの試合ばかり集まっても、「全ランク」のピック率と勝率は人の多い帯の数字に近い。試合の数は見たまま。"""
        low = [game(n, NOON - n * 60, won_red=n % 2 == 0, tier=10) for n in range(4)]
        high = [game(n, NOON - n * 60, tier=22) for n in range(10, 22)]
        for one in high:  # 上のランクだけ、Blue もジェット
            one["players"][5]["agent"] = {"id": JETT}
        self.activity.seen([*low, *high])
        found = self.activity.agents()
        jett = next(item for item in found["agents"] if item["agent"] == JETT)
        self.assertEqual((found["matches"], jett["picks"], jett["wins"]), (16, 28, 14))
        # 人は 66% と 6.6%: アイアン〜ゴールドの 50% が 10/11、アセンダントの 100% が 1/11
        self.assertEqual(jett["pick"], 54.5, "87.5% counted as seen")
        self.assertEqual(found["agents"][0]["agent"], JETT, "by the pick rate")
        one = self.activity.agent(JETT)
        self.assertEqual(
            one["rates"], {"": {"pick": 54.5, "win": jett["win"]}, ASCENT: {"pick": 54.5, "win": jett["win"]}}
        )
        self.assertEqual(self.activity.agents(map_id=ASCENT)["agents"], found["agents"])
        self.assertEqual(self.activity.agents(band_name="ascendant")["agents"][0]["pick"], 100.0)
        # ランク分布が出せれば、その割合で
        self.activity._summary["ranks",] = (self.now, None, {"read": 9, "ap": {"tiers": {10: 1.0, 22: 3.0}}})
        self.assertEqual(self.activity.agents()["agents"][0]["pick"], 87.5)

    def test_a_few_matches_of_a_band_do_not_move_all_ranks(self):
        """1 試合しか無い帯が、そこに人が多いからといって全体の数字を決めない（重みは HEAVIEST まで）。"""
        self.activity.seen([game(n, NOON - n * 60, tier=22) for n in range(1, 40)])
        odd = game(0, NOON, tier=10)
        odd["players"][0]["agent"] = {"id": "55555555-5555-4555-8555-555555555555"}
        self.activity.seen([odd])
        jett = next(item for item in self.activity.agents()["agents"] if item["agent"] == JETT)
        self.assertGreater(jett["pick"], 20)

    def test_unrated_is_counted_as_seen(self):
        self.activity.seen([game(1, NOON, queue="unrated", tier=10), game(2, NOON, queue="unrated", tier=22)])
        self.activity.seen([game(3, NOON, queue="unrated", tier=22, won_red=False)])
        jett = next(item for item in self.activity.agents("unrated")["agents"] if item["agent"] == JETT)
        self.assertEqual((jett["pick"], jett["win"]), (50.0, 66.7))

    def test_attack_wins_follow_the_ranks_too(self):
        """マップの攻撃側の勝率と設置の割合も。"""
        low = [game(n, NOON - n * 60, tier=10) for n in range(2)]
        high = [game(n, NOON - n * 60, tier=22) for n in range(10, 18)]
        for one in high:  # 上のランクでは防衛側が全部取り、A にだけ設置
            for each in one["digest"]["rounds"]:
                each["w"] = "Blue" if each["a"] == "Red" else "Red"
                each["s"] = "A" if each["s"] else ""
        self.activity.seen([*low, *high])
        ascent = self.activity.maps()["maps"][ASCENT]
        self.assertEqual((ascent["matches"], ascent["atk"]), (10, [26, 200]))
        self.assertEqual(ascent["shares"]["atk"], 59.1, "65% x 10/11, and nothing above; 13% counted as seen")
        self.assertEqual(ascent["shares"]["sites"]["B"], [42.0, 100.0])

    def test_broken_site_numbers_are_left_out(self):
        self.activity.seen([game(1, NOON)])
        with self.activity._lock:
            self.activity._connect().execute("UPDATE sides SET sites = ?", (json.dumps({"A": "x", "B": [1]}),))
            self.activity._connect().commit()  # 集計は別の接続で読む
        self.activity._summary.clear()
        self.assertEqual(self.activity.maps()["maps"][ASCENT]["sites"], {})


class SummariesTest(unittest.TestCase):
    """集計は試合が入るたびに捨てない: エージェントのページ 1 枚ごとに 50 万行を読み、本番で 1 分待っても開かなかった
    （2026-12-01）。キューごとに 1 度読み、サイトでは古くなったら裏で作り直す。"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOON + 3600
        self.activity = Activity(Path(folder.name), clock=lambda: self.now)
        self.addCleanup(self.activity.close)
        self.reads = []
        select = self.activity._select

        def counted(query, params):
            self.reads.append(query)
            return select(query, params)

        self.activity._select = counted

    def test_every_agent_page_and_filter_shares_one_read(self):
        self.activity.seen([game(1, NOON), game(2, NOON - 60, won_red=False)])
        first = self.activity.agents()
        reads = len(self.reads)
        self.assertGreater(reads, 0)
        for uuid in {row["agent"] for row in first["agents"]}:
            self.activity.agent(uuid)
            self.activity.comps("competitive", "", uuid)
        self.activity.agents("competitive", "plat-diamond", ASCENT)
        self.activity.comps("competitive", ASCENT)
        self.assertEqual(len(self.reads), reads, "all from the one read of the competitive picks")

    @mock.patch("valtracker.activity.QUICK_SECONDS", 60)
    def test_the_site_answers_from_the_old_numbers_and_rebuilds_behind(self):
        self.activity.behind = True
        self.activity.seen([game(1, NOON)])
        self.assertEqual(self.activity.agents()["matches"], 1)
        self.activity.seen([game(2, NOON - 60)])
        reads = len(self.reads)
        self.assertEqual(self.activity.agents()["matches"], 1, "a new match alone does not make a page read again")
        self.assertEqual(len(self.reads), reads)
        self.now += 61
        self.assertEqual(self.activity.agents()["matches"], 1, "the page does not wait for the new numbers")
        self.activity.wait_rebuilt()
        self.assertEqual(self.activity.agents()["matches"], 2, "rebuilt behind the page")

    def test_the_site_counts_the_slow_pages_behind_at_start(self):
        """再起動のあと、マップ・サーバー・ランク分布を最初に開く人が待たない（2026-12-07: 18〜22 秒）。"""
        self.activity.seen([game(1, NOON)])
        self.activity.behind = True
        self.activity.warm()
        self.activity.wait_rebuilt()
        for key in [("maps", "competitive"), ("picked", "competitive"), ("sticks",), ("ranks",)] + [
            ("servers", region) for region in WARM_REGIONS
        ]:
            self.assertIn(key, self.activity._summary, key)
        reads = len(self.reads)
        self.activity.maps()
        self.activity.servers("ap")
        self.activity.ranks("kr")
        self.activity.yardstick(12)
        self.assertEqual(len(self.reads), reads, "answered from what was counted at start")

    @mock.patch("valtracker.activity.QUICK_SECONDS", -1)
    def test_new_matches_do_not_rebuild_what_takes_long(self):
        """4 分ごとに入る試合のたびに作り直し、VM のディスクの読みの 8 割を占めた（2026-12-25）。"""
        self.activity.behind = True
        self.activity.seen([game(1, NOON)])
        self.activity.agents()
        reads = len(self.reads)
        self.activity.seen([game(2, NOON - 60)])
        self.now += SUMMARY_SECONDS - 1
        self.assertEqual(self.activity.agents()["matches"], 1)
        self.activity.wait_rebuilt()
        self.assertEqual(len(self.reads), reads, "not before its time")
        self.now += 1
        self.activity.agents()
        self.activity.wait_rebuilt()
        self.assertEqual(self.activity.agents()["matches"], 2)

    def test_the_daily_tables_count_the_same_as_the_picks(self):
        """日ごとの表（最初の数え直しと、その後に入った試合）は、ピックの行を直接数えたものと同じ。"""
        before = [game(n, NOON - n * 3 * 3600, won_red=n % 3 != 0) for n in range(1, 9)]
        self.activity.seen(before)
        self.assertFalse(self.activity.rolled())
        self.activity.backfill()
        self.assertTrue(self.activity.rolled())
        self.assertEqual(self.activity._read_rolled("competitive"), self.activity._read_picks("competitive"))
        after = [game(n, NOON + 60 * n, won_red=n % 2 == 0) for n in range(20, 26)]
        after.append(game(30, NOON, queue="unrated"))
        self.activity.seen(after)
        self.activity.seen(after)  # 同じ試合をもう一度読んでも二重に数えない
        for queue in ("competitive", "unrated"):
            rolled, raw = self.activity._read_rolled(queue), self.activity._read_picks(queue)
            self.assertEqual(rolled, raw, queue)
        self.assertGreater(sum(self.activity._read_rolled("competitive")["teams"].values()), 0)

    def test_a_day_not_counted_yet_is_left_to_the_backfill(self):
        """数え直しが途中の日の新しい行は _roll が足さない（あとで数え直しが数える）: 二重にならない。"""
        self.activity.seen([game(1, NOON - 86400 * 3)])
        with self.activity._lock:
            db = self.activity._connect()
            db.execute("INSERT OR REPLACE INTO facts VALUES ('rolled', ?)", ((NOON - 86400 * 3) // 86400,))
            db.commit()
        self.activity.seen([game(2, NOON)])  # まだ数え直していない日
        self.activity.backfill()
        self.assertEqual(
            self.activity._read_rolled("competitive")["games"], self.activity._read_picks("competitive")["games"]
        )

    def test_servers_shift_quarter_hours_to_the_visitors_clock(self):
        self.activity.seen([game(n, NOON + 45 * 60 - n * 7200) for n in range(1, 4)])
        reads = len(self.reads)
        tokyo, india = self.activity.servers("ap", 9), self.activity.servers("ap", 5.5)
        self.assertEqual(len(self.reads), reads + 3, "one read for every time zone")
        hours = lambda found: [h for h, share in enumerate(found["servers"][0]["hours"]) if share]
        utc = sorted(int((NOON + 45 * 60 - n * 7200) / 3600) % 24 for n in range(1, 4))
        self.assertEqual(hours(tokyo), sorted((h + 9) % 24 for h in utc))
        # 12:45 UTC + 5:30 = 18:15
        self.assertEqual(
            hours(india), sorted(int(((NOON + 45 * 60 - n * 7200) / 3600 + 5.5) % 24) for n in range(1, 4))
        )


if __name__ == "__main__":
    unittest.main()
