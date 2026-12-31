"""Windows アプリとしての VAL Tracker: ``python -m valtracker.desktop``、
または VALTracker.exe（.github/workflows/desktop.yml が desktop/VALTracker.py からビルド）。

サイト自身のページを、この PC だけ（127.0.0.1、空いているポート）
でアプリ専用のウィンドウ（WebView2: Windows に入っている Edge のエンジン）に出し、
この PC の Riot Client でサインインする（localclient.py）: 何も貼らなくてよく、
クライアントが試合成立を言った瞬間に /live が切り替わる。

VALORANT の邪魔を決してしないように作る:

- ゲームには一切触らない: プロセスやメモリを読み書きせず、上に何も描かず（オーバーレイ無し）、キーもクリックも送らない。
  サイトと同じく、Riot Client のローカル API と Riot のサーバーと話すだけ
- 通常より低い優先度で動くので、プロセッサーはゲームが先に使う（ウィンドウのプロセスも引き継ぐ。
  Chromium が自分で上げるいくつかは戻す）。Windows 11 の効率モードで、メモリも Windows が先に取り戻す
- ウィンドウはグラフィックカードもアニメーションも使わずに描く: GPU はゲームのもの
- 毎秒聞く代わりに Riot Client のイベントを待ち、隠れているか最小化されたウィンドウは何も聞かない
- 自分を前面に出さない（フルスクリーンのゲームのフォーカスを奪う）
  : 持ち主がほかのプログラムにいる間の試合成立はタスクバーのボタンを光らせ、ゲームが前面にあるときは何もしない（pc.py）
- サイトの裏の仕事（混む時間の推定のためにほかのプレイヤーを見る）は止める

ブラウザーに包まれていないウィンドウに必要なもの: ほかのサイトのリンクは既定のブラウザーで開く（app.js）、戻る・進む・
再読み込みはボタンとキー（app.js）、絵やカレンダーのファイルの保存は場所を聞く、
ウィンドウは前に閉じた場所と大きさで開く（window.json）、新しいビルドは全ページで知らせる（起動 1 分後、
そのあと数時間ごとにサイトに聞く: 小さなリクエスト 1 つ）、タイトルバーはページと同じ明暗（follow_look）。

サイトにはできずアプリができること: 持ち主のフレンドとそれぞれの居場所（friends.py）、
ほかのプログラムが前面にあるときの試合成立の通知と、Windows 起動時の最小化での開始（pc.py）、
この PC でアプリが読むもの全部のチェックアップ（checkup.py）、持ち主がボタンを押したときの自動更新（update.py）。"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import http.client
import json
import os
import random
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from valtracker import NAME, answers, create_app, i18n, jumplist, pc, release, tray, update, wishes
from valtracker.localclient import LocalClient, moment

#: 起動の時間を測る基準（このモジュールを読んだ時刻。ビルドしたアプリではほぼプロセスの開始）。
STARTED = time.perf_counter()

#: ウィンドウのエンジンに伝えること: グラフィックカード無し（VALORANT の GPU を使わない）。
#: 動きはサイトと同じ（2026-11-28、「ウェブの Apple みたいな動作がない」）: スクロールに結び付けた CSS だけで、
#: スクロールしている間しか描かない。Windows の「アニメーション効果」をオフにした人には prefers-reduced-motion で止まる。
#: ひとりでに動き続けるもの（ライブの点の点滅）はアプリでは止める（app.css の body.app）。
BROWSER_ARGUMENTS = "--disable-gpu --disable-features=ElasticOverscroll"
#: ウィンドウの最初の大きさと最小の大きさ（760 px 未満でサイトのスマホ向けレイアウト）。
SIZE, SMALLEST = (1180, 860), (400, 560)
#: 画面でウィンドウの下に空けておく場所: Windows のタスクバー。
TASKBAR = 48
#: ウィンドウが最初に開くページ: 持ち主のホーム（app_home.html）。試合が見つかればライブへ自分で移る（app.js）。
FIRST_PAGE = "/"
#: サーバーのスレッド: ページ、その絵、クライアントの次のイベントを待つページ。
THREADS = 8
#: アプリが動いている間持つもの: 2 回目の起動はこれを見つけ、2 つ起動せずにそう伝える。
MUTEX = "Local\\VALTracker.Desktop"
#: 同じタイトルのウィンドウのうちアプリのもの: WinForms はウィンドウのクラスにこう名前を付ける。
#: ほかのプログラムのウィンドウが同じタイトルのことがある（エクスプローラーで開いたデータフォルダーも "VAL Tracker"）。
WINDOW_CLASS = "WindowsForms10."
#: メッセージボックスの文（訳は locale.py。Windows の表示言語で出す: dialog_lang）。
ALREADY_OPEN = "VAL Tracker はすでに起動しています（タスクバーを確認してください）。"
IN_BROWSER = "ブラウザーで開きました。OK を押すと VAL Tracker を終了します。"
#: ウィンドウが無い理由（window() の答え。出せたら ""）と、
#: そのとき持ち主に聞くこと: ブラウザーは持ち主がそう言ったときだけ開く（ゲームの横のブラウザーこそアプリが避けたいもの
#: ）。
NO_RUNTIME, NO_PART = "runtime", "part"
NO_WINDOW = {
    NO_RUNTIME: "アプリのウィンドウを開けませんでした。Microsoft Edge WebView2 Runtime が見つかりません。",
    NO_PART: "アプリのウィンドウを開けませんでした。必要な部品を読み込めません。\nログ: {log}",
}
IN_BROWSER_INSTEAD = "代わりにブラウザーで開きますか？「いいえ」を選ぶと、何も開かずに終了します。"
#: 翻訳のテスト用の、メッセージボックスの全文。
DIALOGS = (ALREADY_OPEN, IN_BROWSER, *NO_WINDOW.values(), IN_BROWSER_INSTEAD, *tray.WORDS)
#: Windows の表示言語（LANGID）-> ページの言語。繁体字は台湾・香港・マカオ、ほかの中国語は簡体字なので英語の扱い。
WINDOWS_LANGS = {0x0411: "ja", 0x0412: "ko", 0x0404: "zh-TW", 0x0C04: "zh-TW", 0x1404: "zh-TW"}
#: インターネットから来たファイルに Windows が付ける印: ファイル本体の横にある 2 つ目のデータストリーム。
MARK = ":Zone.Identifier"
_held = []  # ミューテックスのハンドル。アプリが動いている間持つ
#: サイトが最新ビルドを答える場所（サイト自身のアドレスの後ろ）。
LATEST = "/app/latest"
#: サイトのリリースノート（tools.changes_json）と、読む大きさの上限。
CHANGES = "/changes.json"
CHANGES_BYTES = 512 * 1024
#: サイトに聞く時刻: 起動 1 分後（ウィンドウが開いている途中ではない）、そのあと 6 時間ごと。聞けなかったとき、
#: 最新ビルドがまだ作っている途中のときは 30 分後。
LOOK_FIRST, LOOK_EVERY, LOOK_AGAIN = 60.0, 6 * 3600.0, 1800.0
#: データフォルダーを別の場所にする環境変数（テスト、ビルドの確かめ）。
HOME_ENV = "VAL_DESKTOP_HOME"
#: 最新ビルドとリリースノートを聞くサイト（"" ならアプリの VAL_PUBLIC、つまり VAL Tracker 自身）。
SITE = ""
#: ビルドの --check で確かめるページ（パス、期待するステータス、Host）。
CHECKS: tuple = (
    ("/", 200, None),
    ("/live", 200, None),
    ("/live/state", 200, None),
    ("/live/next?after=-1", 200, None),
    ("/home/part", 200, None),
    ("/settings", 200, None),
    ("/friends", 200, None),
    ("/checkup", 200, None),
    ("/tools", 200, None),
    ("/", 403, "rebound.example"),
)


@dataclass(frozen=True)
class Identity:
    """このシェル（ウィンドウ、優先度、1 つだけの起動、更新）で動く別のアプリ: Home Page の Hangar（全サイト入り）。
    VAL Tracker 自身は既定のまま（adopt を呼ばない）。

    ``compose(folder, val)``: VAL Tracker の Flask アプリ（``mount`` に置いたもの）を受け取り、ウィンドウに出す
    WSGI アプリ（``wsgi_app`` 属性を持つもの）を返す。``val_folder``: データフォルダーの中の VAL Tracker の場所。"""

    name: str
    mutex: str
    home_env: str
    first_page: str
    site: str
    asset: str
    top: str
    exe: str
    page: str
    run_name: str
    agent: str
    mount: str
    val_folder: str
    compose: Callable
    checks: tuple = field(default=())
    #: 差分更新の一覧（リリースのファイルごとのハッシュと、それを入れた小さな zip。update.delta）。"" なら zip 全部。
    manifest: str = ""
    #: 通知領域のメニューとタスクバーのジャンプリストに並べるページ: ((文, ページ), ...)。文は said で訳す。
    pages: tuple | Callable = field(default=())
    #: 通知の種類（"match"、"y2"、"update" など）を出してよいか: 持ち主の設定（None ならいつも）。
    allowed: Callable[[str], bool] | None = None
    #: ウィンドウの上に自分のバー（戻る・進む・再読み込み、更新、設定）を持つアプリか。持つなら、VAL Tracker のページは
    #: 同じボタンと更新の知らせを出さず、アプリの設定はそのアプリのページに任せる。
    bar: bool = False


def adopt(me: Identity) -> None:
    """``me`` としてふるまう（main の前に 1 回）。ウィンドウのタイトル、メッセージボックス、ログ、データフォルダー、
    1 つだけ起動の印、Windows 起動時の登録名、更新の取り先とリンクが変わる。"""
    global NAME, MUTEX, HOME_ENV, FIRST_PAGE, SITE, CHECKS, IDENTITY
    NAME, MUTEX, HOME_ENV, FIRST_PAGE, SITE = me.name, me.mutex, me.home_env, me.first_page, me.site
    CHECKS = me.checks or CHECKS
    IDENTITY = me
    update.ASSET, update.TOP, update.EXE, update.AGENT = me.asset, me.top, me.exe, me.agent
    update.MANIFEST = me.manifest
    release.PAGE = me.page
    pc.RUN_NAME = me.run_name


#: adopt() で決まった別のアプリ（VAL Tracker 自身なら None）。
IDENTITY: Identity | None = None
#: 本当に終わる（通知領域の「終了する」、更新、--close-after、Windows の終了）: × で通知領域にしまわない。
QUITTING = threading.Event()
#: 通知領域のアイコンと通知（main が作る。ウィンドウの無い間・Windows でないときは通知しない）。
TRAY: tray.Tray | None = None


#: アプリのウィンドウ（main が作ったら入れる）: choose_folder がフォルダーの画面を出す先。
WINDOW: list = []


def choose_folder(start: str = "") -> str | None:
    """Windows のフォルダーを選ぶ画面（持ち主がボタンを押したとき: Hangar の Y2 Converter の保存先）。選んだフォルダーか
    None（やめた、ウィンドウが無い）。"""
    if not WINDOW:
        return None
    try:
        import webview

        found = WINDOW[0].create_file_dialog(webview.FileDialog.FOLDER, directory=start or "")
    except Exception as error:  # ウィンドウが閉じる途中など
        print(f"{NAME}: no folder dialog: {type(error).__name__}", flush=True)
        return None
    if isinstance(found, str):
        return found or None
    return str(found[0]) if found else None


def notify(title: str, text: str, page: str | None = None, kind: str = "") -> str:
    """Windows の通知（tray.Tray.notify）。持ち主がアプリの外にいるときだけ出る。出したら ""、出さなければ理由。
    Hangar の別のサイト（Y2 Converter の変換の完了）もこれで知らせる。``page``: 押したときに開くページ。
    ``kind``: 通知の種類。持ち主がその種類を切っていれば出さない（"off"）。"""
    allowed = IDENTITY.allowed if IDENTITY is not None else None
    if kind and allowed is not None:
        try:
            if not allowed(kind):
                return "off"
        except Exception:  # 設定が読めない: 既定どおり出す
            pass
    return TRAY.notify(title, text, page) if TRAY is not None else "none"


#: 動いている Riot Client の見張り（main が作る）と、サーバーのアドレス（serve のあと）。
LOCAL: LocalClient | None = None
BASE: list[str] = []
#: ウィンドウを戻してページを開く（main が入れる）: Hangar のミニウィンドウの「アプリで開く」。
BRING: list = []


def playing() -> bool:
    """持ち主がいまエージェント選択か試合中か（Riot Client が言うこと。わからなければ False）。Hangar の低負荷モード。"""
    if LOCAL is None:
        return False
    try:
        return moment(LOCAL.presence()) in update.PLAYING
    except Exception:  # 不明
        return False


def game_in_front() -> bool:
    """VALORANT のウィンドウが前面にあるか（Windows 自身が持つタイトルとクラスで。ゲームには何も送らない）。
    わからないときは True（迷ったら何も出さない）。"""
    side = pc.windows()
    if side is None:
        return False
    try:
        _, title, kind = side.front()
    except Exception:
        return True
    return pc.is_game(title, kind)


def busy() -> bool:
    """いまアプリが重い仕事（変換、再生リストの見回り）を待たせるべきか: 試合中か、ゲームが前面。"""
    return playing() or game_in_front()


def data_folder() -> Path:
    r"""設定、保存した一覧、絵: %LOCALAPPDATA%\VAL Tracker（VAL_DESKTOP_HOME で別の場所を指定できる）。"""
    named = os.environ.get(HOME_ENV)
    if named:
        return Path(named)
    home = os.environ.get("LOCALAPPDATA")
    return Path(home) / NAME if home else Path.home() / ".local" / "share" / "val-tracker"


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    kernel.GetPriorityClass.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    return kernel


def calm() -> list[str]:
    """このプロセス（と、優先度を引き継ぐウィンドウのプロセス）をゲームに譲らせる: 通常より低い優先度、
    効率モード（Windows 11: 遅いコア、低いクロック）、低いメモリ優先度。設定できたものを返す。"""
    if sys.platform != "win32":
        return []
    kernel, done = _kernel(), []
    me = kernel.GetCurrentProcess()
    if kernel.SetPriorityClass(me, 0x00004000):  # BELOW_NORMAL_PRIORITY_CLASS
        done.append("priority: below normal")

    class Throttling(ctypes.Structure):
        _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong), ("StateMask", ctypes.c_ulong)]

    class Memory(ctypes.Structure):
        _fields_ = [("MemoryPriority", ctypes.c_ulong)]

    # ProcessPowerThrottling (4): PROCESS_POWER_THROTTLING_EXECUTION_SPEED オン = EcoQoS
    throttling = Throttling(1, 1, 1)
    if kernel.SetProcessInformation(me, 4, ctypes.byref(throttling), ctypes.sizeof(throttling)):
        done.append("efficiency mode")
    # ProcessMemoryPriority (0): MEMORY_PRIORITY_BELOW_NORMAL (4)
    memory = Memory(4)
    if kernel.SetProcessInformation(me, 0, ctypes.byref(memory), ctypes.sizeof(memory)):
        done.append("memory priority: below normal")
    return done


#: 通常より低い以下の優先度クラス（BELOW_NORMAL、IDLE）: そのままにする。
_LOW = (0x00004000, 0x00000040)
#: ウィンドウのプロセスを通常より低い優先度に戻す時刻（ウィンドウが開いてからの秒）: 起動したとき、
#: そのあと KEEP_LOW 秒ごと。
LOWER_AT, KEEP_LOW = (2, 5, 15), 30


class _Entry(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def descendants(pairs: list[tuple[int, int]], root: int) -> set[int]:
    """(プロセス, 親) の組から、``root`` が（何段下でも）起動したプロセス。"""
    found, grew = set(), True
    while grew:
        more = {child for child, parent in pairs if (parent == root or parent in found) and child not in found}
        more.discard(root)
        found |= more
        grew = bool(more)
    return found


def lower_window() -> int:
    """ウィンドウのプロセス（どれもこのアプリが起動した WebView2 のもの）を通常より低い優先度に戻す: 引き継ぐはずだが、
    Chromium がいくつかを自分で上げる（GPU プロセスは通常より高い）。下げた数を返す（Windows だけ）。"""
    if sys.platform != "win32":
        return 0
    kernel, pairs = _kernel(), []
    snapshot = kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return 0
    try:
        entry = _Entry()
        entry.dwSize = ctypes.sizeof(_Entry)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            pairs.append((entry.th32ProcessID, entry.th32ParentProcessID))
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    lowered = 0
    for pid in descendants(pairs, os.getpid()):
        handle = kernel.OpenProcess(0x0200 | 0x1000, False, pid)  # SET_INFORMATION、QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            if kernel.GetPriorityClass(handle) not in _LOW and kernel.SetPriorityClass(handle, 0x00004000):
                lowered += 1
        finally:
            kernel.CloseHandle(handle)
    return lowered


def keep_window_low(stop: threading.Event) -> None:
    """ウィンドウのプロセスが起動したら lower_window を呼び、そのあと KEEP_LOW 秒ごと（新しいレンダラーや、
    Chromium がまた上げたもの）、``stop`` まで。1 回にプロセスの小さな一覧 1 つ。"""

    def run():
        started = time.monotonic()
        for at in LOWER_AT:
            if stop.wait(max(0.0, at - (time.monotonic() - started))):
                return
            lowered = lower_window()
            if lowered:
                print(f"{NAME}: {lowered} window process(es) put below normal", flush=True)
        while not stop.wait(KEEP_LOW):
            lower_window()

    if sys.platform == "win32":
        threading.Thread(target=run, name="keep-low", daemon=True).start()


def first() -> bool:
    """ほかの VAL Tracker アプリが動いていないか（Windows。ほかの OS ではいつも True）。"""
    if sys.platform != "win32":
        return True
    kernel = _kernel()
    handle = kernel.CreateMutexW(None, False, MUTEX)
    _held.append(handle)
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def is_app_window(title: str, kind: str) -> bool:
    """このタイトルとウィンドウクラスのウィンドウがアプリのもの（WINDOW_CLASS）か。"""
    return title == NAME and kind.startswith(WINDOW_CLASS)


def show_running() -> bool:
    """すでに動いている VAL Tracker のウィンドウを、最小化されていれば戻して前面に出す:
    持ち主がアプリをもう一度開いて頼んだ（アプリが前面に出る唯一の場合）。見つからない（まだ起動中）
    か Windows でなければ False。"""
    if sys.platform != "win32":
        return False
    user = ctypes.WinDLL("user32", use_last_error=True)
    each = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user.EnumWindows.argtypes = [each, ctypes.c_void_p]
    user.GetWindowTextW.argtypes = user.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user.IsIconic.argtypes = user.SetForegroundWindow.argtypes = user.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    found = []

    def look(handle, _):
        title, kind = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(128)
        user.GetWindowTextW(handle, title, 64)
        user.GetClassNameW(handle, kind, 128)
        if is_app_window(title.value, kind.value):
            found.append(handle)
        return not found  # 最初の 1 つで止める

    user.EnumWindows(each(look), None)
    if not found:
        return False
    if not user.IsWindowVisible(found[0]):
        user.ShowWindow(found[0], 5)  # SW_SHOW: 通知領域にしまっていた（tray）
    if user.IsIconic(found[0]):
        user.ShowWindow(found[0], 9)  # SW_RESTORE
    user.SetForegroundWindow(found[0])
    return True


def dialog_lang() -> str:
    """メッセージボックスの言語: Windows の表示言語（ページはまだ開いていないので cookie は読めない）。
    ほかの OS では LANG（ja_JP.UTF-8 など）。知らない言語は英語。"""
    if sys.platform == "win32":
        with contextlib.suppress(OSError, AttributeError):
            found = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            return WINDOWS_LANGS.get(
                found, "ja" if found & 0x3FF == 0x11 else "ko" if found & 0x3FF == 0x12 else "en-GB"
            )
        return "en-GB"
    tag = (os.environ.get("LC_ALL") or os.environ.get("LANG") or "").split(".")[0].replace("_", "-")
    return i18n.from_browser(tag) if tag not in ("", "C", "POSIX") else "en-GB"


def said(words: str, **values) -> str:
    """メッセージボックスの文を dialog_lang で（訳が無ければ日本語）。"""
    return i18n.text(dialog_lang(), words, **values)


def menu_pages() -> list[tuple[str, str]]:
    """通知領域のメニューとジャンプリストのページ: [(訳した文, ページ)]。Hangar の ``pages`` は言語を受け取る関数でも
    よい（自分の訳で返す）。VAL Tracker 自身は jumplist.VAL_PAGES。"""
    pages = IDENTITY.pages if IDENTITY is not None else jumplist.VAL_PAGES
    if callable(pages):
        try:
            return list(pages(dialog_lang()))
        except Exception:
            return []
    return [(said(words), page) for words, page in pages]


def tell(words: str) -> None:
    """メッセージボックス（Windows）。ほかではコンソールに 1 行。文は said で訳す。"""
    words = said(words)
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, words, NAME, 0x40)  # MB_ICONINFORMATION
    else:
        print(words, flush=True)


def ask(words: str) -> bool:
    """はい・いいえのメッセージボックス（Windows。Enter で押されるのはいいえ）: はいが押されたか。ほかでは文を出力して、
    答えははい。"""
    if sys.platform != "win32":
        print(words, flush=True)
        return True
    # MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2、IDYES
    return ctypes.windll.user32.MessageBoxW(None, words, NAME, 0x4 | 0x30 | 0x100) == 6


def in_browser(url: str, why: str, log: Path, built: bool | None = None) -> bool:
    """頼まれたから（``why`` が ""）、またはウィンドウが無いから（``why``: window() の答え）、
    ``url`` を既定のブラウザーで開く: 開いたか。ビルドしたアプリは勝手にブラウザーを開かない（ゲームの横のブラウザーこそ
    アプリが避けたいもの）: ウィンドウが無い理由を伝え、先に聞く。"""
    built = bool(getattr(sys, "frozen", False)) if built is None else built
    if built and why and not ask(f"{said(NO_WINDOW[why], log=log)}\n\n{said(IN_BROWSER_INSTEAD)}"):
        return False
    webbrowser.open(url)
    return True


def unmark(home: Path | None, remove=os.remove) -> int:
    """アプリ自身のファイルから Windows の「インターネットから来たファイル」の印を外す: 印があった数を返す。

    ブラウザーはダウンロードした zip に印を付け、エクスプローラーは展開したすべてのファイルに印を引き継ぐ。
    .NET は印の付いたライブラリを読まない（"Operation is not supported"、0x80131515）ので、ウィンドウの部分（pythonnet、
     WebView2 のライブラリ）が起動できず、アプリは代わりにブラウザーで開いていた。
    印はファイルのデータの横の 2 つ目のストリームで、消すのはファイルのプロパティの「許可する」と同じこと。
    見るのはアプリ自身のフォルダーだけ（``home``: update.running_home()、ソースなら None）。
    変えられないファイルはそのままにする。"""
    if home is None:
        return 0
    count = 0
    for path in home.rglob("*"):
        try:
            remove(f"{path}{MARK}")
            count += 1
        except OSError:  # このファイルには印が無い（ふつうはこれ）、またはフォルダーに書けない
            continue
    return count


class OnlyHere:
    """この PC 自身のアドレス宛てのリクエストだけに答える: 名前を 127.0.0.1 に向けた Web ページ（DNS リバインディング）
    は持ち主のページから何も得られない。"""

    def __init__(self, app, hosts: set[str]):
        self.app, self.hosts = app, hosts

    def __call__(self, environ, start_response):
        if environ.get("HTTP_HOST", "") not in self.hosts:
            start_response("403 Forbidden", [("Content-Type", "text/plain; charset=utf-8")])
            return [b"Forbidden"]
        return self.app(environ, start_response)


#: 毎回同じポートで開くための、データフォルダーのファイル（中身は番号だけ）と、最初に選ぶ範囲。OS がほかの通信に
#: 使う範囲（Windows は 49152〜、Linux は 32768〜）とブラウザーが断る番号は避ける。
PORT_FILE, PORTS = "port.txt", range(21000, 32000)


def kept_port(folder: Path) -> int:
    """前に使ったポート（無ければ 0）。ページが自分で覚えるもの（localStorage: 明暗、CoreLab の進捗、保存した記事など）は
    アドレスごとで、ポートが変わると別のサイトになる: 起動のたびに空きポートを取ると、毎回すべて忘れていた。"""
    try:
        found = int((folder / PORT_FILE).read_text("ascii"))
    except OSError, ValueError:
        return 0
    return found if found in PORTS else 0


def port_free(port: int) -> bool:
    """だれも待ち受けていないポートか。Windows では、サーバー（waitress）が使う SO_REUSEADDR だと、使用中のポートにも
    入れてしまう（どちらに届くかわからない）ので、独り占めの印で先に確かめる。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        with contextlib.suppress(OSError):
            alone = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR if alone is None else alone, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def serve_here(app, folder: Path, serve=None):
    """いつものポートでサーバーを起動する: （サーバー, アドレス）。初めてなら選んで覚える。ほかのプログラムが
    使っていれば今回だけ空いているポートで（覚えたものはそのまま: 次は戻れる）。閉じたばかりのウィンドウ（更新の後の
    開き直し）がまだ持っていることがあるので、覚えたポートは 2 秒まで待つ。"""
    serve = serve or globals()["serve"]
    kept = kept_port(folder)
    for port in [kept] * 9 if kept else random.sample(PORTS, 20):
        if not port_free(port):
            if kept:
                time.sleep(0.25)
            continue
        try:
            server, base = serve(app, port)
        except OSError:
            continue
        if not kept:
            with contextlib.suppress(OSError):
                (folder / PORT_FILE).write_text(str(port), "ascii")
        return server, base
    print(f"{NAME}: the usual port {kept or ''} is taken: another one this time", flush=True)
    return serve(app, 0)


