"""検索された答えを VM に残す（2026-12-07「あらゆる端末で検索されたものやキャッシュは全て VM 上で管理…
最後に検索されてから 7 日経ったら消える」）: store.Kept、Archive.sweep、/people。"""

import pickle
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import FakeFetch, make_app

from valtracker import store
from valtracker.archive import Archive
from valtracker.henrik import HEAVY, Henrik

DAY = 24 * 3600
VISITOR = {"homepage.visitor": True}


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class KeptTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "kept.sqlite"
        self.clock = Clock()
        self.kept = self.make()

    def make(self) -> store.Kept:
        kept = store.Kept(8, 2, HEAVY, ("account", "matches"), clock=self.clock)
        kept.open(self.path)
        self.addCleanup(kept.close)
        return kept

    def test_answers_are_shared_through_the_disk(self):
        self.kept.put(("account", "a", "b"), ({"puuid": "p"}, 5.0), store.KEEP_SECONDS)
        other = self.make()  # 再起動のあと、またはほかのプロセス
        self.assertEqual(other.get(("account", "a", "b")), ({"puuid": "p"}, 5.0))
        self.assertIsNone(other.get(("account", "x", "y")))

    def test_kinds_not_listed_stay_in_memory(self):
        self.kept.put(("status", "ap"), ([1], 5.0), 60)
        self.assertEqual(self.kept.get(("status", "ap")), ([1], 5.0))
        self.assertIsNone(self.make().get(("status", "ap")))

    def test_deleted_seven_days_after_the_last_use_not_the_first(self):
        key = ("matches", "ap", "a", "b", "", 0)
        self.kept.put(key, ([1, 2], 5.0), store.KEEP_SECONDS)
        self.clock.now += 6 * DAY
        self.assertIsNotNone(self.make().get(key))  # 6 日目に別の端末から開いた: そこから 7 日
        self.kept.flush()
        self.clock.now += 6.9 * DAY
        self.assertEqual(self.kept.sweep(), 0)
        self.assertIsNotNone(self.make().get(key))
        self.clock.now += 7.1 * DAY
        self.assertEqual(self.kept.sweep(), 1)
        self.assertIsNone(self.make().get(key))
        self.assertEqual(self.kept.stats()["count"], 0)

    def test_not_used_for_seven_days_is_gone_even_before_the_sweep(self):
        self.kept.put(("account", "a", "b"), ({}, 5.0), store.KEEP_SECONDS)
        self.clock.now += 7 * DAY + 1
        self.assertIsNone(self.make().get(("account", "a", "b")))

    def test_size_limit_drops_the_least_recently_used(self):
        for number in range(5):
            self.kept.put(("account", str(number), "t"), ("x" * 5000 + str(number), 1.0), store.KEEP_SECONDS)
            self.clock.now += 10
        size = self.kept.stats()["bytes"]
        with mock.patch.object(store, "MAX_BYTES", size - 1):
            self.kept.sweep()
        fresh = self.make()
        self.assertIsNone(fresh.get(("account", "0", "t")))
        self.assertIsNotNone(fresh.get(("account", "4", "t")))

    def test_broken_rows_are_ignored(self):
        self.kept.put(("account", "a", "b"), ({}, 5.0), store.KEEP_SECONDS)
        self.kept._db.execute("UPDATE kept SET data = x'00'")
        self.kept._db.commit()
        self.assertIsNone(self.make().get(("account", "a", "b")))

    def test_writes_behind_do_not_block_and_finish(self):
        self.kept.behind = True
        self.kept.put(("account", "a", "b"), ({"n": 1}, 5.0), store.KEEP_SECONDS)
        self.kept.flush()
        self.assertEqual(self.make().get(("account", "a", "b")), ({"n": 1}, 5.0))


class HenrikSharedTest(unittest.TestCase):
    def test_another_device_gets_the_player_at_once_after_a_restart(self):
        app, fetch, folder = make_app()
        self.addCleanup(app._test_folder.cleanup)
        client = app.test_client()
        self.assertEqual(client.get("/p/Tester/JP1/part").status_code, 200)
        app.config["VAL_HENRIK"].save()
        app.config["VAL_HENRIK"].lasts.close()
        # 再起動（サイトの更新）: メモリは空。HenrikDev は答えない
        from valtracker import create_app

        again = create_app(instance=folder, fetch=lambda url, headers: (500, b""), send=app.riot)
        again.config["TESTING"] = True
        self.addCleanup(again.config["VAL_HENRIK"].lasts.close)
        self.addCleanup(again.config["VAL_ARCHIVE"].close)
        self.addCleanup(again.config["VAL_ACTIVITY"].close)
        self.addCleanup(again.config["VAL_RATINGS"].close)
        henrik = again.config["VAL_HENRIK"]
        henrik.background = True
        self.assertEqual(henrik.player_state("Tester", "JP1"), "stale")
        with mock.patch.object(Henrik, "_refresh_later"):
            text = again.test_client().get("/p/Tester/JP1", environ_base=VISITOR).get_data(as_text=True)
        self.assertIn('id="games"', text, "the matches are on the page without asking HenrikDev")

    def test_old_pickle_is_moved_into_the_database(self):
        with tempfile.TemporaryDirectory() as folder:
            old = Path(folder) / "henrik-lasts.pickle"
            old.write_bytes(pickle.dumps([(("account", "tester", "jp1"), {"name": "Tester"}, time.time())]))
            henrik = Henrik(lambda: "key", FakeFetch())
            henrik.keep_on_disk(Path(folder) / "kept.sqlite")
            self.assertFalse(old.exists())
            henrik.lasts.memory.clear()
            self.assertEqual(henrik.lasts.get(("account", "tester", "jp1"))[0], {"name": "Tester"})
            henrik.lasts.close()


