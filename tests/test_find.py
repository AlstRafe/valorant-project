"""名前で探す（find.py）: 4 言語のどの名前でも当たり、訪問者の言語で出す。検索欄、全サイトの検索、PC アプリのパレットが使う。"""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from helpers import FakeFetch, make_app

from valtracker import find, i18n
from valtracker.content import Content
from valtracker.hosting import site

JETT = "/agents/11111111-1111-4111-8111-111111111111"
VANDAL = "/weapons/9c82e19d-4575-0200-1a81-3eacf00cf872"
#: フィクスチャは日本語だけ: 頼まれた言語の名前に置き換える。
SAID = {
    "en-US": {
        "ジェット": "Jett",
        "ソーヴァ": "Sova",
        "デュエリスト": "Duelist",
        "イニシエーター": "Initiator",
        "アセント": "Ascent",
        "プライム": "Prime",
        "レイヴァー": "Reaver",
        "ヴァンダル": "Vandal",
        "クラシック": "Classic",
        "ジャッジ": "Judge",
    },
    "ko-KR": {"ジェット": "제트", "ヴァンダル": "밴달", "アセント": "어센트"},
    "zh-TW": {"ジェット": "婕提", "ヴァンダル": "暴徒", "アセント": "義境空島"},
}


class Languages(FakeFetch):
    def _answer(self, url, headers):
        status, body = super()._answer(url, headers)
        for code, names in SAID.items():
            if status == 200 and url.endswith(f"language={code}"):
                # json.dumps の \\uXXXX のままだと置き換えられない
                text = json.dumps(json.loads(body), ensure_ascii=False)
                for name, said in names.items():
                    text = text.replace(name, said)
                return status, text.encode()
        return status, body


class FinderTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now, self.fetch = 1_000_000.0, Languages()
        self.content = Content(Path(folder.name), self.fetch, lambda: self.now)
        self.finder = find.Finder(self.content, lambda: self.now)

    def paths(self, words: str, lang: str = "ja") -> list[str]:
        return [path for _, path, _ in self.finder.search(words, lang)]

    def wait(self) -> None:
        """裏の作り直しが終わるまで。"""
        for thread in threading.enumerate():
            if thread.name == "find":
                thread.join(5)

    def test_a_name_in_any_language_is_said_in_the_visitors(self):
        for words in ("ジェット", "じぇっと", "ｼﾞｪｯﾄ", "Jett", "JETT", "제트", "婕提"):
            for lang, title, note in (
                ("ja", "ジェット", "Jett · デュエリスト"),
                ("ko", "제트", "Jett · デュエリスト"),
                ("en-GB", "Jett", "Duelist"),
            ):
                with self.subTest(words=words, lang=lang):
                    self.assertEqual(self.finder.search(words, lang)[0], (title, JETT, note))

    def test_every_kind(self):
        for words, path in {
            "感度": "/sensitivity",
            "sens": "/sensitivity",
            "レティクル": "/crosshair",
            "アセント": "/maps/7eaecc1b-4337-bbf6-6ab9-04b8f06b3319",
            "バンダル": VANDAL,  # ゲームでは「ヴァンダル」
            "duelist": "/agents?role=dbe8757e-9e92-4ed4-b39f-9dfc589691d4",
            "プライムヴァンダル": "/skins/aa000000-0000-4000-8000-000000000001",  # 間を空けない書き方
            "vandal prime": "/skins/aa000000-0000-4000-8000-000000000001",
        }.items():
            with self.subTest(words=words):
                self.assertEqual(self.paths(words)[0], path)
        self.assertEqual(self.paths("ディストリクト"), [], "a map without a page of its own")
        self.assertEqual(self.paths("スタンダード"), [], "the weapon's own look is no skin")

    def test_the_best_match_comes_first(self):
        self.assertEqual(self.paths("ヴァンダル")[0], VANDAL, "the weapon before its skins")
        self.assertEqual(self.paths("ett"), [], "only from the start of a word")
        self.assertEqual(self.paths("j"), [], "one letter is no question")
        self.assertEqual(self.paths(""), [])

    def test_a_word_inside_another_is_last(self):
        row = find._row(find.ABILITY, "/a", {"ja": "ブレイズ"}, {"ja": "フェニックス"})
        self.assertEqual(find._fit(row, find.folded("レイズ")), 0)
        row = find._row(find.ABILITY, "/a", {"ja": "ブラストパック"}, {"ja": "レイズ · アビリティ"})
        self.assertEqual(find._fit(row, find.folded("レイズ")), 1)

    def test_lists_of_other_languages_do_not_stay_in_memory(self):
        self.content.weapons("ja")  # 訪問者が開いた言語
        self.finder.rows()
        self.assertEqual({code for kind, code in self.content._memory if kind == "weapons"}, {"ja-JP"})

    def test_made_again_behind_the_visitor(self):
        self.assertIn(JETT, self.paths("jett"))
        asked = len(self.fetch.asked)
        self.now += find.KEEP - 1
        self.assertIn(JETT, self.paths("jett"))
        self.assertEqual(len(self.fetch.asked), asked, "kept")
        # 1 日あと、valorant-api.com が答えず、保存した一覧も消えていた: 前のもので答え続ける
        self.now += 86_400
        self.fetch.fail = 503
        self.content._memory.clear()
        for file in self.content.folder.iterdir():
            file.unlink()
        self.assertIn(JETT, self.paths("jett"))
        self.wait()
        self.assertIn(JETT, self.paths("jett"))
        self.assertGreater(len(self.fetch.asked), asked)
        # 戻ったら、早めに（RETRY）読み直す
        self.fetch.fail = None
        self.now += 600
        self.paths("jett")
        self.wait()
        self.assertEqual(self.finder._made[0], self.now)

    def test_pages_are_found_before_the_games_names(self):
        self.fetch.fail = 503
        self.assertEqual(self.paths("クロスヘア"), ["/crosshair"])
        self.assertEqual(self.paths("jett"), [])

    def test_a_slow_start_answers_with_the_pages(self):
        held = threading.Event()
        self.addCleanup(self.wait)
        self.addCleanup(held.set)
        answer = self.fetch.__call__
        slow = Content(self.content.folder, lambda url, headers: held.wait(5) and answer(url, headers))
        finder = find.Finder(slow)
        with mock.patch.object(find, "PATIENCE", 0.01):
            self.assertEqual([path for _, path, _ in finder.search("agents", "en-GB")][:1], ["/agents"])
        self.assertFalse(finder.ready)
        held.set()
        self.wait()
        self.assertTrue(finder.ready)
        self.assertEqual(finder.search("jett", "ja")[0][1], JETT)


