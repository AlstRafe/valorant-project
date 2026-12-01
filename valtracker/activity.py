"""各サーバーの混み具合と、次の試合までの待ち時間: このサイトが見た試合から計算する（Riot も HenrikDev も、
何人遊んでいるかもキューの長さも教えないため）。

サイトが読む試合（プレイヤーの一覧、試合ページ、下のコレクター）ごとに 1 行残す: リージョン、
サーバー（``cluster``: 東京、香港など）、キュー、開始、長さ、プレイヤーの平均ランク。
同じプレイヤーの連続する 2 試合からはその間の時間を残す: 1 つ目の終わりから次の開始まで＝キュー・エージェント選択・
ロードの合計（休憩はもっと長いので省く）。プレイヤーの名前も ID も残さない: 間は 2 つの試合だけでわかる。

そこからサーバーごとに: 1 日のどの時間に試合が始まるか（その日の試合に対する割合なので、
見た試合が何件でも混む時間が目立つ）、キューとランク帯ごとの待ち時間の中央値。標本からの推定なので、ページにもそう書き、
何試合からの数字かも出す。

5 対 5 の試合の各プレイヤーの成績も、誰のものかは残さずに残す: ランク、ACS、ADR、K/D、HS%、KAST、DDΔ、チームが勝ったか。
これがプレイヤーページのスコアと「上位 X%」の物差しになる: 同じランク帯の成績の中でどこにいるか（score.py）。

コレクターは裏でさらに何人かを見る（数分に 1 人、見た試合のプレイヤーから、標本の少ないランク帯から）ので、
数字は訪問者だけに頼らない。ページと同じ HenrikDev のキーと予算を使い、キーが無ければ止まる。"""

from __future__ import annotations

import itertools
import json
import random
import sqlite3
import statistics
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from valtracker import pdmatch, stats
from valtracker.henrik import slim_match
from valtracker.riot import RiotError
from valtracker.util import as_dict, as_list, to_int

#: コレクターが回るリージョン（HenrikDev の名前）。
REGIONS = ("ap", "kr", "eu", "na", "latam", "br")
#: これより古い行は捨てる。
KEEP_DAYS = 28
#: ページが数える日数。
WINDOW_DAYS = 14
#: これより長い待ちはキューではなく休憩、これより短いものは本物ではない。
GAP_MAX = 20 * 60
GAP_MIN = 30
#: 待ち時間用のランク帯（コンペティティブの tier、最初..最後）: 低ランクは上位より待ちが短い。
BANDS = (
    ("iron-gold", 3, 14),
    ("plat-diamond", 15, 20),
    ("ascendant", 21, 23),
    ("immortal-radiant", 24, 27),
)
#: 標本がこれより少ない数字は出さない。
FEW = 6
#: 混む時間をページに出すのに必要な試合数: 少ないと 1 人の一晩が「ピーク」になってしまう。
ENOUGH = 48
#: プレイヤーの成績を物差しにする 5 対 5 のキュー（デスマッチなどは似ていない）。
LINE_QUEUES = ("competitive", "unrated", "premier", "swiftplay")
#: 成績のうちほかと比べる数値。
LINE_STATS = ("acs", "adr", "kd", "hs", "kast", "dd")
#: ランク帯が自分の物差しになるのに必要な成績数（足りなければ全帯をまとめる）。全体でこれより少なければ何も比べない。
LINES_ENOUGH = 200
#: 物差しの各数値に残す点の数（並べた値を等間隔に間引く）。順位はこれで 0.1% ほどの粗さ: 14 日の成績は
#: 50 万件を超え、全部を Python に読むと 1 回 200 MB 近くになり VM（RAM 1 GB）がスワップで止まった（2026-11-29）。
STICK_POINTS = 1001
#: 物差しを読み直す間隔（秒）。新しい成績が入っても、それより早くは読み直さない（読むのに VM で数十秒かかる）。
STICK_SECONDS = 600
#: ランク分布（とその中のプレイヤーの位置）を出すのにリージョンで必要なコンペティティブの成績数。
RANKS_ENOUGH = 100
#: 集計（サーバー・エージェント・マップ・構成）を計算し直す間隔（秒）と、持っておく集計の数。
SUMMARY_SECONDS = 300
SUMMARIES = 400
PUT_PICK = "INSERT OR IGNORE INTO picks VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
PUT_SIDE = "INSERT OR IGNORE INTO sides VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
#: 日ごとの表を作り終えた activity.sqlite の user_version。
ROLLED = 1
#: これより速く計算できた集計は、新しい試合が入ったらすぐ数え直す。
CHEAP_SECONDS = 0.5
#: コレクター: 次のプレイヤーまでの秒数（0: 止める）と、選べる最近のプレイヤーの数。
COLLECT_SECONDS = 240
#: 1 回でゲーム自身の記録から読むプレイヤー 1 人の試合数（Collector._riot）: 数分ごとに数回の呼び出し。
RIOT_MATCHES = 3
CANDIDATES = 600
#: 構成（5 体の組み合わせ）を出す数と、出すのに要る試合数（1 試合の偶然を「構成」にしない）。
COMPS_SHOWN = 10
COMPS_MIN = 2


def _unix(value) -> int:
    try:
        return int(datetime.fromisoformat(str(value)).timestamp())
    except (TypeError, ValueError):
        return 0


def _level(server: dict, hour_now: int) -> dict:
    """サーバーの今の時間の混み具合: その時間の割合を平均の 1 時間（試合の 100/24 %）と比べる。"""
    now = server["hours"][hour_now]
    level = now / (100 / 24)
    if not server.get("enough"):
        return {"now": now, "level": "few"}
    return {"now": now, "level": "busy" if level >= 1.3 else "quiet" if level <= 0.7 else "usual"}


def quiet_hours(shares: list[float]) -> tuple[int, int] | None:
    """1 日の割合の中で静かな時間（平均の 0.7 以下）が一番長く続く範囲。
    0 時をまたいでもよい: （最初の時間, 最後の次の時間）、無ければ None。"""
    quiet = [share <= 0.7 * 100 / 24 for share in shares]
    if all(quiet) or not any(quiet):
        return None
    best, start = (0, 0), None
    for index in range(48):  # 2 周して、0 時をまたぐ範囲も見る
        if quiet[index % 24]:
            start = index if start is None else start
            if index - start + 1 > best[1] - best[0] and index - start < 24:
                best = (start, index + 1)
        else:
            start = None
    return best[0] % 24, best[1] % 24


def band(tier: int) -> str:
    for name, low, high in BANDS:
        if low <= tier <= high:
            return name
    return ""


def _tier(player: dict) -> int:
    """HenrikDev のプレイヤーの tier（番号か {"id": 番号}）。"""
    tier = player.get("tier")
    return to_int(tier.get("id") if isinstance(tier, dict) else tier)


def _teams(match: dict) -> dict[str, bool]:
    """チーム ID → 勝ったか。"""
    return {
        str(team.get("team_id") or ""): bool(team.get("won"))
        for team in match.get("teams") or []
        if isinstance(team, dict) and team.get("team_id")
    }