def serve(app, port: int = 0):
    """サーバーをスレッドで起動する: （サーバー, アドレス）。"""
    from waitress.server import create_server

    hosts: set[str] = set()
    server = create_server(OnlyHere(app, hosts), host="127.0.0.1", port=port, threads=THREADS, ident=NAME)
    port = server.effective_port
    hosts.update({f"127.0.0.1:{port}", f"localhost:{port}"})
    threading.Thread(target=server.run, name="server", daemon=True).start()
    return server, f"http://127.0.0.1:{port}"


#: 2 つ目の起動（ジャンプリスト、「--open ページ」）が動いているアプリにページを頼むための、データフォルダーのファイル:
#: {"port", "token"}。token は起動ごとに作り直す（この PC のこのユーザーのフォルダーにだけある）。
RUNNING = "running.json"
DOOR = "/_app/open"
TOKEN_HEADER = "X-App-Token"


class Door:
    """``POST /_app/open``（TOKEN_HEADER が起動ごとの token と同じときだけ）: 2 つ目の起動が頼んだページを、
    ウィンドウを戻して開く（``bring(page)``）。ほかのリクエストはそのままアプリへ。"""

    def __init__(self, app, token: str, bring):
        self.app, self.token, self.bring = app, token, bring

    def __call__(self, environ, start_response):
        if environ.get("PATH_INFO") != DOOR:
            return self.app(environ, start_response)
        given = environ.get("HTTP_" + TOKEN_HEADER.upper().replace("-", "_"), "")
        ok = environ.get("REQUEST_METHOD") == "POST" and secrets.compare_digest(given, self.token)
        page = ""
        if ok:
            try:
                length = min(int(environ.get("CONTENT_LENGTH") or 0), 4096)
                page = json.loads(environ["wsgi.input"].read(length) or b"{}").get("page") or ""
            except ValueError, AttributeError:
                page = ""
        if ok and isinstance(page, str) and local_page(page):
            self.bring(page)
            start_response("204 No Content", [])
            return []
        start_response("403 Forbidden", [("Content-Type", "text/plain; charset=utf-8")])
        return [b"Forbidden"]


