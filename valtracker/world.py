"""試合以外のゲームまわりのページ: Riot のニュース（/news。 Riot 公式サイトから＝riotweb.py、だめなら HenrikDev）、
eスポーツの予定と結果（/esports。予定は Riot の eスポーツサイト、だめなら HenrikDev。結果と進行中の試合は HenrikDev）、
このサイトが見た試合でのエージェントのピック率・勝率（/agents/stats、activity.py）。どれも全員共通で、
訪問者の言語で出す。"""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime

from flask import Flask, current_app, g, make_response, render_template, request, url_for

from valtracker import i18n, security, shared_url
from valtracker.activity import BANDS, FEW, WINDOW_DAYS
from valtracker.henrik import HenrikError
from valtracker.riotweb import UNDECIDED, RiotWebError
from valtracker.tools import _ics, here, moment_info
from valtracker.util import as_dict, as_list
from valtracker.views import QUEUES, band_name, failure_info, tr

#: こちらの言語ごとの Riot ニュースサイトの言語。
NEWS_LANGS = {"ja": "ja-jp", "ko": "ko-kr", "en-GB": "en-gb", "zh-TW": "zh-tw"}
#: Riot サイトでのニュースの種類 -> 表示名（訳す）。ほかの種類は来たまま出す。
CATEGORIES = {
    "patch_notes": "パッチノート",
    "game_updates": "アップデート",
    "dev": "開発",
    "esports": "eスポーツ",
    "announcements": "お知らせ",
    "community": "コミュニティ",
    "riotstore": "Riot ストア",
}
NEWS_SHOWN = 60
#: eスポーツのページ: 予定（と進行中）か、結果か。
SHOWS = ("upcoming", "results")
#: 結果・予定を出す最大数。
GAMES_SHOWN = 80
#: カレンダー（/esports/calendar.ics）: 選べるチームの数、チーム名の長さ、カレンダーアプリが読み直す間隔の目安（秒）。
CALENDAR_TEAMS = 20
TEAM_NAME_MAX = 60
CALENDAR_REFRESH = 3 * 3600
#: Bo1 の 1 試合の長さの目安（時間）。BoN は N 倍（カレンダーの枠の長さだけに使う）。
HOURS_A_MAP = 1


#: エージェントの数字を集めるキュー（5 人チームで勝ち負けがあるもの）。
STAT_QUEUES = ("competitive", "unrated", "swiftplay", "premier")


def _agent_stats() -> dict:
    content = current_app.config["VAL_CONTENT"]
    queue = request.args.get("queue", "competitive")
    queue = queue if queue in STAT_QUEUES else "competitive"
    bands = {name: (low, high) for name, low, high in BANDS}
    chosen_band = request.args.get("band", "")
    chosen_band = chosen_band if chosen_band in bands and queue == "competitive" else ""
    chosen_map = request.args.get("map", "").lower()[:40]
    found = current_app.config["VAL_ACTIVITY"].agents(queue, chosen_band, chosen_map)
    known = content.map_index(g.lang)
    # 見た試合のマップ（valorant-api.com の uuid）
    maps = {key: known[key] for key in found["maps"] if key in known}
    if chosen_map not in maps:
        chosen_map = ""
        found = current_app.config["VAL_ACTIVITY"].agents(queue, chosen_band, "")
    agents = content.agent_index(g.lang)
    rows = []
    for item in found["agents"]:
        agent = agents.get(item["agent"])
        if agent:
            rows.append(
                item
                | {
                    "name": agent.get("displayName") or "",
                    "icon": agent.get("displayIcon") or "",
                    "role": as_dict(agent.get("role")).get("displayName") or "",
                    "uuid": item["agent"],
                    "few": item["picks"] < FEW,
                }
            )
    sort = request.args.get("sort", "pick")
    sort = sort if sort in ("pick", "win") else "pick"
    if sort == "win":
        rows.sort(key=lambda row: (row["few"], -row["win"], -row["picks"]))
    band_names = [{"key": name, "name": band_name(name)} for name in bands]
    return {
        "rows": rows,
        "matches": found["matches"],
        "queue": queue,
        "queues": [{"key": key, "name": tr(QUEUES[key])} for key in STAT_QUEUES],
        "band": chosen_band,
        "bands": band_names,
        "map": chosen_map,
        "maps": sorted(
            ({"key": key, "name": item.get("displayName") or ""} for key, item in maps.items()),
            key=lambda item: item["name"],
        ),
        "sort": sort,
        "few": FEW,
        "days": WINDOW_DAYS,
        "top_pick": max((row["pick"] for row in rows), default=0),
    }


