"""HenrikDev を待たせない仕組み（2026-12-07 「valorant api が直ぐに応答返ってこない」）: 残り回数のヘッダー、
同じものの呼び出しの一本化、期限切れの答えをすぐ出して裏で読み直す、再起動をまたいで残す答えと集計、
gzip と接続の使い回し、見た試合を裏で書く。"""

import gzip
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import FakeFetch, make_app

from valtracker import create_app, hosting, net
from valtracker.activity import Activity
from valtracker.archive import Archive
from valtracker.cache import Budget
from valtracker.henrik import Henrik, HenrikError


class BudgetHoldTest(unittest.TestCase):
    def test_hold_stops_calls_until_the_time_passes(self):
        now = [100.0]
        budget = Budget(25, 60, clock=lambda: now[0])
        budget.hold(30)
        self.assertFalse(budget.take())
        self.assertEqual(budget.room(), 0)
        self.assertAlmostEqual(budget.wait(), 30)
        now[0] += 31
        self.assertTrue(budget.take())

    def test_room_follows_what_henrikdev_said_is_left(self):
        now = [100.0]
        budget = Budget(25, 60, clock=lambda: now[0])
        budget.note(6, 40)  # HenrikDev はこちらが数えたより多く使ったと言う（試合ごとの Riot への呼び出し）
        self.assertEqual(budget.room(), 6)
        self.assertTrue(budget.take())
        self.assertEqual(budget.room(), 5, "each call takes one of HenrikDev's too")
        now[0] += 41  # 窓が戻った: こちらの数え方に戻る
        self.assertEqual(budget.room(), 24)


class RateHeadersTest(unittest.TestCase):
    def test_low_remaining_holds_the_budget_before_a_429(self):
        def fetch(url, headers):
            return net.Answer(
                200,
                FakeFetch()(url, headers)[1],
                {"x-ratelimit-remaining": "1", "x-ratelimit-reset": "40", "x-ratelimit-limit": "30"},
            )

        henrik = Henrik(lambda: "key", fetch)
        henrik.account("Tester", "JP1")
        self.assertEqual(henrik.limits["limit"], 30)
        self.assertFalse(henrik.budget.take(), "HenrikDev said only 1 call is left")
        self.assertGreater(henrik.budget.wait(), 30)

    def test_429_with_retry_after_holds_that_long(self):
        henrik = Henrik(lambda: "key", lambda url, headers: net.Answer(429, b"{}", {"retry-after": "12"}))
        with self.assertRaises(HenrikError) as caught:
            henrik.account("Tester", "JP1")
        self.assertEqual(caught.exception.kind, "busy")
        self.assertAlmostEqual(henrik.budget.wait(), 12, delta=1)


class SingleFlightTest(unittest.TestCase):
    def test_same_answer_asked_twice_at_once_is_one_call(self):
        inner, calls, gate = FakeFetch(), [], threading.Event()

        def fetch(url, headers):
            calls.append(url)
            gate.wait(5)
            return inner(url, headers)

        henrik = Henrik(lambda: "key", fetch)
        results = []
        threads = [threading.Thread(target=lambda: results.append(henrik.account("Tester", "JP1"))) for _ in range(3)]
        for thread in threads:
            thread.start()
        time.sleep(0.2)
        gate.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 3)


class StaleTest(unittest.TestCase):
    def setUp(self):
        self.fetch = FakeFetch()
        self.henrik = Henrik(lambda: "key", self.fetch)
        self.henrik.background = True
        self.henrik.status("ap")
        self.henrik.cache.drop(("status", "ap"))  # 期限が切れた

    def calls(self):
        return sum("/v1/status/" in url for url, _ in self.fetch.asked)

    def test_expired_answer_comes_at_once_and_is_read_again_behind(self):
        with mock.patch.object(threading.Thread, "start", lambda thread: thread.run()):
            self.assertTrue(self.henrik.status("ap") is not None)
        self.assertEqual(self.calls(), 2, "read again behind the page")
        self.assertIsNotNone(self.henrik.cache.get(("status", "ap")))

    def test_no_background_refresh_when_the_budget_is_low(self):
        while self.henrik.budget.room() >= 8:
            self.henrik.budget.take()
        self.henrik.status("ap")
        time.sleep(0.1)
        self.assertEqual(self.calls(), 1)

    def test_fresh_waits_for_a_new_answer(self):
        self.henrik.mmr("ap", "Tester", "JP1")
        self.henrik.cache.drop(("mmr", "ap", "tester", "jp1"))
        with self.henrik.asking("fresh"):
            self.henrik.mmr("ap", "Tester", "JP1")
        self.assertEqual(sum("/v3/mmr/" in url for url, _ in self.fetch.asked), 2)

    def test_tests_and_old_behaviour_without_background(self):
        self.henrik.background = False
        self.henrik.status("ap")
        self.assertEqual(self.calls(), 2)


