"""Where a line may break in Japanese and Traditional Chinese text: between phrases (文節), never inside a word.

Browsers break Japanese and Chinese between any two characters, so a headline can end up as 「ブラウザの中で練 / 習」
depending on the device's width and fonts. ``word-break: auto-phrase`` fixes that in Chrome only. Instead the server
marks the places between phrases with ``<wbr>`` and the stylesheet sets ``word-break: keep-all`` (break only there,
and at spaces and punctuation) with ``overflow-wrap: anywhere`` (a phrase too long for the line still breaks), which
every browser follows.

The phrases are found with BudouX (https://github.com/google/budoux, Apache License 2.0, ``LICENSE`` here): its
trained models for Japanese (``ja.json``) and Traditional Chinese (``zh-hant.json``) are copied from budoux 0.7.0
unchanged, and ``_chunks`` is its ``Parser.parse``. Its Chinese model also cuts words where it is unsure
(「瀏覽|器」「練|習題」「每|小|時」), so in Chinese only its surer places count (``THRESHOLD``) and a lone character
joins a neighbour (``_join_singles``). Korean breaks between
words already (``word-break: keep-all``), English at spaces.

BudouX's Japanese model sometimes cuts a kanji word too (「架|空」), so there two kanji always stay together.

A short name in Latin letters inside such text stays on one line (never 「Riot / ID」), and so does a word after
one or a number (never 「Riot ID / を」「iThome / 的報導」「資格 / 60 試験」「約 1 / 分」), and a particle after a
closing bracket (never 「（Kubernetes） / を」, nor 「[[site]] / 를」 in Korean). A number keeps its unit (never
「文書6 / 件」「6か / 月」「33萬 / 人」), but a line may break at the space before one where a phrase ends
(「ファイルを / 66 個」).

A phrase longer than ``LONG`` characters would break anywhere in a narrow column (「財産分与金9440億ウ / ォン」), so it
is cut again at the model's next best places (``_split_long``: after 「・」, before a number, 「ように / しました」).

The text itself decides the model, not only the page: a player's or a team's name in Japanese on the English page is
marked too (kana: Japanese; kanji alone: the page's language, Chinese on a Korean or English page).

The rules are the same in every site of this host (homepage/phrases of the home-page repository; CoreLab has them in
js/ui/wrap.js). Every page is marked once it is drawn (``mark_page``, called in ``valtracker/__init__.py``), so every
template, translation and name is covered without changing them. Only text between tags changes; attributes, scripts,
the title and form controls stay as they are.
"""

from __future__ import annotations

import html
import json
import re
from functools import cache, lru_cache
from itertools import pairwise

from valtracker.paths import PACKAGE