class PagesTest(unittest.TestCase):
    def setUp(self):
        self.app, self.fetch, _ = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()

    def get(self, path: str, lang: str = "ja", **query):
        self.client.set_cookie("lang", lang)
        return self.client.get(path, query_string=query, environ_base={"homepage.visitor": True})

    def test_every_page_in_the_list_opens(self):
        for name, path, note, _ in find.PAGES:
            with self.subTest(path=path):
                self.assertEqual(self.get(path).status_code, 200)
            for lang in ("ko", "en-GB", "zh-TW"):
                for text in filter(None, (name, note)):
                    self.assertIn(lang, i18n.TEXTS[text], text)

    def test_the_search_box(self):
        answer = self.get("/search", q="ジェット")
        self.assertEqual(answer.status_code, 200)
        text = answer.get_data(as_text=True)
        self.assertIn("「ジェット」のページ", text)
        self.assertIn(f'<a href="{JETT}"><b>ジェット</b>', text)
        # プレイヤーのつもりだったときの案内も（エラーではないので role="alert" は付けない）
        self.assertIn("プレイヤーを探すとき: タグも入力してください。例: ジェット#JP1", text)
        self.assertNotIn('role="alert"', text)
        self.assertIn("Pages for &#39;ジェット&#39;", self.get("/search", "en-GB", q="ジェット").get_data(as_text=True))

    def test_under_a_mount(self):
        app, _, _ = make_app(mount="/val")
        self.addCleanup(app._test_folder.cleanup)
        query = {"q": "ジェット"}
        answer = app.test_client().get("/find.json", query_string=query, environ_overrides={"SCRIPT_NAME": "/val"})
        self.assertEqual(answer.get_json()["found"][0][1], "/val" + JETT)

    def test_the_palette(self):
        answer = self.get("/find.json", q="ジェット").get_json()
        self.assertEqual(answer["found"][0][:2], ["ジェット", JETT])
        self.assertTrue(answer["ready"])
        self.assertEqual(self.get("/find.json").get_json()["found"], [])


class HostTest(unittest.TestCase):
    def test_the_search_over_all_sites(self):
        with mock.patch.object(find.Finder, "warm") as warm:
            made = site(mount="/val")
        warm.assert_called_once()
        with mock.patch.object(find.Finder, "rows", lambda self: find._pages()):
            found = made["find"]("crosshair", "en-GB")
        self.assertIn(("Crosshair", "/crosshair"), [item[:2] for item in found])
