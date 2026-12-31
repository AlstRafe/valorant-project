"""クロスヘアのギャラリー（gallery.py）、試合の流れ（views._recap）、感度変換の振り向き入力。"""

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import make_app

from valtracker import gallery

CODE = "0;P;c;5;h;0;0l;4;0o;2;0a;1;1b;0"
VISITOR = {"homepage.visitor": True}


class GalleryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = [1_000_000.0]
        self.gallery = gallery.Gallery(Path(folder.name), b"secret", clock=lambda: self.now[0])
        self.addCleanup(self.gallery.close)

    def test_share_and_use(self):
        self.assertEqual(self.gallery.share(" 0;P;c;5 ", "voter-a" * 4), "added")
        self.assertEqual(self.gallery.share("0;P;c;5", "voter-b" * 4), "there")
        self.assertEqual(self.gallery.share("not a code", "voter-a" * 4), "bad")
        self.assertEqual(self.gallery.share(CODE, ""), "bad", "no browser cookie")
        self.gallery.share(CODE, "voter-a" * 4)
        self.assertTrue(self.gallery.use(CODE, "voter-b" * 4))
        self.assertTrue(self.gallery.use(CODE, "voter-b" * 4), "again: still one")
        self.assertFalse(self.gallery.use("0;P;c;1", "voter-b" * 4), "not in the gallery")
        listed, count, own = self.gallery.listed("top", 1, "voter-b" * 4)
        self.assertEqual((count, own), (2, 0))
        self.assertEqual([(item["code"], item["uses"], item["mine"]) for item in listed][0], (CODE, 1, True))
        newest, _, _ = self.gallery.listed("new")
        self.assertEqual(newest[0]["mine"], False)

    def test_limits(self):
        for number in range(gallery.SHARE_DAY):
            self.assertEqual(self.gallery.share(f"0;P;c;{number % 8};h;{number}", "voter-a" * 4), "added")
        self.assertEqual(self.gallery.share("0;P;c;1;h;30", "voter-a" * 4), "busy", "a day's worth from one browser")
        self.now[0] += 86401
        self.assertEqual(self.gallery.share("0;P;c;1;h;30", "voter-a" * 4), "added")


class PagesTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.app, self.fetch, _ = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")

    def get(self, path: str) -> str:
        answer = self.client.get(path, environ_base=VISITOR)
        self.assertEqual(answer.status_code, 200, path)
        return answer.get_data(as_text=True)

    def csrf(self, path: str) -> str:
        return re.search(r'name="csrf" value="([^"]+)"', self.get(path)).group(1)

    def test_share_from_the_crosshair_page(self):
        self.assertIn("まだ共有されたクロスヘアがありません", self.get("/crosshair/gallery"))
        token = self.csrf(f"/crosshair?code={CODE}")
        answer = self.client.post("/crosshair/share", data={"code": CODE, "csrf": token}, environ_base=VISITOR)
        self.assertEqual(answer.status_code, 303)
        self.assertIn("said=added", answer.headers["Location"])
        self.assertIn("val_voter=", answer.headers["Set-Cookie"])
        text = self.get("/crosshair/gallery?order=new&said=added")
        self.assertIn("ギャラリーに載せました", text)
        self.assertIn(f'data-copy="{CODE}"', text)
        used = self.client.post("/crosshair/gallery/use", data={"code": CODE, "csrf": token}, environ_base=VISITOR)
        self.assertEqual(used.status_code, 303)
        self.assertIn("使っている", self.get("/crosshair/gallery"))
        bad = self.client.post("/crosshair/share", data={"code": "x", "csrf": token}, environ_base=VISITOR)
        self.assertEqual(bad.status_code, 400)
        forged = self.client.post("/crosshair/share", data={"code": CODE}, environ_base=VISITOR)
        self.assertEqual(forged.status_code, 400, "no csrf token")

    def test_sensitivity_from_a_turn_distance(self):
        text = self.get("/sensitivity?game=valorant&cm=46.4&dpi=800")
        self.assertIn("46.4 cm", text)
        self.assertIn("Marvel Rivals", text)
        self.assertIn('id="presets"', text)

    def test_the_match_recap(self):
        text = self.get("/m/ap/" + self.match_id() + "?me=Tester%23JP1")
        self.assertIn("試合の流れ", text)
        self.assertIn("前半", text)
        self.assertRegex(text, r'id="share" data-text="[^"]+"')

    def match_id(self) -> str:
        found = re.search(r"/m/ap/([0-9a-f-]+)", self.get("/p/Tester/JP1?full=1"))
        return found.group(1)


if __name__ == "__main__":
    unittest.main()
