"""PC アプリ: PC の Riot Client（localclient.py）と、ページを包むアプリ（desktop.py）。"""

import base64
import contextlib
import http.client
import io
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import ACCESS, ENTITLEMENTS, PUUID, make_app

from valtracker import desktop, localclient, release
from valtracker.localclient import EVENTS, LocalClient, launched, logged_server, read_lockfile, where
from valtracker.paths import ROOT

PARTY = "9a000000-0000-4000-8000-000000000001"
VERSION = "release-13.09-shipping-7-4012345"
FRIEND = "0d0d0d0d-1111-4222-8333-444444444444"


def private(loop: str, party_state: str = "DEFAULT", nested: bool = True) -> str:
    """ゲームが書く形のプレゼンスの private（JSON の base64）: 2024 年から入れ子、それ以前は平ら。"""
    if nested:
        data = {
            "isValid": True,
            "matchPresenceData": {"sessionLoopState": loop, "queueId": "competitive"},
            "partyPresenceData": {"partyId": PARTY, "partyState": party_state},
        }
    else:
        data = {"sessionLoopState": loop, "partyId": PARTY, "partyState": party_state, "queueId": "competitive"}
    return base64.b64encode(json.dumps(data).encode()).decode()


def presence(loop: str, party_state: str = "DEFAULT", puuid: str = PUUID, product: str = "valorant") -> dict:
    return {"puuid": puuid, "product": product, "private": private(loop, party_state)}


def in_party(puuid: str, party: str) -> dict:
    """同じ試合のほかのプレイヤーのプレゼンス（パーティーの ID だけ違う）。"""
    data = {"isValid": True, "partyPresenceData": {"partyId": party, "partySize": 2}}
    return {"puuid": puuid, "product": "valorant", "private": base64.b64encode(json.dumps(data).encode()).decode()}


def event(name: str, data: dict, uri: str = "") -> str:
    return json.dumps([8, name, {"data": data, "eventType": "Update", "uri": uri}])


class FakeClient:
    """Riot Client のローカル API のような答え（localclient の ``ask``）。
    ``signed_in``: クライアントにアカウントがサインインしている、``sessions``: 開いているゲーム、
    ``presences``: 全員のプレゼンス。"""

    def __init__(self):
        self.asked: list[str] = []
        self.signed_in = True
        self.sessions = {
            "host_app": {"productId": "riot_client", "launchConfiguration": {"arguments": []}},
            "5f3a": {
                "productId": "valorant",
                "version": VERSION,
                "launchConfiguration": {
                    "arguments": ["-ares-deployment=ap", "-config-endpoint=https://shared.ap.a.pvp.net"]
                },
            },
        }
        self.presences = [presence("MENUS"), presence("INGAME", puuid=FRIEND)]
        #: クライアントのチャットが出す持ち主のフレンドリスト。
        self.friends = [{"puuid": FRIEND, "game_name": "Tomo", "game_tag": "JP2", "last_online_ts": 0}]

    def __call__(self, door, path):
        self.asked.append(path)
        if door != (5555, "secret"):
            return 0, None
        if path == "/entitlements/v1/token":
            if not self.signed_in:
                return 404, {"errorCode": "RESOURCE_NOT_FOUND"}
            return 200, {"accessToken": ACCESS, "token": ENTITLEMENTS, "subject": PUUID}
        if path == "/chat/v1/session":
            return 200, {"game_name": "Owner", "game_tag": "JP1", "puuid": PUUID, "state": "connected"}
        if path == "/product-session/v1/external-sessions":
            return 200, self.sessions
        if path == "/chat/v4/presences":
            return 200, {"presences": self.presences}
        if path == "/chat/v4/friends":
            return 200, {"friends": self.friends}
        return 404, None


class LocalTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.lockfile = self.folder / "lockfile"
        self.lockfile.write_text("Riot Client:1234:5555:secret:https", encoding="utf-8")
        self.log = self.folder / "ShooterGame.log"
        self.api = FakeClient()
        self.now = 1_800_000_000.0
        self.client = LocalClient(self.lockfile, self.log, ask=self.api, clock=lambda: self.now)

    def listening(self):
        """websocket が接続直後にすること: 起動状態とプレゼンスを最初に見る。"""
        with self.client._lock:
            self.client._listening = True
        self.client._look_again(read_lockfile(self.lockfile))

    def test_the_lockfile(self):
        self.assertEqual(read_lockfile(self.lockfile), (5555, "secret"))
        self.lockfile.write_text("Riot Client:1234", encoding="utf-8")
        self.assertIsNone(read_lockfile(self.lockfile))
        self.assertIsNone(read_lockfile(self.folder / "none"))

    def test_where_from_either_presence(self):
        for nested in (True, False):
            with self.subTest(nested=nested):
                found = where({"private": private("PREGAME", "MATCHMADE_GAME_STARTING", nested)})
                self.assertEqual(
                    found,
                    {
                        "loop": "PREGAME",
                        "party": PARTY,
                        "party_state": "MATCHMADE_GAME_STARTING",
                        "queue": "competitive",
                    },
                )
        self.assertEqual(where({"private": "not base64 {"})["loop"], "")

    def test_the_launch(self):
        self.assertEqual(launched(self.api.sessions), {"running": True, "shard": "ap", "version": VERSION})
        self.assertEqual(launched({"host_app": {"productId": "riot_client"}})["running"], False)
        self.assertEqual(launched(None)["running"], False)

    def test_the_server_in_the_log(self):
        self.log.write_bytes(b"x" * 100 + b"https://glz-latam-1.na.a.pvp.net/session/v1 ...")
        self.assertEqual(logged_server(self.log), ("latam", "na"))
        self.assertIsNone(logged_server(self.folder / "none"))

    def test_signed_in_through_the_client(self):
        tokens, account = self.client.signed_in()
        self.assertEqual((tokens["access"], tokens["entitlements"], tokens["version"]), (ACCESS, ENTITLEMENTS, VERSION))
        self.assertEqual(account, {"puuid": PUUID, "name": "Owner", "tag": "JP1", "shard": "ap", "region": "ap"})
        asked = len(self.api.asked)
        self.client.signed_in()
        self.assertEqual(len(self.api.asked), asked, "kept: not asked at every call")
        self.client.signed_in(renew=True)
        self.assertEqual(self.api.asked[asked:], ["/entitlements/v1/token"], "a refused token: asked again")
        self.now += 3600
        asked = len(self.api.asked)
        self.client.signed_in()
        self.assertIn("/entitlements/v1/token", self.api.asked[asked:], "the hour is over")

    def test_the_log_names_the_region(self):
        """ラテンアメリカとブラジルは na シャードで、パーティーサーバーは専用（glz-latam-1.na）。"""
        self.log.write_bytes(b"https://glz-latam-1.na.a.pvp.net/")
        self.api.sessions["5f3a"]["launchConfiguration"]["arguments"] = ["-ares-deployment=na"]
        account = self.client.signed_in()[1]
        self.assertEqual((account["region"], account["shard"]), ("latam", "na"))

    def test_nobody_signed_in_or_closed(self):
        self.api.signed_in = False
        self.assertIsNone(self.client.signed_in())
        self.api.signed_in = True
        self.lockfile.unlink()
        self.assertIsNone(self.client.signed_in())

    def test_events_tell_where_the_game_is(self):
        self.assertIsNone(self.client.presence(), "not listening: not known (GLZ is asked)")
        self.listening()
        self.assertEqual(self.client.presence(), {"running": True, **where(presence("MENUS"))})
        door, version = read_lockfile(self.lockfile), self.client.version
        self.client.handle(door, event(EVENTS[0], {"presences": [presence("INGAME", puuid=FRIEND)]}))
        self.assertEqual(self.client.version, version, "a friend's presence changes nothing")
        self.client.handle(door, event(EVENTS[0], {"presences": [presence("MENUS", "MATCHMADE_GAME_STARTING")]}))
        self.assertEqual(self.client.version, version + 1)
        self.assertEqual(self.client.presence()["party_state"], "MATCHMADE_GAME_STARTING")
        self.client.handle(door, event(EVENTS[0], {"presences": [presence("MENUS", "MATCHMADE_GAME_STARTING")]}))
        self.assertEqual(self.client.version, version + 1, "the same presence again changes nothing")
        pushed = "/riot-messaging-service/v1/message/ares-pregame/pregame/v1/matches/abc"
        self.client.handle(door, event(EVENTS[2], {"service": "ares-pregame"}, pushed))
        self.assertEqual(self.client.version, version + 2, "Riot's push about agent select")
        self.client.handle(door, event(EVENTS[2], {"service": "chat"}, "/riot-messaging-service/v1/message/chat"))
        self.client.handle(door, "[0, 1]")
        self.client.handle(door, "not json")
        self.assertEqual(self.client.version, version + 2)
        del self.api.sessions["5f3a"]  # VALORANT は閉じている
        self.client.handle(door, event(EVENTS[1], {}))
        self.assertEqual(self.client.presence(), {"running": False})
        self.assertEqual(self.client.version, version + 3)

    def test_wait_for_a_change(self):
        self.assertEqual(self.client.wait(-1, 5), 0, "already newer: at once")
        started = time.monotonic()
        self.assertEqual(self.client.wait(0, 0.05), 0, "nothing new: after the time")
        self.assertGreaterEqual(time.monotonic() - started, 0.04)
        threading.Timer(0.05, self.client._changed_now).start()
        self.assertEqual(self.client.wait(0, 5), 1)

    def test_pages_left_make_way(self):
        """待っている間に離れたページもサーバーのスレッドを持ったまま: 一番古い待ちを手放す。"""
        answers = []
        waiting = [threading.Thread(target=lambda: answers.append(self.client.wait(0, 5))) for _ in range(4)]
        started = time.monotonic()
        for thread in waiting:
            thread.start()
            time.sleep(0.02)
        waiting[0].join(2)
        self.assertFalse(waiting[0].is_alive(), "the oldest of four let go")
        self.assertLess(time.monotonic() - started, 2)
        self.client._changed_now()
        for thread in waiting:
            thread.join(2)
        self.assertEqual(sorted(answers), [0, 1, 1, 1])

    def test_listening(self):
        """lockfile のパスワードで接続し、イベントを頼み、クライアントが閉じるまで読む。"""
        sent, closed = [], threading.Event()
        messages = [event(EVENTS[0], {"presences": [presence("PREGAME")]}), ""]

        class Socket:
            def __init__(socket, door):
                self.assertEqual(door, (5555, "secret"))

            def send(socket, text):
                sent.append(json.loads(text))

            def recv(socket):
                if messages:
                    return messages.pop(0)
                raise ConnectionError("closed")

            def ping(socket):
                pass

            def close(socket):
                closed.set()

        client = LocalClient(self.lockfile, self.log, ask=self.api, connect=Socket)
        seen = []
        original = client.handle
        client.handle = lambda door, text: (original(door, text), seen.append(client.presence()))
        with mock.patch.object(localclient, "RETRY_WAIT", 0.01), mock.patch.object(localclient, "CLOSED_WAIT", 0.01):
            client.start()
            self.assertTrue(closed.wait(5))
            client.stop()
            client._thread.join(5)
        self.assertEqual(sent, [[5, name] for name in EVENTS])
        self.assertEqual(seen[0]["loop"], "PREGAME")
        self.assertIsNone(client.presence(), "closed: not known any more")