MODELS = {"ja": "ja.json", "zh-TW": "zh-hant.json"}
#: How sure the model must be of a place between phrases (BudouX: above 0). The Chinese model's places below about
#: 1500 are often inside a word (瀏覽|82器, 隨|88時, 更|403新, 練|1333習題) and its sure ones well above it.
THRESHOLD = {"ja": 0, "zh-TW": 1500}
#: A phrase longer than this is cut again, at the model's next best place: a narrow card column otherwise breaks it
#: anywhere (「来年150ウォン値上 / げ」「花蓮台東停班停 / 課」).
LONG = 7
#: How sure the Chinese model must be of such a place; the last resort of a phrase longer than ``LAST_RESORT`` is any.
LESS_SURE = 600
LAST_RESORT = 11
#: Text no longer than this is never split (a word or a short label).
SHORT = 4
#: Words in Latin letters one after another, with a space between them ("Riot ID", "VAL Tracker 2").
LATIN_WORDS = re.compile(r"[A-Za-z0-9][\w.+#-]*(?: [A-Za-z0-9][\w.+#-]*)+", re.ASCII)
#: A name in Latin letters, not an abbreviation of two (AI, UN), which goes with the word beside it.
LATIN_NAME = re.compile("[A-Za-z]{3}")
#: Two such words no longer than this together are a name, kept on one line in Japanese, Chinese and Korean text.
NAME = 12
#: Punctuation at the end of a Chinese chunk, not counted as its characters.
LEAD_SCORE = 0
CLAUSE_ENDS = "，。、；：！？）」』"
#: Words the models cut in two, seen in the sites' own texts and headlines (checked against a dictionary): kept whole.
WORDS = {
    "ja": re.compile(
        "として|もう一度|まるごと|いくつ|ひとつ|ときどき|もしか|そろう|そろえ|まとま|まとめ|はみ出|がち|"
        "による|によって|により|に対する|に対して|について|につき|に従って|という|といった|"
        "お気に入り|見えにく|にくかった|にくく|取っておき|見た目|見分け|見落と|手がかり|その他|その後|そのまま|"
        "活性化|増やし|満たせ|当サイト|"
        "における|において|に関[しす]|に対し|につれ|をもって|にわた[りるっ]|を通じ|をめぐ|と共に|呼び出|追い風|落ち着|引き起こ|買い越|"
        "売り越|つり上げ|連れ去|飼い葉|うかがい|役に立|日の出|吊り橋|くるみ割り|もう少し|ちょっとした|こんにちは|騒がし|繰り広|掛け持|もみ合|わくわく|"
        "うつむ|振る舞|思いがけ|つるはし|平方キロメートル|日本たばこ|東南アジア|学生たち|おばあちゃん|おじいちゃん|"
        "ヨルダン川|今なお|全国人民代表大会|"
        "航空|燃料|発電|法定|必需品|防波堤|自動車|住宅|宇宙|電池|空港|事業|気候|景気|"
        "バージョン|バックグラウンド|バックアップ|バックオフ|イメージ|レプリカ|ラウンド|ペレット|スケジュール|"
        r"[分支助]\w?[ちえけ]合[いう]|"
        "[初始]め|代表大会|常務委員|情報通信部|科学技術|公共機関|中央銀行|共同声明|最高裁判所|ショート動画|"
        # 切り替え, 読み比べ, 食い違い: a verb's stem and the verb after it are one word
        "[\u4e00-\u9fff][いきぎしちみりえけせてべめれ]"
        "(?:替|比|合|違|打|書|当|出|込|組|直|取|立|分|付|上|下|落|抜|換|戻|入|置|残|返|終|始|続|過)[ぁ-ん]?|"
        # what follows a word and belongs to it (エージェント別, ヘッドショット率, サイレンサー付き, 3 ラウンド以上)
        "[ァ-ヺー\u4e00-\u9fffA-Za-z](?:[別率用製側順型帯内外氏間](?![ァ-ヺー違])|付き|入り|済み|以上|以下|未満|以外|同士|目)|"
        "eスポーツ|名前#タグ"
    ),
    "zh-TW": re.compile(
        "重新啟動|重新安裝|重新整理|健康檢查|生命週期|法定人數|基礎架構|專有名詞|強制執行|事件驅動|應用程式|作業系統|"
        "即時比分|再試一次|由小到大|由大到小|符合條件|地理位置|保持一致|僅供參考|基本操作|內部結構|客戶資料|使用者|"
        "擁有者|其他人|所有人|代理人|機器人|自衛隊|目的地|路由器|路由表|程式碼|指令碼|資料夾|伺服器|排行榜|最高分|"
        "右上角|左上角|有沒有|為什麼|全部都是|記憶體|主控台|頭條新聞|彈道飛彈|找不到|看不到|看不見|查不到|的話(?!題)|"
        "目前為止|從今天起|另一邊|下一場|下一步|第一篇|第一步|第一次|繼續執行|風險管理|派上用場|因人而異|各不相同|"
        "登入後|對外|之前|以內|以外|實際上|原則上|網路上|"
        "查看|日誌|等待|等級|等同|等到|常駐|牌位段?|對應|對手|答對|映像|域名|用戶|權限|權杖|即可|別名|名稱|額外|允許|定義|"
        "區分|區塊|版本|磁碟|存放|儲存|放在|好友|隊友|元件|變更|讀取|閱讀|了解|別的|部位|帳號|稽核|輸入|命中|到處|"
        "讓給|後移|性比|技能|物種|上限|過年|到達|而是|或是|文中|本身|致電|關聯|運作|更新|還原|還有|才能|不是|已過期|"
        "應對|因應|首都|盤中|期指|台指期|年終|年末年初|上半年|下半年|子公司|法人|涉及|波及|半導體|人工智慧|再生能源|"
        "品牌|量產|出資|股價|免稅店|化妝品|電競|力推|訪美|留在|持有|示範|作弊|糾紛|攻打|製作|體系|體現|升至|意外|定居|"
        "取代|捕捉|見證|償還|款項|駭客|攝影機|執行長|助推器|廚房|人參|島上|以北|上海|韓國|韓文|時期|飯店|用地|"
        "週年|旨在|擊中|銷售|功能|戒指|託管|極左|極右|取得|下調|(?<!修)正在|僅剩|觀看|沉浸|頒獎|頒發|之一|漲勢|治療|確認|並非|處以|"
        "全方位|中長期|今天|安大略|巴基斯坦|紅十字|韓美|上個月|記者團|解決方案|臉書|無人機|影片|短影音|身分證|特斯拉|辦公|"
        "好萊塢|強硬派|溫和派|保守派|改革派|自主(?!張)|線下|量身|基礎設施|停火協議|說出|國際貨幣基金|新都市|"
        "竄改|這種|那種|某種|各種|"
        "對戰|配對|官方|回合|隊伍|隊友|特務|擊殺|死亡|造型|準星|靈敏|玩家|戰績|勝率|積分|排位|選用|賽季|階段|地圖|據點|"
        "進攻|防守|攻方|守方|輻能|核心|經濟|連勝|連敗|數據|數值|統計|最愛|收藏|商店|任務|契約|登入|金鑰|下載|安裝|"
        "重新|檢查|再試|稍後|無法|可能|顯示|瀏覽|頁面|網站|資料|來源|推估|自己|需要|開始|結束|選擇|設定|比較|自動|開機|生命|"
        "本站"
    ),
}
#: Between the items of a list: a break after one is good in a phrase that must break anyway.
LIST_DOTS = "・／"
#: Marks written twice, which stay together.
DASHES = "—―─…‥"
OPENING = set("（「『【〈《［([{")
CLOSING = set("、。，．；：！？）」』】〉》］)]}・…ーゃゅょっぁぃぅぇぉャュョッァィゥェォ々")
TRAILING = re.compile(r"[，。、；：！？）」』\s\u2060]+$")
#: Chinese characters that go with the words after them, when the model leaves one alone (each, every, this, and...).
LEADS = set("各每這那第與和及並把被從在對很再又不沒只也就都哪該某最更多幾兩未還已並可")
CJK = "\u3041-\u30ff\u3400-\u4dbf\u4e00-\u9fff"
#: Text with none of these letters (English, "another site’s search") breaks at its spaces, as the browser does it.
ASIAN = re.compile(rf"[{CJK}\uac00-\ud7a3]")
#: Spaces that are no place to break: after a word in Latin letters or a number before Japanese or Chinese
#: ("Riot ID を", "60 試験"), and between such text and a number after it ("資格 60", "約 1 分").
HELD_SPACE = re.compile(rf"(?<=[A-Za-z0-9.)\]]) (?=[{CJK}])|(?<=[{CJK}]) (?=[0-9])")
#: A number with its counter or unit, and the word that belongs to it (6か月, 7億1000万人, 2月15日, 第28回, 3時間後).
NUMBER = re.compile(
    r"第?(?:[0-9０-９][0-9０-９.,．，]*[兆億万萬年月])*[0-9０-９][0-9０-９.,．，]*[ \u00a0]?[十百千万億兆萬]*[ \u00a0]?"
    r"(?:[かカヶヵケ箇個][月国所年]?|ウォン|米?ドル|ユーロ|ポンド|円|元|人民元|ルピー|パーセント|ポイント|"
    r"[美韓日歐港台]元|日圓|英鎊|港幣|盧布|盧比|"
    r"キロ|メートル|トン|ミリ|セント|ページ|サイト|ミッション|バイト|"
    r"[年月週日時分秒][間]?|[小][時]|分鐘|名|人|件|回|次|本|台|臺|社|家|歳|歲|位|度|点|點|章|問|題|枚|頭|匹|隻|機|艘|段階|戸|戶|棟|校|票|句|"
    r"文|行|語|種|類|種類|段|[号號][機机]?|番|割|倍|つ|처|明|處|座|架|輛|両|塊|項|篇|則|部|條|步|歩|级|級|代)?"
    r"(?:間|目(?![標的指次])|後|前|内|內|末|初め|度|上旬|中旬|下旬|以上|以下|以内|以內|未満|未滿|ぶり|ごと|分|來|来|連勝|連敗|連覇)?"
    # Chinese numerals with their measure word (同一個, 一張, 數十張, 近幾個月, 數十萬韓元)
    r"|[幾數][十百千萬億]+[多餘]?(?:[美韓日歐港台]?元|[人名家輛棟台])?"
    r"|[一二三四五六七八九十兩幾數每][十百千]?(?:個月|[個件張次位名天週年場局回條種項頁行句字隊輪顆把套處倍成])"
)
#: What never starts a line in Japanese: small kana, the long mark, closing marks (NewsBridge: machine translations
#: put Latin brackets and dots around Japanese words, where the model cuts).
NEVER_FIRST = set(
    "ァィゥェォッャュョヮヵヶぁぃぅぇぉっゃゅょゎーゝゞヽヾ々」』】）〕］〉》、。，．・：；！？…‥%％)]}!?,.:;"
)
#: A katakana word up to this long is never cut (「サ|ポーターズ」); a longer one only before a word it ends with
#: (「アカウント|レベル」「オープンソース|ライブラリ」).
KATAKANA_WORD = 7
KATAKANA = re.compile("[ァ-ヺー]+")
#: A Korean name in katakana, whose first part is too short to end a line (「イ・スンミョン」「パク・ソンスン」).
#: Two letters, or one of the family names of three: 「マップ・サーバー」 is a list.
KOREAN_NAME = re.compile(
    "(?<![ァ-ヺー・])(?:[ァ-ヺー]{1,2}|チョン|チャン|クォン|ファン)・[ァ-ヺー]{2,6}(?![ァ-ヺー・])"
)
#: Words that long katakana names are made of: a place to break before them.
KATAKANA_ENDS = re.compile(
    "アカウント|アカデミー|アプリ|アワード|イベント|インターフェース|インテリジェン[スト]|インフラストラクチャ|インフラ|エージェント|"
    "エコシステム|エディション|エンジニアリング|エンターテインメント|オペレーション|カンパニー|キャピタル|キャンペーン|"
    "クラウド|クリエイター|クレジット|グループ|コミュニケーション|コミュニティ|コレクション|コンテンツ|コンピューティング|サービス|サプライヤー|"
    "システム|スクリーン|スコア|スタジオ|セキュリティ|セミコンダクター|センター|ソフトウェア|ソリューション|テクノロジー|"
    "トランスフォーメーション|ドラマ|ネットワーク|バスケット|パートナー|ファクトリー|ファンド|フェスティバル|"
    "フレームワーク|プラットフォーム|ブランド|プロジェクト|プロバイダー|プロファイル|ホールディングス|ボード|マーケット|"
    "マネジメント|メーカー|メンバーシップ|モビリティ|ライブラリ|ランキング|リーグ|レベル"
)
#: What never ends a line: a small っ, opening marks.
NEVER_LAST = set("っッ「『【（〔［〈《([{")
#: Chinese particles, which belong to the word before them (「叢集的」「定義了」).
PARTICLES = re.compile("的(?!確)|了(?!解|不起)|[嗎呢吧們]")
#: Chinese characters that never end a line before another: not, each, this, most, more, very, a few.
LEADING = re.compile("[不未每各該此這那哪第最更很幾](?=[\u4e00-\u9fff])")
#: A long name in kanji alone, which may be cut at the model's less sure places (「中国全国人民代表大会|常務委員会」).
LONG_NAME = re.compile("[\u3400-\u4dbf\u4e00-\u9fff々]{7,}")
#: Where a part of such a name ends (「多目的無人機|複合飛行試験」), not inside 院長, 会議, 機関 and the like.
NAME_ENDS = re.compile("(?<=[会院部省庁局署館社店県市区者的性化用品機器法案権])(?![長議員社場談計合品隊門関能構数])")
#: A short name or remark in brackets, which stays whole (「《Match法案》|通過」「|（綜合第二報）」).
BRACKETED = re.compile(
    "《[^《》 \u3000]{1,8}》|『[^『』 \u3000]{1,6}』|「[^「」 \u3000]{1,6}」|（[^（） \u3000]{1,6}）"
)
#: A range written with a wave dash (「web-21〜23」): a word joiner on each side keeps it on one line.
RANGE = re.compile("(?<=[〜～])(?=[0-9])|(?<=[0-9A-Za-z])(?=[〜～])")
#: Little words that are never cut in two (「ニュースな|ど」「：な|ぜ」).
LITTLE_WORDS = re.compile(
    "など|まで|から|より|ます|です|でき|した|して|ない|こと|もの|ため|ここ|それ|その|この|なぜ|どこ|どう|どの|だれ|まだ|もう"
)
#: Korean text, and the marks its headlines join words with (「화롄·타이둥 휴교·휴업」「접근…화롄」): a place to break.
HANGUL = re.compile("[\uac00-\ud7a3]")
KOREAN_JOINS = re.compile(r"([·…])(?=[^\s<])")
#: A closing bracket with a particle after it (hiragana, Hangul): a word joiner keeps them together.
AFTER_BRACKET = re.compile(r"(?<=[)\]）」』】])(?=[\u3041-\u309f\uac00-\ud7a3])")