def comp_rows(found: dict, agents: dict) -> list[dict]:
    """構成の行: 5 体のエージェント（名前と絵）、試合数、勝率。"""
    rows = []
    for item in as_list(found.get("comps")):
        people = [agents.get(uuid) for uuid in item.get("agents") or []]
        if len(people) != 5 or not all(people):
            continue
        people.sort(
            key=lambda agent: (as_dict(agent.get("role")).get("displayName") or "", agent.get("displayName") or "")
        )
        rows.append(
            {
                "agents": [
                    {
                        "uuid": agent["uuid"],
                        "name": agent.get("displayName") or "",
                        "icon": agent.get("displayIcon") or "",
                    }
                    for agent in people
                ],
                "games": item["games"],
                "win": item["win"],
                "few": item["games"] < FEW,
            }
        )
    return rows


def agent_numbers(uuid: str) -> dict:
    """エージェントのページの集計（このサイトが見た試合）: 全体・マップ別・ランク帯別のピック率と勝率、そのエージェントの
    入った構成。試合が無ければ ``overall`` は None。"""
    content = current_app.config["VAL_CONTENT"]
    activity = current_app.config["VAL_ACTIVITY"]
    queue = request.args.get("queue", "competitive")
    queue = queue if queue in STAT_QUEUES else "competitive"
    found = activity.agent(uuid, queue)

    def line(picks: int, wins: int, games: int) -> dict:
        return {
            "picks": picks,
            "pick": round(100 * picks / (2 * games), 1) if games else 0.0,
            "win": round(100 * wins / picks, 1) if picks else 0.0,
            "few": picks < FEW,
        }

    # 全体とマップの率は、帯の人数の割合に合わせたもの（前の版のサイトが答えるアプリでは、数えたまま）
    rates = as_dict(found.get("rates"))
    known = content.map_index(g.lang)
    maps = [
        line(*counted) | as_dict(rates.get(key)) | {"name": known[key].get("displayName") or "", "uuid": key}
        for key, counted in as_dict(found.get("maps")).items()
        if key in known and len(counted) == 3
    ]
    maps.sort(key=lambda row: (row["few"], -row["win"], -row["picks"]))
    order = [name for name, _, _ in BANDS]
    bands = [
        line(*counted) | {"name": band_name(key)}
        for key, counted in sorted(
            as_dict(found.get("bands")).items(), key=lambda pair: order.index(pair[0]) if pair[0] in order else 99
        )
        if len(counted) == 3
    ]
    agents = {key: value | {"uuid": key} for key, value in content.agent_index(g.lang).items()}
    return {
        "overall": line(found["picks"], found["wins"], found["matches"])
        | as_dict(rates.get(""))
        | {"matches": found["matches"]}
        if found["matches"]
        else None,
        "maps": maps,
        "bands": bands,
        "comps": comp_rows(activity.comps(queue, "", uuid), agents),
        "queue": queue,
        "queue_name": tr(QUEUES[queue]),
        "queues": [{"key": key, "name": tr(QUEUES[key])} for key in STAT_QUEUES],
        "days": WINDOW_DAYS,
        "few": FEW,
    }


def _category(key: str) -> str:
    return tr(CATEGORIES[key]) if key in CATEGORIES else key.replace("_", " ").title()


