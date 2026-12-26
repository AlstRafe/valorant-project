"""サイトのトップページ（home.html）のデータ盤: 検索と同じ画面に、いまの VALORANT の数字を出す。

出すのは、パッチ・アクトの残り・言語の地域のサーバーの混み具合と待ち時間・いま勝っているエージェント・マップごとの
攻めの勝率・ランク帯ごとの真ん中の成績（どれもこのサイトが見た試合から、activity.py）と、大会の予定・Riot の新着
（riotweb.py）。トップページは一番開かれるので、ここでは何も待たない: 集計がまだ無ければその欄を出さず、Riot に
聞く欄は手元に答えがあるときだけ最初から入れる（無ければページのスクリプトが /home/next に頼む）。"""

from __future__ import annotations

import time

from flask import Flask, current_app, g, make_response, render_template, send_file

from valtracker import maps, world
from valtracker.activity import BANDS, FEW, LINES_ENOUGH, WINDOW_DAYS
from valtracker.content import media_path
from valtracker.henrik import HenrikError
from valtracker.riotweb import RiotWebError
from valtracker.tools import HOME_REGION, _clock_text, _notices, _zone, moment_info
from valtracker.util import as_dict
from valtracker.views import band_name, cluster, rank_info, tr

#: 盤を持つ秒数（言語と時計ごと）。元の集計は 1 時間ごとに変わる。
KEEP_SECONDS = 60
#: 強いエージェントに数えるのに必要なピック率（%）と、出す数。
PICKED_ENOUGH = 5
AGENTS_SHOWN = 7
#: マップの行に出す、そのマップで勝っているエージェントの数。
BEST_SHOWN = 3
#: 予定の試合とニュースの行数。
GAMES_NEXT = 4
NEWS_NEXT = 3
#: 言語 -> 混み具合を出すサーバー（その地域に無ければ試合の一番多いサーバー）。
SERVER = {"ja": "Tokyo", "ko": "Seoul", "en-GB": "London", "zh-TW": "Hong Kong"}
#: ランク帯の表に出す数値（activity.LINE_STATS）。
BAND_STATS = ("hs", "acs", "kd", "kast")


def board() -> dict:
    """トップページの盤。PC アプリ（数字をサイトに聞くので待たせる）では空。"""
    app = current_app
    if app.config["VAL_LOCAL"] is not None:
        return {}
    kept = app.extensions.setdefault("val-home", {})
    offset, _ = _zone()
    key, now = (g.lang, offset), time.monotonic()
    found = kept.get(key)
    if found is None or now - found[0] > KEEP_SECONDS:
        found = (now, _board(offset))
        if len(kept) > 64:
            kept.clear()
        # 欠けた盤は残さない（起動直後、ゲームの名前の一覧を読めなかったとき）: 次の訪問者で作り直す
        if all(found[1].get(part) for part in ("agents", "maps", "bands")):
            kept[key] = found
    return found[1]


def _board(offset: float) -> dict:
    activity = current_app.config["VAL_ACTIVITY"]
    values: dict = {"patch": _patch(), "act": _act(), "days": WINDOW_DAYS}
    region = HOME_REGION.get(g.lang, "ap")
    if activity.ready(("servers", region)):
        values["server"] = _server(activity.servers(region, offset))
    if activity.ready(("picked", "competitive")):
        found = activity.agents("competitive")
        values["matches"] = found["matches"]
        values["agents"] = _winners(found)
        if activity.ready(("maps", "competitive")):
            values["maps"] = _maps(activity, found["maps"])
    if activity.sticks_ready():
        values["bands"] = _bands(activity)
    return values


def _patch() -> str:
    """今のゲームのパッチの番号（"13.08"）。わからなければ ""。"""
    version = str(current_app.config["VAL_CONTENT"].client_version().get("riotClientVersion") or "")
    parts = version.removeprefix("release-").split("-", 1)[0].split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 and all(part.isdigit() for part in parts[:2]) else ""