#: The page in pieces: comments, elements whose text is not shown as text or must stay as written (kept whole),
#: tags, and the text between them.
_PIECES = re.compile(
    r"<!--.*?-->"
    r"|<(script|style|textarea|title|template|option|pre|code|kbd|samp|svg)\b[^>]*>.*?</\1\s*>"
    r"|<[^>]*>|[^<]+|<",
    re.DOTALL | re.IGNORECASE,
)


#: Elements that stay on one line (buttons, menus, tabs, badges): no ``<wbr>`` inside them, since Chrome breaks at
#: one even under ``white-space: nowrap`` (「深色模式：/自動」「同じ/パーティー」).
_ONE_LINE = {"button", "summary", "label", "nav"}
#: Longer text is a sentence, whatever it is in (「各ラウンドが終わった時点の数字です。」 as a summary): it may break.
_SENTENCE = 15
#: ...and any element with one of these classes.
_ONE_LINE_CLASS = re.compile(r"""\sclass="[^"]*\b(?:badge|chip|mvp-tag|pn|tag|home-link|home-tab)\b""")
_TAG = re.compile(r"<(/?)([a-zA-Z][\w-]*)")


def mark_page(page: str, lang: str) -> str:
    """A drawn HTML page with ``mark`` applied to the text between its tags (only text with letters beyond ASCII:
    English needs nothing), except inside elements kept on one line (``_ONE_LINE``)."""
    out = []
    held = ""  # the element kept on one line we are inside, and how deep in elements of its name
    depth = 0
    for found in _PIECES.finditer(page):
        piece = found.group()
        if piece[0] == "<":
            # a page has thousands of tags, but few different ones
            name, closing, one_line = _tag(piece) if len(piece) <= TAG_KEPT else _read_tag(piece)
            if held:
                if name == held:
                    depth += -1 if closing else 1
                    if not depth:
                        held = ""
            elif one_line:
                held, depth = name, 1
        elif not piece.isascii():
            if not held or len(piece.strip()) >= _SENTENCE:
                piece = mark(html.unescape(piece), lang)
            elif held in _ONE_LINE:  # only its spaces (「プレイヤー 3（任意）」); a name keeps its own
                piece = html.escape(_hold(html.unescape(piece)))
        out.append(piece)
    return "".join(out)