def local_page(page: str) -> bool:
    """アプリの中のページ（"/" で始まり、ほかのホストへ行かない）か。"""
    return page.startswith("/") and not page.startswith("//") and "\\" not in page and len(page) < 512


def remember_door(folder: Path, base: str, token: str) -> None:
    """2 つ目の起動のために、ポートと token をデータフォルダーに書く。"""
    with contextlib.suppress(OSError):
        (folder / RUNNING).write_text(json.dumps({"port": int(base.rsplit(":", 1)[1]), "token": token}), "utf-8")


def show_page(shown, base: str, page: str) -> None:
    """ウィンドウで ``page`` を開く。自分のバーを持つアプリ（Hangar）では、バーのページの中の枠を移す（window.appGo）:
    ウィンドウのアドレスは最初のページのままなので、load_url で同じアドレスを渡すと何も起きない（WebView2）。"""
    if IDENTITY is not None and IDENTITY.bar:
        with contextlib.suppress(Exception):  # ページがまだ無い: 下の load_url で
            if shown.run_js(f"window.appGo ? window.appGo({json.dumps(page)}) : false") is True:
                print(f"{NAME}: showing {page}", flush=True)
                return
    shown.load_url(base + page)


def forget_door(folder: Path, token: str) -> None:
    with contextlib.suppress(OSError, ValueError):
        if json.loads((folder / RUNNING).read_text("utf-8")).get("token") == token:
            (folder / RUNNING).unlink()