def _news_page() -> tuple[dict, int]:
    chosen = request.args.get("category", "")
    words = request.args.get("q", "").strip()[:60]
    values: dict = {"articles": [], "categories": [], "category": "", "q": words, "patch": None, "problem": ""}
    henrik = current_app.config["VAL_HENRIK"]
    country = NEWS_LANGS.get(g.lang, "en-gb")
    try:
        found = current_app.config["VAL_RIOT_WEB"].news(country)
    except RiotWebError:
        found = None  # Riot 公式の一覧が来なかった: HenrikDev の写し
    try:
        try:
            if found is None:
                found = henrik.news(country)
        except HenrikError as error:
            # Riot サイト（や HenrikDev）にニュースが無い言語: 英語版を出し、ページにそう書く
            if error.kind not in ("down", "notfound") or country == "en-gb":
                raise
            found = henrik.news("en-gb")
            values["english"] = True
    except HenrikError as error:
        code, values["problem"], values["settings_link"] = failure_info(error.kind)
        return values, code
    counts: dict[str, int] = {}
    for item in found:
        if item["category"]:
            counts[item["category"]] = counts.get(item["category"], 0) + 1
    order = list(CATEGORIES)
    keys = sorted(counts, key=lambda key: (order.index(key) if key in order else len(order), key))
    values["categories"] = [
        {
            "name": _category(key),
            "url": url_for("news", category=key, q=words or None),
            "current": key == chosen,
        }
        for key in keys
    ]
    values["category"] = chosen if chosen in counts else ""
    values["every_url"] = url_for("news", q=words or None)
    shown = []
    for item in found:
        if values["category"] and item["category"] != values["category"]:
            continue
        if words and words.lower() not in item["title"].lower():
            continue
        shown.append(item | {"when": moment_info(item["at"]), "category_name": _category(item["category"])})
    values["articles"] = shown[:NEWS_SHOWN]
    patches = [item for item in found if item["category"] == "patch_notes"]
    if patches and not values["category"] and not words:
        values["patch"] = patches[0] | {"when": moment_info(patches[0]["at"])}
    return values, 200


def _undecided(game: dict) -> bool:
    return game["state"] == "unstarted" and all(team["name"].upper() in UNDECIDED for team in game["teams"])


def _gathered(games: list) -> list:
    """対戦チームがどちらも未定で、大会も開始時刻も同じ試合は 1 枚に（``count``: 試合の数）。大会の予選は
    枠だけが先に載るので、「未定 対 未定」の同じカードが 40 枚並んだ（2026-12-24）。"""
    shown, kept = [], {}
    for game in games:
        if _undecided(game):
            key = (game["league"]["id"], game["league"]["name"], game["tournament"], game["at"], game["best_of"])
            if key in kept:
                kept[key]["count"] += 1
                continue
            game = kept[key] = game | {"count": 1}
        shown.append(game)
    return shown


def _esports_page() -> tuple[dict, int]:
    show = request.args.get("show", "upcoming")
    show = show if show in SHOWS else "upcoming"
    chosen = request.args.get("league", "").lower()
    values: dict = {"show": show, "games": [], "leagues": [], "league": "", "live": 0, "problem": ""}
    riot = current_app.config["VAL_RIOT_WEB"]
    try:  # まず Riot 公式の一覧（HenrikDev の呼び出し回数を使わない）
        found = riot.results(g.lang) if show == "results" else riot.esports(g.lang)
    except RiotWebError:
        found = None
    if found is None:
        try:
            found, since = current_app.config["VAL_HENRIK"].esports()
        except HenrikError as error:
            if show == "results" and error.kind not in ("nokey", "badkey"):
                # 予定（Riot）は出せる: エラーにせず、結果がどこにあるかをページに書く
                values["no_results"] = True
                values["detail"] = error.detail if security.is_owner() else ""
                found, since = [], None
            else:
                code, values["problem"], values["settings_link"] = failure_info(error.kind)
                if error.kind == "down":
                    values["problem"] = tr("eスポーツの日程を読み込めませんでした。しばらくしてからお試しください。")
                values["detail"] = error.detail if security.is_owner() else ""
                return values, code
        if since:  # 新しい予定が来なかった: 前回のものを、いつのものか添えて出す
            values["since"] = moment_info(datetime.fromtimestamp(since, UTC).isoformat())
    counts: dict[str, list] = {}
    for item in found:
        if item["league"]["id"]:
            counts.setdefault(item["league"]["id"], [0, item["league"]["name"]])[0] += 1
    values["league"] = chosen if chosen in counts else ""
    ranked = sorted(counts.items(), key=lambda pair: (-pair[1][0], pair[1][1]))
    values["leagues"] = [
        {
            "id": key,
            "name": name,
            "url": url_for("esports", show=show if show != "upcoming" else None, league=key),
            "current": key == values["league"],
        }
        for key, (_, name) in ranked
    ]
    values["every_url"] = url_for("esports", show=show if show != "upcoming" else None)
    values["show_urls"] = {
        key: url_for("esports", show=key if key != "upcoming" else None, league=values["league"] or None)
        for key in SHOWS
    }
    if show == "upcoming":
        values["calendar"] = _calendar_links(values["league"])
    picked = [item for item in found if not values["league"] or item["league"]["id"] == values["league"]]
    if show == "results":
        games = [item | {"watch": _watch(item)} for item in picked if item["state"] == "completed"][::-1]
    else:
        games = [item for item in picked if item["state"] == "inProgress"]
        games += [item for item in picked if item["state"] not in ("completed", "inProgress")]
        games = _gathered(games)
    values["live"] = sum(1 for item in picked if item["state"] == "inProgress")
    values["games"] = _by_day([item | {"when": moment_info(item["at"])} for item in games[:GAMES_SHOWN]])
    return values, 200