def _act() -> dict | None:
    """今のアクトの名前と、終わるまでの日数・時間。"""
    found = current_app.config["VAL_CONTENT"].act(g.lang)
    left = found["ends"].timestamp() - time.time() if found else 0
    if left <= 0:
        return None
    days, hours = int(left // 86400), int(left % 86400 // 3600)
    text = tr("{days}日 {hours}時間", days=days, hours=hours) if days else tr("{hours}時間", hours=max(1, hours))
    return {"name": found["name"], "left": text}


def _server(found: dict) -> dict | None:
    servers = [item for item in found["servers"] if item["level"] != "few"]
    if not servers:
        return None
    server = next((item for item in servers if item["name"] == SERVER.get(g.lang)), servers[0])
    waits = [item["seconds"] for item in found["waits"] if item["queue"] == "competitive" and not item["band"]]
    return {"name": cluster(server["name"]), "level": server["level"], "wait": _clock_text(waits[0]) if waits else ""}


def _agent(uuid: str) -> dict | None:
    known = current_app.config["VAL_CONTENT"].agent_index(g.lang).get(uuid)
    if not known:
        return None
    return {
        "uuid": uuid,
        "name": known.get("displayName") or "",
        "icon": known.get("displayIcon") or "",
        "role": as_dict(known.get("role")).get("displayName") or "",
        "portrait": bool(media_path(known.get("fullPortrait"))),
    }


def _best(found: dict, enough: float) -> list[dict]:
    """よく使われていて勝っている順（同じ勝率なら試合の多いほう）。"""
    rows = [item for item in found["agents"] if item["picks"] >= FEW and item["pick"] >= enough]
    return sorted(rows, key=lambda item: (-item["win"], -item["picks"]))


def _winners(found: dict) -> dict | None:
    rows = _best(found, PICKED_ENOUGH) or _best(found, 0)
    shown = [item | known for item in rows[:AGENTS_SHOWN] if (known := _agent(item["agent"]))]
    if not shown:
        return None
    return {
        "rows": shown,
        "top_pick": max(row["pick"] for row in shown) or 1,
        "star": next((row for row in shown if row["portrait"]), None),
    }


def _maps(activity, played: dict) -> list[dict]:
    """いま回っているマップ（試合の多い順）: 攻めの勝率と、そこで勝っているエージェント。"""
    counted = as_dict(activity.maps("competitive").get("maps"))
    rows = []
    for item in maps._maps(g.lang):
        key = str(item["uuid"]).lower()
        sides = maps._sides(as_dict(counted.get(key)))
        if not played.get(key) or not sides:
            continue
        best = _best(activity.agents("competitive", "", key), PICKED_ENOUGH)[:BEST_SHOWN]
        rows.append(
            {
                "uuid": key,
                "name": item.get("displayName") or "",
                "image": item.get("listViewIcon") or "",
                "games": played[key],
                "sides": sides,
                "best": [row | known for row in best if (known := _agent(row["agent"]))],
            }
        )
    return sorted(rows, key=lambda row: -row["games"])


def _bands(activity) -> list[dict]:
    """ランク帯ごとの真ん中（中央値）の成績。自分の数字と見比べる物差し。"""
    rows = []
    for name, low, high in BANDS:
        stick, lines, used = activity.yardstick(low)
        if used != name or lines < LINES_ENOUGH:
            continue
        lowest, highest = rank_info({"id": low}), rank_info({"id": high})
        if not lowest["name"] or not highest["name"]:
            continue  # ランクの名前がまだ読めていない: 名前の無い行は出さない
        middle = {stat: stick[stat][len(stick[stat]) // 2] for stat in BAND_STATS if stick.get(stat)}
        rows.append({"name": band_name(name), "low": lowest, "high": highest, "lines": lines} | middle)
    # どの帯にもある数値だけ（読めた試合にラウンドの記録が無ければ KAST は無い）
    stats = [stat for stat in BAND_STATS if rows and all(stat in row for row in rows)]
    return [row | {"stats": stats} for row in rows] if stats else []


def coming(ask: bool = False) -> dict | None:
    """大会の次の試合と Riot の新着記事。``ask`` でなければ、手元に答えがあるときだけ（無ければ None）。"""
    web = current_app.config["VAL_RIOT_WEB"]
    country = world.NEWS_LANGS.get(g.lang, "en-gb")
    if not ask and not web.has(g.lang, country):
        return None
    try:
        games = [
            item for item in world._gathered(web.esports(g.lang, ask)) if item["state"] != "completed" and item["at"]
        ]
    except RiotWebError:
        games = []
    try:
        news = web.news(country)
    except RiotWebError:
        news = []
        if ask:
            try:
                news = current_app.config["VAL_HENRIK"].news(country)
            except HenrikError:
                news = []
    # 決まっている対戦を先に（枠だけの試合ばかりが並ばないように）、出すのは時刻の順
    games = sorted(games, key=world._undecided)[:GAMES_NEXT]
    games.sort(key=lambda item: (item["state"] != "inProgress", item["at"]))
    return {
        "games": [item | {"when": moment_info(item["at"])} for item in games],
        "news": [
            item | {"when": moment_info(item["at"]), "category_name": world._category(item["category"])}
            for item in news[:NEWS_NEXT]
        ],
    }


def notice() -> dict:
    """トップページの 1 行のお知らせ（メンテナンス・障害）: 聞きに行かずに、最後に読んだもの。``ask``: 無いか古いので、
    ページのスクリプトが聞き直す（/status/notice）。あとから差し込むだけだと、障害の間ずっと、開くたびに検索の欄が
    読み込みの 1、2 秒後に 1 段下がった（2026-12-25）。"""
    region = HOME_REGION.get(g.lang, "ap")
    found, fresh = current_app.config["VAL_RIOT_WEB"].seen_status(region)
    return {"listed": _notices(found) if found else [], "region": region, "ask": not fresh}


def preview(app: Flask):
    """サイト一覧（Hangar）の VAL Tracker の枠に出す「いま」: 強いエージェント 4 人と、一番の人の絵、パッチとアクトの残り。
    集計がまだ無ければ {}（枠は説明だけになる）。"""

    def now(lang: str = "ja") -> dict:
        with app.test_request_context("/"):
            g.lang = lang
            found = board()
            agents = found.get("agents")
            if not agents:
                return {}
            said = [f"{tr('パッチ')} {found['patch']}"] if found["patch"] else []
            if found["act"]:
                said.append(f"{tr('アクト終了まで')} {found['act']['left']}")
            star = agents["star"]
            return {
                "title": tr("いま強いエージェント"),
                "note": " · ".join(said),
                "items": [[row["name"], f"/agents/{row['uuid']}", f"{row['win']}%"] for row in agents["rows"][:4]],
                "image": f"/art/{star['uuid']}.webp" if star else "",
            }

    return now


def register(app: Flask) -> None:
    @app.get("/home/next")
    def home_next():
        """トップページの「大会」と「Riot の新着」（手元に答えが無かったとき、スクリプトが差し込む）。"""
        response = make_response(render_template("_home_next.html", coming=coming(ask=True)))
        response.headers["Cache-Control"] = "private, max-age=120"
        return response

    @app.get("/art/<uuid:agent>.webp")
    def art(agent):
        """エージェントの全身の絵を、トップページの大きさの軽い絵で（元の PNG は 1 枚 1 MB ほど）。"""
        known = current_app.config["VAL_CONTENT"].agent_index(g.lang).get(str(agent))
        path = media_path(as_dict(known).get("fullPortrait"))
        found = current_app.config["VAL_MEDIA"].light(path) if path else None
        if found is None:
            return "", 404
        kind = "image/webp" if found.suffix == ".webp" else "image/png"
        response = send_file(found, mimetype=kind, max_age=30 * 24 * 3600, conditional=True)
        response.headers["Cache-Control"] = "public, max-age=2592000"
        return response