class KeptOnDiskTest(unittest.TestCase):
    def test_last_answers_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "kept.sqlite"
            fetch = FakeFetch()
            first = Henrik(lambda: "key", fetch)
            first.keep_on_disk(path)
            first.account("Tester", "JP1")
            first.mmr("ap", "Tester", "JP1")
            first.save()
            first.lasts.close()
            again = Henrik(lambda: "key", lambda url, headers: (500, b""))
            again.keep_on_disk(path)
            again.background = True
            self.assertEqual(again.account("Tester", "JP1"), first.account("Tester", "JP1"))
            again.lasts.close()
            path.write_bytes(b"broken")
            broken = Henrik(lambda: "key", fetch)
            broken.keep_on_disk(path)  # 壊れたファイルは無視（HenrikDev に聞くだけ）
            self.assertEqual(broken.account("Tester", "JP1")["name"], "Tester")
            broken.lasts.close()


class SummariesOnDiskTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        activity = Activity(self.folder)
        activity.behind = True
        activity._summary[("maps", "competitive")] = (5.0, 3, {"maps": [1, 2]})
        activity._summary[("sticks",)] = (6.0, None, {"": ({"kd": [1.0]}, 5)})
        activity.save_summaries()

    def test_summaries_come_back_after_a_restart(self):
        kept = Activity(self.folder)._summary
        self.assertEqual(
            kept[("maps", "competitive")], (5.0, -1, {"maps": [1, 2]}), "version -1: rebuilt once behind the page"
        )
        self.assertEqual(kept[("sticks",)], (6.0, None, {"": ({"kd": [1.0]}, 5)}), "what takes long waits for its time")

    def test_summaries_made_by_other_code_are_not_used(self):
        with mock.patch("valtracker.activity.zlib.crc32", return_value=1):
            self.assertEqual(Activity(self.folder)._summary, {})
        (self.folder / "summaries.pickle").write_bytes(b"broken")
        self.assertEqual(Activity(self.folder)._summary, {})


class FirstYardsticksTest(unittest.TestCase):
    def test_site_does_not_wait_for_the_first_yardsticks(self):
        with tempfile.TemporaryDirectory() as folder:
            activity = Activity(Path(folder))
            activity.behind = True
            with mock.patch.object(Activity, "_read_sticks", side_effect=AssertionError("read in the page")):
                with mock.patch.object(Activity, "warm") as warm:
                    self.assertEqual(activity._sticks(""), ({}, 0))
            self.assertTrue(warm.called)