def _facts(match: dict) -> dict | None:
    """（小さくした）試合から行に残すもの: 開始かサーバーの無いものは None。"""
    metadata = as_dict(match.get("metadata"))
    queue = as_dict(metadata.get("queue"))
    started = _unix(metadata.get("started_at"))
    match_id = str(metadata.get("match_id") or "")
    if not started or not match_id:
        return None
    tiers = [tier for player in match.get("players") or [] if isinstance(player, dict) and (tier := _tier(player)) > 2]
    return {
        "id": match_id,
        "region": str(metadata.get("region") or "").lower(),
        "cluster": str(metadata.get("cluster") or ""),
        "queue": str(queue.get("id") or "").lower(),
        "started": started,
        "length": to_int(metadata.get("game_length_in_ms")) // 1000,
        "tier": round(sum(tiers) / len(tiers)) if tiers else 0,
    }


def _map_id(match: dict) -> str:
    """試合のマップの uuid（valorant-api.com のもの、小文字）。無ければ ""。"""
    return str(as_dict(as_dict(match.get("metadata")).get("map")).get("id") or "").lower()


def _picks(match: dict) -> list[tuple]:
    """2 チームの試合での各チームのエージェントと、
    そのチームが勝ったか: ``(match, team, agent, won, queue, tier, map, started)``。プレイヤーは残さず、
    エージェントとチームだけ。"""
    facts = _facts(match)
    teams = _teams(match)
    if not facts or len(teams) != 2 or not any(teams.values()):
        return []  # デスマッチか引き分け: 数えるものが無い
    map_id = _map_id(match)
    found = {}
    for player in match.get("players") or []:
        if not isinstance(player, dict):
            continue
        agent = as_dict(player.get("agent"))
        team, uuid = str(player.get("team_id") or ""), str(agent.get("id") or "").lower()
        if team in teams and uuid:
            found[(team, uuid)] = (
                facts["id"],
                team,
                uuid,
                int(teams[team]),
                facts["queue"],
                facts["tier"],
                map_id,
                facts["started"],
            )
    return list(found.values())


def _sides(match: dict) -> tuple | None:
    """2 チームの試合の攻守とサイト（ダイジェストのラウンドから）: ``(match, map, queue, tier, started,
    攻撃側が取ったラウンド, 攻守のわかるラウンド, サイトの JSON {"A": [設置したラウンド, そのうち攻撃側が取った数]})``。
    ラウンドの無い試合（コレクターの一覧など）と途中で終わった試合は None。"""
    facts = _facts(match)
    map_id = _map_id(match)
    if not facts or not map_id:
        return None
    won = played = 0
    sites: dict[str, list[int]] = {}
    for item in as_list(as_dict(match.get("digest")).get("rounds")):
        if not isinstance(item, dict) or not item.get("a") or not item.get("w"):
            continue
        attacked = item["w"] == item["a"]
        played += 1
        won += attacked
        site = str(item.get("s") or "")[:4]
        if site:  # 設置したラウンドだけサイトがある（rounds._round）
            counted = sites.setdefault(site, [0, 0])
            counted[0] += 1
            counted[1] += attacked
    if played < 5:
        return None
    return (facts["id"], map_id, facts["queue"], facts["tier"], facts["started"], won, played, json.dumps(sites))


def _lines(match: dict) -> list[tuple]:
    """5 対 5 の試合での各プレイヤーの成績: ``(match, slot, queue, tier, acs, adr, kd, hs, kast, dd, won, started)``。
    ``won`` は 1、0.5（引き分け）、0。プレイヤーは残さない: ``slot`` は一覧での位置。"""
    facts = _facts(match)
    if not facts or facts["queue"] not in LINE_QUEUES:
        return []
    rounds = stats.rounds_played(match)
    if rounds < 5:  # 途中で終わった（リメイク）: 試合 1 つ分の数値にならない
        return []
    teams = _teams(match)
    draw = len(teams) == 2 and not any(teams.values())
    rows = []
    for slot, player in enumerate(match.get("players") or []):
        if not isinstance(player, dict) or not player.get("stats"):
            continue
        number = _tier(player)
        found = stats.line(player, rounds, stats.advanced(match, player))
        won = 0.5 if draw else float(teams.get(str(player.get("team_id") or ""), False))
        rows.append(
            (
                facts["id"],
                slot,
                facts["queue"],
                number,
                found["acs"],
                found["adr"],
                found["kd"],
                found["hs"],
                found["kast"],
                found["dd"],
                won,
                facts["started"],
            )
        )
    return rows


def _shaped(kind: str, answer):
    """その名前のメソッドが返す形のサイトの答え（JSON）。その形でなければ None。"""
    if kind == "yardstick":
        if not (isinstance(answer, list) and len(answer) == 3 and isinstance(answer[0], dict)):
            return None
        stick = {str(stat): [float(v) for v in values] for stat, values in answer[0].items() if stat in LINE_STATS}
        return stick, int(answer[1]), str(answer[2])
    if not isinstance(answer, dict):
        return None
    if kind == "ranks":
        tiers = as_dict(answer.get("tiers"))
        return {"lines": int(answer.get("lines") or 0), "tiers": {int(tier): int(n) for tier, n in tiers.items()}}
    wanted = {
        "agents": ("matches", "agents", "maps"),
        "servers": ("servers", "waits", "lengths", "matches"),
        "maps": ("matches", "maps"),
        "comps": ("teams", "comps"),
        "agent": ("matches", "picks", "wins", "maps", "bands"),
    }[kind]
    return answer if all(name in answer for name in wanted) else None


