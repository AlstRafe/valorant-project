"""PC アプリの本物のウィンドウ（WebView2）で、ページがウィンドウの大きさどおりに描かれているかを確かめる。
アプリと同じ設定（desktop.BROWSER_ARGUMENTS、最小化で休む desktop.rest_when_minimized）で、
最小化→元に戻す、最大化→最小化→元に戻す、最小化で開いてから戻す（Windows 起動時の開始）、幅を変える、の後に
ページの幅・高さ（CSS px × 表示スケール）とウィンドウの中の大きさを比べ、ずれていれば知らせる。
画像は <folder> に（何が見えていたか）。Windows で:

python tests/ui/window.py <folder>"""

import ctypes
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import shots

from valtracker import desktop

#: 試すページ: アプリが開くページと、ヘッダーの下に止まる操作のあるプレイヤーのページ。
PAGES = ("/live?phase=ingame", "/p/Tester/JP1?full=1")
#: ウィンドウの中とページの大きさの許すずれ（物理 px。表示スケールの丸め）。
SLACK = 3
#: ページの大きさ（物理 px）と、その文書が描かれているか。
MEASURE = (
    "[Math.round(innerWidth*devicePixelRatio), Math.round(innerHeight*devicePixelRatio), "
    "document.visibilityState, document.documentElement.scrollWidth > innerWidth + 1]"
)


def client(form) -> tuple[int, int, int, int, bool]:
    """ウィンドウの中（物理 px）と、その中の WebView2 コントロールの大きさ、コントロールが見えているか。"""

    found = []

    def read():  # desktop._on_ui の Invoke は .NET の値しか返せない: Python の値はここに置く
        view = form.webview
        found.extend((form.ClientSize.Width, form.ClientSize.Height, view.Width, view.Height, bool(view.Visible)))

    desktop._on_ui(form, read)
    return tuple(found)


def check(window, name: str, folder: Path, failed: list[str]) -> None:
    time.sleep(1.5)  # 元に戻す・最大化のあと、ページが描き直される
    form = window.native
    inside_w, inside_h, view_w, view_h, visible = client(form)
    page = shots.ask(window, MEASURE) or [0, 0, "?", False]
    line = (
        f"{name}: window inside {inside_w}x{inside_h}, view {view_w}x{view_h} visible={visible}, "
        f"page {page[0]}x{page[1]} {page[2]}{' WIDER THAN THE WINDOW' if page[3] else ''}"
    )
    print(line, flush=True)
    wrong = (
        not visible
        or abs(view_w - inside_w) > SLACK
        or abs(view_h - inside_h) > SLACK
        or abs(page[0] - inside_w) > SLACK
        or abs(page[1] - inside_h) > SLACK
        or page[2] != "visible"
        or page[3]
    )
    if wrong:
        failed.append(line)
    found = shots.handle()
    if found:
        from PIL import ImageGrab

        ImageGrab.grab(bbox=shots.bounds(found), all_screens=True).save(folder / f"{name}.png", optimize=True)


def run(window, folder: Path, minimized: bool) -> None:
    failed: list[str] = []
    try:
        if not window.events.loaded.wait(90):
            raise RuntimeError("the first page did not load")
        time.sleep(3)
        ctypes.WinDLL("user32").SetCursorPos(2, 2)
        if minimized:
            time.sleep(4)  # 最小化で開いて休んでいる（desktop.rest）
            window.restore()
            check(window, "started-minimized-restored", folder, failed)
        for path in PAGES:
            slug = path.strip("/").split("?")[0].replace("/", "-")
            shots.show(window, path, "light")
            check(window, f"{slug}-first", folder, failed)
            window.minimize()
            time.sleep(4)  # 休む（TrySuspendAsync）まで
            window.restore()
            check(window, f"{slug}-minimized-restored", folder, failed)
            window.maximize()
            check(window, f"{slug}-maximized", folder, failed)
            window.minimize()
            time.sleep(4)
            window.restore()  # 最大化に戻る
            check(window, f"{slug}-maximized-minimized-restored", folder, failed)
            window.restore()
            time.sleep(1)
            for width in (500, 900):
                window.resize(width, desktop.SIZE[1])
                check(window, f"{slug}-{width}", folder, failed)
            window.minimize()
            time.sleep(2)
            window.resize(*desktop.SIZE)  # 最小化している間に大きさが変わる（前の大きさに戻すなど）
            window.restore()
            check(window, f"{slug}-resized-while-minimized", folder, failed)
    except Exception as error:  # 下で知らせる。何があってもウィンドウは閉じる
        failed.append(f"{type(error).__name__}: {error}")
    finally:
        for line in failed:
            print(f"FAILED {line}", flush=True)
        (folder / ".failed").write_text("\n".join(failed), encoding="utf-8")
        window.destroy()


def main() -> int:
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "window-check").resolve()
    folder.mkdir(parents=True, exist_ok=True)
    minimized = "--minimized" in sys.argv
    serve = [sys.executable, str(ROOT / "tests" / "ui" / "serve.py"), str(shots.PORT), "--desktop"]
    import subprocess

    server = subprocess.Popen(serve, cwd=ROOT)  # このリポジトリ自身のスクリプト
    try:
        shots.wait_for_server(server)
        import webview

        os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", desktop.BROWSER_ARGUMENTS)
        window = webview.create_window(
            desktop.NAME,
            shots.BASE + "/live?lang=ja",
            width=desktop.SIZE[0],
            height=desktop.SIZE[1],
            x=60,
            y=40,
            minimized=minimized,
            min_size=desktop.SMALLEST,
            background_color="#fbfbfa",
            text_select=True,
        )
        desktop.follow_look(window)
        desktop.rest_when_minimized(window)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as storage:
            webview.start(run, (window, folder, minimized), private_mode=False, storage_path=storage)
    finally:
        server.terminate()
    failed = folder / ".failed"
    said = failed.read_text(encoding="utf-8") if failed.exists() else "nothing was checked"
    failed.unlink(missing_ok=True)
    return 1 if said else 0


if __name__ == "__main__":
    sys.exit(main())