def _match(match_id: str, puuids: list[str]) -> dict:
    return {
        "metadata": {"match_id": match_id, "started_at": "2026-12-01T10:00:00+00:00", "queue": {"id": "competitive"}},
        "players": [{"puuid": puuid} for puuid in puuids],
    }


class ArchiveSweepTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = Clock()
        self.archive = Archive(Path(folder.name), clock=self.clock)
        self.addCleanup(self.archive.close)

    def ids(self) -> set[str]:
        return {row[0] for row in self.archive._read("SELECT id FROM matches")}

    def test_lifetime_goes_seven_days_after_the_last_search_but_the_owner_stays(self):
        self.archive.keep([_match("m-old", ["gone", "x"]), _match("m-own", ["me", "x"]), _match("m-kept", ["kept"])])
        for puuid in ("gone", "me", "kept"):
            self.archive.want(puuid, "ap", puuid, "JP1")
        self.archive.keep_rr("gone", {"m-old": {"tier": 3, "rr": 10, "change": 5, "elo": 300, "at": 1}})
        self.clock.now += 5 * DAY
        self.archive.searched("kept")  # 5 日目にまた検索された
        self.clock.now += 3 * DAY
        self.archive.sweep({"me"})
        self.assertEqual(self.ids(), {"m-own", "m-kept"})
        self.assertIsNone(self.archive.player("gone"))
        self.assertIsNotNone(self.archive.player("me"))
        self.assertEqual(self.archive.rr("gone"), {})
        self.assertFalse(self.archive._read("SELECT 1 FROM played WHERE id = 'm-old'"))

    def test_recently_added_matches_stay_without_a_searched_player(self):
        self.archive.keep([_match("m-page", ["a", "b"])])  # 試合ページで開いただけ
        self.clock.now += 6 * DAY
        self.archive.sweep()
        self.assertEqual(self.ids(), {"m-page"})
        self.clock.now += 2 * DAY
        self.archive.sweep()
        self.assertEqual(self.ids(), set())

    def test_player_page_marks_the_player_searched(self):
        app, fetch, folder = make_app()
        self.addCleanup(app._test_folder.cleanup)
        app.test_client().get("/p/Tester/JP1/part")
        found = app.config["VAL_ARCHIVE"]._read("SELECT at FROM searched WHERE puuid = 'puuid-me'")
        self.assertTrue(found)

    def test_sweeper_keeps_the_owner_accounts(self):
        app, fetch, folder = make_app()
        self.addCleanup(app._test_folder.cleanup)
        app.config["VAL_RIOT"].store.save(puuid="OWNER-1", others={"owner-2": {"puuid": "owner-2"}})
        self.assertEqual(app.config["VAL_RIOT"].own_puuids(), {"owner-1", "owner-2"})
        done = app.config["VAL_SWEEPER"].once()
        self.assertEqual(set(done), {"at", "answers", "matches"})


class PeopleTest(unittest.TestCase):
    def setUp(self):
        self.app, self.fetch, self.folder = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()

    def token(self) -> str:
        page = self.client.get("/").get_data(as_text=True)
        return re.search(r'data-csrf="([^"]+)"', page).group(1)

    def test_owner_lists_are_the_same_on_every_device(self):
        sent = {
            "favorites": [{"name": "Tester", "tag": "JP1", "rank": "Gold 1", "icon": "/val/media/x.png"}],
            "recent": [
                {"name": "Tester", "tag": "JP1", "at": 5},
                {"name": "bad", "tag": "#"},
                {"name": "Other", "tag": "KR1", "icon": "https://evil.example/x.png", "at": True},
            ],
        }
        answer = self.client.post("/people", json=sent, headers={"X-CSRF-Token": self.token()})
        self.assertEqual(answer.status_code, 200)
        other = self.app.test_client()  # ほかの端末
        kept = other.get("/people").get_json()
        self.assertEqual(kept["favorites"], sent["favorites"])
        self.assertEqual(kept["recent"], [{"name": "Tester", "tag": "JP1", "at": 5}, {"name": "Other", "tag": "KR1"}])
        self.assertEqual(other.get("/people").headers["Cache-Control"], "no-store")

    def test_visitors_have_no_shared_list(self):
        self.assertEqual(self.client.get("/people", environ_base=VISITOR).status_code, 404)
        self.assertNotIn("data-people", self.client.get("/", environ_base=VISITOR).get_data(as_text=True))
        self.assertEqual(self.client.post("/people", json={}).status_code, 400)  # CSRF の無いもの

    def test_help_says_what_expires(self):
        text = self.client.get("/help", environ_base=VISITOR).get_data(as_text=True)
        self.assertIn("7 日", text)
        english = self.client.get("/help?lang=en-GB", environ_base=VISITOR, follow_redirects=True)
        self.assertIn("7 days after they were last searched", english.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