def _watch(game: dict) -> dict | None:
    """試合の動画: 訪問者の言語の実況、無ければ英語、それも無ければ最初のもの。``name``: 訪問者の言語でないときの言語名。"""
    films = game.get("films") or []
    if not films:
        return {"url": game["vod"], "name": "", "lang": ""} if game.get("vod") else None
    for wanted in (g.lang[:2], "en"):
        for film in films:
            if film["lang"][:2] == wanted:
                return film | ({"name": ""} if wanted == g.lang[:2] else {})
    return films[0]


def _by_day(games: list[dict]) -> list[dict]:
    """その日の最初の試合に ``day``: 上に出す見出し（訪問者の時計での日付）。どの試合にも ``clock``: 見出しの下に出す
    時刻だけ。進行中の試合には時刻を出さないので付けない。
    ページのスクリプトは、日付が違っていたときだけ書き直す（app.js の dayHeads。初めての訪問ではずれを知らない）。"""
    last = ""
    for game in games:
        if game["state"] == "inProgress" or not game["when"]:
            continue
        moment = here(datetime.fromisoformat(game["when"]["iso"]))
        game["clock"] = f"{moment.hour}:{moment.minute:02d}"
        key = f"{moment.year}-{moment.month}-{moment.day}"
        if key != last:
            words = i18n.weekday if moment.year == datetime.now(moment.tzinfo).year else i18n.day
            game["day"] = {"key": key, "text": words(g.lang, moment)}
            last = key
    return games


def _upcoming() -> list:
    """これからの試合と進行中の試合（Riot 公式の一覧、だめなら HenrikDev）。読めなければ HenrikError / RiotWebError。"""
    try:
        found = current_app.config["VAL_RIOT_WEB"].esports(g.lang)
    except RiotWebError:
        found, _ = current_app.config["VAL_HENRIK"].esports()
    return [item for item in found if item["state"] != "completed" and item["at"]]


def _ics_time(at: str) -> str | None:
    try:
        moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _event(game: dict) -> tuple[str, str]:
    """予定 1 件の（名前, 同じ予定だとわかる印）。対戦チームがどちらも未定の試合は、ページと同じく大会と時刻ごとに 1 件
    （``_gathered``）: 予選の枠だけが先に載ると「TBD vs TBD」が 40 件、同じ UID で並んだ（2026-12-25）。
    印は Riot の試合の番号から（時刻やチームが変わっても同じ予定のまま動く）、無ければ大会・時刻・チームから。"""
    league, stage = game["league"]["name"], game["tournament"]
    names = [_named(team["name"]) for team in game["teams"]]
    if "count" in game:
        many = tr("{count} 試合", count=game["count"]) if game["count"] > 1 else ""
        title = " · ".join(part for part in (stage or league, many, tr("対戦チームは未定")) if part)
        same = [game["league"]["id"], stage, game["at"], str(game["best_of"])]
    else:
        title = " vs ".join(names) + (f" ({league})" if league else "")
        same = [game["id"]] if game.get("id") else [game["league"]["id"], game["at"], *sorted(names)]
    return title, hashlib.sha256("|".join(same).encode()).hexdigest()[:24]


def _named(team: str) -> str:
    return tr("未定") if team.upper() in UNDECIDED else team