#: Tags up to this long are remembered (a whole drawing or script is one piece too, and is not).
TAG_KEPT = 300


def _read_tag(piece: str) -> tuple[str, bool, bool]:
    """What ``mark_page`` asks about a tag: its name ("" when nothing can be inside it), whether it closes an element,
    and whether it opens one that stays on one line."""
    tag = _TAG.match(piece)
    if not tag or piece.endswith("/>"):
        return "", False, False
    closing, name = tag.group(1) == "/", tag.group(2).lower()
    return name, closing, not closing and (name in _ONE_LINE or bool(_ONE_LINE_CLASS.search(piece)))


_tag = lru_cache(maxsize=4096)(_read_tag)


@lru_cache(maxsize=4096)
def mark(text: str, lang: str) -> str:
    """``text`` escaped for HTML, with ``<wbr>`` between its phrases when it is Japanese or Chinese.
    ``lang``: the page's language, which says what text in kanji alone is."""
    if len(text) <= SHORT:
        return html.escape(text)
    text = _hold(text)
    marked = _marked(text, _language(text, lang))
    return KOREAN_JOINS.sub(r"\1<wbr>", marked) if HANGUL.search(text) else marked


def _hold(text: str) -> str:
    """``text`` with the spaces and places where no line breaks: 「Riot ID を」「資格 60 試験」「21〜23」."""
    if not ASIAN.search(text):
        return text
    text = HELD_SPACE.sub("\u00a0", LATIN_WORDS.sub(_one_line, text))
    return RANGE.sub("\u2060", AFTER_BRACKET.sub("\u2060", text))


