"""通知領域（タスクバーの右）のアイコンと、Windows の通知。ウィンドウのある PC アプリだけ（desktop.py）。

- アイコン: 左クリックでアプリのウィンドウを戻す。右クリックで「開く」「終了」
- 通知（Windows 10 / 11 では通知センターに残るトースト）: 持ち主がアプリの外にいる間の、試合成立（pc.Alert）と
  Hangar の変換の完了。押すとウィンドウが戻り、そのページを開く

VALORANT の邪魔を決してしないように: ゲームのウィンドウが前面にある間は何も出さない（ゲーム自身が知らせる。
Windows もゲーム中は通知を抑える）。アプリのウィンドウが前面にあるときも出さない（もう見ている）。
アイコンと通知は WinForms の NotifyIcon（pywebview のウィンドウと同じ .NET、同じ UI スレッド）: 新しい部品は要らない。"""

from __future__ import annotations

import contextlib
import sys
import threading
from collections.abc import Callable

from valtracker import pc

#: メニューの文（訳は locale.py。Windows の表示言語で: desktop.dialog_lang）。
OPEN, QUIT = "ウィンドウを開く", "終了する"
#: 試合成立の通知。
MATCH_TITLE = "試合が見つかりました"
MATCH_TEXT = "押すとライブのページを開きます。"
#: 初めて × で通知領域にしまったときに 1 回だけ。
STILL_HERE = "通知領域で動き続けています。終わるにはアイコンを右クリック →「終了する」。"
WORDS = (OPEN, QUIT, MATCH_TITLE, MATCH_TEXT, STILL_HERE)
#: 通知を出しておく時間（ミリ秒。Windows 10 からは Windows が決めるので目安）。
SHOWN_MS = 6000
#: NotifyIcon.Text の上限（Windows の決まり）。
TIP = 63


class Tray:
    """アイコンと通知。``front()``: 前面のウィンドウ（pc.Windows.front と同じ形）。``mine()``: アプリのウィンドウの
    ハンドル（無い間は 0）。``say(words)``: 文の訳。``bring(page)``: ウィンドウを戻して ``page`` を開く
    （page が None ならそのまま）。``quit()``: アプリを閉じる。"""

    def __init__(
        self,
        name: str,
        front: Callable[[], tuple[int, str, str]] | None,
        mine: Callable[[], int],
        say: Callable[[str], str],
        bring: Callable[[str | None], None],
        quit: Callable[[], None],
        pages: list[tuple[str, str]] | None = None,
    ):
        self.name, self.front, self.mine, self.say, self.bring, self.quit = name, front, mine, say, bring, quit
        #: メニューの上に並べるページ（Hangar の各サイト）: [(訳した文, ページ)]。押すとウィンドウを戻してそこを開く。
        self.pages = list(pages or ())
        self.icon = None  # NotifyIcon（Windows、ウィンドウができてから）
        self.form = None
        self._page: str | None = None  # 最後の通知が開くページ
        self._lock = threading.Lock()

    # --- いつ知らせるか（テストできる部分） --------------------------------------

    def quiet(self) -> str:
        """今は知らせない理由（"game" ゲームが前面、"app" アプリが前面）か、知らせてよければ ""。"""
        if self.front is None:
            return ""
        try:
            handle, title, kind = self.front()
        except Exception:  # 前面がわからない: ゲームかもしれないので出さない
            return "game"
        if pc.is_game(title, kind):
            return "game"
        mine = self.mine()
        if mine and handle == mine:
            return "app"
        return ""

    def notify(self, title: str, text: str, page: str | None = None) -> str:
        """通知を出す。出したら ""、出さなければその理由（quiet の答えか "none": アイコンが無い）。"""
        why = self.quiet()
        return why or self.show(title, text, page)

    def show(self, title: str, text: str, page: str | None = None) -> str:
        """前面に何があっても出す（notify から。ビルドのテストは VAL_TRAY_TEST で直接）。"""
        with self._lock:
            icon, form = self.icon, self.form
            if icon is None or form is None:
                return "none"
            self._page = page

        def work():
            icon.BalloonTipTitle = title[:TIP]
            icon.BalloonTipText = text[:255]
            icon.ShowBalloonTip(SHOWN_MS)

        try:
            _on_ui(form, work)
        except Exception as error:  # ウィンドウが閉じる途中など: 知らせないだけ
            print(f"tray: {type(error).__name__}", flush=True)
            return "none"
        print("tray: notified", flush=True)
        return ""

    def clicked(self) -> None:
        """通知が押された: ウィンドウを戻してそのページへ。"""
        with self._lock:
            page, self._page = self._page, None
        self.bring(page)

    # --- Windows ------------------------------------------------------------

    def attach(self, form) -> bool:
        """ウィンドウ（WinForms の Form）ができたら、そのスレッドでアイコンを置く。Windows でなければ何もしない。"""
        if sys.platform != "win32" or form is None:
            return False

        def work():
            import clr  # pythonnet: pywebview のウィンドウがすでに読み込んでいる

            clr.AddReference("System.Windows.Forms")
            clr.AddReference("System.Drawing")
            from System.Drawing import Icon, SystemIcons
            from System.Windows.Forms import ContextMenuStrip, MouseButtons, NotifyIcon

            icon = NotifyIcon()
            try:
                icon.Icon = Icon.ExtractAssociatedIcon(sys.executable)
            except Exception:  # アイコンの無い python.exe など
                icon.Icon = SystemIcons.Application
            icon.Text = self.name[:TIP]
            from System.Windows.Forms import ToolStripSeparator

            menu = ContextMenuStrip()
            for words, page in self.pages:
                menu.Items.Add(words).Click += self._opener(page)
            if self.pages:
                menu.Items.Add(ToolStripSeparator())
            menu.Items.Add(self.say(OPEN)).Click += lambda *_: self.bring(None)
            menu.Items.Add(self.say(QUIT)).Click += lambda *_: self.quit()
            icon.ContextMenuStrip = menu

            def on_click(_, event):
                if event.Button == MouseButtons.Left:
                    self.bring(None)

            icon.MouseClick += on_click
            icon.BalloonTipClicked += lambda *_: self.clicked()
            icon.Visible = True
            return icon

        try:
            made = _on_ui(form, work)
        except Exception as error:  # 古い .NET など: アイコンと通知が無いだけ
            print(f"tray: no icon: {type(error).__name__}: {str(error)[:200]}", flush=True)
            return False
        with self._lock:
            self.icon, self.form = made, form
        print("tray: icon shown", flush=True)
        return True

    def _opener(self, page: str):
        return lambda *_: self.bring(page)

    def close(self) -> None:
        """アイコンを消す（消さないとアプリを閉じたあとも、マウスが通るまで残る）。"""
        with self._lock:
            icon, form, self.icon, self.form = self.icon, self.form, None, None
        if icon is None:
            return

        def work():
            icon.Visible = False
            icon.Dispose()

        with contextlib.suppress(Exception):  # ウィンドウがもう無い: 直接
            if form is not None and not bool(getattr(form, "IsDisposed", False)):
                _on_ui(form, work)
                return
            work()


def _on_ui(form, work):
    """``work()`` を WinForms の UI スレッドで（desktop._on_ui と同じ）。"""
    if not getattr(form, "InvokeRequired", False):
        return work()
    from System import Func, Object

    return form.Invoke(Func[Object](work))
