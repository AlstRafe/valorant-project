"""タスクバーのボタンを右クリックしたときのジャンプリスト（Windows 7 から）: アプリの各ページへ。

押すと Windows がアプリを ``--open <ページ>`` で起動し、そのコピーは動いているアプリにページを頼んで終わる
（desktop.ask_running）。リストは WPF の ``System.Windows.Shell.JumpList``（pywebview のウィンドウと同じ .NET Framework
に入っている）で、ウィンドウの UI スレッドから Windows に渡す: 新しい部品は要らない。"""

from __future__ import annotations

import sys

#: VAL Tracker 自身のアプリのページ（Hangar は desktop.Identity.pages）。
VAL_PAGES = (("ライブ", "/live"), ("フレンド", "/friends"), ("設定", "/settings"))


def tasks(pages, exe: str) -> list[dict]:
    """ジャンプリストの項目: {"title", "path", "args"}。アプリの中のページだけ。"""
    found = []
    for title, page in pages:
        if isinstance(page, str) and page.startswith("/") and not page.startswith("//") and '"' not in page:
            found.append({"title": str(title)[:60], "path": exe, "args": f'--open "{page}"'})
    return found


def apply(form, pages, exe: str, on_ui) -> int:
    """リストを Windows に渡す。渡した項目の数（できなければ 0。アプリはそのまま動く）。"""
    items = tasks(pages, exe)
    if sys.platform != "win32" or form is None or not items:
        return 0

    def work():
        import clr  # pythonnet: pywebview のウィンドウがすでに読み込んでいる

        # WPF は GAC にあるので、短い名前では見つからない（完全な名前で）
        for name in ("WindowsBase", "PresentationCore", "PresentationFramework"):
            clr.AddReference(f"{name}, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35")
        from System.Windows.Shell import JumpList, JumpTask

        jump = JumpList()
        jump.ShowRecentCategory = False
        jump.ShowFrequentCategory = False
        for item in items:
            task = JumpTask()
            task.Title = item["title"]
            task.ApplicationPath = item["path"]
            task.Arguments = item["args"]
            task.IconResourcePath = item["path"]
            jump.JumpItems.Add(task)
        jump.Apply()  # 何も返さない: desktop._on_ui は Func[Type] で、数は .NET の Type に変えられない

    try:
        on_ui(form, work)
        count = len(items)
    except Exception as error:  # 古い .NET など: ジャンプリストが無いだけ
        print(f"jumplist: none: {type(error).__name__}: {str(error)[:200]}", flush=True)
        return 0
    print(f"jumplist: {count} tasks", flush=True)
    return count
