"""Riot 自身の公開ページ（キーもサインインも不要）: playvalorant.com のニュース（ニュースページが読む一覧）、
各リージョンのサーバーのお知らせ（ゲームのステータスページが読むファイル）、
eスポーツの予定と結果（valorantesports.com の試合のページ。ブラウザー用に HTML に入っている）。

これを先に聞き、Riot が答えないときだけ、それを中継しているだけの HenrikDev（henrik.py）に聞く。
HenrikDev の写しは遅れることがある: 2026-11 には、
Riot は 13.09 まであるのに HenrikDev の日本語ニュースは 12.04 で止まっていた。
答えは henrik.py の ``news`` と ``status`` と同じ形なので、ページはどちらでも読める。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from urllib.parse import urlencode

from valtracker import net
from valtracker.cache import TTLCache
from valtracker.henrik import https_only, known_region, slim_status
from valtracker.util import as_dict, as_list, to_int

SITE = "https://playvalorant.com"
NEWS = (
    "https://content.publishing.riotgames.com/publishing-content/v2.0/public/channel/valorant_website/list/"
    "valorant_news_page_list"
)
STATUS = "https://valorant.secure.dyn.riotcdn.net/channels/public/x/status/{region}.json"
#: Riot ニュースサイトの言語（world.NEWS_LANGS でのこちらの言語）-> 一覧のロケール。
LOCALES = {"ja-jp": "ja_JP", "ko-kr": "ko_KR", "en-gb": "en_GB", "zh-tw": "zh_TW"}
#: 頼む最新記事の数（出すのは world.NEWS_SHOWN）。
NEWS_LIMIT = 60
#: これからの 40 試合と、同じページの「結果」のタブ（新しい 40 試合）。
ESPORTS = "https://valorantesports.com/{locale}/matches"
RESULTS = ESPORTS + "?tab=results"
#: こちらの言語 -> eスポーツサイトの言語（リーグとステージの名前がその言語になる）。答えなければ en-US。
ESPORTS_LOCALES = {"ja": "ja-JP", "ko": "ko-KR", "en-GB": "en-GB", "zh-TW": "zh-TW"}
#: ページ内で予定の試合が始まる場所: ページ自身のクエリの答え（JavaScript として）。
EVENT = re.compile(r'\{"__typename":"EventMatch"')
#: YouTube と Twitch の動画の番号。
FILM = re.compile(r"[A-Za-z0-9_-]{6,20}")
#: 答えを持つ秒数と、失敗を覚えておく秒数（その間は聞き直さない。 1 回で net.TIMEOUT かかることがあり、
#: そのときページは HenrikDev に聞く）。
KEEP = {"news": 1800, "status": 300, "esports": 900, "results": 600}
FAILED_KEEP = 120
#: トップページが、聞き直す前にとりあえず出す「最後に読んだお知らせ」を持つ秒数（seen_status）。
STATUS_LAST = 3600
#: 対戦チームが決まっていないときに入っている名前。
UNDECIDED = ("", "TBD", "TBA")
#: 何マップ制 -> 始まってからこの時間（時）が過ぎたら、結果を見つけられなくても「試合中」とは言わない。
LONGEST = {1: 2, 3: 4.5, 5: 7}
#: 1 試合に残す動画（実況の言語ごと）の数。
FILMS = 12


class RiotWebError(Exception):
    def __init__(self, detail: str = ""):
        super().__init__(detail)
        self.detail = detail


class RiotWeb:
    def __init__(self, fetch: net.Fetch = net.fetch, clock=time.time):
        self.fetch, self.clock = fetch, clock
        self.cache = TTLCache(64)

    def news(self, country: str) -> list:
        """その言語（``ja-jp`` など）の最新記事: ``[{"title", "at", "category", "url", "banner"}]``、新しい順。
        最新のパッチノートはほかより古くてもいつも入れる。"""
        locale = LOCALES.get(country)
        if not locale:
            raise RiotWebError(f"no news in {country}")
        listed = self._get(("news", locale), _news_url(locale, NEWS_LIMIT), KEEP["news"], _slim_news)
        if not any(item["category"] == "patch_notes" for item in listed):
            try:
                patch = self._get(("patch", locale), _news_url(locale, 1, "patch_notes"), KEEP["news"], _slim_news)
            except RiotWebError:
                patch = []
            listed = sorted(listed + patch[:1], key=lambda item: item["at"], reverse=True)
        return listed

    def status(self, region: str) -> dict:
        """リージョンのお知らせ: ``{"maintenances": [...], "incidents": [...]}``（henrik.slim_status）。"""
        region = known_region(region)
        found = self._get(("status", region), STATUS.format(region=region), KEEP["status"], slim_status)
        self.cache.put(("status-last", region), found, STATUS_LAST)
        return found

    def seen_status(self, region: str) -> tuple[dict | None, bool]:
        """聞きに行かずに: 最後に読んだお知らせ（1 時間以内。無ければ None）と、それがまだ新しいか。"""
        region = known_region(region)
        fresh = self.cache.get(("status", region))
        return (fresh, True) if fresh is not None else (self.cache.get(("status-last", region)), False)

    def esports(self, lang: str, ask: bool = True) -> list:
        """eスポーツの予定（全リーグの次の 40 試合ほど）を henrik._slim_esports の形で、時刻順に。
        始まっていてまだ結果の無い試合も "inProgress" で入る（_running）。"""
        coming = self._matches("esports", lang)
        return sorted(self._running(coming, lang, ask) + coming, key=lambda game: game["at"])

    def results(self, lang: str) -> list:
        """eスポーツの結果（全リーグの新しい 40 試合）。esports と同じ形に ``films`` （試合の動画）を付けて、時刻順。"""
        return self._matches("results", lang)

    def _matches(self, kind: str, lang: str) -> list:
        address, shape = (RESULTS, _slim_results) if kind == "results" else (ESPORTS, _slim_schedule)
        locale = ESPORTS_LOCALES.get(lang, "en-US")
        try:
            return self._get((kind, locale), address.format(locale=locale), KEEP[kind], shape)
        except RiotWebError:
            if locale == "en-US":
                raise
            return self._get((kind, "en-US"), address.format(locale="en-US"), KEEP[kind], shape)

    def _running(self, coming: list, lang: str, ask: bool) -> list:
        """始まった試合。Riot の予定からは始まると消え、結果には終わってから出るので、前に読んだ予定から出す（点数は
        分からない: ``wins`` は None）。結果に出たもの、結果の一覧（40 試合）より古いもの、長くかかりすぎているものは
        除く。結果が手元に無ければ聞くが、``ask`` でなければ聞かずに何も出さない。"""
        now = self.clock()
        key = ("esports-seen", lang)
        listed = {game["id"] for game in coming}
        kept = {
            game["id"]: game
            for game in self.cache.get(key) or []
            if game["id"] not in listed and now < _starts(game) + LONGEST.get(game["best_of"], 4.5) * 3600
        }
        soon = {
            game["id"]: game
            for game in coming
            if _starts(game) < now + 86400 and any(team["name"].upper() not in UNDECIDED for team in game["teams"])
        }
        self.cache.put(key, [*(kept | soon).values()], 2 * 86400)
        running = [game for game in kept.values() if _starts(game) <= now]
        if not running:
            return []
        try:
            locale = ESPORTS_LOCALES.get(lang, "en-US")
            done = self.results(lang) if ask else self.cache.get(("results", locale))
        except RiotWebError:
            done = None
        if not done:
            return []
        over, oldest = {game["id"] for game in done}, done[0]["at"]
        return [
            game | {"state": "inProgress", "teams": [team | {"wins": None} for team in game["teams"]]}
            for game in running
            if game["id"] not in over and game["at"] >= oldest
        ]

    def has(self, lang: str, country: str) -> bool:
        """eスポーツの予定（``lang``）とニュース（``country``）の両方が手元にあるか（聞きに行かずに答えられるか）。"""
        locale = ESPORTS_LOCALES.get(lang, "en-US")
        games = any(self.cache.get(("esports", known)) is not None for known in (locale, "en-US"))
        return games and self.cache.get(("news", LOCALES.get(country))) is not None

    def _get(self, key, url: str, seconds: float, shape):
        """``shape`` で答え（JSON オブジェクト、ページならその本文）を残す形にする。"""
        kept = self.cache.get(key)
        if kept is not None:
            return kept
        failed = self.cache.get(("failed", key))
        if failed:
            raise RiotWebError(failed)
        page = shape in (_slim_schedule, _slim_results)
        status, body = self.fetch(url, {"Accept": "text/html" if page else "application/json"})
        try:
            if status != 200:
                raise RiotWebError(f"HTTP {status}" if status else f"no answer within {net.TIMEOUT:g} s")
            try:
                data = body.decode("utf-8") if page else json.loads(body.decode("utf-8"))
            except ValueError, UnicodeDecodeError:
                raise RiotWebError(f"an answer that is not JSON ({len(body):,} bytes)") from None
            if not isinstance(data, str if page else dict):
                raise RiotWebError("an answer of another shape")
            found = shape(data)
            if isinstance(found, list) and not found:
                raise RiotWebError("an empty list")
        except RiotWebError as error:
            self.cache.put(("failed", key), error.detail or "failed", FAILED_KEEP)
            raise
        self.cache.put(key, found, seconds)
        return found


def _news_url(locale: str, limit: int, tag: str = "") -> str:
    asked = {"locale": locale, "from": 0, "limit": limit}
    if tag:
        asked["tags"] = tag
    return f"{NEWS}?{urlencode(asked)}"


def _slim_news(data: dict) -> list:
    articles = []
    for item in as_list(data.get("data")):
        if not isinstance(item, dict) or not item.get("title"):
            continue
        action = as_dict(item.get("action"))
        payload = as_dict(action.get("payload"))
        url = str(payload.get("url") or "")
        if url.startswith("/") and not url.startswith("//"):
            url = SITE + url
        elif url.startswith("http://"):
            url = "https://" + url.removeprefix("http://")  # Riot 自身の特設ページに http:// で来るものがある
        tags = {str(tag.get("machineName") or "") for tag in as_list(item.get("tags")) if isinstance(tag, dict)}
        category = as_dict(item.get("category"))
        media = as_dict(item.get("media"))
        if media.get("type") != "image":
            media = as_dict(item.get("imageMedia"))
        articles.append(
            {
                "title": str(item["title"])[:200],
                "at": str(item.get("publishedAt") or ""),
                "category": "patch_notes" if "patch_notes" in tags else str(category.get("machineName") or "").lower(),
                "url": https_only(url),
                "banner": https_only(media.get("url")),
            }
        )
    return sorted(articles, key=lambda item: item["at"], reverse=True)


def _picture(value) -> str:
    """eスポーツサイトの絵。http:// で来るものもある（同じアドレスが https でも答える）。"""
    value = str(value or "")
    if value.startswith("http://static.lolesports.com/"):
        value = "https://" + value.removeprefix("http://")
    return https_only(value)


