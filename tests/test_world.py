"""Riot のニュース（/news）、eスポーツの予定（/esports）、その画像の /pic/ 経由の表示（media.OUTSIDE）。"""

import json
import os
import re
import unittest
from datetime import UTC, datetime
from unittest import mock

from flask import g
from helpers import FakeFetch, make_app

from valtracker.cache import Budget
from valtracker.hosting import DISALLOW
from valtracker.media import outside_path
from valtracker.world import calendar

VISITOR = {"homepage.visitor": True}
VANDAL = "9c82e19d-4575-0200-1a81-3eacf00cf872"


class WorldTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"VAL_HENRIK_KEY": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app, self.fetch, self.folder = make_app()
        self.addCleanup(self.app._test_folder.cleanup)
        self.client = self.app.test_client()
        self.client.set_cookie("lang", "ja")

    def page(self, path: str, status: int = 200) -> str:
        answer = self.client.get(path, environ_base=VISITOR)
        self.assertEqual(answer.status_code, status, path)
        return answer.get_data(as_text=True)

    def test_news_by_kind_and_word(self):
        text = self.page("/news")
        self.assertIn("VALORANT パッチノート 11.10", text)
        self.assertIn("現在のパッチ", text)
        self.assertIn("&lt;b&gt;開発&lt;/b&gt;の話", text, "titles are text, never HTML")
        self.assertNotIn("javascript:", text, "only https links")
        self.assertIn('href="https://valorantesports.com/news/champions"', text, "the article's own link first")
        self.assertRegex(text, r'src="/pic/(\d+/)?rgpub/sanity/images/')
        self.assertNotIn("example.com", text, "pictures only from the known addresses")
        self.assertIn('href="https://playvalorant.com/ja-jp/news/game-updates/valorant-patch-notes-11-10"', text)
        self.assertIn('href="https://www.youtube.com/watch?v=abcdefghijk"', text, "a video's own page")
        self.assertNotIn("//example.com/merch", text)
        # an article with nowhere to go (its address is refused) is not a link: it would open this page once more
        self.assertNotIn('href=""', text)
        self.assertIn('<div class="news-card">', text)
        self.assertTrue(any("valorant_news_page_list?locale=ja_JP" in url for url, _ in self.fetch.asked))
        self.assertFalse(any("api.henrikdev.xyz" in url for url, _ in self.fetch.asked), "Riot's own list first")
        text = self.page("/news?category=esports")
        self.assertIn("Champions の結果", text)
        self.assertNotIn("新しいエージェント", text)
        self.assertNotIn("現在のパッチ", text)
        text = self.page("/news?q=エージェント")
        self.assertIn("新しいエージェント", text)
        self.assertNotIn("Champions の結果", text)
        self.assertIn("に一致するニュースはありません", self.page("/news?q=zzz"))
        self.client.set_cookie("lang", "en-GB")
        self.assertIn("Patch notes", self.page("/news"))
        self.assertTrue(any("locale=en_GB" in url for url, _ in self.fetch.asked))

    def test_riots_own_http_pages_open_with_https(self):
        from valtracker import riotweb

        found = riotweb._slim_news(
            {
                "data": [
                    {"title": "Flashback", "action": {"payload": {"url": "http://flashback.playvalorant.com/"}}},
                    {"title": "Script", "action": {"payload": {"url": "javascript:alert(1)"}}},
                ]
            }
        )
        self.assertEqual([item["url"] for item in found], ["https://flashback.playvalorant.com/", ""])

    def test_a_page_narrowed_down_says_so_in_its_title(self):
        """ブラウザーのタブと履歴で、どの絞り込みだったかが分かる。"""
        for path, title in (
            ("/news?category=esports", "eスポーツ · ニュース · VAL Tracker"),
            ("/news?q=<b>", "&lt;b&gt; · ニュース · VAL Tracker"),
            ("/agents?role=dbe8757e-9e92-4ed4-b39f-9dfc589691d4", "デュエリスト · エージェント · VAL Tracker"),
            ("/agents?role=nothing", "エージェント · VAL Tracker"),
            (f"/skins?weapon={VANDAL}", "ヴァンダル · スキン図鑑 · VAL Tracker"),
            ("/skins", "スキン図鑑 · VAL Tracker"),
        ):
            with self.subTest(path=path):
                self.assertIn(f"<title>{title}</title>", self.page(path))

    def test_news_from_henrikdev_when_riot_does_not_answer(self):
        self.fetch.riot_web_status = 503
        text = self.page("/news")
        self.assertIn("VALORANT パッチノート 11.10", text)
        self.assertTrue(any("/valorant/v1/website/ja-jp" in url for url, _ in self.fetch.asked))
        riot = sum("riotgames.com" in url for url, _ in self.fetch.asked)
        self.page("/news")
        self.assertEqual(sum("riotgames.com" in url for url, _ in self.fetch.asked), riot, "a failure is kept a while")

    def test_news_without_riot_or_henrikdev(self):
        self.fetch.riot_web_status = 503
        self.fetch.henrik_status = 503
        self.assertIn('class="problem"', self.page("/news", 503))

    def test_the_latest_patch_even_when_the_list_has_none(self):
        original = FakeFetch.__call__

        def answer(fetch, url, headers):
            status, body = original(fetch, url, headers)
            if "valorant_news_page_list" in url and "tags=" not in url:
                news = json.loads(body)
                news["data"] = [item for item in news["data"] if isinstance(item, dict) and not item.get("tags")]
                body = json.dumps(news).encode()
            return status, body

        with mock.patch.object(FakeFetch, "__call__", answer):
            text = self.page("/news")
        self.assertIn("現在のパッチ", text)
        self.assertIn("VALORANT パッチノート 11.10", text)
        self.assertTrue(any("tags=patch_notes" in url for url, _ in self.fetch.asked))

    def failing(self, *parts: str, status: int = 400):
        """``parts`` のどれかを含むアドレスには HenrikDev が ``status`` で答える。"""
        original = FakeFetch.__call__

        def answer(fetch, url, headers):
            if any(part in url for part in parts):
                fetch.asked.append((url, headers))
                return status, b'{"errors": []}'
            return original(fetch, url, headers)

        patch = mock.patch.object(FakeFetch, "__call__", answer)
        patch.start()
        self.addCleanup(patch.stop)

    def test_news_in_english_when_the_language_has_none(self):
        self.fetch.riot_web_status = 503
        self.failing("/v1/website/zh-tw")
        self.client.set_cookie("lang", "zh-TW")
        text = self.page("/news")
        self.assertNotIn('class="problem"', text)
        self.assertIn('class="note"', text)
        self.assertTrue(any(url.endswith("/v1/website/en-gb") for url, _ in self.fetch.asked))
        asked = len(self.fetch.asked)
        self.page("/news")
        self.assertEqual(len(self.fetch.asked), asked, "neither is asked again for a while")

    def test_esports_league_by_league_when_the_whole_schedule_fails(self):
        self.failing("/v1/esports/schedule", status=500)
        text = self.page("/esports", 503)
        self.assertIn("eスポーツの日程を読み込めませんでした", text)
        self.assertIn('href="https://valorantesports.com/"', text)
        self.assertNotIn("HTTP 500", text, "what came back is for the owner")
        asked = len(self.fetch.asked)
        self.assertIn("HTTP 500", self.client.get("/esports").get_data(as_text=True))
        self.assertEqual(len(self.fetch.asked), asked, "nothing asked again for a while: each visit cost calls")

    def test_esports_the_last_schedule_when_a_new_one_does_not_come(self):
        self.assertIn("Paper Rex", self.page("/esports"))
        henrik = self.app.config["VAL_HENRIK"]
        henrik.cache.put(("esports",), None, -1)  # 予定が古い: 新しいものを取りに行く
        henrik.budget = Budget(0, 60)  # しかも呼び出し回数を使い切っている
        text = self.page("/esports")
        self.assertIn("Paper Rex", text, "the last schedule rather than 混み合っています")
        self.assertIn("時点のデータを表示しています", text)
        self.assertNotIn('class="problem"', text)
        henrik.budget = Budget(25, 60)
        asked = len(self.fetch.asked)
        self.page("/esports")
        self.assertEqual(len(self.fetch.asked), asked, "not asked again for a while after a failure")

    def days(self, path: str) -> list[str]:
        return re.findall(r'<li class="day" data-day="([\d-]+)">', self.page(path))

    def test_esports_day_by_day_in_the_visitors_own_clock(self):
        self.fetch.esports_page = True
        text = self.page("/esports")
        self.assertEqual(self.days("/esports"), ["2026-11-21", "2026-11-27"], "Japan's days for a Japanese reader")
        first = text.index('data-day="2026-11-21"')
        self.assertLess(first, text.index('class="game unstarted"'), "the day stands above its first match")
        self.assertIn('<time datetime="2026-11-21T07:00:00+09:00">7:00</time>', text, "the day is in the heading")
        self.client.set_cookie("lang", "en-GB")
        text = self.page("/esports")
        self.assertEqual(self.days("/esports"), ["2026-11-20", "2026-11-26"], "Britain's, before the page's script")
        self.assertIn('<time datetime="2026-11-21T07:00:00+09:00">22:00</time>', text)
        self.client.set_cookie("tz", "840")  # キリバス（UTC+14）
        self.assertEqual(self.days("/esports"), ["2026-11-21", "2026-11-27"])

    def test_esports_busy_without_a_last_schedule(self):
        self.app.config["VAL_HENRIK"].budget = Budget(0, 60)
        text = self.page("/esports", 503)
        self.assertIn('href="https://valorantesports.com/"', text, "the official schedule instead")

    def test_esports_from_the_leagues_when_henrikdev_refuses_the_whole_schedule(self):
        original = FakeFetch.__call__

        def answer(fetch, url, headers):
            if url.endswith("/v1/esports/schedule"):
                fetch.asked.append((url, headers))
                return 429, b'{"errors": []}'  # キーの残りより多く使う
            return original(fetch, url, headers)

        with mock.patch.object(FakeFetch, "__call__", answer):
            text = self.page("/esports")
            self.assertIn("Paper Rex", text)
            self.assertTrue(any("league=vct-international," in url for url, _ in self.fetch.asked))
            whole = sum(url.endswith("/v1/esports/schedule") for url, _ in self.fetch.asked)
            self.app.config["VAL_HENRIK"].cache.put(("esports",), None, -1)
            self.page("/esports")
            self.assertEqual(sum(url.endswith("/v1/esports/schedule") for url, _ in self.fetch.asked), whole)

    def test_esports_from_the_leagues(self):
        whole = self.page("/esports")
        self.app.config["VAL_HENRIK"].cache = type(self.app.config["VAL_HENRIK"].cache)(512)
        original = FakeFetch.__call__

        def answer(fetch, url, headers):
            if url.endswith("/v1/esports/schedule"):
                fetch.asked.append((url, headers))
                return 0, b""  # 時間内に答えが無い
            return original(fetch, url, headers)

        with mock.patch.object(FakeFetch, "__call__", answer):
            text = self.page("/esports")
        self.assertIn("Paper Rex", text)
        self.assertEqual(text.count("Paper Rex"), whole.count("Paper Rex"), "each match once")
        self.assertTrue(any("league=vct-international," in url for url, _ in self.fetch.asked))

    def test_esports_calendar_of_upcoming_matches(self):
        answer = self.client.get("/esports/calendar.ics")
        self.assertEqual(answer.status_code, 200)
        self.assertTrue(answer.headers["Content-Type"].startswith("text/calendar"))
        self.assertEqual(answer.headers["X-Robots-Tag"], "noindex")
        text = answer.get_data(as_text=True)
        self.assertTrue(text.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))
        self.assertEqual(text.count("BEGIN:VEVENT"), 2, "in progress and upcoming, not the finished one")
        self.assertIn("DTSTART:20261107T080000Z", text)
        self.assertIn("DURATION:PT3H", text, "Bo3")
        self.assertIn("Sentinels vs Cloud9", text)
        self.assertNotIn("ZETA DIVISION", text)
        self.assertTrue(all(len(line.encode()) <= 75 for line in text.split("\r\n")), "folded lines")
        again = self.client.get("/esports/calendar.ics").get_data(as_text=True)
        uids = [line for line in text.split("\r\n") if line.startswith("UID:")]
        self.assertEqual(uids, [line for line in again.split("\r\n") if line.startswith("UID:")], "stable UIDs")
        only = self.client.get("/esports/calendar.ics?team=cloud9").get_data(as_text=True)
        self.assertEqual(only.count("BEGIN:VEVENT"), 1, "a team, any case")
        self.assertIn("cloud9", only.split("X-WR-CALNAME:")[1].split("\r\n")[0])
        self.assertEqual(
            self.client.get("/esports/calendar.ics?league=vct_pacific").get_data(as_text=True).count("BEGIN:VEVENT"), 1
        )
        self.assertNotIn("BEGIN:VEVENT", self.client.get("/esports/calendar.ics?league=nothing").get_data(as_text=True))
        self.assertNotIn("calendar.ics", self.page("/esports?show=results"))

    def test_ways_into_a_calendar(self):
        address = "localhost/esports/calendar.ics?lang=ja"
        text = self.page("/esports")
        self.assertIn(f'href="webcal://{address}"', text)
        self.assertIn(f'data-copy="http://{address}"', text)
        self.assertIn('href="/esports/calendar.ics?lang=ja" download', text)
        self.assertEqual(self.page("/esports?league=vct_pacific").count("lang=ja&amp;league=vct_pacific"), 3)
        phone = {"User-Agent": "Mozilla/5.0 (Linux; Android 16; Pixel 10) AppleWebKit/537.36 Chrome/150.0 Mobile"}
        text = self.client.get("/esports", environ_base=VISITOR, headers=phone).get_data(as_text=True)
        self.assertNotIn("webcal:", text, "no app opens it there")
        self.assertIn(f'data-copy="http://{address}"', text)

    def test_a_calendar_app_gets_the_language_of_the_address(self):
        answer = self.client.get("/esports/calendar.ics?lang=ko")
        self.assertEqual(answer.status_code, 200, "no redirect: the app keeps no cookie")
        self.assertNotIn("Set-Cookie", answer.headers)
        self.assertIn("X-WR-CALNAME:VALORANT e스포츠", answer.get_data(as_text=True))
        self.assertIn("eスポーツ", self.client.get("/esports/calendar.ics").get_data(as_text=True))

    def test_matches_with_no_teams_yet_are_one_calendar_entry(self):
        def game(at, *teams, **more):
            league = {"name": "Türkiye", "id": "turkiye"}
            return {
                "at": at,
                "state": "unstarted",
                "league": league,
                "tournament": "Open Qualifier 1 · Day 1",
                "best_of": 3,
                "teams": [{"name": name} for name in teams],
            } | more

        open_day = [game("2027-01-14T15:00:00Z", "TBD", "TBD", id=str(number)) for number in range(40)]
        games = [*open_day, game("2027-01-15T15:00:00Z", "TBD", "tbd"), game("2027-01-16T15:00:00Z", "Eldorado", "TBD")]
        with self.app.test_request_context("/", environ_base=VISITOR):
            g.lang = "en-GB"
            text = calendar(games, "Esports", 0).replace("\r\n ", "")
            titles = [line[8:] for line in text.split("\r\n") if line.startswith("SUMMARY:")]
            uids = [line for line in text.split("\r\n") if line.startswith("UID:")]
            self.assertEqual(
                titles,
                [
                    "Open Qualifier 1 · Day 1 · 40 matches · teams to be decided",
                    "Open Qualifier 1 · Day 1 · teams to be decided",
                    "Eldorado vs TBD (Türkiye)",
                ],
            )
            self.assertEqual(len(set(uids)), 3)
            # A match keeps its entry when its time or a team changes
            known = [
                calendar([game(at, "Eldorado", other, id="1138")], "Esports", 0).split("UID:")[1][:24]
                for at, other in (("2027-01-16T15:00:00Z", "TBD"), ("2027-01-16T17:30:00Z", "Fut Esports"))
            ]
            self.assertEqual(known[0], known[1])

    def test_esports_calendar_when_no_schedule_can_be_read(self):
        self.failing("/v1/esports/schedule", status=500)
        answer = self.client.get("/esports/calendar.ics")
        self.assertEqual(answer.status_code, 503)
        self.assertEqual(answer.headers["Retry-After"], "1800")

    def test_esports_schedule_and_results(self):
        text = self.page("/esports")
        self.assertIn("1 試合中", text)
        self.assertIn("Paper Rex", text)
        self.assertIn("Sentinels", text)
        self.assertNotIn("ZETA DIVISION", text, "a result is not in the schedule")
        self.assertNotIn("Only one", text, "a match needs two teams")
        self.assertIn("&lt;i&gt;Gen.G&lt;/i&gt;", text)
        self.assertLess(text.index("Paper Rex"), text.index("Sentinels"), "live matches first")
        self.assertRegex(text, r'src="/pic/(\d+/)?lolesports/teams/prx\.png"')
        text = self.page("/esports?show=results")
        self.assertIn("ZETA DIVISION", text)
        self.assertIn('href="https://www.youtube.com/watch?v=abc"', text)
        self.assertNotIn("Sentinels", text)
        text = self.page("/esports?league=vct_americas")
        self.assertIn("Sentinels", text)
        self.assertNotIn("Paper Rex", text)
        self.assertIn("Sentinels", self.page("/esports?league=nonsense"), "an unknown league: every one")
        self.assertIn("Sentinels", self.page("/esports?show=nonsense"))

    def test_esports_from_riots_own_site(self):
        self.fetch.esports_page = True
        text = self.page("/esports")
        self.assertIn("Team Heretics", text)
        self.assertIn("北アメリカ予選プレイオフ · スイス", text)
        self.assertNotIn("北アメリカ · 北アメリカ予選", text, "the league once when the stage starts with it")
        self.assertIn("Bo5", text)
        self.assertIn("&lt;i&gt;Fnatic&lt;/i&gt;", text, "names are text, never HTML")
        self.assertNotIn("example.com", text, "pictures only from the known addresses")
        self.assertRegex(text, r'src="/pic/(\d+/)?lolesports/teams/th\.png"')
        league = r'src="/pic/(\d+/)?lolesports/leagues/1789037825209_valorant-logo\.png"'
        self.assertRegex(text, league, "http:// made https")
        self.assertNotIn("Only one", text)
        self.assertEqual(
            text.count('<div class="team-row tbd">'), 2, "each match once (a team not decided yet: 未定, no star)"
        )
        self.assertNotIn('data-team="TBD"', text)
        self.assertLess(text.index("北アメリカ"), text.index("Team Heretics"), "by time")
        self.assertEqual(self.fetch.henrik_calls(), [], "no HenrikDev call for the schedule")
        self.assertTrue(any(url == "https://valorantesports.com/ja-JP/matches" for url, _ in self.fetch.asked))
        self.assertIn("Team Heretics", self.page("/esports?league=europe"))
        self.assertNotIn("Team Heretics", self.page("/esports?league=north_america"))
        asked = len(self.fetch.asked)
        self.page("/esports")
        self.assertEqual(len(self.fetch.asked), asked, "kept a while")

    def test_esports_undecided_matches_are_gathered(self):
        """どちらのチームも未定で、大会も時刻も同じ試合は 1 枚に数だけ（枠が先に載る予選）。"""
        blank = {"name": "TBD", "code": "TBD", "icon": "", "won": False, "wins": 0}
        slot = {
            "at": "2099-01-14T15:00:00Z",
            "state": "unstarted",
            "league": {"id": "cup", "name": "Cup", "icon": ""},
            "tournament": "Open",
            "best_of": 3,
            "teams": [blank, blank],
            "vod": "",
        }
        known = slot | {"teams": [blank | {"name": "Known Five"}, blank]}
        later = slot | {"at": "2099-01-15T15:00:00Z"}
        found = [slot] * 40 + [known, later]
        with mock.patch.object(self.app.config["VAL_RIOT_WEB"], "esports", lambda lang: found):
            text = self.page("/esports")
        self.assertEqual(text.count('<li class="game '), 3)
        self.assertIn("<strong>40 試合</strong> <span>対戦チームは未定</span>", text)
        self.assertIn('data-team="Known Five"', text, "a match with one team known keeps its card")
        self.assertEqual(text.count('class="undecided"'), 1, "a match on its own keeps its card too")

    def test_esports_in_english_when_the_language_does_not_answer(self):
        original = FakeFetch.__call__

        def answer(fetch, url, headers):
            if url.startswith("https://valorantesports.com/zh-TW/"):
                fetch.asked.append((url, headers))
                return 404, b""
            return original(fetch, url, headers)

        self.fetch.esports_page = True
        self.client.set_cookie("lang", "zh-TW")
        with mock.patch.object(FakeFetch, "__call__", answer):
            self.assertIn("Team Heretics", self.page("/esports"))
        self.assertTrue(any(url == "https://valorantesports.com/en-US/matches" for url, _ in self.fetch.asked))

    def test_esports_results_from_riots_own_site(self):
        """「結果」は HenrikDev だけに聞いていて、答えの無い日が続くと行き止まりだった（2026-12-26）。"""
        self.fetch.esports_page = True
        text = self.page("/esports?show=results")
        self.assertEqual(self.fetch.henrik_calls(), [])
        self.assertTrue(
            any(url == "https://valorantesports.com/ja-JP/matches?tab=results" for url, _ in self.fetch.asked)
        )
        self.assertEqual(text.count('<li class="game completed">'), 4)
        self.assertLess(text.index("QT DIG ∞"), text.index("SCARZ"), "the newest first")
        self.assertIn("日本予選プレイオフ · Finals", text)
        self.assertRegex(
            text, r'<div class="team-row won" data-team="QT DIG ∞">[\s\S]*?<strong class="wins">3</strong>'
        )
        self.assertIn('href="https://www.youtube.com/watch?v=klLTkpO52Bw&amp;t=8956s"', text, "from the first map on")
        self.assertIn(
            'href="https://www.youtube.com/watch?v=Cr5CNThfw6A&amp;t=2832s"', text, "no Japanese one: English"
        )
        self.assertIn('<small lang="en-SG">English (Singapore)</small>', text)
        self.assertIn('href="https://www.twitch.tv/videos/2951042291?t=3523s"', text)
        self.assertNotIn('<small lang="ja-JP">', text, "the visitor's own language needs no name")
        self.assertIn("Eternal Fire", self.page("/esports?show=results&league=turkiye"))
        self.assertNotIn("SCARZ", self.page("/esports?show=results&league=turkiye"))

    def test_esports_a_match_that_is_being_played(self):
        """Riot の予定からは始まると消え、終わるまで結果にも出ない: その間は「試合中」（点数は分からない）。"""
        riot = self.app.config["VAL_RIOT_WEB"]
        now = datetime(2026, 11, 26, 15, tzinfo=UTC).timestamp()
        riot.clock = lambda: now
        self.fetch.esports_page = True
        before = riot.esports("ja")
        game = next(item for item in before if item["teams"][0]["name"] == "Team Heretics")
        self.assertEqual(game["state"], "unstarted")
        now = datetime.fromisoformat(game["at"]).timestamp() + 1800
        rest = [item for item in before if item["id"] != game["id"]]
        riot.cache.put(("esports", "ja-JP"), rest, 900)
        old = {"id": "1", "at": "2026-11-01T00:00:00Z", "state": "completed"}
        riot.cache.put(("results", "ja-JP"), [old], 900)
        found = [item for item in riot.esports("ja", ask=False) if item["state"] == "inProgress"]
        self.assertEqual([item["id"] for item in found], [game["id"]])
        text = self.page("/esports")
        self.assertIn('<span class="live">試合中</span>', text)
        self.assertIn("1 試合中", text)
        self.assertNotIn('class="wins"', text, "the score is not known")
        # 終わった: 結果に出た
        riot.cache.put(("results", "ja-JP"), [old, game | {"state": "completed"}], 900)
        self.assertEqual({item["state"] for item in riot.esports("ja")}, {"unstarted"})
        # 結果の一覧がもっと新しい試合だけになった: この試合はとっくに終わっている
        riot.cache.put(("results", "ja-JP"), [old | {"at": "2026-12-01T00:00:00Z"}], 900)
        self.assertEqual({item["state"] for item in riot.esports("ja")}, {"unstarted"})
        # 結果が手元に無ければ、聞かずには何も言わない
        riot.cache.drop(("results", "ja-JP"))
        asked = len(self.fetch.asked)
        self.assertEqual({item["state"] for item in riot.esports("ja", ask=False)}, {"unstarted"})
        self.assertEqual(len(self.fetch.asked), asked)

    def test_esports_results_say_where_they_are_when_nobody_has_them(self):
        self.fetch.esports_page = True
        self.app.config["VAL_RIOT_WEB"].cache.put(("failed", ("results", "ja-JP")), "HTTP 404", 60)
        self.app.config["VAL_RIOT_WEB"].cache.put(("failed", ("results", "en-US")), "HTTP 404", 60)
        self.failing("/v1/esports/schedule", status=500)
        text = self.page("/esports?show=results")
        self.assertNotIn('class="problem"', text, "the schedule still works: no error")
        self.assertIn("結果を取得できません", text)
        self.assertIn('href="https://valorantesports.com/"', text)
        self.assertIn("Team Heretics", self.page("/esports"), "the schedule from Riot")

    def test_tools_lead_to_them(self):
        text = self.page("/tools")
        self.assertIn('href="/news"', text)
        self.assertIn('href="/esports"', text)

    def test_outside_pictures(self):
        self.assertEqual(outside_path("https://static.lolesports.com/teams/zeta.png"), "lolesports/teams/zeta.png")
        self.assertIsNone(outside_path("https://static.lolesports.com/../etc/passwd"))
        self.assertIsNone(outside_path("https://evil.example/teams/zeta.png"))
        self.assertIsNone(outside_path("http://static.lolesports.com/teams/zeta.png"))
        answer = self.client.get("/pic/lolesports/teams/zeta.png")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.mimetype, "image/png")
        self.assertEqual(self.client.get("/pic/lolesports/../x.png").status_code, 404)
        self.assertEqual(self.client.get("/pic/other/teams/zeta.png").status_code, 404)
        answer.close()
        self.assertIn("/pic/", DISALLOW, "for crawlers to leave alone, as /media/")
        for costly in ("/p/", "/m/", "/compare?"):
            self.assertIn(costly, DISALLOW, "pages that spend the shared HenrikDev budget or the VM's CPU")