def _one_line(words: re.Match) -> str:
    name = words.group()
    return name.replace(" ", "\u00a0") if name.count(" ") == 1 and len(name) <= NAME else name


def _language(text: str, lang: str) -> str:
    """The model for ``text``: Japanese when it has kana, else for kanji the page's language (Chinese on a page
    in neither), else none ("")."""
    if any("\u3041" <= c <= "\u30ff" or "\u31f0" <= c <= "\u31ff" or "\uff66" <= c <= "\uff9f" for c in text):
        return "ja"
    if any("\u4e00" <= c <= "\u9fff" or "\u3400" <= c <= "\u4dbf" for c in text):
        return lang if lang in MODELS else "zh-TW"
    return ""


def _marked(text: str, lang: str) -> str:
    if not lang:
        return html.escape(text)
    found = _cuts(text, _model(lang))
    rules = NUMBER, WORDS[lang], BRACKETED
    whole = {i for rule in rules for word in rule.finditer(text) for i in range(*_inside(word))}
    counted = {number.end() for number in NUMBER.finditer(text) if not re.search(r"[\d\s]$", number.group())}
    if lang == "ja":
        whole |= _never_cut(text)
    else:
        whole |= {word.start() for word in PARTICLES.finditer(text)} | {word.end() for word in LEADING.finditer(text)}
    scores = {i: score for i, score in found.items() if i not in whole and _may_break(text, i, lang)}
    cuts = {i: score for i, score in scores.items() if score > THRESHOLD[lang]}
    scores |= {
        i: found[i] for i in counted - whole if 0 < i < len(text) and _kanji(text[i])
    }  # 「2500億ドル分|調達する」
    if lang == "zh-TW":
        _before_leads(text, cuts, scores)
        _join_singles(text, cuts)
    # A phrase ends at the space before a number (「ファイルを 66 個」): that space may break again
    open_spaces = {
        i for i, score in found.items() if score > THRESHOLD[lang] and text[i] == "\u00a0" and text[i + 1].isdigit()
    }
    edges = sorted({0, len(text), *cuts, *open_spaces, *(i for i, char in enumerate(text) if char in " \u3000")})
    if lang == "ja":  # never 「使用|率」
        rest = {
            i: _in_name(text, i - name.start(), i, found[i])
            for name in LONG_NAME.finditer(text)
            for i in range(*_inside(name))
            if i not in whole
        }
    else:  # below that the Chinese model cuts words (「攻|打」「雨|林」)
        rest = scores
        scores = {i: LESS_SURE if _seam(text, i) and score < LESS_SURE else score for i, score in scores.items()}
        scores = {i: score for i, score in scores.items() if score >= LESS_SURE}
    places = sorted({*cuts, *_split_long(text, edges, scores, rest)})
    # A sentence does not end on a line of one or two characters (「…と|なる。」), unless what it joins is long
    if places and len(text) >= 12 and len(TRAILING.sub("", text[places[-1] :])) <= 2:
        before = max(edge for edge in {0, *edges, *places[:-1]} if edge < places[-1])
        if len(text) - before <= LONG + 2:
            places.pop()
    open_spaces |= _too_long(text, sorted({*edges, *places}))
    out = []
    for i, char in enumerate(text):
        if i in open_spaces:
            out.append(" ")
            continue
        if i in places:
            out.append("<wbr>")
        out.append(html.escape(char))
    return "".join(out)