def _starts(game: dict) -> float:
    try:
        return datetime.fromisoformat(game["at"]).timestamp()
    except ValueError:
        return 0.0


def _films(match: dict) -> list:
    """試合の動画: 1 マップ目の始まるところから。``[{"lang": "ja-JP", "name": "日本語", "url"}]``（実況の言語ごと）。"""
    films = []
    first = next((game for game in as_list(match.get("games")) if isinstance(game, dict)), {})
    for film in as_list(first.get("vods")):
        if not isinstance(film, dict) or not FILM.fullmatch(str(film.get("parameter") or "")):
            continue
        seconds = max(0, to_int(film.get("startMillis"))) // 1000
        address = {
            "youtube": f"https://www.youtube.com/watch?v={film['parameter']}&t={seconds}s",
            "twitch": f"https://www.twitch.tv/videos/{film['parameter']}?t={seconds}s",
        }.get(str(film.get("provider") or ""))
        spoken = as_dict(film.get("mediaLocale"))
        if address:
            films.append(
                {
                    "lang": str(spoken.get("locale") or "")[:10],
                    "name": str(spoken.get("translatedName") or spoken.get("englishName") or "")[:40],
                    "url": address,
                }
            )
    return films[:FILMS]


def _slim_results(page: str) -> list:
    """「結果」のページの試合のうち、終わったもの。"""
    return [game for game in _slim_schedule(page) if game["state"] == "completed"]