def ask_running(folder: Path, page: str, opener=None) -> bool:
    """動いているアプリに ``page`` を開いてもらう（2 つ目の起動、ジャンプリスト）。頼めたか。"""
    if not local_page(page):
        return False
    try:
        door = json.loads((folder / RUNNING).read_text("utf-8"))
        port, token = int(door["port"]), str(door["token"])
    except OSError, ValueError, KeyError, TypeError:
        return False
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{DOOR}",
        data=json.dumps({"page": page}).encode(),
        headers={"Content-Type": "application/json", TOKEN_HEADER: token},
        method="POST",
    )
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    try:
        with opener(request, timeout=5) as answer:
            return answer.status == 204
    except OSError, http.client.HTTPException:
        return False


#: ミニウィンドウの大きさ（論理ピクセル）と、ゲームと重なるかを見る間隔（秒）。
MINI_SIZE, MINI_LOOK = (340, 260), 0.5
#: 開いているほかのウィンドウ（新しいウィンドウ、ミニウィンドウ）。
OTHERS: list = []


class _Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def _monitor_of(user, handle) -> tuple[int, int, int, int] | None:
    """ウィンドウのあるモニターの長方形（Windows 自身の情報。ウィンドウのプログラムには何も送らない）。"""

    class Info(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("monitor", _Rect), ("work", _Rect), ("flags", ctypes.c_ulong)]

    monitor = user.MonitorFromWindow(handle, 2)  # MONITOR_DEFAULTTONEAREST
    info = Info()
    info.size = ctypes.sizeof(Info)
    if not monitor or not user.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    r = info.monitor
    return (r.left, r.top, r.right, r.bottom)


