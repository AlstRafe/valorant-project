"""Where Japanese and Chinese lines may break (valtracker.phrases, the same as Home Page homepage.phrases)."""

from __future__ import annotations

import unittest

from valtracker.phrases import TAG_KEPT, mark, mark_page


class PhrasesTest(unittest.TestCase):
    def test_japanese_breaks_between_phrases_only(self):
        self.assertEqual(mark("障害対応を練習。", "ja"), "障害対応を<wbr>練習。")
        self.assertEqual(
            mark("アドレスが変わったか、なくなった可能性があります。", "ja"),
            "アドレスが<wbr>変わったか、<wbr>なくなった<wbr>可能性が<wbr>あります。",
        )

    def test_chinese_keeps_one_character_words_with_their_neighbours(self):
        self.assertEqual(mark("在瀏覽器裡練習排除故障。", "zh-TW"), "在瀏覽器裡<wbr>練習排除故障。")
        self.assertEqual(mark("挑一個感興趣的打開看看吧。", "zh-TW"), "挑一個<wbr>感興趣的<wbr>打開<wbr>看看吧。")
        self.assertIn("<wbr>與各特務、", mark("近期對戰與各特務、各地圖的戰績。", "zh-TW"))
        self.assertIn("<wbr>並列閱讀。", mark("原文與譯文並列閱讀。", "zh-TW"))
        marked = mark("每小時收集 BBC、中央社、韓聯社與 InfoQ、iThome 的報導", "zh-TW")
        for word in ("每小時", "中央社", "韓聯社", "InfoQ", "iThome"):
            self.assertIn(word, marked)
        for chunk in marked.split("<wbr>"):
            self.assertGreater(len(chunk.strip()), 1, marked)

    def test_latin_words_and_spaces_get_no_extra_break(self):
        self.assertEqual(mark("Kubernetes と Docker を学ぶ", "ja"), "Kubernetes\u00a0と Docker\u00a0を<wbr>学ぶ")
        self.assertEqual(mark("InfoQ iThome BBC Yonhap", "zh-TW"), "InfoQ iThome BBC Yonhap")

    def test_a_short_name_and_the_word_after_it_stay_on_one_line(self):
        self.assertEqual(
            mark("成績を、Riot ID を入れるだけで。", "ja"), "成績を、<wbr>Riot\u00a0ID\u00a0を<wbr>入れるだけで。"
        )
        self.assertEqual(mark("Riot ID만 입력하면", "ko"), "Riot\u00a0ID만 입력하면")
        self.assertIn("iThome\u00a0的", mark("韓聯社與 InfoQ、iThome 的報導", "zh-TW"))
        self.assertEqual(
            mark("One Riot ID. Lifetime stats.", "en-GB"), "One Riot ID. Lifetime stats."
        )  # English: as it is
        self.assertIn("Google Cloud Platform", mark("Google Cloud Platform の障害", "ja"))  # three words: not a name

    def test_a_long_name_breaks_at_its_space(self):
        """長い名前だけ、押さえた空白を 1 つ開ける（カードの幅より長いとはみ出した）。短い組は押さえたまま。"""
        self.assertEqual(mark("タスクフォース 809 バディー", "ja"), "タスクフォース 809\u00a0バディー")
        self.assertEqual(mark("コンペティティブ 10 試合", "ja"), "コンペティティブ 10\u00a0試合")
        self.assertEqual(mark("資格 60 試験", "ja"), "資格\u00a060\u00a0試験")

    def test_a_label_keeps_its_spaces(self):
        """改行の印を入れない部品（ラベル、ボタン）でも、数字とその前後は分けない。"""
        page = mark_page("<label>プレイヤー 3（任意）</label><button>あと 5 分</button>", "ja")
        self.assertEqual(page, "<label>プレイヤー\u00a03（任意）</label><button>あと\u00a05\u00a0分</button>")

    def test_the_text_decides_the_model(self):
        # a Japanese news title on the English page, Chinese on the Korean one, kanji alone on the Japanese one
        self.assertEqual(
            mark("Kubernetes 新版、スケジューラを改良", "en-GB"), "Kubernetes\u00a0新版、<wbr>スケジューラを改良"
        )
        self.assertEqual(mark("中央社報導颱風接近台灣", "ko"), "中央社<wbr>報導<wbr>颱風接近<wbr>台灣")
        self.assertEqual(mark("翻訳して読み比べる", "zh-TW"), "翻訳して<wbr>読み比べる")

    def test_kanji_words_numbers_and_particles_stay_whole(self):
        self.assertEqual(
            mark("インストール不要・架空データ", "ja"), "インストール<wbr>不要・<wbr>架空データ"
        )  # not 架|空
        self.assertEqual(mark("要新增網站，請在這裡", "zh-TW").split("<wbr>")[0], "要新增網站，")  # not 網|站
        self.assertIn("（資格\u00a060\u00a0試験）", mark("分野別の学習問題（資格 60 試験）", "ja"))
        self.assertIn("約\u00a01\u00a0分", mark("master に push して約 1 分", "ja"))
        self.assertIn("（Kubernetes）\u2060を", mark("復旧せよ（Kubernetes）を見る", "ja"))
        self.assertIn("[[site]]\u2060를", mark("sites.toml에 [[site]]를 하나", "ko"))

    def test_words_of_the_game_stay_whole(self):
        cut = lambda text, lang="ja": mark(text, lang).replace("\u2060", "").split("<wbr>")  # noqa: E731
        self.assertEqual(cut("アカウントレベル"), ["アカウント", "レベル"])  # not 「アカウントレ / ベル」
        self.assertEqual(cut("コンペティティブ"), ["コンペティティブ"])
        self.assertIn("見た目を", cut("ゲームでの見た目を確かめたり、値を動かしたりできます。"))
        self.assertIn("eスポーツ", "".join(cut("VALORANT eスポーツの日程と結果を見られます")))
        for text, word in (
            ("エージェント別の成績をまとめて見られます。", "エージェント別の"),
            ("サイレンサー付きの武器だけを並べます。", "サイレンサー付きの"),
            ("死んだあとに取り返そうとして急ぐと負けます。", "取り返そうと"),
        ):
            self.assertTrue(any(word in piece for piece in cut(text)), cut(text))
        for text, word in (
            ("取得對戰數據後會自動更新，請稍後再試。", "對戰"),
            ("請先刪除不需要的套裝，再重新儲存一次。", "不需要"),
            ("每隔幾秒重新連線到遊戲用戶端一次。", "幾秒"),
        ):
            self.assertTrue(any(word in piece for piece in cut(text, "zh-TW")), cut(text, "zh-TW"))
        for piece in cut("這個武器的傷害和射速都已經更新了，請重新整理頁面。", "zh-TW"):
            self.assertNotIn(piece[0], "的了嗎呢吧們")
        self.assertIn("1〜3", mark("ランクは 1〜3 の段階に分かれています", "ja").replace("\u2060", ""))
        self.assertIn("1\u2060〜\u20603", mark("ランクは 1〜3 の段階に分かれています", "ja"))

    def test_long_names_and_brackets(self):
        cut = lambda text, lang="ja": mark(text, lang).split("<wbr>")  # noqa: E731
        # 「（キングダムクレジット）」 was wider than a small phone's screen
        self.assertEqual(cut("アクセサリー（キングダムクレジット）"), ["アクセサリー", "（キングダム", "クレジット）"])
        self.assertEqual(cut("勝敗（古い順）"), ["勝敗", "（古い順）"])
        self.assertEqual(cut("マップ・サーバーの混雑"), ["マップ・", "サーバーの", "混雑"])  # a list, not a name
        self.assertIn("「仍要更新」", mark("現在會顯示「仍要更新」按鈕。", "zh-TW"))

    def test_the_text_is_escaped(self):
        marked = mark("<b>タグ</b>&を含むテキストです", "ja")
        self.assertNotIn("<b>", marked)
        self.assertTrue(marked.replace("<wbr>", "").startswith("&lt;b&gt;タグ&lt;/b&gt;&amp;"))

    def test_other_languages_and_short_words_stay_as_they_are(self):
        self.assertEqual(mark("인프라 운영 트레이닝 게임", "ko"), "인프라 운영 트레이닝 게임")
        self.assertEqual(mark("Practise <incident> response", "en-GB"), "Practise &lt;incident&gt; response")
        self.assertEqual(mark("毎時更新", "ja"), "毎時更新")
        self.assertEqual(mark("", "ja"), "")


