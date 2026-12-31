"""みんなで付けるものを付けた人（crowd.py）: アカウント、入る前のブラウザー、PC アプリから公開サイトへ。"""

import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from helpers import make_app

from valtracker import crowd, security
from valtracker.localclient import LocalClient

PRIME = "aa000000-0000-4000-8000-000000000001"
REAVER = "aa000000-0000-4000-8000-000000000002"
CODE, OTHER = "0;P;c;5;h;0;0l;4;0o;2;0a;1;1b;0", "0;P;c;1;h;0;0l;3;0o;1;0a;1;1b;0"


class Case(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.app, _, _ = make_app()
        self.addCleanup(self.app._test_folder.cleanup)

    def person(self, account="", app=None, **environ):
        """ブラウザー 1 つ: ``get(path)`` と ``post(path, **form)``。``account`` はその端末が入っているアカウント。"""
        client = (app or self.app).test_client()
        client.set_cookie("lang", "ja")
        base = {"homepage.visitor": True, "homepage.home": "/", **environ}
        client.account = account

        def around():
            return base | ({"homepage.account": lambda: client.account} if client.account else {})

        def get(path, status=200):
            answer = client.get(path, environ_base=around())
            self.assertEqual(answer.status_code, status, path)
            return answer.get_data(as_text=True)

        def post(path, status=303, **form):
            get("/skins/" + PRIME)
            with client.session_transaction() as session:
                form["csrf"] = session["csrf"]
            answer = client.post(path, data=form, environ_base=around())
            self.assertEqual(answer.status_code, status, path)
            return answer.headers.get("Location", "")

        client.see, client.send = get, post
        return client

    def stars(self, client, skin=PRIME):
        """この人がそのスキンに付けた星（0: 付けていない）。"""
        found = re.search(r'value="(\d)" required checked', client.see(f"/skins/{skin}"))
        return int(found.group(1)) if found else 0


class AccountTest(Case):
    def test_one_person_on_two_devices(self):
        phone, pc, stranger = self.person("a1"), self.person("a1"), self.person("b2")
        phone.send(f"/skins/{PRIME}/rate", stars=4)
        self.assertIsNone(phone.get_cookie(crowd.COOKIE), "an account needs no cookie of its own")
        self.assertEqual((self.stars(pc), self.stars(stranger), self.stars(self.person())), (4, 0, 0))
        self.assertIn("1 人が評価", stranger.see(f"/skins/{PRIME}"))
        page = pc.see("/skins?mine=1")
        self.assertIn("自分が評価したスキン（1）", page)
        self.assertIn("プライム ヴァンダル", page)
        self.assertNotIn("レイヴァー ヴァンダル", page)
        self.assertNotIn("自分が評価したスキン", stranger.see("/skins"))
        self.assertIn("評価はアカウントに残り", pc.see(f"/skins/{PRIME}"))
        self.assertIn('href="/account"', self.person().see(f"/skins/{PRIME}"))

        self.assertIn("rated=0", pc.send(f"/skins/{PRIME}/rate", drop=1))
        self.assertEqual(self.stars(phone), 0)
        self.assertIn("評価を取り消しました。", phone.see(f"/skins/{PRIME}?rated=0"))

    def test_what_was_done_before_signing_in(self):
        browser, elsewhere = self.person(), self.person("a1")
        elsewhere.send(f"/skins/{PRIME}/rate", stars=2)
        elsewhere.send("/crosshair/share", code=OTHER)
        elsewhere.send("/crosshair/gallery/use", code=OTHER)
        with mock.patch.object(self.app.config["VAL_RATINGS"], "clock", lambda: 9_000_000_000):
            browser.send(f"/skins/{PRIME}/rate", stars=5)
            browser.send(f"/skins/{REAVER}/rate", stars=3)
        browser.send("/crosshair/share", code=CODE)
        browser.send("/crosshair/gallery/use", code=OTHER)
        self.assertIn("使われた数 2", browser.see("/crosshair/gallery"))
        self.assertIsNotNone(browser.get_cookie(crowd.COOKIE))

        browser.account = "a1"
        self.assertEqual(self.stars(browser), 5, "the newer of the two")
        self.assertIsNone(browser.get_cookie(crowd.COOKIE))
        self.assertEqual((self.stars(elsewhere), self.stars(elsewhere, REAVER)), (5, 3))
        page = elsewhere.see("/crosshair/gallery?order=mine")
        self.assertIn("自分の物（2）", page)
        self.assertIn(f'data-copy="{CODE}"', page)
        self.assertIn("使われた数 1", page)
        self.assertNotIn("使われた数 2", page, "one person now")

        browser.account = ""  # ログアウトすると、この端末はだれでもない
        self.assertEqual(self.stars(browser), 0)

    def test_no_cookie_can_name_an_account(self):
        self.person("a1").send(f"/skins/{PRIME}/rate", stars=4)
        client = self.person()
        client.set_cookie(crowd.COOKIE, "account:a1")
        self.assertEqual(self.stars(client), 0)

    def test_taking_a_crosshair_back(self):
        mine, other = self.person("a1"), self.person()
        mine.send("/crosshair/share", code=CODE)
        self.assertNotIn("ギャラリーから消す", other.see("/crosshair/gallery"))
        self.assertNotIn("自分の物（", other.see("/crosshair/gallery"))
        other.send("/crosshair/gallery/drop", 404, code=CODE)
        page = mine.see("/crosshair/gallery?order=mine")
        self.assertIn("ギャラリーから消す", page)
        self.assertIn("said=dropped", mine.send("/crosshair/gallery/drop", code=CODE, order="mine"))
        self.assertIn("まだ何も載せていません", mine.see("/crosshair/gallery?order=mine&said=dropped"))

        other.send("/crosshair/share", code=CODE)
        with mock.patch.object(security, "is_owner", return_value=True):
            self.assertIn("ギャラリーから消す", mine.see("/crosshair/gallery"), "the owner of the site keeps it clean")
            mine.send("/crosshair/gallery/drop", code=CODE)
        self.assertIn("まだ共有されたクロスヘアがありません", other.see("/crosshair/gallery"))


class PcAppTest(Case):
    """アプリの中の評価とギャラリーは、公開サイトのもの。"""

    def setUp(self):
        super().setUp()
        self.site, self.asked = self.app, []
        nobody = LocalClient(Path("/nonexistent/lockfile"), Path("/nonexistent/log"))
        self.desktop, _, _ = make_app(local=nobody)
        self.addCleanup(self.desktop._test_folder.cleanup)
        for name in ("VAL_RATINGS", "VAL_GALLERY"):
            self.desktop.config[name].ask = crowd.asker("https://site.example/val", self.outside)

    def outside(self, method, url, headers, body):
        """インターネットの代わり。"""
        self.asked.append(json.loads(body))
        if url != "https://site.example/val/crowd":
            return 404, [], b""
        answer = self.site.test_client().open("/crowd", method=method, headers=headers, data=body)
        return answer.status_code, [], answer.data

    def test_what_the_app_sends_is_on_the_site(self):
        window, visitor = self.person(app=self.desktop), self.person()
        window.send(f"/skins/{PRIME}/rate", stars=4)
        window.send("/crosshair/share", code=CODE)
        self.assertIn("1 人が評価", visitor.see(f"/skins/{PRIME}"))
        self.assertIn(f'data-copy="{CODE}"', visitor.see("/crosshair/gallery"))
        visitor.send(f"/skins/{REAVER}/rate", stars=5)
        visitor.send("/crosshair/share", code=OTHER)
        self.assertEqual((self.stars(window), self.stars(window, REAVER)), (4, 0))
        self.assertIn("1 人が評価", window.see(f"/skins/{REAVER}"))
        self.assertIn("自分が評価したスキン（1）", window.see("/skins"))
        page = window.see("/crosshair/gallery")
        self.assertIn(f'data-copy="{OTHER}"', page)
        self.assertEqual(page.count(">消す<"), 1, "the owner of the app is no owner of the site")
        window.send("/crosshair/gallery/use", code=OTHER)
        self.assertIn("使われた数 1", visitor.see("/crosshair/gallery"))
        window.send("/crosshair/gallery/drop", code=CODE)
        self.assertNotIn(f'data-copy="{CODE}"', visitor.see("/crosshair/gallery"))
        window.send("/crosshair/gallery/drop", 404, code=OTHER)

    def test_the_account_of_a_window_in_hangar(self):
        def relay(environ, start_response):
            """homepage/desktop.py の Account: この窓の cookie を公開サイトへ持って行く。"""
            self.assertEqual((environ["SCRIPT_NAME"], environ["PATH_INFO"]), ("/val", "/crowd"))
            account = "a1" if "user=token" in environ["HTTP_COOKIE"] else ""
            found = self.site.test_client().post(
                "/crowd",
                data=environ["wsgi.input"].read(int(environ["CONTENT_LENGTH"])),
                content_type=environ["CONTENT_TYPE"],
                environ_base={"homepage.account": lambda: account},
            )
            start_response(found.status, list(found.headers))
            return [found.data]

        window = self.person(app=self.desktop, **{"homepage.public": relay, "homepage.home": ""})
        window.send(f"/skins/{PRIME}/rate", stars=4)
        self.assertIn('href="/account"', window.see(f"/skins/{PRIME}"))
        phone = self.person("a1")
        self.assertEqual(self.stars(phone), 0)
        window.set_cookie("user", "token")
        self.assertEqual(self.stars(window), 4)
        self.assertEqual(self.stars(phone), 4, "what the window did before it was signed in")
        self.assertIn("評価はアカウントに残り", window.see(f"/skins/{PRIME}"))
        self.assertEqual(self.asked, [])

    def test_no_internet(self):
        window = self.person(app=self.desktop)
        for name in ("VAL_RATINGS", "VAL_GALLERY"):
            self.desktop.config[name].ask = crowd.asker("https://site.example/val", lambda *asked: (0, [], b""))
        self.assertIn("プライム ヴァンダル", window.see("/skins"))
        self.assertIn("rated=away", window.send(f"/skins/{PRIME}/rate", stars=4))
        self.assertIn("サイトにつながりませんでした", window.see(f"/skins/{PRIME}?rated=away"))
        self.assertIn("said=away", window.send("/crosshair/share", code=CODE))
        page = window.see("/crosshair/gallery")
        self.assertIn("サイトにつながりませんでした", page)
        self.assertNotIn("まだ共有されたクロスヘアがありません", page, "nobody knows")

    def test_only_json_and_only_what_it_knows(self):
        client = self.site.test_client()

        def ask(status, asked=None, **more):
            if asked is not None:
                more["json"] = asked
            self.assertEqual(client.post("/crowd", **more).status_code, status, more)

        ask(200, {"do": "overview"})
        ask(200, {"do": "listed", "order": 5, "page": "x", "me": ["?"]})
        ask(404, {"do": "close"})
        ask(400, ["do"])
        ask(400, {"do": "rate", "skin": PRIME, "stars": "5"})
        ask(400, {"do": "rate", "skin": PRIME, "stars": True})
        ask(400, {"do": "rate", "skin": "aa", "stars": 5})
        ask(403, {"do": "overview"}, headers={"Sec-Fetch-Site": "cross-site"})
        ask(400, data='{"do": "overview"}', content_type="text/plain")
        ask(400, data={"do": "overview"})
        self.assertEqual(client.post("/crowd", json={"do": "rate", "skin": PRIME, "stars": 5}).get_json(), False)


if __name__ == "__main__":
    unittest.main()