def _too_long(text: str, edges: list[int]) -> set[int]:
    """The held space to open in a phrase longer than a card is wide, the one nearest to its middle: the skin
    「タスクフォース 809 バディー」 ran out of its card on both sides."""
    spaces = set()
    for a, b in pairwise(edges):
        # not the one inside a name in Latin letters (「Riot ID」), which take about half the room of a kana
        held = [
            i for i in range(a + 2, b - 2) if text[i] == "\u00a0" and not (_latin(text[i - 1]) and _latin(text[i + 1]))
        ]
        if held and sum(0.55 if char.isascii() else 1 for char in text[a:b].strip()) > LAST_RESORT:
            spaces.add(min(held, key=lambda i: abs(i - (a + b) / 2)))
    return spaces


def _never_cut(text: str) -> set[int]:
    """The places in Japanese ``text`` where a line never breaks: inside a katakana word, before a mark or small kana
    that never starts a line, after a small っ or an opening mark, between a number and its unit (「50|回」), and inside 「か月」."""
    held = set()
    for word in KATAKANA.finditer(text):
        if len(word.group()) <= KATAKANA_WORD:
            held.update(range(word.start() + 1, word.end()))
        else:  # オープンソース|ライブラリ
            ends = {word.start() + part.start() for part in KATAKANA_ENDS.finditer(word.group())}
            held.update(set(range(word.start() + 1, word.end())) - ends)
    for word in KOREAN_NAME.finditer(text):
        held.update(range(*_inside(word)))
    for word in LITTLE_WORDS.finditer(text):
        held.add(word.start() + 1)
    for i in range(1, len(text)):
        before, after = text[i - 1], text[i]
        month = before in "かカヵケヶ" and after in "月所国年" and text[i - 2 : i - 1].isdigit()
        until = before in "〜～" and after.isdigit()  # 21〜23
        if after in NEVER_FIRST or before in NEVER_LAST or (before.isdigit() and not after.isspace()) or month or until:
            held.add(i)
    return held


