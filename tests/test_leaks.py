"""日本語以外のページに日本語が出ない、どのページも 500 にならない（持ち主・訪問者、サイトと PC アプリ）。

tests/ui/serve.py の作りもののアプリ（持ち主はサインイン済み、試合・通算・ロードアウト・ライブのすべての場面）を、
リンクをたどって全ページ開く。ゲームの名前などの外部の文はフィクスチャでは日本語だけなので、日本語以外で頼まれた答えの
日本語は ASCII の印にする（helpers.FakeFetch.localise）: それでも残る日本語は、訳し忘れか、ページの言語でない答えを
使っている（言語を見ないキャッシュなど）。"""

import html
import json
import re
import sys
import unittest
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent / "ui"))

import helpers  # noqa: E402
import serve  # noqa: E402

#: 日本語の印: ko と en-GB ではかなと漢字、zh-TW ではかなと中黒「・」（漢字は中国語にもある）。
KANJI = re.compile(r"[ぁ-んァ-ヶー一-龯々]+")
KANA = re.compile(r"[ぁ-んァ-ヶ・]+")
#: 繁体字（Big5）に無い漢字: 簡体字や日本の新字体。zh-TW の画面に出たら混ざっている。
HAN = re.compile(r"[\u3400-\u9fff]")
#: どの言語でも日本語で出してよいもの: 言語メニューの「日本語」「中文」。
ALLOWED = {"日本語", "中文"}
#: 作りもののプレイヤーとフレンドの名前とメモ（名前は訳さない）: 探す前に文から除く。
NAMES = (serve.LONGEST[0], "ながいなまえのプレイヤーさん", "初心者です", "ねこまる", "高校の友だち")
#: 見る属性（画面に出る、または読み上げられる）。
SHOWN = re.compile(r'\s(?:title|aria-label|placeholder|alt|content|data-[a-z-]+)="([^"]*)"')
#: たどらないリンク（POST のフォームの行き先、別のサイト、言語の切り替え、絵）。
SKIP = re.compile(r"^/(?:static|media|pic)/|[?&]lang=|/(?:rate|want|act|equip|account|sets?)(?:$|\?)")
#: 失敗させる Riot の答え（helpers.FakeRiot.broken）。
FAILING = ("contracts", "history", "leaderboard", "loadout", "match", "party", "rank", "rr", "storefront", "wallet")
#: 4 言語すべてを載せる機械用のデータ（リリースノートの JSON）。
DATA = ("/changes.json",)
#: 1 つの形（ID を除いたアドレスと問い合わせのキー）のページを開く数。
PER_SHAPE = 2


def shape(path: str) -> str:
    address = urlsplit(path)
    route = re.sub(r"/[0-9a-f-]{20,}", "/<id>", address.path)
    route = re.sub(r"^/p/[^/]+/[^/]+", "/p/<name>", route)
    return route + "?" + ",".join(sorted(key for key, _ in parse_qsl(address.query)))


def in_big5(char: str) -> bool:
    try:
        char.encode("cp950")
    except UnicodeEncodeError:
        return False
    return True


def shown_text(body: str) -> str:
    """スクリプトとスタイルを除いた、画面の文と属性。"""
    body = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", body)
    return html.unescape(re.sub(r"(?s)<[^>]+>", " ", body) + " " + " ".join(SHOWN.findall(body)))