class DesktopAppTest(unittest.TestCase):
    """PC の Riot Client を使うページ（デスクトップアプリ）。"""

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.lockfile = Path(folder.name) / "lockfile"
        self.lockfile.write_text("Riot Client:1234:5555:secret:https", encoding="utf-8")
        self.api = FakeClient()
        self.local = LocalClient(self.lockfile, Path(folder.name) / "none.log", ask=self.api)
        self.app, self.fetch, self.folder = make_app(local=self.local)
        self.addCleanup(self.app._test_folder.cleanup)
        self.riot = self.app.riot
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")

    def listening(self):
        with self.local._lock:
            self.local._listening = True
        self.local._look_again(read_lockfile(self.lockfile))

    def look(self) -> list[str]:
        """ゲームを 1 回見るときに聞いた Riot サーバーのアドレスを新しく。"""
        riot = self.app.config["VAL_RIOT"]
        riot.cache.put("live", None, 0)
        before = len(self.riot.asked)
        riot.live()
        return [url for _, url, _, _ in self.riot.asked[before:]]

    def test_signed_in_without_pasting(self):
        """ssid 無し: Riot Client のアカウントのトークンとクライアントのバージョンを Riot に送る。"""
        self.riot.phase = "menus"
        text = self.client.get("/live").get_data(as_text=True)
        self.assertIn('class="seats"', text)
        self.assertIn("ゲームと連動して、キュー開始とエージェント選択ができます。", text)
        self.assertNotIn("スマホからも", text)
        self.assertIn('data-push="/live/next"', text)
        sent = [headers for _, url, headers, _ in self.riot.asked if url.startswith("https://glz-ap-1.ap.")]
        self.assertTrue(sent)
        self.assertEqual({headers["X-Riot-ClientVersion"] for headers in sent}, {VERSION})
        settings = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("<strong>Owner#JP1</strong><small>AP · Riot クライアント</small>", settings)
        self.assertIn('<details class="ssid-way">', settings)
        self.assertNotIn('value="riot_off"', settings, "nothing to unlink: it is the client's")
        self.assertIn('data-live-push="/live/next"', self.client.get("/").get_data(as_text=True))

    def test_the_site_has_no_push(self):
        app, _, _ = make_app()
        self.addCleanup(app._test_folder.cleanup)
        client = app.test_client()
        self.assertEqual(client.get("/live/next").status_code, 404)
        self.assertNotIn("data-push", client.get("/live").get_data(as_text=True))
        self.assertNotIn("data-live-push", client.get("/").get_data(as_text=True))

    def test_the_events_save_riots_calls(self):
        """ゲームの状態はクライアントが言う: GLZ のセッションは聞かず、閉じている間は何も聞かない。"""
        self.listening()
        self.riot.phase = "menus"
        asked = self.look()
        self.assertFalse([url for url in asked if "/session/" in url], asked)
        self.assertFalse([url for url in asked if "/parties/v1/players/" in url], "the party's id came with it")
        self.assertEqual(len(self.look()), 1, "the party")
        del self.api.sessions["5f3a"]
        self.local.handle(read_lockfile(self.lockfile), event(EVENTS[1], {}))
        self.assertEqual(self.look(), [], "VALORANT closed: Riot is not asked")
        state = self.client.get("/live/state").get_json()
        self.assertEqual((state["phase"], state["running"]), ("", False))

    def test_the_party_from_the_client_names_party_members_in_the_match(self):
        """試合中もクライアントがパーティーの ID を言う: 仲間（名前を隠していても）の名前に、居場所は聞かない。"""
        self.listening()
        self.riot.phase = "ingame"
        self.local.handle(read_lockfile(self.lockfile), event(EVENTS[0], {"presences": [presence("INGAME")]}))
        asked = self.look()
        self.assertFalse([url for url in asked if "/parties/v1/players/" in url], asked)
        self.assertIn(f"/parties/v1/parties/{PARTY}", " ".join(asked))
        self.assertIn('Secret<span class="tag">#9999</span>', self.client.get("/live").get_data(as_text=True))

    def test_the_client_tells_who_is_in_a_party_with_whom(self):
        """試合中はフレンドでない同じ試合の人のプレゼンスも来る: その partyId で全員のパーティーに番号を付ける
        （持ち主のパーティーが 1）。プレゼンスの名前は使わない: 名前を隠している人は隠したまま。"""
        self.listening()
        self.riot.phase = "ingame"
        strangers = ["b2222222-0000-4000-8000-000000000001", "b2222222-0000-4000-8000-000000000002"]
        for subject in strangers:
            self.riot.pd["coregame"]["Players"].append(
                {
                    "Subject": subject,
                    "TeamID": "Red",
                    "CharacterID": "11111111-1111-4111-8111-111111111111",
                    "PlayerIdentity": {"AccountLevel": 80, "Incognito": True},
                    "SeasonalBadgeInfo": {"Rank": 15},
                }
            )
        theirs = "9b000000-0000-4000-8000-000000000002"
        self.api.presences = [presence("INGAME")] + [
            in_party(subject, theirs) | {"game_name": "Leak", "game_tag": "0000"} for subject in strangers
        ]
        self.api.presences.append(in_party("b2222222-0000-4000-8000-000000000009", theirs))  # この試合にいない
        self.local.handle(read_lockfile(self.lockfile), event(EVENTS[0], {"presences": [presence("INGAME")]}))
        self.look()
        text = self.client.get("/live").get_data(as_text=True)
        self.assertEqual(text.count('<span class="party p1" title="パーティー 1">'), 2, "the owner's party first")
        self.assertEqual(text.count('<span class="party p2" title="パーティー 2">'), 2, "two strangers together")
        self.assertIn(
            '<small class="team-party"><span class="party p2" aria-hidden="true">2</span>パーティー 2 人</small>', text
        )
        self.assertIn("同じ番号の人は同じパーティーです。", text)
        self.assertNotIn("PC アプリだけに表示されます", text, "this is the app")
        self.assertNotIn("Leak", text, "never the name a presence carries")
        asked = self.api.asked.count("/chat/v4/presences")
        self.look()
        self.assertEqual(self.api.asked.count("/chat/v4/presences"), asked, "kept a while: the parties do not change")

    def test_the_other_team_shows_its_parties_as_soon_as_the_client_has_them(self):
        """相手チームのプレゼンスは対戦が始まってから届く: 届くまでは何人わかったかを書き、イベントで届いたら
        その時に /live に読み直させて番号を出す（次の確認や 20 秒を待たない）。"""
        self.listening()
        self.riot.phase = "ingame"
        door = read_lockfile(self.lockfile)
        strangers = ["a1111111-0000-4000-8000-000000000001", "b2222222-0000-4000-8000-000000000001"]
        self.riot.pd["coregame"]["Players"].append(
            {
                "Subject": strangers[1],
                "TeamID": "Blue",
                "CharacterID": "11111111-1111-4111-8111-111111111111",
                "PlayerIdentity": {"AccountLevel": 80, "Incognito": True},
                "SeasonalBadgeInfo": {"Rank": 15},
            }
        )
        self.api.presences = [presence("INGAME")]
        self.local.handle(door, event(EVENTS[0], {"presences": [presence("INGAME")]}))
        text = self.client.get("/live").get_data(as_text=True)
        self.assertIn(
            "試合中に確実にわかるのは自分とフレンドのパーティーだけです",
            text,
            "the owner and the party member from GLZ",
        )
        self.assertNotIn('class="party p2"', text)
        version = self.local.version
        theirs = "9b000000-0000-4000-8000-000000000002"
        self.local.handle(door, event(EVENTS[0], {"presences": [in_party(subject, theirs) for subject in strangers]}))
        self.assertEqual(self.local.version, version + 1, "the page reads again at once")
        self.assertEqual(self.client.get(f"/live/next?after={version}").get_json(), {"version": version + 1})
        text = self.client.get("/live").get_data(as_text=True)
        self.assertEqual(text.count('<span class="party p2" title="パーティー 2">'), 2)
        self.assertNotIn("試合中に確実にわかるのは", text, "everyone is known")
        self.assertIn("同じ番号の人は同じパーティーです。", text)

    def test_an_event_reads_the_game_at_once(self):
        self.listening()
        self.riot.phase = "menus"
        riot = self.app.config["VAL_RIOT"]
        riot.live()
        before = len(self.riot.asked)
        riot.live()
        self.assertEqual(len(self.riot.asked), before, "kept a second")
        self.riot.phase = "pregame"
        self.local.handle(read_lockfile(self.lockfile), event(EVENTS[0], {"presences": [presence("PREGAME")]}))
        self.assertEqual(riot.live()["phase"], "pregame", "the event: read again at once")

    def test_the_next_change(self):
        version = self.local.version
        answer = self.client.get(f"/live/next?after={version - 1}")
        self.assertEqual(answer.get_json(), {"version": version})
        self.assertEqual(answer.headers["Cache-Control"], "no-store")
        threading.Timer(0.05, self.local._changed_now).start()
        self.assertEqual(self.client.get(f"/live/next?after={version}").get_json(), {"version": version + 1})
        self.assertEqual(self.client.get("/live/next", environ_base={"homepage.visitor": True}).status_code, 404)

    def test_client_closed(self):
        """クライアントに誰もサインインしていない: ページは ssid を貼れとは言わず、クライアントを開くように言う。"""
        self.lockfile.unlink()
        text = self.client.get("/live").get_data(as_text=True)
        self.assertIn("Riot クライアントが起動していないか、サインインしていません。", text)
        self.assertEqual(self.client.get("/live/state").get_json()["problem"], "nologin")
        self.assertIn("未連携", self.client.get("/settings").get_data(as_text=True))