def keep_off_game(handle_of, stop: threading.Event, look: float = MINI_LOOK) -> None:
    """ミニウィンドウ（いつも手前）を、VALORANT が前面にある間そのモニターから消す: ゲームの上には決して描かない。
    ほかのモニターなら残す。ゲームが前面でなくなったら、フォーカスを取らずに（SW_SHOWNOACTIVATE）戻す。"""
    if sys.platform != "win32":
        return
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetForegroundWindow.restype = ctypes.c_void_p
    user.MonitorFromWindow.restype = ctypes.c_void_p
    user.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    user.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user.IsWindow.argtypes = user.IsWindowVisible.argtypes = [ctypes.c_void_p]
    side = pc.windows()

    def run():
        hidden = False
        while not stop.wait(look):
            mine = handle_of()
            if not mine:
                continue
            if not user.IsWindow(mine):
                return
            try:
                front, title, kind = side.front() if side is not None else (0, "", "")
                game = pc.is_game(title, kind)
                over = game and (
                    (_monitor_of(user, front) or (0, 0, 0, 0)) == (_monitor_of(user, mine) or (1, 1, 1, 1))
                )
            except Exception:  # わからない: 迷ったら消す
                over = True
            if over and not hidden:
                user.ShowWindow(mine, 0)  # SW_HIDE
                hidden = True
            elif not over and hidden:
                user.ShowWindow(mine, 4)  # SW_SHOWNOACTIVATE
                hidden = False

    threading.Thread(target=run, name="mini", daemon=True).start()


def open_window(page: str, mini: bool = False) -> bool:
    """持ち主が頼んだもう 1 つのウィンドウ（新しいウィンドウ、ミニウィンドウ）で ``page`` を開く。
    ミニは小さく、いつも手前で、ゲームが前面の間はそのモニターから消える（keep_off_game）。開けたか。"""
    if not WINDOW or not BASE or not local_page(page):
        return False
    try:
        import webview

        place = {"width": MINI_SIZE[0], "height": MINI_SIZE[1]} if mini else {"width": 1100, "height": 760}
        screens = _screens(webview)
        if screens and not mini:
            place = fitted(**place, screen=screens[0])
            step = 32 * (1 + len(OTHERS) % 5)  # 前のウィンドウにぴったり重ねない
            place = {**place, "x": max(screens[0][0], place["x"] - step), "y": max(screens[0][1], place["y"] - step)}
        made = webview.create_window(
            f"{NAME} mini" if mini else NAME,
            BASE[0] + page,
            **place,
            min_size=(260, 180) if mini else SMALLEST,
            on_top=mini,
            background_color="#f1eee6" if light_windows() else "#0e1722",
            text_select=True,
        )
    except Exception as error:  # ウィンドウが閉じる途中など
        print(f"{NAME}: no other window: {type(error).__name__}", flush=True)
        return False
    OTHERS.append(made)
    follow_look(made)
    gone = threading.Event()

    def closed():
        gone.set()
        with contextlib.suppress(ValueError):
            OTHERS.remove(made)

    made.events.closed += closed
    if mini:
        made.events.shown += lambda: keep_off_game(lambda: window_handle(made), gone)
    print(f"{NAME}: {'mini' if mini else 'new'} window {page}", flush=True)
    return True


def light_windows() -> bool:
    """Windows がアプリをライトに設定しているか（ページが描く前のウィンドウの色）。"""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as key:
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except ImportError, OSError:
        return False


def read_build() -> dict | None:
    """ビルドしたアプリのコミットと作った時刻（desktop.yml が valtracker/BUILD に書く）。
    ソースから動かしているなら None。"""
    return release.read_build(Path(__file__).with_name("BUILD"))


def _latest(site: str) -> object:
    """サイトが答える最新ビルド（release.py）。"""
    if not site.startswith("https://"):
        raise ValueError("not a site to ask")
    request = urllib.request.Request(site + LATEST, headers={"User-Agent": update.AGENT})
    with urllib.request.urlopen(request, timeout=15) as answer:  # https（上で確かめた）
        return json.loads(answer.read(4096))


def _changes(site: str) -> object:
    """サイトのリリースノート（/changes.json）。"""
    if not site.startswith("https://"):
        raise ValueError("not a site to ask")
    request = urllib.request.Request(site + CHANGES, headers={"User-Agent": update.AGENT})
    with urllib.request.urlopen(request, timeout=15) as answer:  # https（上で確かめた）
        return json.loads(answer.read(CHANGES_BYTES))


def look_for_updates(app, stop: threading.Event, read=_latest, notes=None) -> None:
    """アプリが動いている間、時々（LOOK_FIRST、 LOOK_EVERY）
    最新ビルドをサイトに聞く: 新しいものは app.config["VAL_UPDATE"] に入れる（全ページでそう出る）。
    そのとき新しいビルドで変わったこと（サイトのリリースノート、release.since）も "notes" に。読めなければ無しで知らせる。
    ビルドしたアプリでなければ（ソースから）何もしない。"""
    notes = notes or _changes
    build = app.config.get("VAL_BUILD")
    if not build:
        return

    def run():
        wait = LOOK_FIRST
        while not stop.wait(wait):
            wait = LOOK_EVERY
            try:
                told = read(SITE or app.config["VAL_PUBLIC"])
                found = release.newer(build, told, time.time())
            except OSError, ValueError, http.client.HTTPException:
                # HTTPException も: 途中で切れた答えでこのスレッドが止まると、もう二度と確かめない
                wait = LOOK_AGAIN  # ネット無し、またはサイトが落ちている: 30 分後に
                continue
            if found and not found["ready"]:
                wait = LOOK_AGAIN  # 変更から数分しか経っていない: そのビルドはまだ作っている途中
                continue
            if found:
                try:
                    found["notes"] = release.since(build, told, notes(SITE or app.config["VAL_PUBLIC"]))
                except OSError, ValueError, http.client.HTTPException:
                    found["notes"] = []  # リリースノートが読めなくても、新しいビルドは知らせる
            app.config["VAL_UPDATE"] = found
            app.config["VAL_UPDATE_LOOKED"] = time.time()

    threading.Thread(target=run, name="updates", daemon=True).start()


#: ウィンドウを閉じた場所: データフォルダーの window.json。
PLACE = "window.json"