def calendar(games: list, name: str, now: float) -> str:
    """試合の予定の iCalendar（RFC 5545）。"""
    stamp = datetime.fromtimestamp(now, UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//VAL Tracker//Esports//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "NAME:" + _ics(name),
        "X-WR-CALNAME:" + _ics(name),
        f"REFRESH-INTERVAL;VALUE=DURATION:PT{CALENDAR_REFRESH // 3600}H",
        f"X-PUBLISHED-TTL:PT{CALENDAR_REFRESH // 3600}H",
    ]
    for game in _gathered(games):
        start = _ics_time(game["at"])
        if start is None:
            continue
        title, same = _event(game)
        where = " · ".join(part for part in (game["league"]["name"], game["tournament"]) if part)
        about = where + (f" · Bo{game['best_of']}" if game["best_of"] else "")
        lines += [
            "BEGIN:VEVENT",
            f"UID:{same}@val-tracker-esports",
            "DTSTAMP:" + stamp,
            "DTSTART:" + start,
            f"DURATION:PT{HOURS_A_MAP * max(1, game['best_of'])}H",
            "SUMMARY:" + _ics(title),
            "DESCRIPTION:" + _ics(about + "\n" + shared_url("esports")),
            "URL:" + shared_url("esports"),
            "TRANSP:TRANSPARENT",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    # 1 行 75 オクテットまで（RFC 5545 3.1）: 長い行は折り返す
    folded = []
    for line in lines:
        data = line.encode()
        while len(data) > 75:
            cut = 75
            while cut > 0 and (data[cut] & 0xC0) == 0x80:  # UTF-8 の文字の途中で切らない
                cut -= 1
            folded.append(data[:cut].decode())
            data = b" " + data[cut:]
        folded.append(data.decode())
    return "\r\n".join(folded) + "\r\n"


def _calendar_links(league: str) -> dict:
    """カレンダーに入れる 3 つの道: ``webcal``（iPhone・Mac・Outlook が購読の画面を開く。Android には開くアプリが無く
    エラーになるので出さない。PC アプリのウィンドウからも開けない）、``address``（Google カレンダーなどに貼る）、
    ``file``（いまある試合だけ）。カレンダーアプリは cookie を持たないので、言語はアドレスに書く。"""
    asked = {"lang": g.lang} | ({"league": league} if league else {})
    address = shared_url("esports_calendar", **asked)
    opens = "Android" not in request.headers.get("User-Agent", "") and not current_app.config.get("VAL_PUBLIC")
    return {
        "webcal": "webcal" + address[address.index(":") :] if opens else "",
        "address": address,
        "file": url_for("esports_calendar", **asked),
    }


def _calendar_response():
    league = request.args.get("league", "").lower()[:60]
    teams = [name[:TEAM_NAME_MAX] for name in request.args.getlist("team") if name.strip()][:CALENDAR_TEAMS]
    try:
        games = _upcoming()
    except HenrikError, RiotWebError:
        response = make_response("", 503)
        response.headers["Retry-After"] = "1800"
        return response
    if league:
        games = [item for item in games if item["league"]["id"] == league]
    if teams:
        wanted = {name.casefold() for name in teams}
        games = [item for item in games if any(team["name"].casefold() in wanted for team in item["teams"])]
    name = tr("VALORANT eスポーツ")
    if teams:
        name += " · " + ", ".join(teams[:3]) + (" …" if len(teams) > 3 else "")
    elif league:
        name += " · " + next((item["league"]["name"] for item in games if item["league"]["name"]), league)
    response = make_response(calendar(games, name, time.time()))
    response.headers["Content-Type"] = "text/calendar; charset=utf-8"
    response.headers["Content-Disposition"] = 'inline; filename="valorant-esports.ics"'
    response.headers["Cache-Control"] = f"public, max-age={CALENDAR_REFRESH // 6}"
    response.headers["X-Robots-Tag"] = "noindex"
    return response


def register(app: Flask) -> None:
    @app.get("/news")
    def news():
        values, code = _news_page()
        return render_template("news.html", **values), code

    @app.get("/agents/stats")
    def agent_stats():
        return render_template("agent_stats.html", **_agent_stats())

    @app.get("/esports")
    def esports():
        values, code = _esports_page()
        return render_template("esports.html", **values), code

    @app.get("/esports/calendar.ics")
    def esports_calendar():
        """これからの試合をカレンダーアプリに（リーグ ``league``、チーム ``team``（いくつでも）で絞る）。"""
        return _calendar_response()