class Activity:
    def __init__(self, folder: Path, clock=time.time):
        #: PC アプリ: サイトの数字の聞き方 (kind, params) -> JSON（_ask）。サイトでは None
        self.shared: Callable[[str, dict], dict | None] | None = None
        self._shared: dict = {}
        self.path = Path(folder) / "activity.sqlite"
        self.clock = clock
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        #: 数分持つ集計 (読んだ時刻, 数字, 計算にかかった秒)。新しい試合が入っても捨てない: 期限が来たら裏で計算し直す（_summarised）
        self._summary: dict[tuple, tuple[float, dict, float]] = {}
        #: 集計ごとの「計算中」
        self._building: dict[tuple, threading.Lock] = {}
        #: 物差し（読んだ時刻, {ランク帯（"" は全帯）: ({stat: 間引いて並べた値}, 成績の数)}）。全帯を 1 度に読む
        self._yardsticks: tuple[float, dict[str, tuple[dict, int]]] | None = None
        #: 物差しを読み直すのは 1 スレッドだけ（ほかは前の物差しで答える）
        self._sticks_building = threading.Lock()
        #: 大きな集計の読み（物差し・エージェント・構成・マップ）は 1 つずつ、別の接続で流し読む: 同時に何本も
        #: 50 万行を読むとメモリが足りず、書き込み（_lock）を待たせるとページが止まる（2026-11-29）
        self._reading = threading.RLock()
        self._reader: sqlite3.Connection | None = None
        #: 物差しを裏で読んでいるスレッド（テストが待つ）
        self._sticks_reader: threading.Thread | None = None
        self._pruned = 0.0
        #: 日ごとの表（pick_days など）が出来ているか（_connect が user_version から読む）
        self._rolled = False
        self._rollups_started = False
        #: 最近の試合で見たプレイヤー（コレクター用）: (region, puuid, tier)。メモリだけ
        self.candidates: list[tuple[str, str, int]] = []

    def _connect(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, check_same_thread=False)
            # WAL: 大きな集計を読んでいる間も試合を書ける（読む側と書く側が互いを待たない）
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS matches (
                    id TEXT PRIMARY KEY, region TEXT, cluster TEXT, queue TEXT,
                    started INTEGER, length INTEGER, tier INTEGER);
                CREATE INDEX IF NOT EXISTS matches_started ON matches (started);
                CREATE TABLE IF NOT EXISTS gaps (
                    before TEXT, after TEXT, region TEXT, queue TEXT, tier INTEGER, at INTEGER, seconds INTEGER,
                    PRIMARY KEY (before, after));
                CREATE INDEX IF NOT EXISTS gaps_at ON gaps (at);
                CREATE TABLE IF NOT EXISTS picks (
                    match TEXT, team TEXT, agent TEXT, won INTEGER, queue TEXT, tier INTEGER, map TEXT,
                    started INTEGER, PRIMARY KEY (match, team, agent));
                CREATE INDEX IF NOT EXISTS picks_started ON picks (started);
                CREATE TABLE IF NOT EXISTS lines (
                    match TEXT, slot INTEGER, queue TEXT, tier INTEGER, acs REAL, adr REAL, kd REAL, hs REAL,
                    kast REAL, dd REAL, won REAL, started INTEGER, PRIMARY KEY (match, slot));
                CREATE INDEX IF NOT EXISTS lines_started ON lines (started);
                CREATE TABLE IF NOT EXISTS sides (
                    match TEXT PRIMARY KEY, map TEXT, queue TEXT, tier INTEGER, started INTEGER,
                    atk INTEGER, rounds INTEGER, sites TEXT);
                CREATE INDEX IF NOT EXISTS sides_started ON sides (started);
                CREATE TABLE IF NOT EXISTS pick_days (
                    day INTEGER, queue TEXT, tier INTEGER, map TEXT, agent TEXT, picks INTEGER, wins INTEGER,
                    PRIMARY KEY (day, queue, tier, map, agent));
                CREATE TABLE IF NOT EXISTS match_days (
                    day INTEGER, queue TEXT, tier INTEGER, map TEXT, matches INTEGER,
                    PRIMARY KEY (day, queue, tier, map));
                CREATE TABLE IF NOT EXISTS comp_days (
                    day INTEGER, queue TEXT, map TEXT, comp TEXT, games INTEGER, wins INTEGER,
                    PRIMARY KEY (day, queue, map, comp));
                CREATE TABLE IF NOT EXISTS side_days (
                    day INTEGER, queue TEXT, map TEXT, matches INTEGER, atk INTEGER, rounds INTEGER,
                    PRIMARY KEY (day, queue, map));
                CREATE TABLE IF NOT EXISTS site_days (
                    day INTEGER, queue TEXT, map TEXT, site TEXT, planted INTEGER, taken INTEGER,
                    PRIMARY KEY (day, queue, map, site));
                """
            )
            self._rolled = self._db.execute("PRAGMA user_version").fetchone()[0] >= ROLLED
            if (
                not self._rolled
                and self._db.execute("SELECT 1 FROM picks UNION ALL SELECT 1 FROM sides LIMIT 1").fetchone() is None
            ):
                # まだ試合の無いファイル: 日ごとの表は空のままで出来ている
                self._db.execute(f"PRAGMA user_version = {ROLLED}")
                self._rolled = True
        return self._db

    # -- 日ごとの集計 ------------------------------------------------------------------------------------
    # エージェント・マップ・構成のページは、試合 1 件ずつの表（picks・sides: 50 万行を超える）を毎回数えず、
    # 日ごとに足した表を数える（14 日分で数千行）。試合が入るときに足し、古い日は捨てる。試合は 1 つのマップと
    # 1 つのランクなので、日・キュー・ランク・マップごとの試合数は足せる。

    def _roll(self, db: sqlite3.Connection, picks: list[tuple], sides: list[tuple]) -> None:
        """新しく入った試合の picks と sides の行を日ごとの表に足す。"""
        teams: dict[tuple, list] = {}
        matches: dict[str, tuple] = {}
        for match, team, agent, won, queue, tier, place, started in picks:
            day = int(started) // 86400
            db.execute(
                "INSERT INTO pick_days VALUES (?, ?, ?, ?, ?, 1, ?) ON CONFLICT DO UPDATE"
                " SET picks = picks + 1, wins = wins + excluded.wins",
                (day, queue, tier, place or "", agent, won),
            )
            matches[match] = (day, queue, tier, place or "")
            teams.setdefault((match, team), [day, queue, place or "", won, []])[4].append(agent)
        db.executemany(
            "INSERT INTO match_days VALUES (?, ?, ?, ?, 1) ON CONFLICT DO UPDATE SET matches = matches + 1",
            list(matches.values()),
        )
        for day, queue, place, won, agents in teams.values():
            if len(set(agents)) == 5:
                db.execute(
                    "INSERT INTO comp_days VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO UPDATE"
                    " SET games = games + 1, wins = wins + excluded.wins",
                    (day, queue, place, ",".join(sorted(agents)), won),
                )
        for _, place, queue, _, started, atk, rounds, sites in sides:
            day = int(started) // 86400
            db.execute(
                "INSERT INTO side_days VALUES (?, ?, ?, 1, ?, ?) ON CONFLICT DO UPDATE"
                " SET matches = matches + 1, atk = atk + excluded.atk, rounds = rounds + excluded.rounds",
                (day, queue, place, atk, rounds),
            )
            try:
                planted = as_dict(json.loads(sites or "{}"))
            except ValueError:
                planted = {}
            for site, counted in planted.items():
                if isinstance(counted, list) and len(counted) == 2:
                    db.execute(
                        "INSERT INTO site_days VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE"
                        " SET planted = planted + excluded.planted, taken = taken + excluded.taken",
                        (day, queue, place, str(site), to_int(counted[0]), to_int(counted[1])),
                    )

    def build_rollups(self) -> None:
        """日ごとの表を、今ある試合から 1 度だけ作る（この表の無かった版から上がったとき。裏のスレッドで）。
        作り終わるまでのページは試合 1 件ずつの表を数える。書き込みは自分の接続でまとめて 1 回
        （その間の試合はロック待ちで入らない: 数字はおまけ）。"""
        with self._lock:
            self._connect()
            if self._rolled:
                return
        db = sqlite3.connect(self.path, timeout=60)
        try:
            db.execute("BEGIN IMMEDIATE")
            for table in ("pick_days", "match_days", "comp_days", "side_days", "site_days"):
                db.execute(f"DELETE FROM {table}")
            db.execute(
                "INSERT INTO pick_days SELECT started / 86400, queue, tier, COALESCE(map, ''), agent, COUNT(*),"
                " SUM(won) FROM picks GROUP BY 1, 2, 3, 4, 5"
            )
            db.execute(
                "INSERT INTO match_days SELECT day, queue, tier, place, COUNT(*) FROM (SELECT started / 86400 AS day,"
                " queue, tier, COALESCE(map, '') AS place FROM picks GROUP BY match) GROUP BY 1, 2, 3, 4"
            )
            comps = db.execute(
                "SELECT started / 86400, queue, COALESCE(map, ''), group_concat(agent, ','), MAX(won) FROM picks"
                " GROUP BY match, team HAVING COUNT(*) = 5"
            )
            while batch := comps.fetchmany(2000):
                db.executemany(
                    "INSERT INTO comp_days VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO UPDATE"
                    " SET games = games + 1, wins = wins + excluded.wins",
                    [
                        (day, queue, place, ",".join(sorted(str(joined).split(","))), won or 0)
                        for day, queue, place, joined, won in batch
                    ],
                )
            db.execute(
                "INSERT INTO side_days SELECT started / 86400, queue, map, COUNT(*), SUM(atk), SUM(rounds) FROM sides"
                " GROUP BY 1, 2, 3"
            )
            db.execute(
                "INSERT INTO site_days SELECT sides.started / 86400, sides.queue, sides.map, part.key,"
                " SUM(CAST(json_extract(part.value, '$[0]') AS INTEGER)),"
                " SUM(CAST(json_extract(part.value, '$[1]') AS INTEGER))"
                " FROM sides, json_each(CASE WHEN json_valid(sides.sites) AND json_type(sides.sites) = 'object'"
                " THEN sides.sites ELSE '{}' END) AS part"
                " WHERE part.type = 'array' AND json_array_length(part.value) = 2 GROUP BY 1, 2, 3, 4"
            )
            db.execute(f"PRAGMA user_version = {ROLLED}")
            with self._lock:  # 作り終えた瞬間から、入る試合は seen() が足す
                db.commit()
                self._rolled = True
                self._summary.clear()
        except sqlite3.Error:
            db.rollback()
        finally:
            db.close()

    def _since_day(self) -> int:
        return int(self.clock() - WINDOW_DAYS * 86400) // 86400

    def _agents(self, queue: str, band_name: str, map_id: str) -> dict:
        if not self._rolled:
            return self._raw_agents(queue, band_name, map_id)
        where, params = "queue = ? AND day >= ?", [queue, self._since_day()]
        if band_name:
            bounds = next(((low, high) for name, low, high in BANDS if name == band_name), None)
            if bounds is None:
                return {"matches": 0, "agents": [], "maps": {}}
            where += " AND tier BETWEEN ? AND ?"
            params += bounds
        by_map = dict(
            self._select(f"SELECT map, SUM(matches) FROM match_days WHERE {where} GROUP BY map", tuple(params))
        )
        maps = {place: count for place, count in by_map.items() if place}
        if map_id:
            where += " AND map = ?"
            params.append(map_id)
            matches = by_map.get(map_id, 0)
        else:
            matches = sum(by_map.values())
        listed = [
            {
                "agent": agent,
                "picks": picks,
                "wins": wins,
                "pick": round(100 * picks / (2 * matches), 1) if matches else 0.0,
                "win": round(100 * wins / picks, 1) if picks else 0.0,
            }
            for agent, picks, wins in self._select(
                f"SELECT agent, SUM(picks), SUM(wins) FROM pick_days WHERE {where} GROUP BY agent", tuple(params)
            )
        ]
        listed.sort(key=lambda item: (-item["picks"], item["agent"]))
        return {"matches": matches, "agents": listed, "maps": maps}

    def _maps(self, queue: str) -> dict:
        if not self._rolled:
            return self._raw_maps(queue)
        params = (queue, self._since_day())
        maps: dict[str, dict] = {}
        for map_id, count, won, played in self._select(
            "SELECT map, SUM(matches), SUM(atk), SUM(rounds) FROM side_days WHERE queue = ? AND day >= ? GROUP BY map",
            params,
        ):
            maps[map_id] = {"matches": count, "atk": [won, played], "sites": {}}
        for map_id, site, planted, taken in self._select(
            "SELECT map, site, SUM(planted), SUM(taken) FROM site_days WHERE queue = ? AND day >= ? GROUP BY map, site",
            params,
        ):
            if map_id in maps:
                maps[map_id]["sites"][site] = [planted, taken]
        return {"matches": sum(item["matches"] for item in maps.values()), "maps": maps}

    def _comps(self, queue: str, map_id: str, agent: str) -> dict:
        if not self._rolled:
            return self._raw_comps(queue, map_id, agent)
        where, params = "queue = ? AND day >= ?", [queue, self._since_day()]
        if map_id:
            where += " AND map = ?"
            params.append(map_id)
        full = 0
        listed = []
        for joined, games, wins in self._select(
            f"SELECT comp, SUM(games), SUM(wins) FROM comp_days WHERE {where} GROUP BY comp", tuple(params)
        ):
            full += games
            agents = joined.split(",")
            if games >= COMPS_MIN and (not agent or agent in agents):
                listed.append({"agents": agents, "games": games, "wins": wins, "win": round(100 * wins / games, 1)})
        listed.sort(key=lambda item: (-item["games"], -item["win"], item["agents"]))
        return {"teams": full, "comps": listed[:COMPS_SHOWN]}

    def _agent(self, uuid: str, queue: str) -> dict:
        if not self._rolled:
            return self._raw_agent(uuid, queue)
        params = (queue, self._since_day())
        where = "queue = ? AND day >= ?"
        by_map: dict[str, int] = {}
        by_band: dict[str, int] = {}
        for place, tier, count in self._select(
            f"SELECT map, tier, SUM(matches) FROM match_days WHERE {where} GROUP BY map, tier", params
        ):
            by_map[place] = by_map.get(place, 0) + count
            named = band(tier or 0) if queue == "competitive" else ""
            if named:
                by_band[named] = by_band.get(named, 0) + count
        found: dict = {"matches": sum(by_map.values()), "picks": 0, "wins": 0, "maps": {}, "bands": {}}
        for place, tier, picks, wins in self._select(
            f"SELECT map, tier, SUM(picks), SUM(wins) FROM pick_days WHERE {where} AND agent = ? GROUP BY map, tier",
            (*params, uuid),
        ):
            found["picks"] += picks
            found["wins"] += wins
            named = band(tier or 0) if queue == "competitive" else ""
            for part, name, seen in (("maps", place, by_map), ("bands", named, by_band)):
                if name:
                    counted = found[part].setdefault(name, [0, 0, seen.get(name, 0)])
                    counted[0] += picks
                    counted[1] += wins
        return found

    # -- 見たもの ---------------------------------------------------------------------------------------

    def _ask(self, kind: str, params: dict):
        """PC アプリ用のサイト自身の数字（``shared``: サイトへの聞き方。サイト自身では None）
        : サイトは一日中試合を見ていて、アプリ自身のファイルには持ち主が開いたものしか無い。 10 分持つ。
        サイトが答えなければ None（5 分後に聞き直す）で、アプリ自身の数字を出す。"""
        if self.shared is None:
            return None
        key = (kind, tuple(sorted(params.items())))
        now = self.clock()
        kept = self._shared.get(key)
        if kept and now < kept[0]:
            return kept[1]
        try:
            found = _shaped(kind, self.shared(kind, params))
        except Exception:  # 途中で何が起きても: アプリ自身の数字
            found = None
        if len(self._shared) > 200:
            self._shared.clear()
        self._shared[key] = (now + (600 if found is not None else 300), found)
        return found

    def seen(self, matches: list, puuid: str = "") -> int:
        """試合を残す（``puuid`` がその人のものならプレイヤーの一覧として、試合の間の待ちも）。新しかった数を返す。"""
        facts = [found for match in matches or [] if isinstance(match, dict) for found in [_facts(match)] if found]
        if not facts:
            return 0
        gaps = []
        if puuid:
            ordered = sorted(facts, key=lambda item: item["started"])
            for before, after in itertools.pairwise(ordered):
                wait = after["started"] - (before["started"] + before["length"])
                if before["length"] and GAP_MIN <= wait <= GAP_MAX and before["queue"] == after["queue"]:
                    gaps.append(
                        (
                            before["id"],
                            after["id"],
                            after["region"],
                            after["queue"],
                            after["tier"],
                            after["started"],
                            wait,
                        )
                    )
        self._remember(matches)
        picks = [row for match in matches or [] if isinstance(match, dict) for row in _picks(match)]
        lines = [row for match in matches or [] if isinstance(match, dict) for row in _lines(match)]
        sides = [found for match in matches or [] if isinstance(match, dict) for found in [_sides(match)] if found]
        rows = [(f["id"], f["region"], f["cluster"], f["queue"], f["started"], f["length"], f["tier"]) for f in facts]
        try:
            with self._lock:
                db = self._connect()
                before = db.total_changes
                db.executemany("INSERT OR IGNORE INTO matches VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
                new = db.total_changes - before
                db.executemany("INSERT OR IGNORE INTO gaps VALUES (?, ?, ?, ?, ?, ?, ?)", gaps)
                # 本当に入った行だけを日ごとの表に足す（同じ試合を何度見ても 1 回）
                picked = [row for row in picks if db.execute(PUT_PICK, row).rowcount]
                # 一覧で先に見た試合（ラウンド無し）を、あとでラウンドつきで読んだときも入る
                sided = [row for row in sides if db.execute(PUT_SIDE, row).rowcount]
                if self._rolled:
                    self._roll(db, picked, sided)
                db.executemany("INSERT OR IGNORE INTO lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", lines)
                self._prune(db)
                db.commit()
        except (sqlite3.Error, OverflowError):  # OverflowError: SQLite の整数に入らない数（壊れた答え）
            return 0  # 数字はおまけ: ディスクがいっぱい・ロック中でもページを壊さない
        if new or sided:
            self._changed()
        return new

    def _remember(self, matches: list) -> None:
        for match in matches or []:
            region = str(as_dict(as_dict(match).get("metadata")).get("region") or "").lower()
            for player in as_list(as_dict(match).get("players")):
                if not isinstance(player, dict) or not player.get("puuid"):
                    continue
                self.candidates.append((region, str(player["puuid"]), _tier(player)))
        del self.candidates[:-CANDIDATES]

    def _prune(self, db: sqlite3.Connection) -> None:
        now = self.clock()
        if now - self._pruned < 3600:
            return
        self._pruned = now
        oldest = int(now - KEEP_DAYS * 86400)
        db.execute("DELETE FROM matches WHERE started < ?", (oldest,))
        db.execute("DELETE FROM gaps WHERE at < ?", (oldest,))
        db.execute("DELETE FROM picks WHERE started < ?", (oldest,))
        db.execute("DELETE FROM lines WHERE started < ?", (oldest,))
        db.execute("DELETE FROM sides WHERE started < ?", (oldest,))
        for table in ("pick_days", "match_days", "comp_days", "side_days", "site_days"):
            db.execute(f"DELETE FROM {table} WHERE day < ?", (oldest // 86400,))

    # -- ページに出すもの -------------------------------------------------------------------------------

    def _summarised(self, key: tuple, compute: Callable[[], dict], seconds: float = SUMMARY_SECONDS) -> dict:
        """数分持つ集計。古くなったら裏のスレッド 1 つが計算し直し、その間は前の数字で答える（集計は VM で
        数十秒かかり、要求の中でしていたので /maps や /servers が 60 秒で切れていた: 2026-12-01）。まだ 1 度も
        無ければ計算を待つ（同じ集計を同時に何本も計算しない）。"""
        kept = self._summary.get(key)
        age = self.clock() - kept[0] if kept else None
        if kept and 0 <= age < seconds:
            return kept[1]
        with self._lock:
            building = self._building.setdefault(key, threading.Lock())
        if kept:
            if building.acquire(blocking=False):

                def again() -> None:
                    try:
                        self._store(key, compute)
                    finally:
                        building.release()

                threading.Thread(target=again, name="activity-summary", daemon=True).start()
            return kept[1]
        with building:
            kept = self._summary.get(key)
            if kept:  # 待つ間にほかのスレッドが計算した
                return kept[1]
            return self._store(key, compute)

    def _store(self, key: tuple, compute: Callable[[], dict]) -> dict:
        took = time.monotonic()
        found = compute()
        took = time.monotonic() - took
        if len(self._summary) >= SUMMARIES and key not in self._summary:
            del self._summary[min(self._summary, key=lambda item: self._summary[item][0])]
        self._summary[key] = (self.clock(), found, took)
        return found

    def _changed(self) -> None:
        """新しい試合が入った: すぐ計算できる集計（試合の少ないうち）は捨てて次に数え直す。重いものは期限まで
        そのまま（試合が入るたびに数え直すと、数分ごとに数十秒の集計が走る）。"""
        for key, kept in list(self._summary.items()):
            if kept[2] < CHEAP_SECONDS:
                self._summary.pop(key, None)

    def servers(self, region: str, offset_hours: float = 9) -> dict:
        """リージョンの直近 WINDOW_DAYS
        日の ``{"servers": [{"name", "matches", "hours": [24 個の割合], "now": 割合, "level", "peak", "quiet", "tier"}], "waits": [{"queue", "band", "seconds", "samples"}], "lengths": [{"queue", "seconds", "samples"}], "matches",
        "hour_now"}``。時間は訪問者の時刻（UTC から ``offset_hours``）。試合が ENOUGH 未満のサーバーは level "few" で、
        ピークも静かな時間も無し。数分持つ。"""
        shared = self._ask("servers", {"region": region, "offset": offset_hours})
        if shared is not None:
            return shared
        found = dict(self._summarised(("servers", region, offset_hours), lambda: self._servers(region, offset_hours)))
        # 今の時間だけは毎回（数字は数分前のまま）
        hour_now = int(((self.clock() / 3600) + offset_hours) % 24)
        found["hour_now"] = hour_now
        found["servers"] = [server | _level(server, hour_now) for server in found["servers"]]
        return found

    def _servers(self, region: str, offset_hours: float) -> dict:
        since = int(self.clock() - WINDOW_DAYS * 86400)
        by_server: dict[str, dict] = {}
        # 時間ごとの数は SQLite で数える（試合を 1 行ずつ Python に読まない）
        for cluster, hour, count, tiers, tiered in self._select(
            "SELECT cluster, CAST(started / 3600.0 + ? AS INTEGER) % 24 AS hour, COUNT(*),"
            " SUM(CASE WHEN tier THEN tier ELSE 0 END), SUM(CASE WHEN tier THEN 1 ELSE 0 END)"
            " FROM matches WHERE region = ? AND started >= ? AND cluster != '' GROUP BY cluster, hour",
            (offset_hours, region, since),
        ):
            item = by_server.setdefault(cluster, {"counts": [0] * 24, "tiers": 0, "tiered": 0})
            item["counts"][int(hour) % 24] += count
            item["tiers"] += tiers or 0
            item["tiered"] += tiered or 0
        servers = []
        for name, item in by_server.items():
            total = sum(item["counts"])
            shares = [round(100 * count / total, 1) for count in item["counts"]]
            enough = total >= ENOUGH
            servers.append(
                {
                    "name": name,
                    "matches": total,
                    "hours": shares,
                    "enough": enough,
                    "peak": shares.index(max(shares)) if enough else None,
                    "quiet": quiet_hours(shares) if enough else None,
                    "tier": round(item["tiers"] / item["tiered"]) if item["tiered"] else 0,
                }
            )
        servers.sort(key=lambda server: -server["matches"])
        grouped: dict[tuple[str, str], list[int]] = {}
        for queue, tier, seconds in self._select(
            "SELECT queue, tier, seconds FROM gaps WHERE region = ? AND at >= ?", (region, since)
        ):
            grouped.setdefault((queue, ""), []).append(seconds)
            if queue == "competitive" and band(tier):
                grouped.setdefault((queue, band(tier)), []).append(seconds)
        listed = [
            {"queue": queue, "band": name, "seconds": round(statistics.median(values)), "samples": len(values)}
            for (queue, name), values in grouped.items()
            if len(values) >= FEW
        ]
        by_queue: dict[str, list[int]] = {}
        for queue, length in self._select(
            "SELECT queue, length FROM matches WHERE region = ? AND started >= ? AND length > 0", (region, since)
        ):
            by_queue.setdefault(queue, []).append(length)
        return {
            "servers": servers,
            "lengths": sorted(
                (
                    {"queue": queue, "seconds": round(statistics.median(values)), "samples": len(values)}
                    for queue, values in by_queue.items()
                    if len(values) >= FEW
                ),
                key=lambda item: -item["samples"],
            ),
            "waits": sorted(
                listed,
                key=lambda item: (-sum(i["samples"] for i in listed if i["queue"] == item["queue"]), item["band"]),
            ),
            "matches": sum(server["matches"] for server in servers),
        }

    def agents(self, queue: str = "competitive", band_name: str = "", map_id: str = "") -> dict:
        """直近 WINDOW_DAYS 日に見た試合での各エージェントのピック率とチームの勝率:
        ``{"matches", "agents": [{"agent", "picks", "wins", "pick"（チームに対する %）, "win"（%）
        }], "maps": {map: 試合数}}``（ピックの多い順）。キュー、ランク帯（BANDS の名前）、マップで絞る。数分持つ。"""
        shared = self._ask("agents", {"queue": queue, "band": band_name, "map": map_id})
        if shared is not None:
            return shared
        return self._summarised(("agents", queue, band_name, map_id), lambda: self._agents(queue, band_name, map_id))

    def _raw_agents(self, queue: str, band_name: str, map_id: str) -> dict:
        where, params = "queue = ? AND started >= ?", [queue, int(self.clock() - WINDOW_DAYS * 86400)]
        if band_name:
            bounds = next(((low, high) for name, low, high in BANDS if name == band_name), None)
            if bounds is None:
                return {"matches": 0, "agents": [], "maps": {}}
            where += " AND tier BETWEEN ? AND ?"
            params += bounds
        # 試合はどれも 1 つのマップなので、マップごとの試合数の和が試合数
        by_map = {
            place: count
            for place, count in self._select(
                f"SELECT map, COUNT(DISTINCT match) FROM picks WHERE {where} GROUP BY map", tuple(params)
            )
        }
        maps = {place: count for place, count in by_map.items() if place}
        if map_id:
            where += " AND map = ?"
            params.append(map_id)
            matches = by_map.get(map_id, 0)
        else:
            matches = sum(by_map.values())
        counts = list(
            self._select(f"SELECT agent, COUNT(*), SUM(won) FROM picks WHERE {where} GROUP BY agent", tuple(params))
        )
        listed = [
            {
                "agent": agent,
                "picks": picks,
                "wins": wins or 0,
                "pick": round(100 * picks / (2 * matches), 1) if matches else 0.0,
                "win": round(100 * (wins or 0) / picks, 1) if picks else 0.0,
            }
            for agent, picks, wins in counts
        ]
        listed.sort(key=lambda item: (-item["picks"], item["agent"]))
        return {"matches": matches, "agents": listed, "maps": maps}

    def _select(self, query: str, params: tuple):
        """読むだけの問い合わせの行を 1 行ずつ（読めなければそこまで: 数字はおまけ）。大きな集計の読みは
        1 つずつ、書き込みとは別の接続で（_reading）。最後まで読むこと。"""
        with self._reading:
            try:
                if self._reader is None:
                    with self._lock:
                        self._connect()  # 表を作る
                    self._reader = sqlite3.connect(self.path, check_same_thread=False)
                yield from self._reader.execute(query, params)
            except sqlite3.Error:
                return

    def maps(self, queue: str = "competitive") -> dict:
        """直近 WINDOW_DAYS 日のマップごとの攻守とサイト（ラウンドまで読んだ試合から）: ``{"matches", "maps": {map:
        {"matches", "atk": [攻撃側が取ったラウンド, ラウンド], "sites": {"A": [設置, そのうち攻撃側が取った]}}}}``。"""
        shared = self._ask("maps", {"queue": queue})
        if shared is not None:
            return shared
        return self._summarised(("maps", queue), lambda: self._maps(queue))

    def _raw_maps(self, queue: str) -> dict:
        params = (queue, int(self.clock() - WINDOW_DAYS * 86400))
        maps: dict[str, dict] = {}
        for map_id, count, won, played in self._select(
            "SELECT map, COUNT(*), SUM(atk), SUM(rounds) FROM sides WHERE queue = ? AND started >= ? GROUP BY map",
            params,
        ):
            maps[map_id] = {"matches": count, "atk": [won or 0, played or 0], "sites": {}}
        # サイトの JSON も SQLite で足す（壊れた JSON・形の違うものは数えない）
        for map_id, site, planted, taken in self._select(
            "SELECT sides.map, part.key, SUM(CAST(json_extract(part.value, '$[0]') AS INTEGER)),"
            " SUM(CAST(json_extract(part.value, '$[1]') AS INTEGER))"
            " FROM sides, json_each(CASE WHEN json_valid(sides.sites) AND json_type(sides.sites) = 'object'"
            " THEN sides.sites ELSE '{}' END) AS part"
            " WHERE sides.queue = ? AND sides.started >= ? AND part.type = 'array'"
            " AND json_array_length(part.value) = 2 GROUP BY sides.map, part.key",
            params,
        ):
            if map_id in maps:
                maps[map_id]["sites"][str(site)] = [planted or 0, taken or 0]
        return {"matches": sum(item["matches"] for item in maps.values()), "maps": maps}

    def comps(self, queue: str = "competitive", map_id: str = "", agent: str = "") -> dict:
        """直近 WINDOW_DAYS 日の 5 体の構成ごとの試合数と勝率: ``{"teams": 5 体がそろったチームの数, "comps":
        [{"agents": [uuid × 5、並べ替え済み], "games", "wins", "win"（%）}]}``（多い順に COMPS_SHOWN まで、
        COMPS_MIN 試合から）。マップと、構成に入っているエージェントで絞る。"""
        shared = self._ask("comps", {"queue": queue, "map": map_id, "agent": agent})
        if shared is not None:
            return shared
        return self._summarised(("comps", queue, map_id, agent), lambda: self._comps(queue, map_id, agent))

    def _raw_comps(self, queue: str, map_id: str, agent: str) -> dict:
        where, params = "queue = ? AND started >= ?", [queue, int(self.clock() - WINDOW_DAYS * 86400)]
        if map_id:
            where += " AND map = ?"
            params.append(map_id)
        counts: dict[tuple, list[int]] = {}
        full = 0
        # チームごとの 5 体は SQLite でまとめる（チームは試合の 2 倍、行はその 5 倍）。uuid に , は無い
        for joined, won in self._select(
            f"SELECT group_concat(agent, ','), MAX(won) FROM picks WHERE {where}"
            " GROUP BY match, team HAVING COUNT(*) = 5",
            tuple(params),
        ):
            agents = tuple(sorted(str(joined).split(",")))
            if len(set(agents)) != 5:
                continue
            full += 1
            if agent and agent not in agents:
                continue
            counted = counts.setdefault(agents, [0, 0])
            counted[0] += 1
            counted[1] += won or 0
        listed = [
            {"agents": list(agents), "games": games, "wins": wins, "win": round(100 * wins / games, 1)}
            for agents, (games, wins) in counts.items()
            if games >= COMPS_MIN
        ]
        listed.sort(key=lambda item: (-item["games"], -item["win"], item["agents"]))
        return {"teams": full, "comps": listed[:COMPS_SHOWN]}

    def agent(self, uuid: str, queue: str = "competitive") -> dict:
        """1 体のエージェントの直近 WINDOW_DAYS 日: ``{"matches"（全試合）, "picks", "wins", "maps": {map: [ピック, 勝ち,
        そのマップの試合]}, "bands": {帯: [ピック, 勝ち, その帯の試合]}}``。ピック率はピック ÷ (2 × 試合)。"""
        shared = self._ask("agent", {"queue": queue, "agent": uuid})
        if shared is not None:
            return shared
        return self._summarised(("agent", queue, uuid), lambda: self._agent(uuid, queue))

    def _raw_agent(self, uuid: str, queue: str) -> dict:
        params = (queue, int(self.clock() - WINDOW_DAYS * 86400))
        where = "queue = ? AND started >= ?"
        by_map = dict(self._select(f"SELECT map, COUNT(DISTINCT match) FROM picks WHERE {where} GROUP BY map", params))
        by_band: dict[str, int] = {}
        if queue == "competitive":
            named = " ".join(f"WHEN tier BETWEEN {low} AND {high} THEN '{name}'" for name, low, high in BANDS)
            for name, count in self._select(
                f"SELECT CASE {named} ELSE '' END AS named, COUNT(DISTINCT match) FROM picks WHERE {where}"
                " GROUP BY named",
                params,
            ):
                if name:
                    by_band[name] = count
        found: dict = {"matches": sum(by_map.values()), "picks": 0, "wins": 0, "maps": {}, "bands": {}}
        for place, tier, picks, wins in self._select(
            f"SELECT map, tier, COUNT(*), SUM(won) FROM picks WHERE {where} AND agent = ? GROUP BY map, tier",
            (*params, uuid),
        ):
            wins = wins or 0
            found["picks"] += picks
            found["wins"] += wins
            named = band(tier or 0) if queue == "competitive" else ""
            for part, name, seen in (("maps", place, by_map), ("bands", named, by_band)):
                if name:
                    counted = found[part].setdefault(name, [0, 0, seen.get(name, 0)])
                    counted[0] += picks
                    counted[1] += wins
        return found

    def ranks(self, region: str) -> dict:
        """リージョンの直近 WINDOW_DAYS 日のコンペティティブの成績（1 試合 1 人 1 件）
        が各ランクに何件あるか: ``{"lines", "tiers": {tier: 件数}}``。
        多く遊ぶ人ほど多く数えられる（見分けるためのプレイヤーを残さない）。10 分ごとに読み直す。"""
        shared = self._ask("ranks", {"region": region})
        if shared is not None:
            return shared
        return self._summarised(("ranks", region), lambda: self._ranks(region), 600)

    def _ranks(self, region: str) -> dict:
        query = (
            "SELECT lines.tier, COUNT(*) FROM lines JOIN matches ON matches.id = lines.match"
            " WHERE lines.queue = 'competitive' AND lines.started >= ? AND lines.tier > 2 AND matches.region = ?"
            " GROUP BY lines.tier"
        )
        rows = list(self._select(query, (int(self.clock() - WINDOW_DAYS * 86400), region)))
        return {"lines": sum(count for _, count in rows), "tiers": {int(tier): count for tier, count in rows}}

    def yardstick(self, tier: int) -> tuple[dict, int, str]:
        """直近 WINDOW_DAYS 日の ``tier`` のランク帯の成績。数値ごとに並べたもの（``{stat: [値]}``）、成績の数、
        帯の名前（全帯が物差しのときは ""。帯の成績が LINES_ENOUGH 未満のときなど）。
        全体で LINES_ENOUGH 未満なら何も無し（``{}, 0, ""``）。 10 分ごとに読み直す。"""
        shared = self._ask("yardstick", {"tier": int(tier)})
        if shared is not None:
            return shared
        name = band(tier)
        own = self._sticks(name) if name else ({}, 0)
        if own[1] >= LINES_ENOUGH:
            return own[0], own[1], name
        every = self._sticks("")
        return (every[0], every[1], "") if every[1] >= LINES_ENOUGH else ({}, 0, "")

    def _sticks(self, name: str) -> tuple[dict, int]:
        """ランク帯 ``name``（"" は全帯）の物差し。古くなったら裏のスレッド 1 つが読み直し、その間は前の物差しで
        答える（キャッシュが切れた瞬間に全スレッドが 50 万件を読み、サイト全体が止まっていた。読み直しを要求の
        中でしても、その 1 人が VM で 30 秒待つ）。まだ 1 度も読んでいなければ読み終わるまで待つ。"""
        kept = self._yardsticks
        if kept is None:
            with self._sticks_building:
                if self._yardsticks is None:  # 待つ間にほかのスレッドが読んでいなければ
                    self._yardsticks = (self.clock(), self._read_sticks())
            kept = self._yardsticks
        elif self._sticks_due(kept[0]):
            self.warm()
        return kept[1].get(name, ({}, 0)) if kept else ({}, 0)

    def warm(self) -> None:
        """物差しを裏のスレッドで読む（まだ無いか古いとき。読んでいる最中なら何もしない）。サイトの起動時にも呼ぶ。
        日ごとの表がまだ無ければ（前の版のファイル）、それも 1 度だけ裏で作る。"""
        if not self._rollups_started:
            self._rollups_started = True
            threading.Thread(target=self.build_rollups, name="activity-rollups", daemon=True).start()
        kept = self._yardsticks
        if (kept is not None and not self._sticks_due(kept[0])) or not self._sticks_building.acquire(blocking=False):
            return

        def read() -> None:
            try:
                if self._yardsticks is kept:
                    self._yardsticks = (self.clock(), self._read_sticks())
            finally:
                self._sticks_building.release()

        self._sticks_reader = threading.Thread(target=read, name="yardsticks", daemon=True)
        self._sticks_reader.start()

    def _sticks_due(self, read_at: float) -> bool:
        age = self.clock() - read_at
        return age >= STICK_SECONDS or age < 0

    def _read_sticks(self) -> dict[str, tuple[dict, int]]:
        """直近 WINDOW_DAYS 日の成績から、全帯と各ランク帯の物差しを作る: 数値ごとに SQLite で並べて流し読み、
        STICK_POINTS 点に等間隔に間引いた値だけを残す（メモリは件数によらない。数値ごとにロックを手放す）。"""
        since = int(self.clock() - WINDOW_DAYS * 86400)
        bands = {tier: name for name, low, high in BANDS for tier in range(low, high + 1)}
        last = STICK_POINTS - 1
        found: dict[str, tuple[dict, int]] = {}
        try:
            # +started: 索引で 50 万行を飛び飛びに読むより、表を順に読むほうがずっと速い
            rows = list(
                self._select(
                    f"SELECT tier, COUNT(*), {', '.join(f'COUNT({stat})' for stat in LINE_STATS)}"
                    " FROM lines WHERE +started >= ? GROUP BY tier",
                    (since,),
                )
            )
            totals: dict[str, list[int]] = {}
            for tier, *counts in rows:
                for key in {"", bands.get(tier, "")}:
                    sums = totals.setdefault(key, [0] * len(counts))
                    for index, value in enumerate(counts):
                        sums[index] += value
            sticks: dict[str, dict] = {key: {} for key in totals}
            for index, stat in enumerate(LINE_STATS, start=1):
                # 帯ごとに [これまでの数, 件数 - 1, 次に残す順番 k, 残した値]
                state = {key: [0, sums[index] - 1, 0, []] for key, sums in totals.items() if sums[index]}
                # 数値ごとに読みを手放す（その間にほかの集計が読める）。数えた後に入った成績は数えない
                for tier, value in self._select(
                    f"SELECT tier, {stat} FROM lines WHERE +started >= ? AND {stat} IS NOT NULL ORDER BY {stat}",
                    (since,),
                ):
                    for key in ("", bands.get(tier, "")) if tier in bands else ("",):
                        seen = state.get(key)
                        if seen is None or seen[0] > seen[1]:
                            continue
                        # 件数が STICK_POINTS 以下なら全部、多ければ k*(n-1)//last 番目だけ
                        if seen[1] < STICK_POINTS or seen[0] == seen[2] * seen[1] // last:
                            seen[3].append(float(value))
                            seen[2] += 1
                        seen[0] += 1
                for key, seen in state.items():
                    sticks[key][stat] = seen[3]
        except sqlite3.Error:
            return found
        return {key: (sticks[key], sums[0]) for key, sums in totals.items()}

    def close(self) -> None:
        with self._reading:
            if self._reader is not None:
                self._reader.close()
                self._reader = None
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def count(self) -> int:
        try:
            with self._lock:
                return self._connect().execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        except sqlite3.Error:
            return 0


class Collector:
    """専用のスレッドで COLLECT_SECONDS ごとに 1 人ずつ見る（モジュールの説明を参照）。"""

    def __init__(self, activity: Activity, henrik, seconds: float = COLLECT_SECONDS, riot=None, maps=None):
        self.activity, self.henrik, self.seconds = activity, henrik, seconds
        #: ゲーム自身の記録用の、持ち主の Riot アカウント（riot.Riot）とマップの索引（呼び出せるもの）
        self.riot, self.maps = riot, maps
        #: ゲーム自身の記録から読んだ試合。もう読まない
        self.read: set[str] = set()
        self._started = False
        self._lock = threading.Lock()
        self.looked: set[str] = set()
        #: リージョンごとに見たプレイヤーの数
        self.regions: dict[str, int] = {}

    def start(self) -> None:
        with self._lock:
            if self._started or not self.seconds:
                return
            self._started = True
        threading.Thread(target=self._run, name="activity", daemon=True).start()

    def _run(self) -> None:
        while True:
            time.sleep(self.seconds)
            try:
                self.once()
            except Exception:  # 失敗した回は次にまた試す
                pass

    def _riot(self) -> int | None:
        """ゲーム自身の記録（PD の試合履歴と試合詳細、持ち主の連携アカウント）
        からの 1 人のプレイヤーの最新の試合: 持ち主が会ったことのない人のまるごとの試合を、
        HenrikDev のキーも予算も使わずに。持ち主自身のリージョンだけ（記録はリージョンごと）。最初は持ち主、
        次に読んだ試合のプレイヤー。名前は読まない（pdmatch）。 None: 今回は無し（アカウントが無い、
        リージョンに新しい人がいない、 Riot が断った）なので、今までどおり HenrikDev に聞く。"""
        if self.riot is None or self.maps is None:
            return None
        try:
            status = self.riot.status()
            region = status["shard"]
            if not status["linked"] or status["signed_out"] or region not in REGIONS:
                return None
            fresh = [item for item in self.activity.candidates if item[0] == region and item[1] not in self.looked]
            puuid = random.choice(fresh)[1] if fresh else self.riot.me()
            if not puuid or puuid in self.looked:
                return None
            self.looked.add(puuid)
            self.regions[region] = self.regions.get(region, 0) + 1
            new = [item["id"] for item in self.riot.history(region, puuid)["matches"] if item["id"] not in self.read]
            matches = []
            for match_id in new[:RIOT_MATCHES]:
                self.read.add(match_id)
                raw = pdmatch.to_v4(self.riot.match_details(region, match_id), region, self.maps())
                if raw and raw["metadata"].get("is_completed", True):
                    matches.append(slim_match(raw))
        except RiotError:
            return None
        if len(self.read) > 5000:
            self.read.clear()
        return self.activity.seen(matches, puuid)

    def pick(self) -> tuple[str, str] | None:
        """まだ見ていないプレイヤー: これまで一番少ないリージョン、次にランク帯から。"""
        fresh = [item for item in self.activity.candidates if item[1] not in self.looked and item[0]]
        if not fresh:
            return None
        bands: dict[str, int] = {}
        for _, puuid, tier in self.activity.candidates:
            if puuid in self.looked:
                bands[band(tier)] = bands.get(band(tier), 0) + 1
        fresh.sort(key=lambda item: (self.regions.get(item[0], 0), bands.get(band(item[2]), 0), random.random()))
        region, puuid, _ = fresh[0]
        return region, puuid

    def once(self) -> int:
        """1 人のプレイヤーの最新の試合を数字に入れる。新しかった試合数を返す。時々（と、見る人がいなくなったとき）
        一番見ていないリージョンのランキングから 1 人選び、どのリージョンも埋まるようにする。"""
        own = self._riot()
        if own is not None:
            return own
        if not self.henrik.key():
            return 0
        chosen = self.pick()
        if chosen is None or random.random() < 0.1:
            region = min(REGIONS, key=lambda key: (self.regions.get(key, 0), random.random()))
            board = self.henrik.leaderboard(region)
            players = [item for item in board.get("players") or [] if item.get("puuid") and not item.get("hidden")]
            if players:
                chosen = (region, random.choice(players)["puuid"])
        if chosen is None:
            return 0
        region, puuid = chosen
        self.looked.add(puuid)
        self.regions[region] = self.regions.get(region, 0) + 1
        if len(self.looked) > 20 * CANDIDATES:
            self.looked.clear()
        return self.activity.seen(self.henrik.matches_by_puuid(region, puuid), puuid)