class AppPagesTest(unittest.TestCase):
    """PC アプリのウィンドウで変わるページの動き（まわりにブラウザーのバーが無い）。"""

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": "", "VAL_PUBLIC_SITE": ""})  # 既定のサイト
        self.env.start()
        self.addCleanup(self.env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        lockfile = Path(folder.name) / "lockfile"
        lockfile.write_text("Riot Client:1234:5555:secret:https", encoding="utf-8")
        self.local = LocalClient(lockfile, Path(folder.name) / "none.log", ask=FakeClient())
        self.app, _, _ = make_app(local=self.local)
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")
        self.site, _, _ = make_app()
        self.addCleanup(self.site._test_folder.cleanup)

    def test_the_own_app_points_to_hangar(self):
        for path in ("/", "/settings"):
            self.assertIn('href="https://haruxera.duckdns.org/app"', self.client.get(path).get_data(as_text=True), path)
        self.assertNotIn("app-moved", self.client.get("/maps").get_data(as_text=True))
        self.assertNotIn("app-moved", self.site.test_client().get("/").get_data(as_text=True))
        with mock.patch.object(desktop, "IDENTITY", object()):  # inside Hangar: nothing to point to
            self.assertNotIn("app-moved", self.client.get("/").get_data(as_text=True))

    def test_the_windows_own_buttons(self):
        text = self.client.get("/").get_data(as_text=True)
        self.assertIn('<body class="app" data-public="https://haruxera.duckdns.org/val">', text)
        for go in ("back", "forward", "reload"):
            self.assertIn(f'data-go="{go}"', text)
        site = self.site.test_client().get("/").get_data(as_text=True)
        self.assertNotIn('class="app"', site)
        self.assertNotIn("data-go=", site)

    def test_links_given_away_lead_to_the_public_site(self):
        """アプリ自身のアドレス（127.0.0.1、その時のポート）はほかの端末からはどこにも行かない。"""
        code = "0;P;c;5"
        text = self.client.get("/crosshair", query_string={"code": code}).get_data(as_text=True)
        self.assertIn('data-copy="https://haruxera.duckdns.org/val/crosshair?code=0', text)
        calendar = self.client.get("/shop/reminder.ics").get_data(as_text=True)
        self.assertIn("https://haruxera.duckdns.org/val/shop", calendar)
        site = self.site.test_client().get("/crosshair", query_string={"code": code}).get_data(as_text=True)
        self.assertIn('data-copy="http://localhost/crosshair?code=0', site)

    def test_the_first_start_says_where_the_key_goes(self):
        self.app.config["VAL_SETTINGS"].save(henrik_key="")
        text = self.client.get("/").get_data(as_text=True)
        self.assertIn("HenrikDev の API キーが未設定です。", text)
        self.assertIn("プレイヤー検索に必要です", text)
        self.app.config["VAL_SETTINGS"].save(henrik_key="HDEV-x")
        self.assertNotIn("API キーが未設定です", self.client.get("/").get_data(as_text=True))
        visitor = self.site.test_client().get("/", environ_base={"homepage.visitor": True})
        self.assertNotIn("API キーが未設定です", visitor.get_data(as_text=True))

    def test_settings_of_the_app(self):
        text = self.client.get("/settings").get_data(as_text=True)
        self.assertNotIn("サイトの持ち主専用", text)
        self.assertIn('data-pref="val.live.switch"', text)
        self.assertIn("ソースから実行中", text)
        self.assertIn(self.app.instance_path, text)
        self.assertIn("キーはこの PC にのみ保存されます", text)
        self.app.config["VAL_BUILD"] = {"commit": "a" * 40, "date": "2026-11-12"}
        self.app.config["VAL_UPDATE_LOOKED"] = 1.0
        self.assertIn("2026-11-12 · aaaaaaa</code> — 最新です", self.client.get("/settings").get_data(as_text=True))
        self.assertNotIn('id="app-title"', self.site.test_client().get("/settings").get_data(as_text=True))

    def test_a_newer_build_is_told_on_every_page(self):
        self.assertNotIn("app-update", self.client.get("/tools").get_data(as_text=True))
        url = "https://github.com/AlstRafe/valorant-project/releases/download/desktop/VALTracker-windows.zip"
        self.app.config["VAL_UPDATE"] = {"commit": "b" * 40, "date": "2026-11-13", "url": url}
        for path in ("/tools", "/live", "/settings"):
            text = self.client.get(path).get_data(as_text=True)
            self.assertIn(f'<a href="{url}" target="_blank" rel="noopener">ダウンロード</a>', text, path)
        self.assertNotIn("update-notes", text, "no release notes read: none shown")
        # 新しいビルドで変わったこと（サイトのリリースノートから、release.since）
        self.app.config["VAL_UPDATE"]["notes"] = [
            {"day": "2026-11-30", "kind": "new", "texts": {"ja": "ライブを速くしました。", "en-GB": "Faster Live."}}
        ]
        text = self.client.get("/tools").get_data(as_text=True)
        self.assertIn("<summary>新しいビルドで変わったこと（1 件）</summary>", text)
        self.assertIn('<span class="note-kind note-new">新機能</span> ライブを速くしました。', text)
        self.client.set_cookie("lang", "en-GB")
        self.assertIn("</span> Faster Live.</li>", self.client.get("/tools").get_data(as_text=True))

    def test_live_while_the_game_is_closed(self):
        """ゲームが開くまですることは無い（アプリは /live で開く）: 持ち主のほかのページはクリック 1 つ。"""
        self.app.riot.phase = ""
        text = self.client.get("/live").get_data(as_text=True)
        self.assertIn('class="me-box"', text)
        self.assertIn('href="/p/Owner/JP1"', text)
        self.assertIn('href="/shop"', text)

    def test_agent_select_in_one_screen(self):
        """エージェント選択: チームはピックするエージェントの横で、ページの見出しは上に出さない。"""
        self.app.riot.phase = "pregame"
        text = self.client.get("/live").get_data(as_text=True)
        self.assertIn('<div class="live-cols pregame-cols">', text)
        self.assertIn('<section class="live-pick"', text)
        self.assertNotIn('<p class="lead">', text)
        self.assertNotIn('class="me-box"', text)
        self.app.riot.phase = "ingame"
        self.app.config["VAL_RIOT"].cache.put("live", None, 0)
        self.assertIn('<div class="live-cols">', self.client.get("/live").get_data(as_text=True))


class UpdateTest(unittest.TestCase):
    """リポジトリが非公開（GitHub はアプリに 404）: どれが最新ビルドかはサイトが言う。"""

    BUILD = {"commit": "a" * 40, "time": 1_794_463_677, "date": "2026-11-12 15:07"}
    LATER = {"commit": "b" * 40, "time": 1_794_470_000}
    NOW = 1_794_480_000.0

    def test_a_newer_build(self):
        found = release.newer(self.BUILD, self.LATER, self.NOW)
        self.assertEqual((found["commit"], found["url"], found["ready"]), ("b" * 40, release.PAGE, True))
        self.assertTrue(found["url"].startswith("https://github.com/AlstRafe/valorant-project/releases/"))
        self.assertIsNone(release.newer(self.BUILD, {"commit": "a" * 40, "time": 1_794_470_000}, self.NOW), "this one")
        self.assertIsNone(release.newer(None, self.LATER, self.NOW), "run from the source: nothing to compare")
        older = {"commit": "c" * 40, "time": self.BUILD["time"] - 60}
        self.assertIsNone(release.newer(self.BUILD, older, self.NOW), "the site is behind this build")

    def test_a_change_minutes_old_is_still_being_built(self):
        soon = self.LATER["time"] + 5 * 60
        self.assertFalse(release.newer(self.BUILD, self.LATER, soon)["ready"])
        self.assertTrue(release.newer(self.BUILD, self.LATER, self.LATER["time"] + release.BUILT_AFTER)["ready"])

    def test_an_answer_that_is_not_one(self):
        for told in (None, [], "x", {}, {"commit": "master", "time": 1}, {"commit": "b" * 40, "time": "soon"}):
            self.assertIsNone(release.newer(self.BUILD, told, self.NOW), told)
        self.assertIsNone(release.newer(self.BUILD, {"commit": "b" * 40, "time": True}, self.NOW))
        # 答えの中身は開かない: リンクはリリースのページ
        told = self.LATER | {"url": "https://evil.example/", "page": "https://evil.example/"}
        self.assertEqual(release.newer(self.BUILD, told, self.NOW)["url"], release.PAGE)

    def test_what_the_new_build_changes(self):
        """サイトのリリースノートのうち、このビルドの日（日本時間）より後の行。無ければ新しいビルドの日の行。"""
        build = {"commit": "a" * 40, "time": 1_794_463_677}  # 2026-11-12 15:07 JST
        told = {"commit": "b" * 40, "time": 1_794_870_000}  # 2026-11-17 JST
        answer = {
            "changes": [
                {"day": "2026-11-17", "kind": "fix", "ja": "直しました。", "en-GB": "Fixed."},
                {"day": "2026-11-13", "kind": "new", "ja": "足しました。"},
                {"day": "2026-11-12", "kind": "new", "ja": "この日の分は入っているかもしれない"},
                {"day": "2026-11-01", "kind": "new", "ja": "古い"},
            ]
        }
        found = release.since(build, told, answer)
        self.assertEqual([line["day"] for line in found], ["2026-11-17", "2026-11-13"])
        self.assertEqual(
            found[0], {"day": "2026-11-17", "kind": "fix", "texts": {"ja": "直しました。", "en-GB": "Fixed."}}
        )
        # 後の日の行が無い（同じ日にもう 1 度ビルド）: 新しいビルドの日の行
        same_day = {"commit": "b" * 40, "time": build["time"] + 3600}
        older = {"changes": answer["changes"][2:]}
        self.assertEqual(
            [line["texts"]["ja"] for line in release.since(build, same_day, older)],
            ["この日の分は入っているかもしれない"],
        )
        self.assertEqual(release.since(build, told, {"changes": "x"}), [])
        self.assertEqual(release.since(build, told, None), [])

    def test_the_builds_stamp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        stamp = Path(folder.name) / "BUILD"
        with mock.patch.object(desktop, "__file__", str(Path(folder.name) / "desktop.py")):
            self.assertIsNone(desktop.read_build(), "no stamp: run from the source")
            stamp.write_text("c" * 40 + " 1794463677", encoding="ascii")
            found = desktop.read_build()
            self.assertEqual((found["commit"], found["time"]), ("c" * 40, 1_794_463_677))
            self.assertRegex(found["date"], r"^2026-11-1[12] \d\d:\d\d$")
            for wrong in ("not-a-commit 1794463677", "c" * 40 + " 2026-11-12", "c" * 40, ""):
                stamp.write_text(wrong, encoding="ascii")
                self.assertIsNone(desktop.read_build(), wrong)

    def test_the_stamp_is_the_last_commit_that_changed_the_app(self):
        """ビルド（desktop.yml）とサイトで同じ答え: ここではこのリポジトリ自身の履歴。"""
        if not (ROOT / ".git").exists():
            self.skipTest("not a clone")
        found = release.source(ROOT)
        self.assertRegex(found["commit"], "^[0-9a-f]{40}$")
        self.assertGreater(found["time"], 1_700_000_000)
        self.assertIsNone(release.source(Path(tempfile.gettempdir()) / "no-such-clone"))

    def test_the_site_says_the_newest_build(self):
        app, _, _ = make_app()
        self.addCleanup(app._test_folder.cleanup)
        with mock.patch.object(release, "latest", return_value=self.LATER):
            answer = app.test_client().get("/app/latest")
        self.assertEqual(answer.get_json(), self.LATER)
        self.assertIn("max-age=300", answer.headers["Cache-Control"])
        with mock.patch.object(release, "latest", return_value=None):
            self.assertEqual(app.test_client().get("/app/latest").status_code, 404, "not a clone")

    def test_older_hangar_buttons_are_sent_to_hangars_own_build(self):
        app, _, _ = make_app()
        self.addCleanup(app._test_folder.cleanup)
        client = app.test_client()
        answer = client.get(
            "/app/latest", headers={"User-Agent": "Hangar-desktop"}, environ_overrides={"SCRIPT_NAME": "/val"}
        )
        self.assertEqual((answer.status_code, answer.headers["Location"]), (307, "/app/latest"))

    def app(self):
        """PC アプリ（既定の公開サイト、動いていない Riot Client）。"""
        env = mock.patch.dict(os.environ, {"VAL_PUBLIC_SITE": ""})
        env.start()
        self.addCleanup(env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        local = LocalClient(Path(folder.name) / "lockfile", Path(folder.name) / "none.log", ask=FakeClient())
        app, _, _ = make_app(local=local)
        self.addCleanup(app._test_folder.cleanup)
        return app

    def test_the_app_itself_does_not_answer_it(self):
        app = self.app()
        with mock.patch.object(release, "latest", return_value=self.LATER) as asked:
            self.assertEqual(app.test_client().get("/app/latest").status_code, 404)
        asked.assert_not_called()

    def test_read_again_only_now_and_then(self):
        with (
            mock.patch.object(release, "source", side_effect=[self.LATER, None]) as read,
            mock.patch.dict(release._kept, {"at": 0.0, "found": None}),
        ):
            self.assertEqual(release.latest(ROOT, now=1000.0), self.LATER)
            self.assertEqual(release.latest(ROOT, now=1000.0 + release.KEPT - 1), self.LATER)
            self.assertEqual(read.call_count, 1)
            self.assertIsNone(release.latest(ROOT, now=1000.0 + release.KEPT))

    def looked(self, told, now: float):
        app = self.app()
        app.config["VAL_BUILD"] = self.BUILD
        stop = threading.Event()
        self.addCleanup(stop.set)
        asked = []
        looked = threading.Event()

        def read(site):
            asked.append(site)
            looked.set()
            if isinstance(told, Exception):
                raise told
            return told

        with (
            mock.patch.multiple(desktop, LOOK_FIRST=0.01, LOOK_EVERY=60, LOOK_AGAIN=60),
            mock.patch.object(desktop.time, "time", return_value=now),
        ):
            desktop.look_for_updates(app, stop, read, lambda site: {"changes": []})
            self.assertTrue(looked.wait(5))
            for _ in range(100):
                if app.config["VAL_UPDATE_LOOKED"]:
                    break
                time.sleep(0.01)
        self.assertEqual(asked, ["https://haruxera.duckdns.org/val"])
        return app

    def test_looked_for_while_the_app_runs(self):
        app = self.looked(self.LATER, self.NOW)
        self.assertEqual(app.config["VAL_UPDATE"]["url"], release.PAGE)
        self.assertTrue(app.config["VAL_UPDATE_LOOKED"])

    def test_not_told_while_it_is_being_built_or_the_site_is_down(self):
        app = self.looked(self.LATER, self.LATER["time"] + 60)
        self.assertIsNone(app.config["VAL_UPDATE"])
        self.assertFalse(app.config["VAL_UPDATE_LOOKED"], "not yet 「最新です」: looked at again soon")
        app = self.looked(OSError("no network"), self.NOW)
        self.assertIsNone(app.config["VAL_UPDATE"])

    def test_a_cut_off_answer_does_not_stop_the_looking(self):
        """途中で切れた答え（http.client の例外、OSError ではない）でスレッドが止まると、もう二度と確かめなかった。"""
        made, real = [], threading.Thread

        def thread(*args, **kwargs):
            made.append(real(*args, **kwargs))
            return made[-1]

        with mock.patch.object(desktop.threading, "Thread", side_effect=thread):
            app = self.looked(http.client.IncompleteRead(b"half"), self.NOW)
        self.assertIsNone(app.config["VAL_UPDATE"])
        self.assertTrue(made[0].is_alive(), "still looking: again after LOOK_AGAIN")

    def test_only_the_site_is_asked(self):
        with self.assertRaises(ValueError):
            desktop._latest("http://127.0.0.1:1")
        with self.assertRaises(ValueError):
            desktop._latest("")

    def test_not_looked_for_from_the_source(self):
        app, _, _ = make_app()
        self.addCleanup(app._test_folder.cleanup)
        with mock.patch.object(threading, "Thread") as thread:
            desktop.look_for_updates(app, threading.Event(), lambda site: {})
        thread.assert_not_called()


class NoWindowTest(unittest.TestCase):
    """PC に届いた形のアプリ（ダウンロードした zip を展開）と、ウィンドウを出せないときの動き。"""

    def test_the_mark_of_a_download_is_taken_off_the_apps_own_files(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "_internal" / "pythonnet").mkdir(parents=True)
            marked = [home / "_internal" / "pythonnet" / "Python.Runtime.dll", home / "_internal" / "base.zip"]
            for path in (*marked, home / "VALTracker.exe"):
                path.write_bytes(b"")
            removed = []

            def remove(name):
                if not any(name == f"{path}:Zone.Identifier" for path in marked):
                    raise FileNotFoundError(name)  # .exe（「実行」で印が外れた）とフォルダー
                removed.append(name)

            self.assertEqual(desktop.unmark(home, remove), 2)
            self.assertEqual(sorted(removed), sorted(f"{path}:Zone.Identifier" for path in marked))
            self.assertTrue(all(path.exists() for path in marked), "the files themselves stay")
            self.assertEqual(desktop.unmark(home), 0, "nothing marked: nothing done")
        self.assertEqual(desktop.unmark(None), 0, "the source: no folder of its own")

    def test_a_folder_that_cannot_be_written_is_left(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "VALTracker.exe").write_bytes(b"")

            def remove(name):
                raise PermissionError(name)

            self.assertEqual(desktop.unmark(Path(folder), remove), 0)

    def test_the_built_app_asks_before_it_opens_a_browser(self):
        log = Path("desktop.log")
        for why in (desktop.NO_PART, desktop.NO_RUNTIME):
            with (
                self.subTest(why=why),
                mock.patch.object(desktop, "ask", return_value=False) as asked,
                mock.patch.object(desktop.webbrowser, "open") as opened,
                mock.patch.object(desktop, "dialog_lang", return_value="ja"),
            ):
                self.assertFalse(desktop.in_browser("http://127.0.0.1:1/live", why, log, built=True))
                opened.assert_not_called()
                (words,), _ = asked.call_args
                self.assertIn("ウィンドウを開けませんでした", words)
                self.assertIn("ブラウザーで開きますか", words)
        with (
            mock.patch.object(desktop, "ask", return_value=True),
            mock.patch.object(desktop.webbrowser, "open") as opened,
        ):
            self.assertTrue(desktop.in_browser("http://127.0.0.1:1/live", desktop.NO_PART, log, built=True))
            opened.assert_called_once_with("http://127.0.0.1:1/live")

    def test_a_browser_that_was_asked_for_opens_without_a_question(self):
        with (
            mock.patch.object(desktop, "ask") as asked,
            mock.patch.object(desktop.webbrowser, "open") as opened,
        ):
            self.assertTrue(desktop.in_browser("http://127.0.0.1:1/live", "", Path("desktop.log"), built=True))
            self.assertTrue(desktop.in_browser("http://127.0.0.1:1/live", desktop.NO_PART, Path("x"), built=False))
            asked.assert_not_called()
            self.assertEqual(opened.call_count, 2)

    def test_no_window_says_why(self):
        """pywebview が無い（ここのように）なら、理由を出力（アプリのログ）して知らせる。間違った推測はしない。"""
        out = io.StringIO()
        with (
            mock.patch.dict(sys.modules, {"webview": None}),
            contextlib.redirect_stdout(out),
            tempfile.TemporaryDirectory() as folder,
        ):
            self.assertEqual(desktop.window("http://127.0.0.1:1/live", Path(folder)), desktop.NO_PART)
        self.assertIn("no window: ", out.getvalue())
        self.assertNotIn("WebView2", desktop.IN_BROWSER, "the box after the browser opened guesses nothing")


class DialogLanguageTest(unittest.TestCase):
    """メッセージボックスは日本語だけではなく、Windows の表示言語で（ページがまだ無いので cookie は読めない）。"""

    @unittest.skipIf(sys.platform == "win32", "LANG is not read on Windows")
    def test_the_system_language_picks_the_words(self):
        for system, lang in (("ko_KR.UTF-8", "ko"), ("zh_TW.UTF-8", "zh-TW"), ("de_DE.UTF-8", "en-GB"), ("C", "en-GB")):
            with self.subTest(system=system), mock.patch.dict(os.environ, {"LANG": system, "LC_ALL": ""}):
                self.assertEqual(desktop.dialog_lang(), lang)
        with mock.patch.dict(os.environ, {"LANG": "en_GB.UTF-8", "LC_ALL": ""}):
            self.assertEqual(desktop.said(desktop.ALREADY_OPEN), "VAL Tracker is already open (see the taskbar).")
            self.assertIn("Log: x.log", desktop.said(desktop.NO_WINDOW[desktop.NO_PART], log="x.log"))

    def test_windows_language_ids(self):
        self.assertEqual(desktop.WINDOWS_LANGS[0x0404], "zh-TW")
        self.assertNotIn(0x0804, desktop.WINDOWS_LANGS, "Simplified Chinese gets English")


class OpenedTwiceTest(unittest.TestCase):
    """2 回目の起動では、開いていると言うだけでなく、動いているアプリのウィンドウを前に出す。"""

    def test_which_window_is_the_apps(self):
        self.assertTrue(desktop.is_app_window("VAL Tracker", "WindowsForms10.Window.8.app.0.141b42a_r6_ad1"))
        self.assertFalse(desktop.is_app_window("VAL Tracker", "CabinetWClass"), "the data folder open in Explorer")
        self.assertFalse(desktop.is_app_window("VAL Tracker - Google Chrome", "WindowsForms10.Window.8.app.0.1"))

    def test_the_window_comes_back(self):
        with (
            mock.patch.object(desktop, "first", return_value=False),
            mock.patch.object(desktop, "show_running", return_value=True) as shown,
            mock.patch.object(desktop, "tell") as told,
        ):
            self.assertEqual(desktop.main([]), 0)
        shown.assert_called_once()
        told.assert_not_called()

    def test_said_when_the_window_is_not_there_yet(self):
        with (
            mock.patch.object(desktop, "first", return_value=False),
            mock.patch.object(desktop, "show_running", return_value=False),
            mock.patch.object(desktop, "tell") as told,
        ):
            self.assertEqual(desktop.main([]), 0)
        told.assert_called_once_with(desktop.ALREADY_OPEN)

    @unittest.skipIf(os.name == "nt", "another system's answer")
    def test_no_windows_to_look_through_elsewhere(self):
        self.assertFalse(desktop.show_running())


class PlaceTest(unittest.TestCase):
    """ウィンドウは前に閉じた場所（window.json）に、その画面がまだあれば開く。"""

    SCREENS = [(0, 0, 1920, 1080), (1920, 0, 2560, 1440)]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def save(self, **values):
        (self.folder / desktop.PLACE).write_text(json.dumps(values), encoding="utf-8")

    def test_first_start(self):
        """In the middle of the main screen, above the taskbar, said as numbers: pywebview's own middle does not work, and
        Windows' own place put the right edge (the settings) outside a small screen."""
        middle = {"x": 370, "y": 86, "width": 1180, "height": 860, "maximized": False}
        self.assertEqual(desktop.placed(self.folder, self.SCREENS), middle)

    def test_the_whole_window_is_on_the_screen(self):
        small = (0, 0, 1366, 768)
        for saved in ({}, {"x": 700, "y": 500, "width": 1180, "height": 700}, {"x": 40, "y": 700}):
            self.save(**saved)
            found = desktop.placed(self.folder, [small])
            self.assertTrue(0 <= found["x"] <= 1366 - found["width"], found)
            self.assertTrue(0 <= found["y"] <= 768 - desktop.TASKBAR - found["height"], found)
        self.save(x=1700, y=40, width=1000, height=800)  # 2 つの画面にまたがっていた: そのまま
        self.assertEqual(desktop.placed(self.folder, self.SCREENS)["x"], 1700)
        self.save(x=-8, y=0, width=976, height=1040)  # 画面の左半分に付けた（枠は 8 px 外）: そのまま
        self.assertEqual(desktop.placed(self.folder, self.SCREENS)["x"], -8)

    def test_where_it_was_left(self):
        self.save(x=2100, y=40, width=1400, height=1000, maximized=False)
        self.assertEqual(
            desktop.placed(self.folder, self.SCREENS),
            {"x": 2100, "y": 40, "width": 1400, "height": 1000, "maximized": False},
        )

    def test_never_larger_than_its_screen(self):
        small = [(0, 0, 1366, 768)]
        middle = {"x": 93, "y": 0, "width": 1180, "height": 720, "maximized": False}
        self.assertEqual(desktop.placed(self.folder, small), middle)
        enlarged = [(0, 0, 1280, 720)]  # 1920 x 1080、150 %
        middle = {"x": 50, "y": 0, "width": 1180, "height": 672, "maximized": False}
        self.assertEqual(desktop.placed(self.folder, enlarged), middle)
        # 2 つ目の画面に大きく残していたが、今日はその画面が小さい
        self.save(x=1940, y=20, width=2400, height=1300, maximized=False)
        found = desktop.placed(self.folder, [(0, 0, 1920, 1080), (1920, 0, 1600, 900)])
        self.assertEqual(found, {"x": 1920, "y": 0, "width": 1600, "height": 852, "maximized": False})
        tiny = [(0, 0, 320, 480)]
        self.assertEqual(desktop.placed(self.folder, tiny)["width"], desktop.SMALLEST[0], "never under the smallest")

    def test_a_screen_unplugged_since(self):
        self.save(x=5000, y=40, width=1400, height=1000, maximized=True)
        found = desktop.placed(self.folder, self.SCREENS)
        self.assertEqual((found["x"], found["width"], found["maximized"]), (260, 1400, True), "in the middle")
        self.assertNotIn("x", desktop.placed(self.folder, []), "the screens not known: in the middle")

    def test_nonsense_is_ignored(self):
        self.save(x="a", y=None, width=50, height=99999, maximized="yes")
        middle = {"x": 370, "y": 86, "width": 1180, "height": 860, "maximized": False}
        self.assertEqual(desktop.placed(self.folder, self.SCREENS), middle)
        (self.folder / desktop.PLACE).write_text("[1, 2", encoding="utf-8")
        self.assertEqual(desktop.placed(self.folder, self.SCREENS)["width"], 1180)

    def test_read_as_the_window_closes(self):
        class Box:
            def __init__(self, x, y, width, height):
                self.X, self.Y, self.Width, self.Height = x, y, width, height

        class Form:
            _scale = 1.5
            WindowState = "FormWindowState.Maximized"
            Bounds = Box(-12, -12, 3864, 2184)
            RestoreBounds = Box(150, 75, 1770, 1290)

        self.assertEqual(desktop.left(Form()), {"x": 100, "y": 50, "width": 1180, "height": 860, "maximized": True})
        Form.WindowState = "Normal"
        Form.Bounds = Box(300, 150, 1800, 1500)
        self.assertEqual(desktop.left(Form())["width"], 1200)
        self.assertIsNone(desktop.left(None), "no form (not Windows)")
        Form.Bounds = Box(0, 0, 30, 30)
        self.assertIsNone(desktop.left(Form()), "too small to be the window")

        class Handlers(list):  # pywebview のイベント: += でハンドラーを足す
            def __iadd__(self, handler):
                self.append(handler)
                return self

        window = SimpleNamespace(native=Form(), events=SimpleNamespace(closing=Handlers()))
        Form.Bounds = Box(300, 150, 1800, 1500)
        desktop.remember(window, self.folder)
        (closing,) = window.events.closing
        closing()
        saved = json.loads((self.folder / desktop.PLACE).read_text(encoding="utf-8"))
        self.assertEqual(saved, {"x": 200, "y": 100, "width": 1200, "height": 1000, "maximized": False})


class TitleBarTest(unittest.TestCase):
    """ウィンドウのタイトルバーをページの見た目に合わせる（desktop.follow_look）。"""

    class Handlers(list):  # pywebview のイベント: += でハンドラーを足す
        def __iadd__(self, handler):
            self.append(handler)
            return self

    def window(self, answer):
        asked = []

        def evaluate_js(script):
            asked.append(script)
            if isinstance(answer, Exception):
                raise answer
            return answer

        handle = SimpleNamespace(ToInt64=lambda: 4242)
        events = SimpleNamespace(loaded=self.Handlers())
        window = SimpleNamespace(evaluate_js=evaluate_js, native=SimpleNamespace(Handle=handle), events=events)
        put = []
        desktop.follow_look(window, lambda handle, look: put.append((handle, look)))
        return window, asked, put

    def test_dark_page_dark_bar(self):
        for dark in (True, False):
            window, asked, put = self.window(dark)
            self.assertEqual(put, [], "nothing before a page has loaded")
            (loaded,) = window.events.loaded
            loaded()
            loaded()
            self.assertEqual(put, [(4242, dark)] * 2, "at every page")
            self.assertEqual(asked, [desktop.IS_DARK] * 2, "one question a page")

    def test_the_owners_choice_before_windows_own(self):
        self.assertIn("data-theme", desktop.IS_DARK)
        self.assertIn("prefers-color-scheme: dark", desktop.IS_DARK)
        self.assertLess(desktop.IS_DARK.index("data-theme"), desktop.IS_DARK.index("prefers-color-scheme"))

    def test_a_page_that_does_not_answer(self):
        for answer in (None, "dark", RuntimeError("the window is closing")):
            window, _, put = self.window(answer)
            window.events.loaded[0]()
            self.assertEqual(put, [])

    def test_no_bar_to_colour_elsewhere(self):
        if sys.platform != "win32":
            self.assertFalse(desktop.title_bar(4242, True))
        self.assertFalse(desktop.title_bar(0, True), "no window")


class RestTest(unittest.TestCase):
    """最小化の間ウィンドウのエンジンを休ませる（desktop.rest、desktop.rest_when_minimized）。"""

    class Handlers(list):  # pywebview のイベント: += でハンドラーを足す
        def __iadd__(self, handler):
            self.append(handler)
            return self

    class Core:
        def __init__(self):
            self.calls, self.MemoryUsageTargetLevel, self.IsSuspended = [], "Normal", False

        def TrySuspendAsync(self):
            self.calls.append("suspend")
            self.IsSuspended = True

        def Resume(self):
            self.calls.append("resume")
            self.IsSuspended = False

    def form(self, state="Normal", core=True):
        view = SimpleNamespace(Visible=True, CoreWebView2=self.Core() if core else None)
        return SimpleNamespace(WindowState=f"FormWindowState.{state}", webview=view, InvokeRequired=False)

    def test_minimised_window_stops_drawing_and_freezes(self):
        form = self.form()
        levels = lambda: ("Low", "Normal")  # noqa: E731
        self.assertTrue(desktop.rest(form, True, levels))
        core = form.webview.CoreWebView2
        self.assertFalse(form.webview.Visible, "WebView2 told it is not seen: no drawing, page sees hidden")
        self.assertEqual((core.calls, core.MemoryUsageTargetLevel), (["suspend"], "Low"))
        self.assertFalse(desktop.rest(form, True, levels), "already resting: nothing more")
        self.assertTrue(desktop.rest(form, False, levels))
        self.assertTrue(form.webview.Visible)
        self.assertEqual((core.calls, core.MemoryUsageTargetLevel), (["suspend", "resume"], "Normal"))
        self.assertFalse(desktop.rest(form, False, levels), "already awake")

    def test_no_engine_yet_or_old_runtime(self):
        self.assertFalse(desktop.rest(self.form(core=False), True, lambda: None), "still opening")
        self.assertFalse(desktop.rest(SimpleNamespace(), True, lambda: None), "not a WinForms window")
        form = self.form()

        def refuse():
            raise RuntimeError("navigating")

        form.webview.CoreWebView2.TrySuspendAsync = refuse
        self.assertTrue(desktop.rest(form, True, lambda: None), "not frozen, but still not drawing")
        self.assertFalse(form.webview.Visible)

    def test_follows_the_window_state(self):
        form = self.form()
        names = ("minimized", "restored", "maximized", "shown", "loaded")
        window = SimpleNamespace(native=form, events=SimpleNamespace(**{name: self.Handlers() for name in names}))
        timers = []

        class Timer:
            def __init__(self, seconds, run):
                timers.append((seconds, run))

            def start(self):
                pass

        desktop.rest_when_minimized(window, lambda f, hidden: desktop.rest(f, hidden, lambda: None), Timer)
        for name in names:
            self.assertEqual(len(getattr(window.events, name)), 1, name)
        window.events.shown[0]()
        self.assertTrue(form.webview.Visible, "opened normally: awake")
        form.WindowState = "FormWindowState.Minimized"
        with mock.patch("builtins.print") as said:
            window.events.minimized[0]()
            self.assertFalse(form.webview.Visible)
            self.assertEqual(len(timers), 1, "reports whether the page froze")
            timers[0][1]()
            self.assertIn("suspended: True", " ".join(str(c) for c in said.call_args_list))
        form.WindowState = "FormWindowState.Maximized"
        window.events.maximized[0]()
        self.assertTrue(form.webview.Visible, "back from the taskbar to maximised")
        window.events.loaded[0]()  # 何も変わらない
        self.assertEqual(len(timers), 1)

    def test_started_minimised_rests_once_the_page_is_there(self):
        form = self.form("Minimized", core=False)
        window = SimpleNamespace(
            native=form,
            events=SimpleNamespace(
                **{n: self.Handlers() for n in ("minimized", "restored", "maximized", "shown", "loaded")}
            ),
        )
        desktop.rest_when_minimized(
            window, lambda f, hidden: desktop.rest(f, hidden, lambda: None), lambda *a: mock.Mock()
        )
        window.events.shown[0]()
        self.assertTrue(form.webview.Visible, "no engine yet")
        form.webview.CoreWebView2 = self.Core()
        window.events.loaded[0]()
        self.assertFalse(form.webview.Visible)


class AppMotionTest(unittest.TestCase):
    """PC アプリのウィンドウはグラフィックカードを使わない: スクロールの間ずっと描き直すもの（スクロールに結び付けた
    動き、ぼかし）はアプリでは一度だけの動き・不透明な地に替える（app.css の body.app.reveal、app.js の reveal()）。
    スクロールに結び付けた動きを足したら、アプリの替えにも足すこと。"""

    CSS = (Path(desktop.__file__).parent / "static" / "css" / "app.css").read_text(encoding="utf-8")
    JS = (Path(desktop.__file__).parent / "static" / "js" / "app.js").read_text(encoding="utf-8")
    #: サイトだけのスクロールの動きを囲むもの（アプリの body には届かない）。
    SITE_ONLY = "@scope (body:not(.app)) {"

    @staticmethod
    def tidy(text: str) -> str:
        return re.sub(r"\s*([(),>])\s*", r"\1", re.sub(r"\s+", " ", text)).strip()

    @classmethod
    def split(cls) -> tuple[str, str]:
        """(サイトだけの囲みの中, その外)。"""
        start = cls.CSS.index(cls.SITE_ONLY)
        depth, at = 0, start
        for at in range(start + len(cls.SITE_ONLY) - 1, len(cls.CSS)):
            depth += (cls.CSS[at] == "{") - (cls.CSS[at] == "}")
            if depth == 0:
                break
        return cls.CSS[start : at + 1], cls.CSS[:start] + cls.CSS[at + 1 :]

    def scroll_linked(self, css: str) -> set[str]:
        found = set()
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            if not re.search(r"animation-timeline:\s*(view\(\)|--)", body):
                continue
            depth, part, parts = 0, "", []
            for char in self.tidy(selectors.split("*/")[-1]):
                depth += (char == "(") - (char == ")")
                if char == "," and depth == 0:
                    parts.append(part)
                    part = ""
                else:
                    part += char
            found.update(p.strip() for p in [*parts, part])
        return found

    def test_no_scroll_linked_motion_in_the_app(self):
        """Edge（WebView2）では、スクロールの時間軸の規則とアプリの時間の再生を同じ要素に重ねると再生がやり直され続け、
        トップの見本が薄く右にずれたまま止まっていた（2026-12-12）。アプリにはスクロールの動きを一切届けない。"""
        inside, outside = self.split()
        self.assertGreater(len(self.scroll_linked(inside)), 3, "the site still has its scroll motion")
        for selector in sorted(self.scroll_linked(outside)):
            self.assertTrue(selector.startswith("body:not(.app)"), selector)
        self.assertNotIn("body.app", inside)

    def test_scroll_motion_starts_readable(self):
        """スマホの「ページ全体」のスクリーンショットは、まだ見ていない部分を動きの始まりの姿で写す。薄い・切り抜いた所から
        始めていたころは、戦績の数字と試合の一覧が白く抜けた（2026-12-26）。"""
        frames = dict(re.findall(r"@keyframes ([\w-]+) \{\n(.*?)\n\}", self.CSS, re.S))
        tied = set()
        for start in re.finditer(r"@supports \(animation-timeline: view\(\)\) \{", self.CSS):
            depth, at = 1, start.end()
            while depth:
                depth += (self.CSS[at] == "{") - (self.CSS[at] == "}")
                at += 1
            for value in re.findall(r"animation(?:-name)?:([^;]+);", self.CSS[start.end() : at]):
                tied.update(name for name in re.findall(r"[\w-]+", value) if name in frames)
        self.assertGreater(len(tied), 3)
        for name in sorted(tied):
            self.assertNotRegex(frames[name], r"opacity|clip-path|visibility|filter", name)

    def test_every_scroll_motion_plays_once_in_the_app(self):
        """サイトのスクロールの動きそれぞれに、アプリの一度だけの再生（body.app.reveal、app.js の REVEAL）がある。"""
        inside, outside = self.split()
        tidy = self.tidy(outside)
        for selector in sorted(self.scroll_linked(inside)):
            if ":nth-child(" in selector:
                continue  # 並びの遅れ・向き: アプリでは nth-child の遅れ
            self.assertIn(f"body.app.reveal {selector}", tidy, selector)
            # app.js の REVEAL が見るもの: 疑似要素はその持ち主
            owner = re.sub(r"( li)?::(before|after)$", "", selector)
            self.assertTrue(owner.split(":is(")[0].split(">")[-1].strip() in self.JS or "data-page" in owner, owner)
        self.assertIn("both paused", outside)
        self.assertIn("animation-play-state: running !important", outside)

    def test_no_blur_anywhere(self):
        """ぼかしはスクロールの間ずっと描き直す。帯はサイトでもアプリでも不透明な紺。"""
        self.assertNotIn("backdrop-filter: blur", self.CSS)

    def test_nothing_moves_by_itself_in_the_app(self):
        self.assertRegex(self.CSS, r"body\.app \.live-tab \.live-dot \{\s*animation: none")


class ServerTest(unittest.TestCase):
    def test_only_this_pcs_address(self):
        def app(environ, start_response):
            start_response("200 OK", [])
            return [b"ok"]

        gate = desktop.OnlyHere(app, {"127.0.0.1:5000"})
        said = []
        self.assertEqual(gate({"HTTP_HOST": "127.0.0.1:5000"}, lambda *a: said.append(a[0])), [b"ok"])
        self.assertEqual(gate({"HTTP_HOST": "rebound.example"}, lambda *a: said.append(a[0])), [b"Forbidden"])
        self.assertEqual(said, ["200 OK", "403 Forbidden"])

    def test_the_builds_check(self):
        """.exe のビルドが実行するもの（--check）。本物のサーバーとテストの答えで。"""
        with mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""}):
            app, _, _ = make_app(local=LocalClient(Path("/nonexistent/lockfile"), Path("/nonexistent/log")))
            self.addCleanup(app._test_folder.cleanup)
            server, base = desktop.serve(app)
            self.addCleanup(server.close)
            with mock.patch("sys.stdout"):
                self.assertEqual(desktop.check(base), 0)

    def test_the_window_processes(self):
        """アプリが起動したプロセス（何段下でも。WebView2 のブラウザー・GPU・ページのプロセス）。ほかのものは含めない。"""
        pairs = [(10, 1), (20, 10), (21, 20), (22, 20), (30, 21), (40, 2), (10, 10)]
        self.assertEqual(desktop.descendants(pairs, 10), {20, 21, 22, 30})
        self.assertEqual(desktop.descendants(pairs, 99), set())

    def test_the_data_folder(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": "C:/Users/me/AppData/Local", "VAL_DESKTOP_HOME": ""}):
            self.assertEqual(desktop.data_folder(), Path("C:/Users/me/AppData/Local") / "VAL Tracker")
        with mock.patch.dict(os.environ, {"VAL_DESKTOP_HOME": "/tmp/x"}):
            self.assertEqual(desktop.data_folder(), Path("/tmp/x"))


if __name__ == "__main__":
    unittest.main()


class AnotherApp(unittest.TestCase):
    """Home Page の Hangar（全サイト入り）が同じシェルで動く: adopt で名前・データ・更新の取り先が変わる。"""

    def test_adopt(self):
        from valtracker import pc, update

        me = desktop.Identity(
            name="Hangar",
            mutex="Local\\Hangar.Desktop",
            home_env="HANGAR_HOME",
            first_page="/",
            site="https://example.org",
            asset="https://github.com/o/r/releases/download/app/Hangar-windows.zip",
            top="Hangar",
            exe="Hangar.exe",
            page="https://github.com/o/r/releases/tag/app",
            run_name="Hangar",
            agent="Hangar-desktop",
            mount="/val",
            val_folder="val",
            compose=lambda folder, val: val,
            checks=(("/val/", 200, None),),
        )
        names = ("NAME", "MUTEX", "HOME_ENV", "FIRST_PAGE", "SITE", "CHECKS", "IDENTITY")
        with contextlib.ExitStack() as stack:
            for name in names:
                stack.enter_context(mock.patch.object(desktop, name, getattr(desktop, name)))
            for module, name in ((update, "ASSET"), (update, "TOP"), (update, "EXE"), (update, "AGENT")):
                stack.enter_context(mock.patch.object(module, name, getattr(module, name)))
            stack.enter_context(mock.patch.object(release, "PAGE", release.PAGE))
            stack.enter_context(mock.patch.object(pc, "RUN_NAME", pc.RUN_NAME))
            desktop.adopt(me)
            self.assertEqual((desktop.NAME, desktop.MUTEX, desktop.CHECKS), ("Hangar", me.mutex, me.checks))
            self.assertEqual(
                (update.TOP, update.EXE, update.AGENT, release.PAGE), ("Hangar", "Hangar.exe", me.agent, me.page)
            )
            self.assertEqual(pc.RUN_NAME, "Hangar")
            with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"HANGAR_HOME": folder}):
                self.assertEqual(desktop.data_folder(), Path(folder))
            self.assertTrue(desktop.is_app_window("Hangar", "WindowsForms10.Window"))
        self.assertEqual(desktop.NAME, "VAL Tracker")
        self.assertIsNone(desktop.IDENTITY)


