"""名前で探す: このサイトのページ、エージェント（ロールとアビリティも）、マップ、武器、スキン。

使う所: 全サイトの検索（Home Page の Ctrl+K と /search。hosting.py の ``find``）、検索欄にタグの無い言葉が入ったとき
（views.search）、PC アプリのコマンドパレット（``/find.json``、app.js の palette）。

名前は 4 言語のどれでも当たり（「ジェット」「じぇっと」「Jett」「제트」）、出すのは訪問者の言語（英語名をひとことに添える）。
ゲームの名前は valorant-api.com の一覧（content.py）から裏で作り、名前だけをメモリに残す。"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass

from flask import Flask, current_app, g, jsonify, request

from valtracker import heatmap, i18n
from valtracker.content import Content
from valtracker.util import as_dict, as_list, lower_id

#: ページ: 題名、アドレス、ひとこと（ツールの一覧 tools.html と同じ言い方）、ほかの呼び方。
PAGES = (
    ("エージェント", "/agents", "アビリティと役割", ""),
    ("ピック率と勝率", "/agents/stats", "エージェント別のピック率と勝率", "tier list meta ティア 環境"),
    ("マップ", "/maps", "コールアウト・攻守の勝率・強い構成", ""),
    ("武器", "/weapons", "ダメージ・確殺数・TTK", "銃"),
    ("ロードアウト比較", "/weapons/loadouts", "ダメージ・確殺数・TTK", "シールド アーマー"),
    ("クロスヘア", "/crosshair", "プレビュー・作成・定番コード", "レティクル reticle 照準"),
    ("感度変換", "/sensitivity", "他ゲームからの変換と振り向き距離", "edpi dpi cm/360 sens センシ"),
    ("ランキング", "/leaderboard", "地域別の上位プレイヤー", "レディアント radiant"),
    ("ランクの分布", "/ranks", "ランク別の人数比と上位 %", ""),
    ("プレイヤー比較", "/compare", "2 人の戦績を並べて比較", ""),
    ("プレイスタイル診断", "/survey", "向いている役割と伸ばすところ", ""),
    ("サーバー状況", "/status", "メンテナンス・障害情報", "落ちてる down 鯖"),
    ("サーバーの混雑状況", "/servers", "時間帯別の混雑と待ち時間の目安", "ping 鯖"),
    ("マップとパーティー", "/queues", "マッププールとランク差の制限", ""),
    ("経済計算", "/economy", "試合中の経済の目安", "クレジット eco エコ"),
    ("ストア", "/shop", "販売中のバンドル", "ショップ shop bundle"),
    ("スキン図鑑", "/skins", "全スキンの動画と評価", ""),
    ("ニュース", "/news", "パッチノートと公式ニュース", ""),
    ("eスポーツ", "/esports", "大会の日程・結果・ライブスコア", "vct masters champions マスターズ"),
    ("ヘルプ", "/help", "用語集", "使い方 riot id タグ acs kast rr"),
    ("リリースノート", "/changes", "変わったこと", "更新 アップデート"),
)
#: 種類。当たり方が同じなら、先に書いたものが先。
PAGE, AGENT, MAP, WEAPON, ROLE, ABILITY, SKIN = range(7)
#: 1 つのものの呼び名（ひとことに。locale.py の「エージェント」はページの題名なので、英語では複数形）。
ONE = {
    AGENT: {"ja": "エージェント", "ko": "요원", "en-GB": "Agent", "zh-TW": "特務"},
    MAP: {"ja": "マップ", "ko": "맵", "en-GB": "Map", "zh-TW": "地圖"},
    ROLE: {"ja": "役割", "ko": "역할군", "en-GB": "Role", "zh-TW": "定位"},
    ABILITY: {"ja": "アビリティ", "ko": "스킬", "en-GB": "Ability", "zh-TW": "技能"},
    SKIN: {"ja": "スキン", "ko": "스킨", "en-GB": "Skin", "zh-TW": "造型"},
}
#: 出す数（検索欄のページ、パレット）。全サイトの検索は 5 つまで使う。
FOUND = 8
#: 作り直すまでの秒。ゲームの名前がまだ読めていないときは早めに。
KEEP = 6 * 3600.0
RETRY = 300.0
#: 初めの 1 回だけ、できるのを待つ秒（間に合わなければページの名前だけで答える）。
PATIENCE = 1.5

#: ひらがなはカタカナと同じに（変換する前の「じぇっと」）。
_KANA = {code: code + 0x60 for code in range(0x3041, 0x3097)}
#: ゲームの「ヴァンダル」と、ふだん書かれる「バンダル」を同じに。
_VU = {"ヴァ": "バ", "ヴィ": "ビ", "ヴェ": "ベ", "ヴォ": "ボ", "ヴ": "ブ"}


@dataclass(frozen=True, slots=True)
class Row:
    kind: int
    path: str
    names: dict  # 言語 -> 題名
    notes: dict  # 言語 -> ひとこと
    text: str  # 探す相手: どの言語の題名とひとことも（folded）


def folded(text: str) -> str:
    """見比べるときの形: 全角・半角、大文字・小文字、ひらがな・カタカナの違いを無くす。"""
    text = " ".join(unicodedata.normalize("NFKC", text).casefold().split()).translate(_KANA)
    return re.sub("ヴ[ァィェォ]?", lambda found: _VU[found[0]], text)


def _within(part: str, text: str) -> bool:
    """``part`` が ``text`` にあるか。英数字は語の頭だけ（"ion" は "Ion" に当たり、"Dimension" には当たらない）。"""
    if part not in text:
        return False
    return not part[0].isascii() or re.search(rf"(?<![a-z0-9]){re.escape(part)}", text) is not None


def _heads(parts: list[str], text: str) -> bool:
    """どの言葉も、``text`` のどれかの語の頭にあるか（「レイズ」は「ブレイズ」の頭ではない）。"""
    return all(re.search(rf"(?<!\w){re.escape(part)}", text) for part in parts)


def _row(kind: int, path: str, names: dict, notes: dict, more: str = "") -> Row:
    # 間を空けない書き方（「プライムヴァンダル」）でも当たるように、つなげた形も
    joined = ["".join(name.split()) for name in names.values() if " " in name]
    return Row(kind, path, names, notes, folded(" ".join([*names.values(), *joined, *notes.values(), more])))


def _fit(row: Row, asked: str) -> int:
    """当てはまり具合: 題名と同じ 4、題名の始まり 3、題名のどれかの語の頭 2、ひとことの語の頭 1、語の途中 0。"""
    parts, whole = asked.split(), asked.replace(" ", "")
    names = [folded(name) for name in row.names.values()]
    joined = [name.replace(" ", "") for name in names]
    if whole in joined:
        return 4
    if any(name.startswith(whole) for name in joined):
        return 3
    return 2 if any(_heads(parts, name) for name in names) else int(_heads(parts, row.text))


def _pages() -> list[Row]:
    return [
        _row(
            PAGE,
            path,
            {lang: i18n.text(lang, name) for lang in i18n.LANGS},
            {lang: i18n.text(lang, note) for lang in i18n.LANGS},
            more,
        )
        for name, path, note, more in PAGES
    ]


def _game(content: Content, lang: str) -> dict[tuple, tuple[str, str]]:
    """ゲームの名前（1 言語）: ``(種類, アドレス, スロット) -> (題名, ひとこと)``。"""
    from valtracker import skinlib, weapons  # どちらも views から読む（この上で読むと輪になる）

    said: dict[tuple, tuple[str, str]] = {}
    for agent in content.agents(lang):
        path, name = f"/agents/{lower_id(agent['uuid'])}", str(agent.get("displayName") or "")
        role = as_dict(agent.get("role"))
        said[AGENT, path, ""] = (name, str(role.get("displayName") or ONE[AGENT][lang]))
        if role.get("uuid"):
            address = f"/agents?role={lower_id(role['uuid'])}"
            said[ROLE, address, ""] = (str(role.get("displayName") or ""), ONE[ROLE][lang])
        for ability in as_list(agent.get("abilities")):
            if isinstance(ability, dict) and ability.get("displayName"):
                title = " ".join(str(ability["displayName"]).split())
                said[ABILITY, path, str(ability.get("slot"))] = (title, f"{name} · {ONE[ABILITY][lang]}")
    for item in content.map_index(lang).values():
        if item.get("tacticalDescription") and heatmap.plan(item):  # 地図のページがあるもの（maps.py）
            said[MAP, f"/maps/{lower_id(item['uuid'])}", ""] = (str(item.get("displayName") or ""), ONE[MAP][lang])
    for uuid, weapon in content.arsenal(lang).items():
        if weapon.get("category") in weapons.CATEGORIES and as_dict(weapon.get("stats")).get("ranges"):
            category = i18n.text(lang, weapons.CATEGORY_NAMES[weapon["category"]])
            said[WEAPON, f"/weapons/{uuid}", ""] = (str(weapon.get("displayName") or ""), category)
    for skin in skinlib.names(content, lang):
        said[SKIN, f"/skins/{skin['uuid']}", ""] = (skin["name"], skin["tier"] or ONE[SKIN][lang])
    return said


def _build(content: Content) -> list[Row]:
    by_lang = {lang: _game(content, lang) for lang in i18n.LANGS}
    rows = _pages()
    for key in dict.fromkeys(key for said in by_lang.values() for key in said):
        names = {lang: said[key][0] for lang, said in by_lang.items() if key in said and said[key][0]}
        if names:
            rows.append(_row(key[0], key[1], names, {lang: by_lang[lang][key][1] for lang in names}))
    return rows


class Finder:
    """探す相手の一覧。作るのに数秒かかる（初めは取り寄せも）ので裏で作り、古くなっても前のもので答える。"""

    def __init__(self, content: Content, clock=time.time):
        self._content, self._clock = content, clock
        self._making = threading.Lock()
        self._ready = threading.Event()
        self._made: tuple[float, list[Row]] = (float("-inf"), _pages())

    @property
    def ready(self) -> bool:
        """はじめの一覧ができたか（まだなら、答えはページの名前だけ）。"""
        return self._ready.is_set()

    def start(self) -> None:
        """古ければ（まだ無ければ）裏で作る。"""
        since, rows = self._made
        keep = KEEP if len(rows) > len(PAGES) else RETRY
        if self._clock() - since >= keep and self._making.acquire(blocking=False):
            threading.Thread(target=self._make, name="find", daemon=True).start()

    def rows(self) -> list[Row]:
        self.start()
        self._ready.wait(PATIENCE)
        return self._made[1]

    def _make(self) -> None:
        try:
            rows = _build(self._content)
            if len(rows) > len(PAGES) or not self._ready.is_set():
                self._made = (self._clock(), rows)
            else:  # 作り直しで何も読めなかった: 前のものを使い続け、早めにもう一度
                self._made = (self._clock() - KEEP + RETRY, self._made[1])
        finally:
            self._ready.set()
            self._making.release()

    def warm(self, wait: float) -> None:
        """起動してしばらくしたら作っておく（最初に探す人を待たせない）。"""
        timer = threading.Timer(wait, self.start)
        timer.daemon = True
        timer.start()

    def search(self, words: str, lang: str, limit: int = FOUND) -> list[tuple[str, str, str]]:
        """どの言葉も含むものを ``(題名, サイト内のアドレス, ひとこと)`` で、題名がよく当てはまるものから。"""
        asked = folded(words)
        if len(asked) < 2:
            return []
        parts = asked.split()
        found = [
            (-_fit(row, asked), row.kind, order, row)
            for order, row in enumerate(self.rows())
            if all(_within(part, row.text) for part in parts)
        ]
        found.sort(key=lambda hit: hit[:3])
        return [_said(row, lang) for *_, row in found[:limit]]


def _said(row: Row, lang: str) -> tuple[str, str, str]:
    title = row.names.get(lang) or next(iter(row.names.values()))
    note = row.notes.get(lang, "")
    english = row.names.get("en-GB", "")
    if row.kind != PAGE and english and folded(english) != folded(title):
        note = f"{english} · {note}" if note else english
    return title, row.path, note


def register(app: Flask) -> None:
    @app.get("/find.json")
    def find_json():
        """PC アプリのコマンドパレット（app.js の palette）が、開いたとき（言葉なし。作り始める）と打つたびに聞く。"""
        finder, words = current_app.config["VAL_FIND"], request.args.get("q", "")[:80]
        if not words:
            finder.start()
        found = [[title, request.script_root + path, note] for title, path, note in finder.search(words, g.lang)]
        return jsonify({"found": found, "ready": finder.ready})
