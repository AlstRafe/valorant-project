"""ゲームの絵をここから配る: media.valorant-api.com から 1 回取って instance/media/
に置く（ページはほかのアドレスから何も読まない）。

頼むのは valorant-api.com の形の画像パスだけ（``agents/<uuid>/displayicon.png``、
``competitivetiers/<uuid>/<tier>/smallicon.png``）なので、このルートでほかのものは取れない。

ニュースとeスポーツの絵（Riot のニュースサイト、チームのロゴ）も同じように、OUTSIDE にある少数のアドレスから、
それぞれ決まった形のパスだけを取る（``outside``、/pic/ で配る）。"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from valtracker import content, net

PATH = re.compile(
    r"[a-z]{3,24}(/[a-z]{3,24})?(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|/[0-9]{1,3}){1,3}"
    r"(/abilities/[a-z0-9]{3,24})?/[a-z]{3,32}2?\.png"
)
PNG = b"\x89PNG\r\n\x1a\n"
MAX_BYTES = 4 * 1024 * 1024
#: 軽くした絵（light）の高さ（px）。
LIGHT_HEIGHT = 900
#: /pic/<key>/<path>: 取りに行くアドレス（小さい絵を頼むための付け足しも含む）と、そこで頼むパスの形。
OUTSIDE = {
    "rgpub": (
        "https://cmsassets.rgpub.io/",
        "?w=960&fm=jpg&q=80",
        re.compile(
            r"sanity/images/[a-z0-9]{4,16}/[a-z0-9_-]{2,40}/[0-9a-f]{20,64}-[0-9]{1,5}x[0-9]{1,5}\.(jpg|png|webp)"
        ),
    ),
    "contentstack": (
        "https://images.contentstack.io/",
        "?width=960&format=jpg&quality=80",
        re.compile(r"v3/assets/blt[0-9a-f]{8,24}/blt[0-9a-f]{8,24}/[A-Za-z0-9._-]{1,120}\.(jpg|jpeg|png|webp)"),
    ),
    "lolesports": (
        "https://static.lolesports.com/",
        "",
        re.compile(r"(teams|leagues)/[A-Za-z0-9._-]{1,120}\.(png|jpg|jpeg|webp)"),
    ),
}
#: 配る絵の種類（先頭のバイトで見分ける）。
KINDS = ((PNG, "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"RIFF", "image/webp"))


def kind(body: bytes) -> str | None:
    """先頭のバイトからの絵のメディアタイプ（配らない種類なら None）。"""
    for start, name in KINDS:
        if body.startswith(start) and (name != "image/webp" or body[8:12] == b"WEBP"):
            return name
    return None


def outside_path(url) -> str | None:
    """外部の絵のアドレス -> /pic/ の下のパス（OUTSIDE のものでなければ None）。"""
    url = str(url or "").split("?", 1)[0]
    for key, (base, _, shape) in OUTSIDE.items():
        if url.startswith(base) and shape.fullmatch(url[len(base) :]):
            return f"{key}/{url[len(base) :]}"
    return None


#: 取れなかった絵はこの間もう頼まない。
MISS_SECONDS = 600


class Media:
    def __init__(self, folder: Path, fetch: net.Fetch = net.fetch):
        self.folder = Path(folder) / "media"
        self.fetch = fetch
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._missed: dict[str, float] = {}

    def file(self, path: str) -> Path | None:
        """ディスクの絵。まだ無ければ先に取る。無ければ None。"""
        if not PATH.fullmatch(path):
            return None
        return self._kept(path, self.folder / path, content.MEDIA + path, png_only=True)

    def light(self, path: str) -> Path | None:
        """``path`` の絵を高さ LIGHT_HEIGHT の WebP にしたもの（1 枚 1 MB ほどの全身の絵が 60 KB ほどになる）。
        Pillow が無い所（PC アプリ）や作れないときは元の PNG。"""
        whole = self.file(path)
        if whole is None:
            return None
        target = self.folder / "light" / path.replace(".png", ".webp")
        if target.is_file():
            return target
        try:
            from PIL import Image
        except ImportError:
            return whole
        try:
            with Image.open(whole) as picture:
                box = picture.getbbox()  # まわりの透明な余白を落とす
                small = picture.convert("RGBA").crop(box) if box else picture.convert("RGBA")
                small.thumbnail((LIGHT_HEIGHT * 2, LIGHT_HEIGHT))
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_suffix(f".{os.getpid()}.tmp")
                small.save(temporary, "WEBP", quality=82, method=4)
            temporary.replace(target)
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            print(f"VAL Tracker: {path} を小さくできませんでした: {error!r}", flush=True)
            return whole
        return target

    def outside(self, path: str) -> Path | None:
        """ニュース・eスポーツの絵（OUTSIDE の ``<key>/<path>``）。まだ無ければ先に取る。"""
        key, _, rest = path.partition("/")
        if key not in OUTSIDE or ".." in rest or not OUTSIDE[key][2].fullmatch(rest):
            return None
        base, smaller, _ = OUTSIDE[key]
        return self._kept(path, self.folder / "outside" / path, base + rest + smaller, png_only=False)

    def _kept(self, path: str, target: Path, address: str, png_only: bool) -> Path | None:
        if target.is_file():
            return target
        with self._guard:
            if len(self._locks) > 2000:  # でたらめなパスでこれらが際限なく増えないように
                self._locks.clear()
                self._missed.clear()
            lock = self._locks.setdefault(path, threading.Lock())
        with lock:  # 同時にいくつのページが頼んでも、絵 1 枚につき取りに行くのは 1 回
            if target.is_file():
                return target
            if time.monotonic() - self._missed.get(path, -MISS_SECONDS) < MISS_SECONDS:
                return None
            status, body = self.fetch(address, {"Accept": "image/png" if png_only else "image/*"})
            found = kind(body) if status == 200 else None
            if not found or (png_only and found != "image/png") or len(body) > MAX_BYTES:
                self._missed[path] = time.monotonic()
                return None
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_suffix(f".{os.getpid()}.tmp")
                temporary.write_bytes(body)
                temporary.replace(target)
            except OSError:
                return None
        return target
