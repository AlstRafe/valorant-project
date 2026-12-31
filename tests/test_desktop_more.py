"""PC アプリのシェルの追加（2026-12-17、Hangar のため）: 差分更新、2 つ目の起動からのページ、通知の種類、
通知領域のメニューのページ、ジャンプリストの項目。"""

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from valtracker import desktop, jumplist, tray, update
from valtracker.update import UpdateError

NEW = "c" * 40


def _hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class Release:
    """リリースの作りもの: 一覧と小さな zip。``fetched``: ダウンロードしたもの。"""

    def __init__(self, files: dict[str, bytes], groups: dict[str, str], commit: str = NEW):
        packs: dict[str, bytes] = {}
        for group in sorted(set(groups.values())):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as file:
                for name, body in files.items():
                    if groups[name] == group:
                        file.writestr(name, body)
            packs[f"pack-{group}.zip"] = data.getvalue()
        self.assets = {name: body for name, body in packs.items()}
        manifest = {
            "commit": commit,
            "files": {name: [_hash(body), len(body), f"pack-{groups[name]}.zip"] for name, body in files.items()},
            "packs": {name: [_hash(body), len(body)] for name, body in packs.items()},
        }
        self.assets["Hangar-files.json"] = json.dumps(manifest).encode()
        self.fetched: list[str] = []

    def fetch(self, url, target, told, rate=0):
        name = url.rsplit("/", 1)[-1]
        self.fetched.append(name)
        body = self.assets[name]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        told(len(body), len(body))


class DeltaTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "app"
        patcher = mock.patch.multiple(
            update,
            MANIFEST="https://github.com/x/y/releases/download/app/Hangar-files.json",
            TOP="Hangar",
            EXE="Hangar.exe",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.old = {
            "Hangar.exe": b"old exe",
            "_internal/valtracker/BUILD": b"a" * 40 + b" 1",
            "_internal/python.dll": b"big runtime" * 100,
        }
        for name, body in self.old.items():
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_bytes(body)

    def test_only_the_changed_packs_are_downloaded(self):
        files = dict(self.old, **{"Hangar.exe": b"new exe", "_internal/valtracker/BUILD": f"{NEW} 2".encode()})
        groups = {"Hangar.exe": "exe", "_internal/valtracker/BUILD": "val", "_internal/python.dll": "runtime"}
        release = Release(files, groups)
        told = []
        new = update.delta(self.home, self.root / "update", NEW, release.fetch, lambda d, t: told.append((d, t)))
        self.assertEqual(sorted(release.fetched), ["Hangar-files.json", "pack-exe.zip", "pack-val.zip"])
        for name, body in files.items():
            self.assertEqual((new / name).read_bytes(), body)
        self.assertTrue(told)

    def test_a_pack_that_does_not_match_its_hash_is_refused(self):
        files = dict(self.old, **{"_internal/valtracker/BUILD": f"{NEW} 2".encode()})
        release = Release(files, {name: "all" for name in files})
        release.assets["pack-all.zip"] += b"changed on the way"
        with self.assertRaises(UpdateError) as caught:
            update.delta(self.home, self.root / "update", NEW, release.fetch, lambda *_: None)
        self.assertEqual(caught.exception.kind, "badfile")

    def test_another_build_and_paths_outside_are_refused(self):
        files = dict(self.old, **{"_internal/valtracker/BUILD": f"{NEW} 2".encode()})
        release = Release(files, {name: "all" for name in files}, commit="d" * 40)
        with self.assertRaises(UpdateError) as caught:
            update.delta(self.home, self.root / "update", NEW, release.fetch, lambda *_: None)
        self.assertEqual(caught.exception.kind, "notready")
        for bad in ("../evil.dll", "/abs.dll", "C:/x.dll", "a\\b.dll"):
            manifest = {
                "commit": NEW,
                "files": {"Hangar.exe": ["0", 1, "p.zip"], "_internal/valtracker/BUILD": ["0", 1, "p.zip"]},
                "packs": {"p.zip": ["0", 1]},
            }
            manifest["files"][bad] = ["0", 1, "p.zip"]
            with self.assertRaises(UpdateError, msg=bad):
                update.read_manifest(json.dumps(manifest).encode(), NEW)

    def test_the_updater_falls_back_to_the_whole_zip(self):
        from helpers import make_app
        from test_update import build_zip

        app = make_app()[0]
        app.config["VAL_BUILD"] = {"commit": "a" * 40, "time": 1}
        fetched = []

        def fetch(url, target, told, rate=0):
            fetched.append(url.rsplit("/", 1)[-1])
            if url.endswith(".json"):
                raise UpdateError("network", "404")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(build_zip(NEW, top="Hangar").replace(b"VALTracker.exe", b"Hangar.exe\x00\x00\x00\x00"))

        started = []
        updater = update.Updater(
            app,
            self.home,
            lambda: "",
            lambda: None,
            ask=lambda site: {"commit": NEW, "time": 1, "built": 1},
            fetch=fetch,
            start=started.append,
            pause=0,
            notes=lambda site: {},
        )
        with mock.patch.object(update.release, "newer", return_value={"commit": NEW, "ready": True}):
            app.config["VAL_BUILD"] = {"commit": "a" * 40, "time": 1}
            with mock.patch.object(update, "unpack", return_value=self.home) as unpacked:
                updater._run()
        self.assertEqual(fetched[0], "Hangar-files.json")
        self.assertEqual(len(fetched), 2)  # 一覧が無い: zip 全部
        self.assertTrue(unpacked.called)
        self.assertTrue(started)


class DoorTest(unittest.TestCase):
    def call(self, door, path="/_app/open", method="POST", token="secret", body=b'{"page": "/val/live"}'):
        environ = {
            "PATH_INFO": path,
            "REQUEST_METHOD": method,
            "HTTP_X_APP_TOKEN": token,
            "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": io.BytesIO(body),
        }
        seen = {}
        door(environ, lambda status, headers: seen.setdefault("status", status))
        return seen["status"]

    def test_the_second_start_opens_a_page_with_the_token_only(self):
        opened = []
        door = desktop.Door(lambda e, s: (s("200 OK", []), [b"page"])[1], "secret", opened.append)
        self.assertTrue(self.call(door).startswith("204"))
        self.assertEqual(opened, ["/val/live"])
        self.assertTrue(self.call(door, token="wrong").startswith("403"))
        self.assertTrue(self.call(door, method="GET").startswith("403"))
        self.assertTrue(self.call(door, body=b'{"page": "//evil.example/"}').startswith("403"))
        self.assertTrue(self.call(door, path="/").startswith("200"))
        self.assertEqual(opened, ["/val/live"])

    def test_the_running_file(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            desktop.remember_door(folder, "http://127.0.0.1:5123", "t0k")
            asked = []

            class Answer:
                status = 204

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    return False

            def opener(request, timeout):
                asked.append((request.full_url, request.headers, request.data))
                return Answer()

            self.assertTrue(desktop.ask_running(folder, "/y2/", opener=opener))
            self.assertEqual(asked[0][0], "http://127.0.0.1:5123/_app/open")
            self.assertEqual(asked[0][1]["X-app-token"], "t0k")
            self.assertFalse(desktop.ask_running(folder, "https://evil.example/", opener=opener))
            desktop.forget_door(folder, "other")
            self.assertTrue((folder / desktop.RUNNING).exists())
            desktop.forget_door(folder, "t0k")
            self.assertFalse((folder / desktop.RUNNING).exists())
            self.assertFalse(desktop.ask_running(folder, "/y2/", opener=opener))


class NotifyKindTest(unittest.TestCase):
    def test_a_kind_the_owner_turned_off_is_not_shown(self):
        shown = []

        class Tray:
            def notify(self, title, text, page):
                shown.append(title)
                return ""

        me = mock.Mock(allowed=lambda kind: kind != "y2")
        with mock.patch.multiple(desktop, TRAY=Tray(), IDENTITY=me):
            self.assertEqual(desktop.notify("done", "file", "/y2/", kind="y2"), "off")
            self.assertEqual(desktop.notify("match", "", "/val/live", kind="match"), "")
        self.assertEqual(shown, ["match"])


class MenuTest(unittest.TestCase):
    def test_tray_pages_and_jump_list_items(self):
        opened = []
        icon = tray.Tray("Hangar", None, lambda: 0, str, opened.append, lambda: None, pages=[("Y2", "/y2/")])
        icon._opener("/y2/")()
        self.assertEqual(opened, ["/y2/"])
        items = jumplist.tasks([("ライブ", "/val/live"), ("bad", "https://x"), ("q", '/a"b')], r"C:\Hangar\Hangar.exe")
        self.assertEqual(items, [{"title": "ライブ", "path": r"C:\Hangar\Hangar.exe", "args": '--open "/val/live"'}])
        me = mock.Mock(pages=lambda lang: [("Site list", "/")])
        with mock.patch.object(desktop, "IDENTITY", me):
            self.assertEqual(desktop.menu_pages(), [("Site list", "/")])
        with mock.patch.object(desktop, "IDENTITY", None):
            self.assertEqual([page for _, page in desktop.menu_pages()], ["/live", "/friends", "/settings"])

    def test_busy_follows_the_game(self):
        with mock.patch.object(desktop, "LOCAL", None), mock.patch.object(desktop.pc, "windows", return_value=None):
            self.assertFalse(desktop.busy())
        local = mock.Mock(presence=lambda: {"running": True, "loop": "INGAME", "party_state": "", "queue": ""})
        with mock.patch.object(desktop, "LOCAL", local):
            self.assertTrue(desktop.playing())


if __name__ == "__main__":
    unittest.main()