class ArchiveKnownTest(unittest.TestCase):
    def test_a_match_kept_once_is_not_packed_again(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Archive(Path(folder))
            match = {
                "metadata": {"match_id": "a" * 8, "is_completed": True, "started_at": "2026-12-01T00:00:00Z"},
                "players": [],
            }
            self.assertEqual(archive.keep([match]), 1)
            with mock.patch("valtracker.archive._pack", side_effect=AssertionError("packed again")):
                self.assertEqual(archive.keep([match]), 0)
            archive._db.close()  # Windows: 開いたファイルは消せない


class PlayerPageTest(unittest.TestCase):
    def setUp(self):
        self.app, self.fetch, self.folder = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()
        self.henrik = self.app.config["VAL_HENRIK"]

    def test_seen_player_shows_at_once_from_the_last_answer_and_checks_for_new(self):
        self.assertEqual(self.client.get("/p/Tester/JP1/part").status_code, 200)
        self.henrik.background = True
        for key in list(self.henrik.cache.keys()):
            if key[0] in ("mmr", "rr", "matches"):
                self.henrik.cache.drop(key)
        self.assertEqual(self.henrik.player_state("Tester", "JP1"), "stale")
        with mock.patch.object(Henrik, "_refresh_later") as later:  # 裏の読み直しは頼むだけ
            text = self.client.get("/p/Tester/JP1").get_data(as_text=True)
        self.assertIn("data-stale=", text)
        self.assertIn('id="games"', text, "the matches are on the page at once")
        self.assertNotIn('class="wait"', text)
        self.assertTrue(later.called)

    def test_unknown_player_still_loads_behind_the_page(self):
        text = self.client.get("/p/Tester/JP1").get_data(as_text=True)
        self.assertIn('class="wait"', text)
        self.assertNotIn("data-stale=", text)

    def test_a_crawler_gets_the_shell_and_costs_nothing(self):
        self.assertEqual(self.client.get("/p/Tester/JP1/part").status_code, 200)
        calls = len(self.fetch.asked)
        with (
            mock.patch.object(Henrik, "player_state") as state,
            mock.patch.object(self.app.config["VAL_ARCHIVE"], "searched") as searched,
        ):
            answer = self.client.get("/p/Tester/JP1", environ_base={"homepage.client": "crawler"})
        self.assertEqual(answer.status_code, 200)
        self.assertIn('class="wait"', answer.get_data(as_text=True))
        state.assert_not_called()
        searched.assert_not_called()
        self.assertEqual(len(self.fetch.asked), calls, "no HenrikDev call for a crawler")


class NetTest(unittest.TestCase):
    def test_answer_is_a_pair_with_headers(self):
        status, body = net.Answer(200, b"x", {"a": "b"})
        self.assertEqual((status, body), (200, b"x"))
        self.assertEqual(net.headers_of(net.Answer(200, b"")), {})
        self.assertEqual(net.headers_of((200, b"")), {})

    def test_connection_is_used_again_and_gzip_is_unpacked(self):
        made = []

        class Response:
            status, length, will_close = 200, 0, False

            def __init__(self, body):
                self.body = body

            def getheaders(self):
                return [("Content-Encoding", "gzip"), ("X-RateLimit-Remaining", "9")]

            def read(self, limit):
                return self.body

            def isclosed(self):
                return True

        class Connection:
            def __init__(self, host, timeout, context):
                made.append(host)

            def request(self, method, path, headers):
                self.asked = headers

            def getresponse(self):
                return Response(gzip.compress(b'{"data": 1}'))

            def close(self):
                pass

        net._pool.clear()
        with (
            mock.patch.object(net, "_direct", return_value=True),
            mock.patch("http.client.HTTPSConnection", Connection),
        ):
            for _ in range(3):
                answer = net.fetch("https://api.example.org/x?y=1")
                self.assertEqual(tuple(answer), (200, b'{"data": 1}'))
        self.assertEqual(made, ["api.example.org"])
        self.assertEqual(answer.headers["x-ratelimit-remaining"], "9")
        net._pool.clear()

    def test_gzip_bomb_is_cut(self):
        with mock.patch.object(net, "MAX_BYTES", 1000):
            self.assertEqual(len(net._unpack(gzip.compress(b"0" * 100000), "gzip")), 1000)


if __name__ == "__main__":
    unittest.main()


class TemplatesTest(unittest.TestCase):
    """画面のひな形は起動のときに全部読み、直したものを残す（hosting.prepare）。"""

    def setUp(self):
        self.app, self.fetch, self.folder = make_app()

    def compiled(self, app, changed: str = "") -> list[str]:
        """prepare が直したひな形の名前。``changed``: 中身が変わったことにするもの。"""
        env, names = app.jinja_env, []
        source, compile_one = env.loader.get_source, type(env).compile

        def get_source(environment, name):
            text, path, fresh = source(environment, name)
            return (text + "<!-- 新しい -->" if name == changed else text), path, fresh

        def compile_(this, text, name=None, *rest, **more):
            names.append(name)
            return compile_one(this, text, name, *rest, **more)

        with mock.patch.object(type(env), "compile", compile_), mock.patch.object(env.loader, "get_source", get_source):
            hosting.prepare(app)
        return names

    def again(self):
        """再起動したアプリ（同じ instance/）。"""
        app = create_app(instance=self.folder, fetch=self.fetch)
        for name in ("VAL_ACTIVITY", "VAL_RATINGS", "VAL_GALLERY", "VAL_ARCHIVE"):
            self.addCleanup(app.config[name].close)
        self.addCleanup(app.config["VAL_HENRIK"].lasts.close)
        app.config["TESTING"] = True
        return app

    def test_only_what_changed_is_compiled_again(self):
        (self.folder / "templates-0.1").mkdir()  # 前の版の Jinja のもの
        self.assertCountEqual(self.compiled(self.app), self.app.jinja_env.list_templates())
        self.assertEqual(len(list(self.folder.glob("templates-*"))), 1)
        self.assertEqual(self.compiled(self.again()), [])
        self.assertEqual(self.compiled(self.again(), "help.html"), ["help.html"])

    def test_pages_do_not_need_the_folder(self):
        hosting.prepare(self.app)
        kept = next(self.folder.glob("templates-*"))
        for file in kept.iterdir():
            file.write_bytes(file.read_bytes()[:20])  # 途中で切れたもの
        broken = self.again()
        hosting.prepare(broken)
        self.assertEqual(broken.test_client().get("/help").status_code, 200)
        self.assertFalse(kept.exists(), "the next start makes them anew")
        kept.write_text("ここにフォルダは作れない", encoding="utf-8")
        refused = self.again()
        hosting.prepare(refused)
        self.assertEqual(refused.test_client().get("/help").status_code, 200)
