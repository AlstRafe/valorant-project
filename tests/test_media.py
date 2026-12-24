"""配る絵の大きさ（valtracker/media.py）: ページは出す大きさに合った軽い絵を頼む。"""

import contextlib
import importlib.util
import io
import re
import unittest

from helpers import make_app

from valtracker.media import WIDTHS, width_for

JETT = "agents/11111111-1111-4111-8111-111111111111/displayicon.png"
#: 訪問者のページで、絵を出すもの。
PAGES = (
    "/",
    "/agents",
    f"/{JETT.rpartition('/')[0]}",
    "/agents/stats",
    "/maps",
    "/weapons",
    "/skins",
    "/ranks",
    "/queues",
)
HAS_PILLOW = importlib.util.find_spec("PIL") is not None


def face(size: int = 1024) -> bytes:
    """本物と同じ形の絵: まわりが透明な ``size`` 四方の PNG。"""
    from PIL import Image

    picture = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    picture.paste((200, 80, 90, 255), (size // 4, size // 4, size, size))
    out = io.BytesIO()
    picture.save(out, "PNG")
    return out.getvalue()


class WidthTest(unittest.TestCase):
    def test_the_width_asked_for(self):
        """スマホの画面は 1 px を 2〜3 点で描く: 出す幅の 2.5 倍に足りる、いちばん小さいもの。"""
        self.assertEqual(
            [width_for(shown) for shown in (16, 24, 36, 44, 72, 160, 256, 452)], [64, 64, 128, 128, 256, 640, 640, 1024]
        )
        self.assertEqual(width_for(4000), WIDTHS[-1])


class Pictures(unittest.TestCase):
    """アプリと、絵を頼むところ（下の 2 つで共通）。"""

    def setUp(self):
        self.app, self.fetch, self.folder = make_app()
        self.client = self.app.test_client()
        self.media = self.app.config["VAL_MEDIA"]

    def ask(self, path: str):
        answer = self.client.get(path)
        self.addCleanup(answer.close)
        return answer


class MediaTest(Pictures):
    def test_every_picture_of_a_page_says_its_size(self):
        """エージェントの顔の元の絵は 1 枚 400 KB ほど: 幅を言わない所が 1 つあると、一覧だけで 12 MB になる。"""
        self.media.can_shrink = True
        for path in (*PAGES, "/p/Tester/JP1"):
            with self.subTest(path=path):
                answer = self.ask(path)
                self.assertEqual(answer.status_code, 200)
                text = answer.get_data(as_text=True)
                self.assertNotRegex(text, r"/(media|pic)/[a-z]", "a whole picture")
        self.assertRegex(self.ask("/agents").get_data(as_text=True), rf'src="/media/256/{re.escape(JETT)}"')

    def test_without_pillow_the_whole_picture(self):
        """PC アプリ: 絵は手元のディスクから。小さくする道具（Pillow）は入れていない。"""
        self.media.can_shrink = False
        self.assertIn(f'src="/media/{JETT}"', self.ask("/agents").get_data(as_text=True))
        answer = self.ask(f"/media/256/{JETT}")
        self.assertEqual((answer.status_code, answer.mimetype), (200, "image/png"))
        self.assertIn("max-age=2592000", answer.headers["Cache-Control"])

    def test_only_the_widths_the_pages_use(self):
        for bad in ("/media/300/", "/media/99999/", "/media/-1/"):
            with self.subTest(path=bad):
                self.assertEqual(self.ask(bad + JETT).status_code, 404)
        self.assertEqual(self.ask("/media/128/agents/x/displayicon.png").status_code, 404)
        self.assertFalse([url for url, _ in self.fetch.asked if "media.valorant-api.com" in url], "nothing fetched")


@unittest.skipUnless(HAS_PILLOW, "Pillow（サーバーと CI には入っている）")
class ShrinkTest(Pictures):
    """小さくするところ（サーバーと同じく Pillow で）。"""

    def keep(self, body: bytes, path: str = JETT) -> None:
        whole = self.media.folder / path
        whole.parent.mkdir(parents=True, exist_ok=True)
        whole.write_bytes(body)

    def test_the_first_visitor_does_not_wait(self):
        from PIL import Image

        self.keep(face())
        first = self.ask(f"/media/128/{JETT}")
        self.assertEqual((first.status_code, first.mimetype), (200, "image/png"), "the whole one until it is made")
        self.assertEqual(first.headers["Cache-Control"], "public, max-age=60", "asked again soon")
        self.assertTrue(self.media.settle())
        second = self.ask(f"/media/128/{JETT}")
        self.assertEqual((second.status_code, second.mimetype), (200, "image/webp"))
        self.assertIn("max-age=2592000", second.headers["Cache-Control"])
        self.assertNotIn("Cookie", second.headers.get("Vary", ""))
        with Image.open(io.BytesIO(second.data)) as picture:
            self.assertEqual((picture.size, picture.mode), ((128, 128), "RGBA"), "the empty space around it stays")
        self.assertLess(len(second.data), len(first.data))
        self.assertEqual(self.ask(f"/media/{JETT}").mimetype, "image/png", "the whole one is still there")

    def test_a_small_picture_is_not_made_larger(self):
        from PIL import Image

        self.keep(face(100))
        self.ask(f"/media/1024/{JETT}")
        self.assertTrue(self.media.settle())
        with Image.open(io.BytesIO(self.ask(f"/media/1024/{JETT}").data)) as picture:
            self.assertEqual(picture.size, (100, 100))

    def test_a_picture_that_cannot_be_read(self):
        """壊れた絵は元のまま配り、頼まれるたびに作り直そうとはしない。"""
        self.keep(face()[:200])
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            for _ in range(3):
                self.assertEqual(self.ask(f"/media/128/{JETT}").status_code, 200)
                self.assertTrue(self.media.settle())
        self.assertEqual(said.getvalue().count("小さくできませんでした"), 1)

    def test_pictures_of_the_news(self):
        path = "rgpub/sanity/images/dsfx7636/news/0123456789abcdef0123456789abcdef01234567-1920x1080.jpg"
        self.keep(face(), f"outside/{path}")
        self.ask(f"/pic/640/{path}")
        self.assertTrue(self.media.settle())
        self.assertEqual(self.ask(f"/pic/640/{path}").mimetype, "image/webp")


if __name__ == "__main__":
    unittest.main()