class SamePortTest(unittest.TestCase):
    """毎回同じアドレスで開く: ページが覚えるもの（localStorage）はアドレス（ポートも）ごと。"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def start(self):
        def app(environ, start_response):
            start_response("200 OK", [])
            return [b"ok"]

        server, base = desktop.serve_here(app, self.folder)
        self.addCleanup(server.close)
        return server, base

    def test_the_same_address_at_every_start(self):
        server, base = self.start()
        server.close()
        self.assertIn(int(base.rsplit(":", 1)[1]), desktop.PORTS)
        self.assertEqual(self.start()[1], base)

    def test_a_port_someone_else_has_is_left_alone_this_time(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            with mock.patch.object(desktop, "PORTS", range(1024, 65536)):
                taken = other.getsockname()[1]
                (self.folder / desktop.PORT_FILE).write_text(str(taken), "ascii")
                self.assertFalse(desktop.port_free(taken))
                with mock.patch("sys.stdout"):
                    base = self.start()[1]
                self.assertNotEqual(base, f"http://127.0.0.1:{taken}")
                self.assertEqual(desktop.kept_port(self.folder), taken)  # 次は戻れる

    def test_a_broken_file_is_a_first_start(self):
        for words in ("", "x", "80", "99999"):
            (self.folder / desktop.PORT_FILE).write_text(words, "ascii")
            self.assertEqual(desktop.kept_port(self.folder), 0, words)


class BarTest(unittest.TestCase):
    """自分のバーを持つアプリ（Hangar の Identity(bar=True)）の中。"""

    class Window:
        def __init__(self, answer):
            self.answer, self.ran, self.loaded = answer, [], []

        def run_js(self, script):
            self.ran.append(script)
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

        def load_url(self, url):
            self.loaded.append(url)

    def test_a_page_opens_inside_the_bars_frame(self):
        bar = mock.patch.object(desktop, "IDENTITY", mock.Mock(bar=True))
        with bar, mock.patch("sys.stdout"):
            shown = self.Window(True)
            desktop.show_page(shown, "http://127.0.0.1:1", "/y2/")
            self.assertIn('window.appGo("/y2/")', shown.ran[0])
            self.assertEqual(shown.loaded, [])
            for answer in (False, None, RuntimeError("closing")):  # まだバーのページが無い
                shown = self.Window(answer)
                desktop.show_page(shown, "http://127.0.0.1:1", "/y2/")
                self.assertEqual(shown.loaded, ["http://127.0.0.1:1/y2/"], answer)
        shown = self.Window(True)
        desktop.show_page(shown, "http://127.0.0.1:1", "/live")  # VAL Tracker のアプリ
        self.assertEqual((shown.ran, shown.loaded), ([], ["http://127.0.0.1:1/live"]))

    def test_val_trackers_pages_leave_the_bars_buttons_out(self):
        with mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""}):
            app, _, _ = make_app(local=LocalClient(Path("/nonexistent/lockfile"), Path("/nonexistent/log")))
        self.addCleanup(app._test_folder.cleanup)
        app.config["VAL_UPDATE"] = {"commit": "b" * 40, "date": "2026-12-31", "url": "https://x.example/", "notes": []}
        own = app.test_client().get("/settings").get_data(as_text=True)
        self.assertIn('data-go="back"', own)
        self.assertIn('class="app-update"', own)
        self.assertIn('name="autostart"', own)
        with mock.patch.object(desktop, "IDENTITY", mock.Mock(bar=True)):
            inside = app.test_client().get("/settings").get_data(as_text=True)
        for gone in ('data-go="back"', 'class="app-update"', 'name="autostart"'):
            self.assertNotIn(gone, inside)
        self.assertIn('href="/hangar/"', inside)
        self.assertIn("data-own", inside)


class ChooseFolderTest(unittest.TestCase):
    """Hangar の Y2 Converter の「保存先を変える」: pywebview のフォルダーの画面（desktop.choose_folder）。"""

    def tearDown(self):
        desktop.WINDOW.clear()

    def test_without_a_window_nothing(self):
        self.assertIsNone(desktop.choose_folder("C:/"))

    def test_the_chosen_folder(self):
        asked = []

        class Window:
            def create_file_dialog(self, kind, directory=""):
                asked.append((int(kind), directory))
                return ("D:/Music",) if directory else None

        desktop.WINDOW[:] = [Window()]
        fake = mock.MagicMock()
        fake.FileDialog.FOLDER = 20
        with mock.patch.dict(sys.modules, {"webview": fake}):
            self.assertEqual(desktop.choose_folder("C:/Users"), "D:/Music")
            self.assertIsNone(desktop.choose_folder(""))  # やめた
        self.assertEqual(asked, [(20, "C:/Users"), (20, "")])
