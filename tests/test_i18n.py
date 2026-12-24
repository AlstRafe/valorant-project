"""ページに出る文はすべて韓国語・英語・中国語の訳がある（持ち主専用のページも）。"""

import ast
import re
import unittest
from pathlib import Path

from valtracker import analysis, checkup, coach, crosshair, desktop, i18n, insights, smurf, weapons, wishes
from valtracker.collection import TABS
from valtracker.compare import LINES
from valtracker.live import STATE_WORDS
from valtracker.locale import TEXTS
from valtracker.owner import (
    EQUIP_FAILURES,
    EQUIP_SAID,
    LIVE_SAID,
    UPDATE_BUTTONS,
    UPDATE_FAILURES,
    UPDATE_FORCE,
    UPDATE_SAID,
)
from valtracker.skinlib import LEVEL_ITEMS
from valtracker.tools import CLOCKS, PARTY_WORDS, REGION_NAMES
from valtracker.views import BUYS, CLUSTERS, ENDINGS, FAILURES, LOBBY_LABELS, MATCH_NOT_FOUND, QUEUES, RIOT_FAILURES
from valtracker.world import CATEGORIES

PACKAGE = Path(__file__).resolve().parent.parent / "valtracker"


def used_texts() -> set[str]:
    found = set()
    for template in (PACKAGE / "templates").glob("*.html"):
        found.update(re.findall(r"\bt\('((?:[^'\\]|\\.)*)'", template.read_text(encoding="utf-8")))
    for module in PACKAGE.glob("*.py"):
        tree = ast.parse(module.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in (
                "tr",
                "text",
            ):
                arguments = [arg for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
                found.update(arg.value for arg in arguments if re.search(r"[ぁ-んァ-ヶ一-龯]", arg.value))
    found.update(QUEUES.values())
    found.update(ENDINGS.values())
    found.update(BUYS.values())
    found.update(REGION_NAMES.values())
    found.update(CLUSTERS.values())
    found.update(PARTY_WORDS.values())
    found.update(CATEGORIES.values())
    found.update(LEVEL_ITEMS.values())
    found.update(name for _, name, _, _ in LINES if re.search(r"[ぁ-んァ-ヶ一-龯]", name))
    found.update(name for _, name in CLOCKS.values())
    found.update(smurf.WORDS)
    found.update(insights.WORDS)
    found.update(coach.WORDS)
    found.update(analysis.LABELS.values())
    found.update(analysis.BUY_NAMES.values())
    found.update(analysis.HIGHLIGHT_NAMES.values())
    found.update(crosshair.COLOUR_NAMES)
    found.update(crosshair.PRESETS)
    found.update(label for label, _ in LOBBY_LABELS.values() if re.search(r"[ぁ-んァ-ヶ一-龯]", label))
    found.update(text for _, visitor, owner in FAILURES.values() for text in (visitor, owner) if text)
    found.update(("自動", "オフ", "オン"))
    found.update(RIOT_FAILURES.values())
    found.add(MATCH_NOT_FOUND)
    found.update(desktop.DIALOGS)
    found.update((wishes.TITLE, wishes.TEXT))
    found.update(TABS.values())
    found.update(STATE_WORDS.values())
    found.update(EQUIP_SAID.values())
    found.update(EQUIP_FAILURES.values())
    found.update(words for words, _ in LIVE_SAID.values())
    found.update((*UPDATE_SAID.values(), *UPDATE_FAILURES.values(), *UPDATE_BUTTONS.values(), *UPDATE_FORCE.values()))
    found.update(checkup.TEXTS)  # PC アプリのチェックアップと、フレンドの居場所（friends.WORDS）
    found.add("{state}（{map}）")
    for words in (weapons.CATEGORY_NAMES, weapons.WALLS, weapons.ALTS, weapons.FEATURES, weapons.MODES):
        found.update(words.values())
    found.update(name for _, name in weapons.PARTS)
    found.update(name for name, _ in weapons.ARMORS.values())
    return found


class TranslationsTest(unittest.TestCase):
    def test_every_text_is_translated(self):
        missing = {
            text: [lang for lang in i18n.LANGS[1:] if not TEXTS.get(text, {}).get(lang)]
            for text in sorted(used_texts())
        }
        missing = {text: langs for text, langs in missing.items() if langs}
        self.assertEqual(missing, {}, "訳のない文言")

    def test_placeholders_match(self):
        for ja, translations in TEXTS.items():
            for lang, said in translations.items():
                with self.subTest(ja=ja, lang=lang):
                    self.assertEqual(set(re.findall(r"{\w+}", said)), set(re.findall(r"{\w+}", ja)))

    def test_plural_choices_are_of_the_text(self):
        """「{count:match|matches}」の count は、日本語の文にもある名前だけ。"""
        for ja, translations in TEXTS.items():
            for lang, said in translations.items():
                for name in re.findall(r"{(\w+):[^}|]*\|[^}]*}", said):
                    with self.subTest(ja=ja, lang=lang):
                        self.assertIn(f"{{{name}}}", ja)

    def test_no_unused_translations(self):
        self.assertEqual(sorted(set(TEXTS) - used_texts()), [], "使われていない訳")


class ChoiceTest(unittest.TestCase):
    def test_cookie_wins(self):
        self.assertEqual(i18n.chosen({"HTTP_COOKIE": "lang=ko", "HTTP_ACCEPT_LANGUAGE": "en"}), "ko")

    def test_browser(self):
        self.assertEqual(i18n.from_browser("zh-CN,zh;q=0.9"), "zh-TW")
        self.assertEqual(i18n.from_browser("en-US"), "en-GB")
        self.assertEqual(i18n.from_browser("fr-FR"), "en-GB")
        self.assertEqual(i18n.from_browser(""), "ja")
        self.assertEqual(i18n.from_browser("fr;q=1, ko;q=0.5"), "ko")

    def test_a_bad_cookie_is_no_choice(self):
        self.assertEqual(i18n.chosen({"HTTP_COOKIE": "lang=xx"}), "ja")

    def test_english_counts_one_and_many(self):
        self.assertEqual(i18n.text("en-GB", "{count} 試合", count=1), "1 match")
        self.assertEqual(i18n.text("en-GB", "{count} 試合", count="1"), "1 match")
        self.assertEqual(i18n.text("en-GB", "{count} 試合", count="1,204"), "1,204 matches")
        self.assertEqual(i18n.text("en-GB", "マップ"), "Maps")
        self.assertEqual(i18n.text("en-GB", "マップ", one=True), "Map")
        self.assertEqual(i18n.text("ko", "マップ", one=True), i18n.text("ko", "マップ"))

    def test_korean_particles_follow_the_word(self):
        said = lambda agent: i18n.text("ko", "{agent} で確定", agent=agent)  # noqa: E731
        self.assertEqual(said("제트"), "제트로 확정")  # 母音のあと
        self.assertEqual(said("세이지"), "세이지로 확정")
        self.assertEqual(said("바이퍼 팀"), "바이퍼 팀으로 확정")  # 子音のあと
        self.assertEqual(said("서울"), "서울로 확정")  # ㄹ のあとは「로」
        self.assertEqual(said("KAY/O"), "KAY/O(으)로 확정")  # 読みの分からない字のあとは両方

    def test_no_space_between_kana_and_kanji(self):
        """「{name} の動画」の空きは、英字の名前のときだけ残る。"""
        self.assertEqual(i18n.text("ja", "{name} の動画", name="KAY/O"), "KAY/O の動画")
        self.assertEqual(i18n.text("ja", "{name} の動画", name="ジェット"), "ジェットの動画")
        self.assertEqual(i18n.text("ja", "{agent} で確定", agent="KAY/O"), "KAY/O で確定")
        self.assertNotRegex(i18n.text("zh-TW", "{agent} で確定", agent="婕提"), "婕提 | 婕提")
        self.assertEqual(i18n.text("ja", "{count} 試合", count=3), "3 試合")

    def test_missing_text_is_japanese(self):
        self.assertEqual(i18n.text("ko", "どこにもない文"), "どこにもない文")


if __name__ == "__main__":
    unittest.main()
