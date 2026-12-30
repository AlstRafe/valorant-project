"""ツール: ランキング、サーバーステータス、クロスヘアコード、ストア。"""

import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from helpers import fixture, make_app

from valtracker import crosshair
from valtracker.henrik import from_first_place

VISITOR = {"homepage.visitor": True}


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app, self.fetch, self.folder = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")

    def test_the_numbers_for_the_pc_app(self):
        """サイトが集計したもの（JSON）: アプリ自身のファイルには持ち主の試合しか無い。"""
        ranks = self.client.get("/numbers/ranks?region=ap")
        self.assertEqual(ranks.get_json(), {"lines": 0, "tiers": {}, "read": 0})
        self.assertIn("max-age=600", ranks.headers["Cache-Control"])
        self.assertEqual(self.client.get("/numbers/yardstick?tier=16").get_json(), [{}, 0, ""])
        self.assertEqual(self.client.get("/numbers/agents?queue=competitive").get_json()["matches"], 0)
        self.assertIn("servers", self.client.get("/numbers/servers?region=ap&offset=9").get_json())
        for path in ("/numbers/ranks?region=moon", "/numbers/agents?queue=x", "/numbers/agents?band=x", "/numbers/x"):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def page(self, path: str, status: int = 200, **kwargs) -> str:
        answer = self.client.get(path, **kwargs)
        self.assertEqual(answer.status_code, status, path)
        return answer.get_data(as_text=True)

    def test_the_playstyle_quiz_and_where_its_result_points(self):
        text = self.page("/survey", environ_base=VISITOR)
        self.assertIn("survey-data.js", text)
        self.assertIn('data-summary=""', text)  # 単独で動くとき、全サイトのまとめは無い
        self.assertIn('data-summary="/survey"', self.page("/survey", environ_overrides={"SCRIPT_NAME": "/val"}))
        data = Path(self.app.static_folder, "js", "survey-data.js").read_text(encoding="utf-8")
        addresses = set(re.findall(r'href: "([^"]+)"', data))
        self.assertGreater(len(addresses), 5)
        for path in addresses:
            self.page(path, environ_base=VISITOR)

    def test_tools_page_leads_to_each(self):
        text = self.page("/tools", environ_base=VISITOR)
        for path in ("/crosshair", "/status", "/leaderboard", "/shop"):
            self.assertIn(f'href="{path}"', text)
        self.assertNotIn('href="/settings"', text)

    def test_tools_by_kind(self):
        text = self.page("/tools", environ_base=VISITOR)
        headings = re.findall(r'<h2 id="tools-\d">([^<]+)</h2>', text)
        self.assertEqual(headings, ["試合の前に", "プレイヤーとランク", "ニュースと大会", "スキンとストア"])
        self.assertIn('href="/agents/stats"', text, "the pick and win rates are a tool too")
        self.assertNotIn("マイアカウント", text)
        self.assertIn('<h2 id="tools-me">マイアカウント</h2>', self.page("/tools"))

    # -- ランキング ----------------------------------------------------------------------------------

    def test_leaderboard_comes_later_then_at_once(self):
        text = self.page("/leaderboard")
        self.assertIn('data-load="/leaderboard/part?region=ap"', text, "Japanese visitors start in Asia Pacific")
        self.assertEqual(self.fetch.henrik_calls(), [])
        part = self.page("/leaderboard/part?region=ap")
        self.assertIn("/v3/leaderboard/ap/pc?size=50&start_index=0", self.fetch.henrik_calls()[0])
        self.assertIn('href="/p/TopFrag/JP1"', part)
        self.assertIn("1,234", part)
        self.assertIn("非公開のプレイヤー", part)
        self.assertIn("620 RR から", part, "Radiant's threshold")
        self.assertIn("· 1 位から", part)
        self.assertIn("501 位から", part, "Immortal 3 starts after the Radiants")
        self.assertIn('href="/leaderboard?region=ap&amp;page=11"', part, "and leads to the page where it starts")
        text = self.page("/leaderboard")
        self.assertNotIn("data-load", text, "kept: shown at once")
        self.assertIn("TopFrag", text)

    def test_the_first_place_of_a_rank_is_the_same_however_it_is_counted(self):
        """Riot と HenrikDev は 1 から、前の HenrikDev は 0 から数えた（レディアントが「2 位から」だった。2026-12-26）。"""
        for first in (0, 1):
            found = from_first_place([{"tier": 26, "from": 500 + first}, {"tier": 27, "from": first}])
            self.assertEqual({item["tier"]: item["from"] for item in found}, {27: 1, 26: 501})
        self.assertEqual(from_first_place([]), [])

    def test_leaderboard_region_by_language(self):
        self.client.set_cookie("lang", "ko")
        self.assertIn('data-load="/leaderboard/part?region=kr"', self.page("/leaderboard"))
        self.assertIn("리더보드", self.page("/leaderboard"))
        self.assertIn('data-load="/leaderboard/part?region=eu"', self.page("/leaderboard?region=eu"))
        self.assertIn('data-load="/leaderboard/part?region=kr"', self.page("/leaderboard?region=xx"))

    def test_leaderboard_pages(self):
        self.page("/leaderboard/part?region=na&page=3")
        self.assertIn("/v3/leaderboard/na/pc?size=50&start_index=100", self.fetch.henrik_calls()[0])
        self.page("/leaderboard/part?region=na&page=999")
        self.assertIn("start_index=9950", self.fetch.henrik_calls()[1], "at most 200 pages")
        self.page("/leaderboard/part?page=x")

    def link_riot(self):
        page = self.client.get("/settings").get_data(as_text=True)
        token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        self.client.post("/settings", data={"csrf": token, "do": "riot", "riot": "ssid-1"})

    def pd_boards(self) -> list[str]:
        return [url for _, url, _, _ in self.app.riot.asked if "/mmr/v1/leaderboards/" in url]

    def test_leaderboard_from_riot_first(self):
        self.link_riot()
        part = self.page("/leaderboard/part?region=ap", environ_base=VISITOR)
        (asked,) = self.pd_boards()
        self.assertEqual(
            asked,
            "https://pd.ap.a.pvp.net/mmr/v1/leaderboards/affinity/ap/queue/competitive/season/"
            "aaaa0000-0000-4000-8000-000000000003?startIndex=0&size=50",
            "the act being played, from the game's own server",
        )
        self.assertEqual(self.fetch.henrik_calls(), [], "HenrikDev is not asked")
        self.assertIn('data-source="riot"', part)
        self.assertIn('href="/p/RiotTop/AP1"', part)
        self.assertIn("1,301", part)
        self.assertIn("Riot 公式データ", part)
        self.assertIn("650 RR から", part, "Radiant's RR, from Riot's tiers")
        self.assertIn("· 1 位から", part)
        self.assertIn("501 位から", part, "Immortal 3 from the 501st")
        self.assertNotIn("<small>0 RR から", part, "Immortal 1 has no place of its own on the list")
        # 名前を隠しているプレイヤー: 順位・ランク・RR・勝利数だけ
        self.assertIn("1,250", part)
        self.assertNotIn("Hidden Name", part)
        self.assertNotIn("XX1", part)
        self.assertIn("非公開", part)
        # しばらく保持: ページはすぐ出て、2 回目の呼び出しは無い
        self.assertNotIn("data-load=", self.page("/leaderboard?region=ap", environ_base=VISITOR))
        self.assertEqual(len(self.pd_boards()), 1)
        # 韓国のランキングは韓国のサーバーにある
        self.page("/leaderboard/part?region=kr&page=2", environ_base=VISITOR)
        self.assertIn("https://pd.kr.a.pvp.net/mmr/v1/leaderboards/affinity/kr/", self.pd_boards()[-1])
        self.assertIn("startIndex=50&size=50", self.pd_boards()[-1])

    def test_leaderboard_from_henrikdev_when_riot_fails(self):
        self.link_riot()
        self.app.riot.broken.add("leaderboard")
        part = self.page("/leaderboard/part?region=ap", environ_base=VISITOR)
        self.assertIn('data-source="henrik"', part)
        self.assertIn("TopFrag", part)
        self.assertNotIn("Riot から直接", part)
        self.assertIn("/v3/leaderboard/ap/pc?size=50&start_index=0&page=1", self.fetch.henrik_calls()[0])
        # リージョンはしばらく休む: 訪問のたびに Riot に聞かない
        self.page("/leaderboard/part?region=ap&page=2", environ_base=VISITOR)
        self.assertEqual(len(self.pd_boards()), 1)

    def test_find_a_player_on_the_leaderboard(self):
        text = self.page("/leaderboard?region=ap&q=TopFrag%23JP1", environ_base=VISITOR)
        self.assertIn('value="TopFrag#JP1"', text)
        self.assertIn('data-load="/leaderboard/part?region=ap&amp;q=TopFrag%23JP1"', text)
        self.assertIn('href="/leaderboard?region=kr&amp;q=TopFrag%23JP1"', text, "other regions look for them too")
        part = self.page("/leaderboard/part?region=ap&q=TopFrag%23JP1", environ_base=VISITOR)
        self.assertIn("&name=TopFrag&tag=JP1", self.fetch.henrik_calls()[-1])
        self.assertIn('href="/p/TopFrag/JP1"', part)
        self.assertNotIn("Second Best", part, "only who was looked for")
        self.assertNotIn('class="thresholds"', part)
        self.assertIn("ランキング全体に戻る", part)
        self.assertNotIn('rel="next"', part)
        # Riot 公式: 名前で頼み、タグはこちらで確かめる
        self.link_riot()
        part = self.page("/leaderboard/part?region=ap&q=riottop%23ap1", environ_base=VISITOR)
        self.assertIn("&query=riottop", self.pd_boards()[-1])
        self.assertIn('href="/p/RiotTop/AP1"', part)
        self.assertNotIn("RiotTopper", part, "a name that only starts so is someone else")
        self.assertIn(
            'href="/p/RiotTop/AP1"', self.page("/leaderboard/part?region=ap&q=riottop＃ＡＰ１", environ_base=VISITOR)
        )
        # 名前だけ: そう始まる人もみな
        part = self.page("/leaderboard/part?region=ap&q=riott", environ_base=VISITOR)
        self.assertIn('href="/p/RiotTop/AP1"', part)
        self.assertIn('href="/p/RiotTopper/AP2"', part)
        self.assertNotIn("1,250", part, "nor does Riot's answer to a name give a hidden player away")
        # 隠している名前では見つからない
        part = self.page("/leaderboard/part?region=ap&q=Hidden%20Name%23XX1", environ_base=VISITOR)
        self.assertNotIn("1,250", part)
        self.assertIn("非公開のプレイヤーは名前で検索できません", part)
        # Riot ID ではない
        part = self.page("/leaderboard/part?region=ap&q=%23%23", 400, environ_base=VISITOR)
        self.assertIn("「名前#タグ」の形式で入力してください。", part)

    def test_a_name_nobody_has_leaves_the_leaderboard_alone(self):
        self.link_riot()
        for self.app.riot.nobody, name in (("null", "zzzzqq"), ("404", "zzzzqqq")):
            part = self.page(f"/leaderboard/part?region=ap&q={name}", environ_base=VISITOR)
            self.assertIn(f"「{name}」はこの地域のランキングにいません。", part)
            self.assertIn('data-source="riot"', self.page("/leaderboard/part?region=ap", environ_base=VISITOR))
        self.assertEqual(self.fetch.henrik_calls(), [], "HenrikDev is not asked")
        # Riot が検索だけ答えない: その名前だけを休む。HenrikDev はタグが無いと探せない（HTTP 400）
        self.app.riot.broken.add("leaderboard search")
        for _ in range(2):
            part = self.page("/leaderboard/part?region=ap&q=riottop", 400, environ_base=VISITOR)
            self.assertIn("タグも入力してください。例: riottop#JP1", part)
        self.assertEqual(sum("query=riottop" in url for url in self.pd_boards()), 1)
        self.assertEqual(self.fetch.henrik_calls(), [])
        self.assertIn('data-source="riot"', self.page("/leaderboard/part?region=ap", environ_base=VISITOR))
        self.assertIn("TopFrag", self.page("/leaderboard/part?region=ap&q=TopFrag%23JP1", environ_base=VISITOR))

    def test_leaderboard_without_a_key(self):
        self.app.config["VAL_SETTINGS"].save(henrik_key="")
        text = self.page("/leaderboard", 503, environ_base=VISITOR)
        self.assertIn("準備中", text)

    # -- サーバーステータス ------------------------------------------------------------------------

    def test_status_in_the_visitors_language(self):
        text = self.page("/status")
        self.assertIn("定期メンテナンス", text)
        self.assertIn("メンテナンスのためサーバーを停止しています。", text, "the latest update")
        self.assertIn("実施中", text)
        self.assertNotIn("Console sign-in issue", text, "a console-only notice is not the PC game's")
        self.client.set_cookie("lang", "ko")
        self.assertIn("Scheduled maintenance", self.page("/status?region=ap"), "English when Riot wrote no Korean")

    def test_top_page_notice(self):
        self.assertIn('data-load="/status/notice"', self.page("/"))
        notice = self.page("/status/notice")
        self.assertIn('href="/status?region=ap"', notice)
        self.assertIn("定期メンテナンス", notice)
        app, _, _ = make_app(key="")
        self.addCleanup(app._test_folder.cleanup)
        notice = app.test_client().get("/status/notice").get_data(as_text=True)
        self.assertIn("定期メンテナンス", notice, "Riot's own file needs no HenrikDev key")
        self.assertFalse(any("/valorant/v1/status/" in url for url, _ in self.fetch.asked))

    def test_top_page_holds_the_notice_it_knows(self):
        """差し込むだけだと、障害の間ずっと、開くたびに検索の欄が 1 段下がった。"""
        self.assertRegex(self.page("/"), r'<div class="notice-box" data-load="[^"]+" data-quiet hidden></div>')
        self.page("/status/notice")
        text = self.page("/")
        self.assertRegex(text, r'<div class="notice-box"><a class="notice-line" href="/status\?region=ap">')
        self.assertIn("定期メンテナンス", text)
        self.assertNotIn('data-load="/status/notice"', text, "read a moment ago: no need to ask again")
        web = self.app.config["VAL_RIOT_WEB"]
        web.cache.drop(("status", "ap"))  # 5 分たった: 前のものを出して、聞き直す
        asked = len(self.fetch.asked)
        text = self.page("/")
        self.assertRegex(text, r'<div class="notice-box" data-load="/status/notice" data-quiet><a class="notice-line"')
        self.assertEqual(len(self.fetch.asked), asked, "the top page waits for nothing")
        web.cache.clear()  # 1 時間たった
        self.assertNotIn("定期メンテナンス", self.page("/"))

    def test_status_from_henrikdev_when_riot_does_not_answer(self):
        self.fetch.riot_web_status = 503
        self.assertIn("定期メンテナンス", self.page("/status"))
        self.assertTrue(any("/valorant/v1/status/ap" in url for url, _ in self.fetch.asked))
        self.fetch.henrik_status = 503
        self.assertIn('class="problem"', self.page("/status?region=eu", 503))
        self.assertEqual(self.page("/status/notice?region=eu").strip(), "", "nothing to say when neither answers")

    def test_no_notices(self):
        found = {"maintenances": [], "incidents": []}
        with mock.patch.object(self.app.config["VAL_RIOT_WEB"], "status", return_value=found):
            self.assertIn("メンテナンス・障害ともにありません", self.page("/status?region=eu"))
            self.assertEqual(self.page("/status/notice").strip(), "")

    # -- クロスヘア ----------------------------------------------------------------------------------

    def test_crosshair_code(self):
        text = self.page("/crosshair?code=0;P;c;5;h;0;0l;4;0o;2;0a;1;1b;0")
        self.assertIn('fill="#00ffff"', text, "cyan")
        self.assertIn("シアン", text)
        self.assertIn('data-copy="0;P;c;5;h;0;0l;4;0o;2;0a;1;1b;0"', text)
        self.assertNotIn('style="', text)
        self.assertIn('id="xh-save" data-code="0;P;c;5;h;0;0l;4;0o;2;0a;1;1b;0"', text, "the one shown can be kept")
        self.assertIn('data-copy="http://localhost/crosshair?code=0;P;c;5;h;0', text, "and its link sent")
        self.assertIn('id="xh-saved"', text)

    def form(self, code: str, **changed) -> dict:
        """作る欄のフォームが送るもの: いまのコードの値（チェックボックスはオンのものだけ）に ``changed``。"""
        primary = crosshair.parse(code or "0")["primary"]
        sent = {"edit": "1", "code": code, "u": "#ffffff"}
        for key, (kind, _, _) in crosshair.EDIT.items():
            if kind != "bool":
                sent[key] = str(primary[key])
            elif int(primary[key]):
                sent[key] = "1"
        for key, value in changed.items():
            if value is None:
                sent.pop(key, None)
            else:
                sent[key] = value
        return sent

    def test_make_a_crosshair(self):
        """作る欄: 値を変えると、そのコードのページへ（共有・保存できるアドレス）。"""
        code = "0;P;c;5;h;0;0l;4;0o;2;0a;1;1b;0"
        text = self.page("/crosshair?code=" + code)
        self.assertIn('id="make"', text)
        self.assertIn('<input id="mk-0l" name="0l" type="range" min="0" max="20" step="1" value="4">', text)
        self.assertIn('<input name="h" type="checkbox" value="1">', text, "outlines off in this code")
        answer = self.client.get("/crosshair", query_string=self.form(code, **{"0l": "12", "d": "1"}))
        self.assertEqual(answer.status_code, 303)
        made = re.search(r"code=([^#&]+)", answer.headers["Location"]).group(1)
        self.assertEqual(made, "0;P;c;5;h;0;d;1;0l;12;0o;2;0a;1;1b;0", "only what differs from the game's default")
        self.assertTrue(answer.headers["Location"].endswith("#make"))
        self.assertIn('value="12"', self.page("/crosshair?code=" + made))
        # 何も変えなければ同じ見た目のコード
        same = self.client.get("/crosshair", query_string=self.form(code)).headers["Location"]
        self.assertEqual(crosshair.parse(re.search(r"code=([^#&]+)", same).group(1)), crosshair.parse(code))

    def test_make_keeps_the_rest_of_the_code(self):
        """ADS・スコープ・全般の区切りと、知らないキーは残す。範囲の外は端に、読めない数は元のまま。"""
        code = "0;s;1;P;c;5;zz;9;A;c;1;S;b;1;c;0;s;0.481"
        asked = self.form(code, c="8", u="#12abef", z="99", a="lots", **{"1b": None})
        made = crosshair.edit(code, asked)
        self.assertTrue(made.startswith("0;s;1;P;c;8;u;12ABEFFF;"), made)
        self.assertTrue(made.endswith(";A;c;1;S;b;1;c;0;s;0.481"), made)
        found = crosshair.parse(made)
        self.assertEqual(found["primary"]["z"], 6, "the game's largest dot")
        self.assertEqual(found["primary"]["a"], 1.0, "unreadable: kept")
        self.assertEqual(found["primary"]["zz"], 9)
        self.assertEqual(found["primary"]["1b"], 0)
        self.assertEqual(crosshair.colour(found["primary"]), "#12abef")
        self.assertEqual(
            crosshair.edit("not a code", {"c": "nan", "0b": "1"}),
            crosshair.edit("0", {"c": "nan", "0b": "1"}),
            "an unreadable code starts from the game's default",
        )
        self.assertEqual(
            crosshair.parse(crosshair.edit("", {"c": "8", "0b": "1"}))["primary"]["c"], 0, "no colour: white"
        )

    def test_bad_crosshair_code(self):
        text = self.page("/crosshair?code=hello%20world", 400)
        self.assertIn("クロスヘアコードとして読み取れません", text)
        self.assertNotIn('id="xh-save"', text, "nothing to keep")
        self.assertIn('id="xh-saved"', self.page("/crosshair"), "the ones kept are listed on every visit")

    def test_parse(self):
        found = crosshair.parse("0;s;1;P;c;8;u;FF8800FF;h;0;d;1;z;3;0l;0;1b;0;zz;9;A;c;1;S;c;0;d;1")
        self.assertEqual(crosshair.colour(found["primary"]), "#ff8800")
        self.assertEqual(found["unknown"], ["P:zz"])
        self.assertIsNotNone(found["ads"], "an A section: the ADS crosshair is its own")
        self.assertEqual(crosshair.colour(found["ads"]), "#00ff00")
        self.assertEqual(crosshair.colour(found["sniper"]), "#ffffff")
        boxes = crosshair.shapes(found["primary"])
        self.assertEqual(len(boxes), 1, "only the dot: no outlines, no lines")
        self.assertEqual((boxes[0]["w"], boxes[0]["h"]), (3, 3))
        self.assertIsNone(crosshair.parse("0;P;c"), "a key without its value")
        self.assertIsNone(crosshair.parse("<script>"))
        self.assertIsNone(crosshair.parse("P;c;1"), "no version")
        default = crosshair.parse("0")
        self.assertIsNone(default["ads"])
        self.assertEqual(len(crosshair.shapes(default["primary"])), 16, "8 lines and their outlines")

    def test_what_makes_a_crosshair_move_is_known(self):
        """移動・射撃エラーはゲーム自身の設定で、サイトが知らない設定ではない。"""
        found = crosshair.parse("0;P;h;0;f;0;m;1;0l;4;0o;2;0a;1;0m;1;0f;0;0s;0.5;0e;2;1m;0;1f;0;1s;1;1e;1;s;0")
        self.assertEqual(found["unknown"], [])
        about = crosshair.describe(found["primary"])
        self.assertEqual((about["inner"]["moving"], about["inner"]["firing"]), (True, False))
        self.assertEqual((about["outer"]["moving"], about["outer"]["firing"]), (False, False))
        self.assertFalse(about["fade"])
        rest = crosshair.describe(crosshair.parse("0")["primary"])
        self.assertEqual((rest["inner"]["moving"], rest["inner"]["firing"]), (False, True), "the game's default")
        self.assertEqual((rest["outer"]["moving"], rest["outer"]["firing"]), (True, True))
        self.assertEqual(
            len(crosshair.shapes(found["primary"])), 8, "drawn at rest: 4 inner and 4 outer lines, no outlines"
        )
        text = self.page("/crosshair?code=0;P;c;5;h;0;0l;4;0o;2;0a;1;0f;0;1b;0")
        self.assertIn("射撃エラー オフ", text)
        self.assertNotIn("まだ知らない設定", text)
        self.assertIn("静止・非射撃時の見た目", text)

    def test_presets_read_back(self):
        for name, settings in crosshair.PRESETS.items():
            with self.subTest(name=name):
                code = crosshair.code(crosshair.PRIMARY | settings)
                self.assertEqual(crosshair.parse(code)["primary"], crosshair.PRIMARY | settings)

    # -- ストア --------------------------------------------------------------------------------------

    def test_featured_for_everyone(self):
        text = self.page("/shop", environ_base=VISITOR)
        self.assertIn("プライム", text, "the bundle's name from valorant-api.com")
        self.assertIn("プライム ヴァンダル", text, "a skin in the visitor's language")
        self.assertIn("New Spray", text, "HenrikDev's name when valorant-api.com has none yet")
        self.assertIn("2,000", text)
        self.assertIn("<s>1,775</s>", text, "the price before the discount")
        self.assertIn("取り消し線は 1 つずつ買うときのもの", text)
        self.assertIn("残り 5 日", text)
        self.assertRegex(text, r'data-until="\d+"')
        self.assertNotIn("今日のスキン", text)
        self.assertNotIn('href="/collection"', text)

    def test_what_comes_free_with_the_bundle_still_has_its_price(self):
        """まとめて買うとナイフは 0 VP: 値段が何も出ず、いくらの物か分からなかった（2026-12-26）。"""
        answer = json.loads(fixture("henrik_featured.json"))
        answer["data"][0]["items"][0]["discounted_price"] = 0
        with mock.patch("helpers.fixture", return_value=json.dumps(answer).encode()):
            bundles = self.app.config["VAL_HENRIK"].featured()
        self.assertEqual((bundles[0]["items"][0]["price"], bundles[0]["items"][0]["base"]), (0, 1775))
        text = self.page("/shop", environ_base=VISITOR)
        self.assertIn("<s>1,775</s> <strong>0</strong>", text)
        self.assertNotIn("1 つずつは買えない", text)

    def test_a_bundle_sold_only_as_a_whole(self):
        answer = json.loads(fixture("henrik_featured.json"))
        answer["data"][0]["whole_sale_only"] = True
        with mock.patch("helpers.fixture", return_value=json.dumps(answer).encode()):
            self.app.config["VAL_HENRIK"].featured()
        text = self.page("/shop", environ_base=VISITOR)
        self.assertIn("1 つずつは買えないバンドルです。", text)
        self.assertNotIn("取り消し線は 1 つずつ", text)

    def test_owner_before_linking(self):
        text = self.page("/shop")
        self.assertIn("Riot アカウントが未連携です", text)
        self.assertIn("注目のバンドル", text, "the featured bundles, as everyone sees them")

    def test_owner_store(self):
        page = self.page("/settings")
        token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        self.client.post("/settings", data={"csrf": token, "do": "riot", "riot": "ssid-1"})
        text = self.page("/shop")
        posted = [(method, url) for method, url, _, _ in self.app.riot.asked if "/storefront/" in url]
        self.assertEqual(posted[0][0], "POST")
        self.assertIn("Owner さんの今日のスキン", text)
        self.assertIn("レイヴァー ナイフ", text)
        self.assertIn("3,550", text)
        self.assertIn("残り 5 時間 3 分", text)
        self.assertIn("ナイトマーケット", text)
        self.assertIn("−40%", text)
        self.assertIn("<s>1,775</s> <strong>1,065</strong>", text)
        self.assertIn("1,900", text, "the bundle's price")
        self.assertIn("ルーキー", text, "a title among the accessories")
        self.assertIn("4,000", text)
        self.assertIn("所持", text, "what is owned is marked")
        self.assertNotIn("注目のバンドル", text, "the owner's own bundles instead")
        self.assertIn("1,250", text, "the wallet")


if __name__ == "__main__":
    unittest.main()