def _in_name(text: str, at: int, i: int, score: float) -> float:
    """How good a place is ``at`` characters into a long name in kanji: the model does not know these names (only a
    high score says something), whose words are mostly of two characters and end in 会, 院, 品 or the like
    (「多目的無人機|複合飛行試験」「世界代表者大会|輸出商談会」「必需品|法定安全在庫」)."""
    return (score if score > -300 else -900) + 300 * (at % 2 == 0) + 400 * bool(NAME_ENDS.match(text, i))


def _inside(word: re.Match) -> tuple[int, int]:
    return word.start() + 1, word.end()


def _may_break(text: str, i: int, lang: str) -> bool:
    """No break inside a run of Latin letters and digits ("InfoQ"), nor next to a space (a break is there already,
    or none may be) or a word joiner, nor after an opening bracket or before a closing one (a ``<wbr>`` would allow
    it), nor in Japanese between two kanji (「架|空データ」 is one word; 「毎時|集めて」 may stay together)."""
    before, after = text[i - 1], text[i]
    if (_latin(before) and _latin(after)) or _held(before) or _held(after):
        return False
    if before in OPENING or after in CLOSING:  # never 「（ / 「表示」」
        return False
    if before == after and before in DASHES:  # 「7選―― / そして」, not 「7選― / ―そして」
        return False
    return not (lang == "ja" and _kanji(before) and _kanji(after))


def _seam(text: str, i: int) -> bool:
    """Whether the text changes its kind at ``i``: at a bracket, after 「…」, or between Chinese and a name in Latin
    letters (「取代|TGV」「1萬300日圓|（約」), a place that is good in a phrase that must break somewhere."""
    before, after = text[i - 1], text[i]
    if after in OPENING or before in "）」』】》…":
        return True
    if _kanji(before):
        return bool(LATIN_NAME.match(text, i))
    return _kanji(after) and bool(LATIN_NAME.fullmatch(text[max(0, i - 3) : i]))


def _split_long(text: str, edges: list[int], scores: dict[int, float], rest: dict[int, float]) -> list[int]:
    """More places inside the phrases longer than ``LONG``: the model's next best one, preferably near the middle,
    until each piece is short enough or no place is left. Never leaves fewer than two characters. ``rest``: worse
    places, for a phrase longer than ``LAST_RESORT`` that has no other."""
    found = []
    todo = list(pairwise(edges))
    while todo:
        a, b = todo.pop()
        size = len(text[a:b].strip(CLAUSE_ENDS + " \u00a0\u2060\u3000（「『("))
        if size <= LONG:
            continue
        near = lambda i, score: score - 40 * abs(i - (a + b) / 2)  # noqa: B023 (used in this round only)
        # after 「…」 and 「・」 first (a headline's halves, a list's items), then the surer and the nearer to the middle
        first = a + (text[a] in " \u3000")  # the space before the phrase is none of its characters
        inside = [
            (near(i, score) + _liking(text, i), i)
            for i, score in scores.items()
            if first + 2 <= i <= b - 2
            and (min(i - first, b - i) >= 5 or not _in_katakana(text, i))
            and (size > LAST_RESORT or not _ending(text, i))
        ]
        if not inside and size > LAST_RESORT:
            inside = [(near(i, score), i) for i, score in rest.items() if first + 3 <= i <= b - 3]
        if not inside:
            continue
        cut = max(inside)[1]
        found.append(cut)
        todo += [(a, cut), (cut, b)]
    return found


def _in_katakana(text: str, i: int) -> bool:
    """Whether a place is inside a run of katakana, not before a word it ends with."""
    return bool(KATAKANA.match(text[i - 1]) and KATAKANA.match(text[i])) and not KATAKANA_ENDS.match(text, i)


def _liking(text: str, i: int) -> int:
    """How much better (or worse) a place is than the model says."""
    before = text[i - 1]
    if before == "…" or (KATAKANA.match(before) and KATAKANA_ENDS.match(text, i)):
        return 1500
    if before in LIST_DOTS:
        return 600
    leads = before in LEADS and _kanji(text[i])  # 「美對|中管制」
    return -2000 if leads or _ending(text, i) else 0