def crawl(app, lang: str, visitor: bool) -> tuple[dict, dict]:
    """``({アドレス: ステータス（500 以上）}, {日本語の語: 最初に出たアドレス})``。"""
    client = app.test_client()
    client.set_cookie("lang", lang)
    if visitor:
        client.set_cookie("visitor", "1")
    start = [rule.rule for rule in app.url_map.iter_rules() if "GET" in rule.methods and "<" not in rule.rule]
    queue = [
        *start,
        "/p/Tester/JP1?full=1",
        "/p/Owner/JP1?full=1",
        "/live?phase=queue",
        "/live?phase=found",
        "/live?phase=pregame",
        "/live?phase=ingame",
        "/live?phase=none",
        "/collection?loadout=none",
        "/?update=1",
    ]
    seen: set[str] = set()
    shapes: Counter = Counter()
    broken: dict[str, int] = {}
    leaks: dict[str, str] = {}
    marks = KANA if lang == "zh-TW" else KANJI
    while queue:
        path = queue.pop(0)
        if path in seen or shapes[shape(path)] >= PER_SHAPE:
            continue
        seen.add(path)
        shapes[shape(path)] += 1
        answer = client.get(path)
        if answer.status_code == 500 or answer.status_code > 503:  # 503 は「混雑」「応答なし」のページ
            broken[path] = answer.status_code
        if path in DATA:
            continue
        if "json" in answer.content_type:  # ライブの状態、フレンドの数など: ページのスクリプトが出す文
            body, text = "", json.dumps(answer.get_json(silent=True), ensure_ascii=False)
        elif "html" in answer.content_type:
            body = answer.get_data(as_text=True)
            text = re.sub(r"\s+", "", shown_text(body).replace("\u2060", ""))
        else:
            continue
        for name in NAMES:
            text = text.replace(name, " ")
        for word in marks.findall(text):
            if word not in ALLOWED:
                leaks.setdefault(word, path)
        if lang == "zh-TW":
            for char in HAN.findall(text):
                if not in_big5(char):
                    leaks.setdefault(char, path)
        for link in re.findall(r'(?:href|action)="(/[^"#]*)', body):
            link = html.unescape(link)
            if not link.startswith("//") and not SKIP.search(link):
                queue.append(link)
    return broken, leaks


class LeakTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        # serve.build は helpers のフィクスチャと絵を差し替える: ほかのテストのために戻す
        kept = helpers.fixture, helpers.PNG, helpers.FakeFetch

        def restore():
            helpers.fixture, helpers.PNG, helpers.FakeFetch = kept

        self.addCleanup(restore)

    def check(self, flags: list[str], failing: bool = False) -> None:
        app = serve.build(flags, localise=True)
        self.addCleanup(app._test_folder.cleanup)
        if hasattr(app, "_client_folder"):  # PC アプリの作りものの Riot Client のフォルダーも
            self.addCleanup(app._client_folder.cleanup)
        if failing:  # HenrikDev と Riot が答えない: エラーの文もページの言語で、500 にはならない
            fetch = app.config["VAL_CONTENT"].fetch
            fetch.henrik_status, fetch.riot_web_status = 503, 503
            app.riot.broken.update(FAILING)
            henrik = app.config["VAL_HENRIK"]
            for cache in (henrik.cache, henrik.lasts, henrik.spares, app.config["VAL_RIOT"].cache):
                cache.clear()  # 前に読んだ答えも無い（初めての訪問者）
        for lang in ("ko", "en-GB", "zh-TW"):
            for visitor in (False, True):
                with self.subTest(lang=lang, visitor=visitor, flags=flags):
                    broken, leaks = crawl(app, lang, visitor)
                    self.assertEqual(broken, {})
                    self.assertEqual(leaks, {})

    def test_no_japanese_in_css_content(self):
        """CSS の content の文は訳せない（「いまここ」が英語のライブのページに残った）: 文はテンプレートに置く。"""
        css = (Path(__file__).resolve().parent.parent / "valtracker" / "static" / "css" / "app.css").read_text("utf-8")
        css = re.sub(r"(?s)/\*.*?\*/", "", css)
        words = [text for text in re.findall(r'content:\s*("[^"]*"|\'[^\']*\')', css) if KANJI.search(text)]
        self.assertEqual(words, [])

    def test_site(self):
        self.check([])

    def test_desktop_app(self):
        self.check(["--desktop"])

    def test_when_the_sources_fail(self):
        self.check([], failing=True)


if __name__ == "__main__":
    unittest.main()