def _slim_schedule(page: str) -> list:
    """予定ページの試合: ページ内の ``{"__typename":"EventMatch",...}`` オブジェクトを 1 つずつ（JSON。
    ただし JavaScript の ``undefined`` が値になっていることがある）。"""
    page = page.replace(":undefined", ":null")
    decoder, found = json.JSONDecoder(), {}
    for spot in EVENT.finditer(page):
        try:
            item, _ = decoder.raw_decode(page, spot.start())
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("id"):
            found[str(item["id"])] = item
    games = []
    for item in found.values():
        teams = [team for team in as_list(item.get("matchTeams")) if isinstance(team, dict) and team.get("name")]
        if item.get("type") != "match" or len(teams) != 2:
            continue
        league = as_dict(item.get("league"))
        tournament = as_dict(item.get("tournament"))
        match = as_dict(item.get("match"))
        strategy = as_dict(match.get("strategy"))
        stage = " · ".join(str(part)[:60] for part in (tournament.get("name"), item.get("blockName")) if part)
        each = []
        for team in teams:
            result = as_dict(team.get("result"))
            each.append(
                {
                    "name": str(team["name"])[:60],
                    "code": str(team.get("code") or "")[:8],
                    "icon": _picture(team.get("image")),
                    "won": result.get("outcome") == "win",
                    "wins": to_int(result.get("gameWins")),
                }
            )
        games.append(
            {
                "id": str(item["id"])[:80],
                "at": str(item.get("startTime") or ""),
                "state": str(item.get("state") or ""),
                "league": {
                    "name": str(league.get("name") or "")[:60],
                    "id": str(league.get("slug") or league.get("name") or "").lower()[:40],
                    "region": "",
                    "icon": _picture(league.get("image")),
                },
                "tournament": stage,
                "best_of": to_int(strategy.get("count")) if strategy.get("type") == "bestOf" else 0,
                "vod": "",
                "films": _films(match),
                "teams": each,
            }
        )
    return sorted(games, key=lambda item: item["at"])