def _ending(text: str, i: int) -> bool:
    """An ending or a particle, which belongs to the word before it (「2027年末|までに」), as a kanji does to a
    Latin word (「AI供應|鏈」)."""
    return "\u3041" <= text[i] <= "\u309f" or (_kanji(text[i - 1]) and any(map(_latin, text[max(0, i - 3) : i - 1])))


def _before_leads(text: str, cuts: dict[int, float], scores: dict[int, float]) -> None:
    """Chinese: a break after a character that leads the words after it (``LEADS``) moves before it, when the model
    has nothing against it (「地圖與|特務」 -> 「地圖|與特務」)."""
    for i in sorted(cuts):
        if text[i - 1] in LEADS and i - 1 not in cuts and scores.get(i - 1, -1) > LEAD_SCORE:
            del cuts[i]
            cuts[i - 1] = scores[i - 1]


def _join_singles(text: str, cuts: dict[int, float]) -> None:
    """No chunk of one character (「每|小|時」, 「站，」, 「）」): it joins the chunk before it (「瀏覽器裡的」), or the
    one after it at the start, after punctuation, when it leads the words after it (``LEADS``: 「各特務」「並列」) or
    is the same character again (「看看」). A space ends a chunk too (「創高　新發行」)."""
    while True:
        edges = [0, *sorted(cuts), len(text)]
        for a, b in reversed(list(pairwise(edges))):  # from the end: 「與|各|特務」 -> 「與各特務」
            head, *_, tail = parts if len(parts := re.split("[ \u3000]", text[a:b])) > 1 else ("", "")
            if len(tail) == 1 and b in cuts:
                del cuts[b]
                break
            if len(head.rstrip(CLAUSE_ENDS)) == 1 and a in cuts:
                del cuts[a]
                break
            chunk = text[a:b].strip().rstrip(CLAUSE_ENDS)
            if len(chunk) > 1 or (a not in cuts and b not in cuts):
                continue
            forward = (
                a not in cuts
                or chunk in LEADS
                or text[a - 1] in CLAUSE_ENDS
                or text[a - 1].isspace()
                or text[a] == text[b : b + 1]  # 「看看吧」
            )
            del cuts[b if forward and b in cuts else a]
            break
        else:
            return


def _kanji(char: str) -> bool:
    return "\u4e00" <= char <= "\u9fff" or "\u3400" <= char <= "\u4dbf" or char in "々〆"


def _held(char: str) -> bool:
    return char.isspace() or char == "\u2060"


def _latin(char: str) -> bool:
    """A letter (with an accent too: 「Noël」), a digit or a mark inside names and addresses."""
    return (char.isalnum() and char < "\u0250") or char in "#-_./:'"


@cache
def _model(lang: str) -> dict:
    model = json.loads((PACKAGE / "phrases" / MODELS[lang]).read_text(encoding="utf-8"))
    model["_base"] = -sum(sum(group.values()) for group in model.values()) * 0.5
    return model


def _cuts(sentence: str, model: dict) -> dict[int, float]:
    """BudouX's Parser.parse without its last step: for each character i how sure the model is of a break before it
    (the sum of the scores of the characters around it; BudouX breaks above 0). In order."""
    get = lambda group, key: model.get(group, {}).get(key, 0)  # noqa: E731
    cuts = {}
    for i in range(1, len(sentence)):
        score = model["_base"]
        if i > 2:
            score += get("UW1", sentence[i - 3])
        if i > 1:
            score += get("UW2", sentence[i - 2])
        score += get("UW3", sentence[i - 1])
        score += get("UW4", sentence[i])
        if i + 1 < len(sentence):
            score += get("UW5", sentence[i + 1])
        if i + 2 < len(sentence):
            score += get("UW6", sentence[i + 2])
        if i > 1:
            score += get("BW1", sentence[i - 2 : i])
        score += get("BW2", sentence[i - 1 : i + 1])
        if i + 1 < len(sentence):
            score += get("BW3", sentence[i : i + 2])
        if i > 2:
            score += get("TW1", sentence[i - 3 : i])
        if i > 1:
            score += get("TW2", sentence[i - 2 : i + 1])
        if i + 1 < len(sentence):
            score += get("TW3", sentence[i - 1 : i + 2])
        if i + 2 < len(sentence):
            score += get("TW4", sentence[i : i + 3])
        cuts[i] = score
    return cuts