class PageTest(unittest.TestCase):
    """The whole drawn page: only the text between tags changes."""

    def test_text_between_tags_only(self):
        page = (
            '<title>VAL Tracker: プレイヤーの戦績</title><script>if(a>0){b="試合の横に、もうひとつの画面"}</script>'
            '<a href="/help" title="ゲームより低い優先度で動作します">ゲームより低い優先度で動作します</a>'
            "<!-- 直近の試合を、ゲームのキャリアと -->"
            '<input placeholder="名前#タグを入れる"><textarea>同じランク帯の中での位置も</textarea>'
            "<code>Riot ID を入れる</code><p>Riot ID を入れるだけで。</p><p>One Riot ID.</p>"
        )
        marked = mark_page(page, "ja")
        self.assertIn('title="ゲームより低い優先度で動作します">ゲームより<wbr>低い優先度で<wbr>動作します</a>', marked)
        for kept in (
            "<title>VAL Tracker: プレイヤーの戦績</title>",
            '<script>if(a>0){b="試合の横に、もうひとつの画面"}</script>',
            "<!-- 直近の試合を、ゲームのキャリアと -->",
            "<textarea>同じランク帯の中での位置も</textarea>",
            "<code>Riot ID を入れる</code>",
            "<p>One Riot ID.</p>",
        ):
            self.assertIn(kept, marked)
        self.assertIn("<p>Riot\u00a0ID\u00a0を<wbr>入れるだけで。</p>", marked)

    def test_one_line_elements_get_no_break(self):
        page = (
            '<button class="theme"><span class="words">深色模式：自動</span></button>'
            '<span id="x" class="badge">同じパーティー</span><nav><a>エージェント選択</a></nav>'
            "<p>ゲームより低い優先度で動作します</p>"
        )
        marked = mark_page(page, "zh-TW")
        self.assertEqual(marked.count("<wbr>"), 2, marked)
        self.assertTrue(marked.startswith(page[: page.index("<p>")]))

    def test_long_tags_and_void_tags_are_read_the_same(self):
        words = "ゲームより低い優先度"
        for tag in (f'<b title="{"x" * TAG_KEPT}" class="tag">', '<b class="tag">'):
            self.assertEqual(mark_page(f"{tag}{words}</b>", "ja"), f"{tag}{words}</b>")
        void = '<image class="tag" x="0"/>'
        self.assertEqual(mark_page(f"{void}<p>{words}</p>", "ja"), f"{void}<p>ゲームより<wbr>低い優先度</p>")
        nested = f"<nav><a>{words}</a><nav>{words}</nav>{words}</nav>"
        self.assertEqual(mark_page(nested, "ja"), nested, "until the outer one closes")

    def test_escaped_text_stays_escaped(self):
        marked = mark_page("<p>&lt;script&gt; と &amp; の説明です</p>", "ja")
        self.assertEqual(marked.replace("<wbr>", ""), "<p>&lt;script&gt; と &amp; の説明です</p>")
        self.assertEqual(mark_page("<p>a < b</p>", "ja"), "<p>a < b</p>")


if __name__ == "__main__":
    unittest.main()