def fitted(width: int, height: int, screen: tuple[int, int, int, int]) -> dict:
    """``screen``（x, y, 幅, 高さ）の真ん中に、画面より大きくせずに（小さい画面や拡大表示: 1366 x 768、
    1920 x 1080 で 150 %）置いた create_window の大きさと位置。下にタスクバーの場所を空ける。
    位置をいつも言うのは、pywebview の「真ん中に開く」が効かず（枠ができた後に頼むので）、Windows が左上から
    ずらした所に開くため: 小さい画面では右端のボタン（設定）と下のタブが画面の外に出ていた。"""
    left, top, wide, high = screen
    width = max(SMALLEST[0], min(width, wide))
    height = max(SMALLEST[1], min(height, high - TASKBAR))
    return {
        "width": width,
        "height": height,
        "x": left + max(0, (wide - width) // 2),
        "y": top + max(0, (high - TASKBAR - height) // 2),
    }


def placed(folder: Path, screens: list[tuple[int, int, int, int]]) -> dict:
    """前に閉じた場所からの create_window の大きさと位置: 大きさ（最小以上、画面以下）、
    位置は左上が今の ``screens``（x, y, 幅, 高さ）のどれかにあるときだけ（無ければメイン画面の真ん中）、
    最大化していたか。"""
    try:
        saved = json.loads((folder / PLACE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        saved = {}
    if not isinstance(saved, dict):
        saved = {}

    def number(key, low, high, default):
        value = saved.get(key)
        return int(value) if isinstance(value, int | float) and low <= value <= high else default

    found = {
        "width": number("width", SMALLEST[0], 10000, SIZE[0]),
        "height": number("height", SMALLEST[1], 10000, SIZE[1]),
        "maximized": saved.get("maximized") is True,
    }
    x, y = number("x", -20000, 20000, None), number("y", -20000, 20000, None)

    def on(x, y):
        """その点のある画面。"""
        return next((one for one in screens if one[0] <= x < one[0] + one[2] and one[1] <= y < one[1] + one[3]), None)

    # タイトルバーの左端は画面の上にないといけない（その後外した画面なら真ん中に開く）
    screen = on(x + 40, y + 10) if x is not None and y is not None else None
    if screen is None:  # メイン画面
        return found | fitted(found["width"], found["height"], screens[0]) if screens else found
    middle = fitted(found["width"], found["height"], screen)
    found |= {"width": middle["width"], "height": middle["height"]}
    if on(x + found["width"] - 16, y + 10) is None:  # 右端のボタンが画面の外（画面が小さくなった）: 入る所まで寄せる
        x = max(screen[0], screen[0] + screen[2] - found["width"])
    y = max(screen[1], min(y, screen[1] + screen[3] - TASKBAR - found["height"]))
    return found | {"x": x, "y": y}


def left(form) -> dict | None:
    """閉じるときのウィンドウ（WinForms のフォーム）の状態: 通常の大きさと位置（最大化・
    最小化しているなら戻ったときのもの）と、最大化しているか。読めなければ None。"""
    try:
        scale = float(
            getattr(form, "_scale", 1.0) or 1.0
        )  # pywebview のもの: ウィンドウの 1 ピクセルあたりの画面のピクセル
        shape = str(form.WindowState).rsplit(".", 1)[-1]
        bounds = form.Bounds if shape == "Normal" else form.RestoreBounds
        found = {
            "x": round(bounds.X / scale),
            "y": round(bounds.Y / scale),
            "width": round(bounds.Width / scale),
            "height": round(bounds.Height / scale),
            "maximized": shape == "Maximized",
        }
    except Exception:  # WinForms でない（別のプラットフォーム）、またはフォームがもう無い
        return None
    return found if found["width"] >= SMALLEST[0] and found["height"] >= SMALLEST[1] else None


def remember(window, folder: Path) -> None:
    """閉じるときにウィンドウの場所を書く（window.json）: 次回はそこに開く（placed）。"""

    def closing():
        found = left(getattr(window, "native", None))
        if found is not None:
            with contextlib.suppress(OSError):
                (folder / PLACE).write_text(json.dumps(found), encoding="utf-8")

    window.events.closing += closing


#: 今ページが暗いか: ヘッダーのボタンでの持ち主の選択（<html data-theme>、theme.py）、無ければ Windows 自身の設定。
IS_DARK = (
    "(function(){var t=document.documentElement.getAttribute('data-theme');"
    "return t?t==='dark':matchMedia('(prefers-color-scheme: dark)').matches})()"
)


def title_bar(handle: int, dark: bool) -> bool:
    """ウィンドウのタイトルバーを暗く・明るくする（2020 年以降の Windows 10。古いものは自分のまま）。
    Windows が受け入れたか。"""
    if sys.platform != "win32" or not handle:
        return False
    try:
        dwm = ctypes.WinDLL("dwmapi")
        dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long

        def put(what: int, value: int) -> bool:
            number = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(handle, what, ctypes.byref(number), ctypes.sizeof(number)) == 0

        took = put(20, int(dark))  # DWMWA_USE_IMMERSIVE_DARK_MODE
        put(38, 2 if dark else 1)  # DWMWA_SYSTEMBACKDROP_TYPE（pywebview が Windows 自身の見た目で設定するもの）
        return took
    except OSError, AttributeError:
        return False


def follow_look(window, put=title_bar) -> None:
    """タイトルバーをページごとにページの見た目に合わせる: pywebview は Windows 自身の見た目にするので、
    持ち主がヘッダーのボタンでダーク・ライトを選ぶとページと合わなくなる（白いバーの下に暗いページ）。
    読み込み終わったページに 1 回聞くだけで、その間は何もしない。"""

    def loaded():
        handle = window_handle(window)
        try:
            dark = window.evaluate_js(IS_DARK)
        except Exception:  # ウィンドウが閉じる途中
            return
        if handle and isinstance(dark, bool):
            put(handle, dark)

    window.events.loaded += loaded


#: 最小化を確かめて書く時刻（秒）: TrySuspendAsync は少しあとに終わる。
REST_REPORT = 3.0


def _on_ui(form, work):
    """``work()`` を WinForms の UI スレッドで（pywebview のイベントはそれぞれ自分のスレッドで呼ばれる）。"""
    if not getattr(form, "InvokeRequired", False):
        return work()
    from System import Func, Type  # pythonnet: pywebview がウィンドウを作るときにある

    return form.Invoke(Func[Type](work))


def _memory_levels():
    """WebView2 に頼むメモリの使い方（低い, 普通）。古い WebView2 で無ければ None。"""
    try:
        from Microsoft.Web.WebView2.Core import CoreWebView2MemoryUsageTargetLevel as level

        return level.Low, level.Normal
    except Exception:  # 古い WebView2 SDK、または Windows でない
        return None


def rest(form, hidden: bool, levels=_memory_levels) -> bool:
    """最小化している間（``hidden``）、ウィンドウのエンジンを休ませる。UI スレッドで呼ぶ。変えたか。
    - 「見えていない」と伝える（コントロールの Visible -> WebView2 の IsVisible）: 描くのをやめ、ページは
      visibilitychange で何も聞かなくなる（app.js）。
    - ページを凍らせる（TrySuspendAsync: タイマーもスクリプトも止まる。IsVisible が偽のときだけ受け付ける）。
    - メモリを減らすよう頼む（MemoryUsageTargetLevel.Low: 使っていないものを捨てる）。
    戻したら Visible を真に（WebView2 はそれで動き出す）、Resume、メモリは普通に。試合成立の知らせは Python 側
    （pc.py）で、ページが凍っていても届く。"""
    view = getattr(form, "webview", None)
    core = getattr(view, "CoreWebView2", None)
    if core is None:  # まだエンジンが無い（開いている途中）: 次のイベント（loaded）でもう一度
        return False
    if bool(view.Visible) != hidden:
        return False  # もうそうなっている
    view.Visible = not hidden
    found = levels()
    if found is not None:
        with contextlib.suppress(Exception):  # 古い WebView2 Runtime
            core.MemoryUsageTargetLevel = found[0] if hidden else found[1]
    with contextlib.suppress(Exception):  # 移動の途中など: 凍らせないだけ
        if hidden:
            core.TrySuspendAsync()
        else:
            core.Resume()
    return True


def rest_when_minimized(window, put=rest, later=threading.Timer) -> None:
    """最小化したらウィンドウのエンジンを休ませ（rest）、戻したら起こす。最小化で開いたとき（Windows 起動時の
    開始）はページを読み終わったところで休む。アプリのログに 1 行ずつ書く（休んだら、凍ったかどうかも）。"""

    def sync():
        form = getattr(window, "native", None)
        if form is None:
            return

        def work():
            hidden = str(form.WindowState).endswith("Minimized")
            if not put(form, hidden):
                return
            print(f"{NAME}: window {'resting' if hidden else 'awake'}", flush=True)
            if hidden:
                timer = later(REST_REPORT, report)
                timer.daemon = True
                timer.start()

        def report():
            def read():
                core = getattr(getattr(form, "webview", None), "CoreWebView2", None)
                print(f"{NAME}: window suspended: {getattr(core, 'IsSuspended', None)}", flush=True)

            with contextlib.suppress(Exception):  # ウィンドウが閉じる途中
                _on_ui(form, read)

        with contextlib.suppress(Exception):  # ウィンドウが閉じる途中
            _on_ui(form, work)

    events = window.events
    events.minimized += sync
    events.restored += sync
    events.maximized += sync
    events.shown += sync
    events.loaded += sync


def window_handle(shown) -> int:
    """ウィンドウのハンドル（Windows のもの）。無い間は 0（まだウィンドウが無い、または WinForms のものでない）。"""
    try:
        return int(shown.native.Handle.ToInt64())
    except Exception:  # ウィンドウが無い、別のプラットフォーム、または閉じる途中
        return 0


def _screens(webview) -> list[tuple[int, int, int, int]]:
    try:
        return [(screen.x, screen.y, screen.width, screen.height) for screen in webview.screens]
    except Exception:  # 不明: ウィンドウは真ん中に開く
        return []


def window(url: str, folder: Path, close_after: float = 0, minimized: bool = False, made=None) -> str:
    """閉じるまで ``url`` をアプリのウィンドウに出し、"" を返す。
    ウィンドウが出せなければその理由（理由はアプリのログに出力する）: NO_PART（pywebview が無い、
    またはその .NET 部分が起動できない）か NO_RUNTIME（WebView2 の無い Windows）。
    ``minimized``: タスクバーに開く（Windows 起動時の開始）。``made(window)``: ウィンドウができたら知らせる。"""
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", BROWSER_ARGUMENTS)
    try:
        import webview

        if sys.platform == "win32":
            from webview.platforms import winforms

            if winforms.renderer != "edgechromium":  # Internet Explorer のエンジン: ページには新しいものが必要
                print(f"{NAME}: no window: WebView2 Runtime was not found (engine: {winforms.renderer})", flush=True)
                return NO_RUNTIME
    except Exception as error:  # pywebview が無い、またはその .NET 部分が起動できない
        print(f"{NAME}: no window: {type(error).__name__}: {str(error)[:600]}", flush=True)
        return NO_PART
    # ページが保存する絵やカレンダーのファイル: Windows の「名前を付けて保存」（無いとウィンドウが捨ててしまう）
    webview.settings["ALLOW_DOWNLOADS"] = True
    start = placed(folder, _screens(webview))
    shown = webview.create_window(
        NAME,
        url,
        width=start["width"],
        height=start["height"],
        x=start.get("x"),
        y=start.get("y"),
        maximized=start["maximized"] and not minimized,
        minimized=minimized,
        min_size=SMALLEST,
        background_color="#f1eee6" if light_windows() else "#0e1722",  # サイトの地の色
        text_select=True,
    )
    remember(shown, folder)
    follow_look(shown)
    rest_when_minimized(shown)
    if made is not None:
        made(shown)

    def close_later():
        time.sleep(close_after)
        QUITTING.set()
        shown.destroy()

    # cookie（言語、セッション）とページ自身の一覧はアプリのフォルダーに残す
    webview.start(close_later if close_after else None, private_mode=False, storage_path=str(folder / "window"))
    return ""


def check(base: str) -> int:
    """ビルドのテスト（--check）: ページが答え、外のアドレスは断る。全部よければ 0。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    failed = 0
    for path, wanted, host in CHECKS:
        request = urllib.request.Request(base + path, headers={"Host": host} if host else {})
        started = time.perf_counter()
        try:
            with opener.open(request, timeout=60) as answer:
                status, body = answer.status, answer.read()
        except urllib.error.HTTPError as error:
            status, body = error.code, b""
        except OSError as error:
            status, body = 0, str(error).encode()
        took = time.perf_counter() - started
        ok = status == wanted
        failed += not ok
        print(
            f"{'ok ' if ok else 'BAD'} {status} {path} ({host or 'here'}) {took * 1000:.0f} ms {len(body)} B",
            flush=True,
        )
    if getattr(sys, "frozen", False) and not answers.DECODERS:  # 無くても動くので、ここで見ないと気づかない
        print("BAD msgspec: not in this build", flush=True)
        failed += 1
    return 1 if failed else 0


def _output(folder: Path) -> None:
    """コンソールが無い（.exe）ときは、出力するものをアプリのフォルダーの desktop.log に書く。"""
    if sys.stdout is None or sys.stderr is None or getattr(sys, "frozen", False):
        try:
            log = open(folder / "desktop.log", "w", encoding="utf-8", buffering=1)
        except OSError:  # 書けないフォルダー・空きの無いディスク: ログ無しで起動する（起動できないよりよい）
            log = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stderr = log


def _install_over(target: str, pid: int) -> int:
    """更新の新しいビルドの部分（update.install_over）。
    したことはアプリのデータフォルダーの update.log に書く（.exe にはコンソールが無い。
    アプリ自身のログは動いているアプリのもの）。"""
    folder = data_folder()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        log = open(folder / "update.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        log = None

    def write(words: str) -> None:
        if log is not None:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {words}\n")

    calm()  # 試合中の「それでも更新する」でも、入れ替えはゲームに譲る（優先度、効率モード）
    try:
        return update.install_over(Path(target), pid, log=write)
    finally:
        if log is not None:
            log.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="VALTracker", description="VAL Tracker を PC のアプリとして開く")
    parser.add_argument("--port", type=int, default=0, help="the server's port (0: any free one)")
    parser.add_argument("--browser", action="store_true", help="open in the default browser, not a window")
    parser.add_argument("--check", action="store_true", help="start, check that the pages answer, stop")
    parser.add_argument("--close-after", type=float, default=0, help="close the window after this many seconds")
    parser.add_argument(pc.MINIMISED, action="store_true", help="open in the taskbar (the start with Windows)")
    parser.add_argument(update.INSTALL, metavar="FOLDER", help="put this build in place of the app in FOLDER")
    parser.add_argument("--wait-pid", type=int, default=0, help="with --install-over: the app to wait for")
    parser.add_argument(update.UPDATED, action="store_true", help="the app was just updated (the page says so)")
    parser.add_argument("--open", metavar="PAGE", default="", help="open this page (the taskbar's jump list)")
    args = parser.parse_args(argv)
    if args.install_over:
        # ダウンロードしたアプリ（update.py）が起動した新しいビルド: アプリと入れ替わって終わる
        return _install_over(args.install_over, args.wait_pid)
    if not args.check and not first():
        # 2 回開いた: すでにあるウィンドウが戻ってくる（最小化、またはほかのウィンドウの裏）。
        # ジャンプリストから（--open）なら、そのページを開いてもらう
        if args.open and ask_running(data_folder(), args.open):
            return 0
        if not show_running():
            tell(ALREADY_OPEN)
        return 0
    folder = data_folder()
    folder.mkdir(parents=True, exist_ok=True)
    _output(folder)  # 上の確認の後: 動いているアプリのログは空にしない
    calmed = calm()
    print(f"{NAME}: {', '.join(calmed) or 'no Windows priorities (not Windows)'}", flush=True)
    # ダウンロードした zip から展開した: ウィンドウの部分を読む前に Windows の印を外す
    home = update.running_home()
    unmarked = unmark(home)
    if unmarked:
        print(f"{NAME}: {unmarked} of the app's files were marked as come from the internet: unmarked", flush=True)
    os.environ.setdefault("VAL_COLLECT_SECONDS", "0")  # 混む時間のコレクター: サイトの仕事で、PC の仕事ではない
    global LOCAL
    local = LOCAL = LocalClient()
    if IDENTITY is None:
        app = served = create_app(instance=folder, local=local)
    else:  # 全サイト入りのアプリ: VAL Tracker はその中の 1 サイト（自分のマウントと、データフォルダーの中の場所）
        app = create_app(mount=IDENTITY.mount, instance=folder / IDENTITY.val_folder, local=local)
        served = IDENTITY.compose(folder, app)
    app.config["VAL_BUILD"] = read_build()
    app.config["VAL_CALM"] = calmed
    # ほかのプログラムが前面にあるときの試合成立: タスクバーのボタンが光る（pc.py）
    shown: list = []
    windows_side = pc.windows()
    opened: list = []  # サーバーのアドレス（serve のあと）

    def handle() -> int:
        return window_handle(shown[0]) if shown else 0

    def bring(page: str | None) -> None:
        """通知やアイコンが押された（持ち主が頼んだ）: ウィンドウを戻して前に、page があればそこへ。"""
        if not shown:
            return
        form = getattr(shown[0], "native", None)

        def work():
            if str(form.WindowState).endswith("Minimized"):
                from System.Windows.Forms import FormWindowState

                form.WindowState = FormWindowState.Normal
            form.Show()
            rest(form, False)  # 通知領域にしまっていた間は休ませていた
            form.Activate()

        with contextlib.suppress(Exception):  # ウィンドウが閉じる途中
            if form is not None:
                _on_ui(form, work)
            if page and opened:
                show_page(shown[0], opened[0], page)

    def quit_app() -> None:
        QUITTING.set()
        if shown:
            shown[0].destroy()

    global TRAY
    TRAY = tray.Tray(
        NAME,
        windows_side.front if windows_side is not None else None,
        handle,
        said,
        bring,
        quit_app,
        pages=menu_pages() if IDENTITY is not None else [],
    )
    match_page = (IDENTITY.mount if IDENTITY is not None else "") + "/live"
    app.config["VAL_ALERT"] = alert = pc.Alert(
        app.config["VAL_SETTINGS"],
        folder,
        handle,
        windows_side,
        toast=lambda: notify(said(tray.MATCH_TITLE), said(tray.MATCH_TEXT), match_page, kind="match"),
    )
    local.listen(alert)
    app.config["VAL_AUTOSTART"] = pc.Autostart.here()
    # 設定の「フォルダーを開く」: Windows のエクスプローラーで（持ち主が押したときだけ）
    app.config["VAL_OPEN"] = getattr(os, "startfile", None)
    # 持ち主がボタンを押したら自動更新（update.py）
    stopping = threading.Event()

    def where() -> str:
        seen = local.presence()
        return moment(seen) if seen and seen.get("running") else ""

    def close() -> None:
        stopping.set()
        quit_app()

    app.config["VAL_UPDATER"] = update.Updater(app, home, where, close, site=SITE)
    app.config["VAL_UPDATED"] = bool(args.updated)
    BRING[:] = [bring]
    token = secrets.token_urlsafe(24)
    served.wsgi_app = Door(served.wsgi_app, token, bring)
    # --check（ビルドのテスト）と --port はそのポートで、ふだんは毎回同じところで
    server, base = serve(served, args.port) if args.port or args.check else serve_here(served, folder)
    opened.append(base)
    BASE[:] = [base]
    if not args.check:
        remember_door(folder, base, token)
    print(f"{NAME}: start: serving after {(time.perf_counter() - STARTED) * 1000:.0f} ms", flush=True)
    local.start()
    if not args.check:
        look_for_updates(app, stopping)
        shop_page = (IDENTITY.mount if IDENTITY is not None else "") + "/shop"
        wishes.Watch(
            app,
            folder,
            lambda found: notify(
                said(wishes.TITLE), said(wishes.TEXT, skins=said("、").join(found)), shop_page, kind="shop"
            ),
            dialog_lang,
        ).start(stopping)
        update.clean(folder, home)
    print(f"{NAME}: {base}/ (data: {folder})", flush=True)
    try:
        if args.check:
            return check(base)
        keep_window_low(stopping)
        first_page = base + (args.open if local_page(args.open) else FIRST_PAGE)

        def made(window_) -> None:
            shown.append(window_)
            WINDOW[:] = [window_]

            # アイコンはウィンドウの .NET の Form ができてから、そのスレッドで
            def place() -> None:
                print(f"{NAME}: start: window shown after {(time.perf_counter() - STARTED) * 1000:.0f} ms", flush=True)
                if (
                    TRAY is not None
                    and TRAY.attach(getattr(window_, "native", None))
                    and os.environ.get("VAL_TRAY_TEST")
                ):
                    TRAY.show(NAME, "VAL_TRAY_TEST")  # ビルドのテスト: 通知を出せること
                # タスクバーのボタンを右クリックしたときのページ（ビルドしたアプリだけ: 起動するものがある）
                pages = menu_pages()
                if getattr(sys, "frozen", False) and pages:
                    jumplist.apply(getattr(window_, "native", None), pages, sys.executable, _on_ui)

            window_.events.shown += place

            def closing():
                """× で閉じた: 選んでいれば（既定）通知領域にしまい、動き続ける（試合成立や変換の通知、更新の知らせ）。"""
                settings = app.config["VAL_SETTINGS"]
                if QUITTING.is_set() or pc.shutting_down() or TRAY is None or TRAY.icon is None:
                    return True
                if not pc.chosen(settings)["close_to_tray"]:
                    return True
                form = getattr(window_, "native", None)

                def put_away():
                    form.Hide()
                    rest(form, True)

                def later():
                    time.sleep(0.05)  # 閉じるのを止めてから（FormClosing の中で隠さない）
                    with contextlib.suppress(Exception):
                        _on_ui(form, put_away)
                    if not settings.load().get("tray_told"):
                        settings.save(tray_told=True)
                        TRAY.show(NAME, said(tray.STILL_HERE))

                threading.Thread(target=later, name="tray", daemon=True).start()
                return False

            window_.events.closing += closing

        why = "" if args.browser else window(first_page, folder, args.close_after, args.minimized, made)
        if args.browser or why:
            if not in_browser(first_page, why, folder / "desktop.log"):
                return 0  # ウィンドウが無く、持ち主はブラウザーを望まなかった
            if getattr(sys, "frozen", False):  # 止めるためのコンソールが無い: ボックスの OK がその代わり
                tell(IN_BROWSER)
                return 0
            print("Ctrl+C で終わります。", flush=True)
            while not stopping.wait(3600):
                pass
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        forget_door(folder, token)
        if TRAY is not None:
            TRAY.close()
        local.stop()
        server.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