class AbilityNamesTest(unittest.TestCase):
    """アビリティでのキルは HenrikDev が英語名だけで言う（日本語のページに "Blade Storm" と出ていた。2026-12-01）。"""

    def test_an_ability_kill_in_the_visitors_language(self):
        import tempfile
        from pathlib import Path

        from valtracker.content import Content

        def agents(name: str, ult: str) -> bytes:
            ability = {"slot": "Ultimate", "displayName": ult, "displayIcon": "https://media.valorant-api.com/u.png"}
            return json.dumps({"data": [{"uuid": "AAA", "displayName": name, "abilities": [ability]}]}).encode()

        answers = {"en-US": agents("Jett", "Blade Storm"), "ja-JP": agents("ジェット", "ブレードストーム")}

        def fetch(url, headers=None):
            return 200, next(body for code, body in answers.items() if code in url)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        content = Content(Path(folder.name), fetch)
        self.assertEqual(content.ability("ja", "blade storm")["displayName"], "ブレードストーム")
        self.assertEqual(content.ability("ja", "Vandal"), {})
        self.assertEqual(content.ability("ja", ""), {})

    def test_an_ability_the_game_holds_as_a_weapon(self):
        """チェンバーのヘッドハンターは武器の uuid で来るが、valorant-api.com の武器一覧に無い。"""
        app, _, _ = make_app()
        self.addCleanup(app._test_folder.cleanup)
        from valtracker.content import ABILITY_WEAPONS

        with app.test_request_context("/"):
            from flask import g

            from valtracker import views

            g.lang = "ja"
            content = app.config["VAL_CONTENT"]
            agent = next(iter(content.agent_index("ja")))
            with mock.patch.dict(ABILITY_WEAPONS, {"856d9a7e-4b06-dc37-15dc-9d809c37cb90": (agent, "Ultimate")}):
                self.assertEqual(views._weapon("856d9a7e-4b06-dc37-15dc-9d809c37cb90")["name"], "Ult")
            unknown = views._weapon("00000000-0000-4000-8000-000000000000")
            self.assertEqual(unknown["name"], "アビリティ", "never the bare uuid")


if __name__ == "__main__":
    unittest.main()
