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

コレクターは裏でさらに何人かを見る（数分に 1 人。だれを見るかは walk.py）ので、数字は訪問者だけに頼らない。ページと同じ
HenrikDev のキーと予算を使い、キーが無ければ止まる。次に見る人の候補の ID だけは、見るまで残す（walks の表）。"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import pickle
import random
import sqlite3
import statistics
import threading
import time
import zlib
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from operator import itemgetter
from pathlib import Path

from valtracker import pdmatch, spread, stats, walk
from valtracker.henrik import HenrikError, slim_match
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
#: 物差しとランク分布を持つ秒数: 14 日分の並びは半日では動かないが、作り直すと成績の表をまるごと読む
STICK_SECONDS = 12 * 3600
#: まだ分布を出せない間は、「いま N 人分の試合を読みました」のためにこの秒数だけ持つ（表がまだ小さく、数えるのは一瞬）。
COUNT_SECONDS = 600
#: ランク分布が数える日数と、出すのに必要な、コレクターが読んだ人の数（全リージョンで / そのリージョンで）。真ん中のランクの
#: 「上位 X%」が偶然で動く幅は、2,500 人（2 日ほど）で 6 ポイント、1 万人（7 日）で 3 ポイントほど
RANK_DAYS = 28
WALKED = 2500
RANKS_ENOUGH = 100
#: 1 つのリージョンで読む人はまだ少ないので、ほかのリージョンで読んだ人もこの人数分まで足して見る。
BORROWED = 2500
#: コレクター: 次の回までの秒数（0: 止める）、1 人から読むコンペティティブの試合の数、1 回に HenrikDev から読む人の数。
COLLECT_SECONDS = 240
READ_MATCHES = 2
READ_PEOPLE = 3
#: 構成（5 体の組み合わせ）を出す数と、出すのに要る試合数（1 試合の偶然を「構成」にしない）。
COMPS_SHOWN = 10
COMPS_MIN = 2
#: 集計（エージェント・構成・マップ・サーバー）を持つ秒数
SUMMARY_SECONDS = 3600
#: 起動時に集計を作っておく地域（言語の既定: ja・zh-TW→ap、ko→kr、en-GB→eu）
WARM_REGIONS = ("ap", "kr", "eu")
#: サイト: 試合がまだ少なく、作るのに CPU を QUICK_SECONDS 秒も使わない集計だけは、新しい試合が入れば FRESH_SECONDS 秒で
#: 作り直す。どの集計もそうしていたら、4 分ごとに入る試合のたびに作り直し、VM のディスクの読みの 8 割を占めた（2026-12-25）
FRESH_SECONDS = 60
QUICK_SECONDS = 0.01
#: 構成の 5 体を並べてつなぐ式（3.44 からは並べ方を書ける。それより前は並べた副問い合わせの順のまま）。
ORDERED_AGENTS = (
    "group_concat(agent, ' ' ORDER BY agent)" if sqlite3.sqlite_version_info >= (3, 44) else "group_concat(agent, ' ')"
)
#: 持ち主のリージョンの道（walk.py）は、どのランク帯も同じくらい見る: エージェントなどのランク帯別の数字の多くはここから
EVENLY = walk.evenly(BANDS)
#: 帯 -> そこにいる人のおおよその割合（ランク分布が出せるまでの代わり。_shares）
TYPICAL_BANDS = {name: sum(walk.TYPICAL[tier] for tier in range(low, high + 1)) for name, low, high in BANDS}
#: 「全ランク」の数字での 1 試合の重みの上限（_weights）: 試合の少ない帯の偶然で、全体の数字を動かさない
HEAVIEST = 5.0
#: ランク帯の名前を出す SQL の式（band() と同じ。tier から）。
BAND_SQL = (
    "CASE "
    + " ".join(f"WHEN tier BETWEEN {low} AND {high} THEN '{name}'" for name, low, high in BANDS)
    + " ELSE '' END"
)
#: 日ごとの表がそろった印（facts の rolled。日の番号よりずっと大きい）。
ROLLED = 10**9


def _unix(value) -> int:
    try:
        return int(datetime.fromisoformat(str(value)).timestamp())
    except TypeError, ValueError:
        return 0


def _percent(part: float, whole: float) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


def _rates(picks: float, wins: float, games: float) -> dict:
    """エージェントのピック率（1 試合に 2 チーム）と勝率（%）。"""
    return {"pick": _percent(picks, 2 * games), "win": _percent(wins, picks)}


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


#: Riot のサーバーの一覧（サポートの「Server Select」、2026-06）: リージョン -> サーバー（HenrikDev の ``cluster``）。
#: 北米・中南米・ブラジルの試合を HenrikDev は全部 "na" と書く（Riot のデータベースが 1 つ）ので、2 つのページが
#: いつも空だった（2026-12-26）。一覧に無いサーバーの試合は HenrikDev の言うとおりに数える。
SERVERS = {
    "ap": ("Hong Kong", "Tokyo", "Singapore", "Sydney", "Mumbai", "Manila"),
    "kr": ("Seoul",),
    "eu": ("Frankfurt", "Paris", "Stockholm", "Istanbul", "London", "Warsaw", "Madrid", "Bahrain", "Cape Town"),
    "na": (
        "US West (Oregon)",
        "US West (N. California)",
        "US East (N. Virginia)",
        "US Central (Texas)",
        "US Central (Illinois)",
        "US Central (Georgia)",
    ),
    "latam": ("Santiago", "Mexico City", "Miami"),
    "br": ("Sao Paulo",),
}
HOMES = {name: region for region, names in SERVERS.items() for name in names}


def _facts(match: dict) -> dict | None:
    """（小さくした）試合から行に残すもの: 開始かサーバーの無いものは None。"""
    metadata = as_dict(match.get("metadata"))
    cluster = str(metadata.get("cluster") or "")
    started = _unix(metadata.get("started_at"))
    match_id = str(metadata.get("match_id") or "")
    if not started or not match_id:
        return None
    tiers = [tier for player in match.get("players") or [] if isinstance(player, dict) and (tier := _tier(player)) > 2]
    return {
        "id": match_id,
        "region": HOMES.get(cluster) or str(metadata.get("region") or "").lower(),
        "cluster": cluster,
        "queue": stats.queue_id(metadata),
        "started": started,
        "length": to_int(metadata.get("game_length_in_ms")) // 1000,
        "tier": round(sum(tiers) / len(tiers)) if tiers else 0,
    }


def _ranked(matches: list, region: str, puuid: str) -> list[tuple[int, str, int, list]]:
    """``puuid`` の人の、そのリージョンのコンペティティブの新しい試合 2 つまで: ``(開始, ID, その人のランク, ほかの人たち
    [puuid, ランク])``、新しい順。ランクの決まっていない人は除く。"""
    found = []
    for match in matches:
        facts = _facts(match)
        if not facts or facts["queue"] != "competitive" or facts["region"] != region:
            continue
        tiers = {
            str(player["puuid"]): _tier(player)
            for player in as_list(match.get("players"))
            if isinstance(player, dict) and player.get("puuid")
        }
        own = tiers.pop(puuid, 0)
        others = [[other, tier] for other, tier in tiers.items() if tier in walk.TYPICAL]
        if own in walk.TYPICAL and others:
            found.append((facts["started"], facts["id"], own, others))
    return sorted(found, key=itemgetter(0), reverse=True)[:READ_MATCHES]


def _match_id(match: dict) -> str:
    return str(as_dict(match.get("metadata")).get("match_id") or "")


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
        return {"lines": int(answer.get("lines") or 0), "tiers": {int(tier): float(n) for tier, n in tiers.items()}}
    wanted = {
        "agents": ("matches", "agents", "maps"),
        "servers": ("servers", "waits", "lengths", "matches"),
        "maps": ("matches", "maps"),
        "comps": ("teams", "comps"),
        "agent": ("matches", "picks", "wins", "maps", "bands"),
    }[kind]
    return answer if all(name in answer for name in wanted) else None


def _thinned(counts: Counter) -> list[float]:
    """値ごとの件数から、並べた値。STICK_POINTS 点より多ければ、等間隔に間引いて残す。"""
    values, total = sorted(counts), counts.total()
    if total <= STICK_POINTS:
        return [value for value in values for _ in range(counts[value])]
    ends = list(itertools.accumulate(counts[value] for value in values))
    last = STICK_POINTS - 1
    return [values[bisect_right(ends, point * (total - 1) // last)] for point in range(STICK_POINTS)]


class Activity:
    def __init__(self, folder: Path, clock=time.time):
        #: PC アプリ: サイトの数字の聞き方 (kind, params) -> JSON（_ask）。サイトでは None
        self.shared: Callable[[str, dict], dict | None] | None = None
        self._shared: dict = {}
        self.path = Path(folder) / "activity.sqlite"
        self.clock = clock
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        #: 集計: key -> (作った時刻, そのときの _version（None: 新しい試合が入っても作り直さない）, 集計)。_summarize
        self._summary: dict[tuple, tuple[float, int | None, dict]] = {}
        #: 新しい試合が入るたびに 1 増える（集計が古いかどうか）
        self._version = 0
        #: サイト: 古い集計は裏のスレッドが作り直す（その間は前の数字）。False（テスト・PC アプリ）はその場で作る
        self.behind = False
        #: 集計を作るのは 1 つずつ
        self._building = threading.Lock()
        self._waiting: dict[tuple, Callable[[], dict]] = {}
        self._waiting_lock = threading.Lock()
        self._rebuilder: threading.Thread | None = None
        #: 日ごとの表の数え直し（サイトで 1 度だけ。終わっても持ったまま）
        self._backfilling = threading.Lock()
        #: 大きな集計の読み（物差し・エージェント・構成・マップ）は 1 つずつ、別の接続で流し読む: 同時に何本も
        #: 50 万行を読むとメモリが足りず、書き込み（_lock）を待たせるとページが止まる（2026-11-29）
        self._reading = threading.RLock()
        self._reader: sqlite3.Connection | None = None
        self._pruned = 0.0
        self._pruning = threading.Lock()
        #: 入れ終えた試合（ID -> ラウンドつきだったか）と、その間の待ち（(前の ID, 後の ID)）。メモリだけ（seen）
        self._done: dict = {}
        #: 集計をディスクに残す: 再起動（更新のたび）のあと、最初の訪問者が集計の作り直し（VM で /maps
        #: 123 秒、2026-12-07）を待たず、前の数字ですぐ答えて裏で作り直す
        self.saved_path = Path(folder) / "summaries.pickle"
        #: 集計を作るコード（このファイル）の印: 変わったら、残した集計は形が違うかもしれないので使わない
        self._code = 0
        self._saving = threading.Lock()
        self._load_saved()

    def _load_saved(self) -> None:
        try:
            self._code = zlib.crc32(Path(__file__).read_bytes())
            with open(self.saved_path, "rb") as file:
                code, saved = pickle.load(file)  # noqa: S301 - このサーバー自身が instance/ に書いたもの
            if code == self._code:
                # 版を -1 に: 試合の数の版はプロセスごとに 0 から数えるので、すぐ作れる集計は必ず 1 度作り直す
                self._summary = {
                    key: (float(made), None if version is None else -1, found)
                    for key, (made, version, found) in saved.items()
                }
        except (
            OSError,
            pickle.PickleError,
            EOFError,
            AttributeError,
            ImportError,
            IndexError,
            KeyError,
            TypeError,
            ValueError,
        ):
            return

    def save_summaries(self) -> None:
        """今の集計を書く（書き終えてから入れ替える）。裏のスレッドから。"""
        if not self.behind:
            return
        temporary = self.saved_path.with_suffix(f".{threading.get_ident()}.tmp")  # 2 つのスレッドが同時に書いても
        try:
            with self._saving, open(temporary, "wb") as file:
                pickle.dump((self._code, dict(self._summary)), file, protocol=pickle.HIGHEST_PROTOCOL)
            with self._saving:
                os.replace(temporary, self.saved_path)
        except (OSError, pickle.PickleError, TypeError, AttributeError) as error:
            with contextlib.suppress(OSError):
                temporary.unlink()
            print(f"VAL Tracker: 集計を保存できませんでした: {error!r}", flush=True)

    def _connect(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, check_same_thread=False)
            # WAL: 大きな集計を読んでいる間も試合を書ける（読む側と書く側が互いを待たない）
            self._db.execute("PRAGMA journal_mode=WAL")
            # WAL なら NORMAL でも壊れない（電源が落ちたときに最後の数件が消えるだけ）: 試合を書くたびの fsync を
            # やめる（VM のディスクは遅く、IO 待ちが 10% あった。2026-12-14）
            self._db.execute("PRAGMA synchronous=NORMAL")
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
                    queue TEXT, day INTEGER, agent TEXT, map TEXT, band TEXT, picks INTEGER, wins INTEGER,
                    PRIMARY KEY (queue, day, agent, map, band));
                CREATE TABLE IF NOT EXISTS game_days (
                    queue TEXT, day INTEGER, map TEXT, band TEXT, games INTEGER,
                    PRIMARY KEY (queue, day, map, band));
                CREATE TABLE IF NOT EXISTS comp_days (
                    queue TEXT, day INTEGER, map TEXT, comp TEXT, games INTEGER, wins INTEGER,
                    PRIMARY KEY (queue, day, map, comp));
                DROP TABLE IF EXISTS met_days;
                CREATE TABLE IF NOT EXISTS walks (region TEXT PRIMARY KEY, state TEXT);
                CREATE TABLE IF NOT EXISTS walk_pairs (
                    region TEXT, day INTEGER, via INTEGER, tier INTEGER, met REAL,
                    PRIMARY KEY (region, day, via, tier));
                CREATE TABLE IF NOT EXISTS walk_people (
                    region TEXT, day INTEGER, tier INTEGER, people INTEGER, weight REAL, rest REAL,
                    PRIMARY KEY (region, day, tier));
                CREATE TABLE IF NOT EXISTS facts (key TEXT PRIMARY KEY, value INTEGER);
                """
            )
            if not self._db.execute("SELECT 1 FROM facts WHERE key = 'homes'").fetchone():
                self._rehome(self._db)
        return self._db

    @staticmethod
    def _rehome(db: sqlite3.Connection) -> None:
        """SERVERS ができる前に残した行のリージョンを、サーバーで付け直す（1 度だけ）。"""
        db.executemany(
            "UPDATE matches SET region = ? WHERE cluster = ? AND region != ?",
            [(region, name, region) for name, region in HOMES.items()],
        )
        db.execute(
            "UPDATE gaps SET region = (SELECT region FROM matches WHERE id = gaps.after)"
            " WHERE after IN (SELECT id FROM matches)"
        )
        db.execute("INSERT OR REPLACE INTO facts VALUES ('homes', 1)")
        db.commit()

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
        """試合を残す（``puuid`` がその人のものならプレイヤーの一覧として、試合の間の待ちも）。新しかった数を返す。
        入れ終えた試合は数えない: 同じ 15 試合の一覧は、その人のページを開くたびに来る。"""
        matches = [match for match in matches or [] if isinstance(match, dict)]
        facts = [found for match in matches for found in [_facts(match)] if found]
        gaps = []
        if puuid:
            ordered = sorted(facts, key=lambda item: item["started"])
            for before, after in itertools.pairwise(ordered):
                wait = after["started"] - (before["started"] + before["length"])
                if (
                    before["length"]
                    and GAP_MIN <= wait <= GAP_MAX
                    and before["queue"] == after["queue"]
                    and (before["id"], after["id"]) not in self._done
                ):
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
        matches = [match for match in matches if self._done.get(_match_id(match), -1) < bool(match.get("digest"))]
        ids = {_match_id(match) for match in matches}
        facts = [found for found in facts if found["id"] in ids]
        if not facts and not gaps:
            if self.behind:
                self._prune_later()
            return 0
        picks = [row for match in matches for row in _picks(match)]
        lines = [row for match in matches for row in _lines(match)]
        sides = [found for match in matches for found in [_sides(match)] if found]
        rows = [(f["id"], f["region"], f["cluster"], f["queue"], f["started"], f["length"], f["tier"]) for f in facts]
        try:
            with self._lock:
                db = self._connect()
                # 同じ試合を別の人からまた見つけても、数えるのは 1 度だけ
                new = sum(
                    db.execute("INSERT OR IGNORE INTO matches VALUES (?, ?, ?, ?, ?, ?, ?)", row).rowcount
                    for row in rows
                )
                db.executemany("INSERT OR IGNORE INTO gaps VALUES (?, ?, ?, ?, ?, ?, ?)", gaps)
                fresh = []
                for row in picks:
                    if db.execute("INSERT OR IGNORE INTO picks VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row).rowcount:
                        fresh.append(row)
                self._roll(db, fresh)
                # 一覧で先に見た試合（ラウンド無し）を、あとでラウンドつきで読んだときも入る
                counted = db.total_changes
                db.executemany("INSERT OR IGNORE INTO sides VALUES (?, ?, ?, ?, ?, ?, ?, ?)", sides)
                sided = db.total_changes != counted
                db.executemany("INSERT OR IGNORE INTO lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", lines)
                if not self.behind:
                    self._prune(db)
                db.commit()
        except sqlite3.Error, OverflowError:  # OverflowError: SQLite の整数に入らない数（壊れた答え）
            return 0  # 数字はおまけ: ディスクがいっぱい・ロック中でもページを壊さない
        if new or sided:
            self._version += 1
        if len(self._done) > 50000:
            self._done.clear()
        self._done |= {_match_id(match): bool(match.get("digest")) for match in matches}
        self._done |= {gap[:2]: True for gap in gaps}
        if self.behind:
            self._prune_later()
        return new

    def _prune_later(self) -> None:
        """サイト: 古い行を消すのは裏で（試合ページを開いた人の要求の中で 1 秒以上かかっていた。2026-12-14）。"""
        if self.clock() - self._pruned < 3600 or not self._pruning.acquire(blocking=False):
            return

        def prune() -> None:
            try:
                with self._lock:
                    db = self._connect()
                    self._prune(db)
                    db.commit()
            except sqlite3.Error as error:
                print(f"VAL Tracker: 古い試合の数字を消せませんでした: {error!r}", flush=True)
            finally:
                self._pruning.release()

        threading.Thread(target=prune, name="prune", daemon=True).start()

    # -- コレクターの道（walk.py）とランク分布のもと --------------------------------------------------------

    def walk_of(self, region: str, pulls: dict[int, float]) -> walk.Walk:
        """リージョンの道の続き（無ければ歩き始め）。再起動（更新のたび）をまたぐ。"""
        try:
            with self._lock:
                row = self._connect().execute("SELECT state FROM walks WHERE region = ?", (region,)).fetchone()
        except sqlite3.Error:
            row = None
        return walk.Walk.load(pulls, row[0] if row else "")

    def walked(self, region: str, way: walk.Walk, puuid: str, matches: list, starts: list[int]) -> bool:
        """道（``way``）が ``puuid`` の人に着き、その人の試合を読んだ: その人のランクと、試合にいた人のランクを数えに入れ、
        道の続きを残す。``starts``: その人の最近のコンペティティブの開始時刻（どのくらいの間隔で遊ぶか）。
        コンペティティブの試合が無ければ、その人を候補から外して False。"""
        games = _ranked(matches, region, puuid)
        weight = way.arrive(games[0][2], [[game, others] for _, game, _, others in games]) if games else 0.0
        if not games:
            way.drop(puuid)
        now = int(self.clock())
        starts = [at for at in starts if 0 < at <= now] or [started for started, *_ in games]
        met: Counter = Counter()
        for _, _, own, others in games if weight else ():
            for _, tier in others:
                met[own, tier] += weight / len(games) / len(others)
        try:
            with self._lock:
                db = self._connect()
                db.execute("INSERT OR REPLACE INTO walks VALUES (?, ?)", (region, way.dump()))
                if weight:
                    rest = min(KEEP_DAYS, (now - min(starts)) / 86400 / len(starts))
                    db.execute(
                        "INSERT INTO walk_people VALUES (?, ?, ?, 1, ?, ?) ON CONFLICT (region, day, tier) DO UPDATE"
                        " SET people = people + 1, weight = weight + excluded.weight, rest = rest + excluded.rest",
                        (region, now // 86400, way.tier, weight, weight * rest),
                    )
                    db.executemany(
                        "INSERT INTO walk_pairs VALUES (?, ?, ?, ?, ?) ON CONFLICT (region, day, via, tier)"
                        " DO UPDATE SET met = met + excluded.met",
                        [(region, now // 86400, *pair, count) for pair, count in met.items()],
                    )
                db.commit()
        except sqlite3.Error:
            return False
        return bool(games)

    # -- 日ごとの集計表（エージェント・構成のページはこれを読む）-------------------------------------------
    # 14 日分のピック（50 万行）を数え直すと、VM では 1 キューに 100〜300 秒かかった（2026-12-01）。新しい行を入れるときに
    # 日ごとの小さな表（pick_days・game_days・comp_days）に足しておき、ページはその数千行だけを読む。

    def _rolled_to(self, db: sqlite3.Connection) -> int:
        """この日（UTC の日の番号）より前は日ごとの表に入っている。ROLLED なら全部。"""
        found = db.execute("SELECT value FROM facts WHERE key = 'rolled'").fetchone()
        return int(found[0]) if found else 0

    def _roll(self, db: sqlite3.Connection, rows: list[tuple]) -> None:
        """新しく入ったピックの行（``_lock`` の中で）を日ごとの表に足す。まだ数え直していない日の行は、
        数え直し（_backfill）が数えるので足さない。"""
        if not rows:
            return
        rolled = self._rolled_to(db)
        rows = [row for row in rows if row[7] // 86400 < rolled]
        cells: dict[tuple, list[int]] = {}
        games: dict[tuple, set] = {}
        teams: dict[tuple, list] = {}
        for match, team, agent, won, queue, tier, place, started in rows:
            day = started // 86400
            counted = cells.setdefault((queue, day, agent, place or "", band(tier)), [0, 0])
            counted[0] += 1
            counted[1] += won
            games.setdefault((queue, day, place or "", band(tier)), set()).add(match)
            teams.setdefault((match, team), [queue, day, place or "", won, []])[4].append(agent)
        db.executemany(
            "INSERT INTO pick_days VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (queue, day, agent, map, band)"
            " DO UPDATE SET picks = picks + excluded.picks, wins = wins + excluded.wins",
            [(*key, picks, wins) for key, (picks, wins) in cells.items()],
        )
        db.executemany(
            "INSERT INTO game_days VALUES (?, ?, ?, ?, ?) ON CONFLICT (queue, day, map, band)"
            " DO UPDATE SET games = games + excluded.games",
            [(*key, len(seen)) for key, seen in games.items()],
        )
        comps: dict[tuple, list[int]] = {}
        for queue, day, place, won, agents in teams.values():
            if len(agents) == 5:
                counted = comps.setdefault((queue, day, place, " ".join(sorted(agents))), [0, 0])
                counted[0] += 1
                counted[1] += won
        db.executemany(
            "INSERT INTO comp_days VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (queue, day, map, comp)"
            " DO UPDATE SET games = games + excluded.games, wins = wins + excluded.wins",
            [(*key, games_, wins) for key, (games_, wins) in comps.items()],
        )

    def rolled(self) -> bool:
        """日ごとの表がそろっているか（そろうまでは、ページはピックの行を直接数える）。"""
        try:
            with self._lock:
                return self._rolled_to(self._connect()) >= ROLLED
        except sqlite3.Error:
            return False

    def backfill(self) -> None:
        """日ごとの表を、今あるピックの行から 1 日ずつ作る（最初の 1 回だけ。1 日ごとに書き込みのロックを手放す）。
        その日を数え終えるまで、その日の新しい行は _roll が足さない（二重に数えない）。"""
        while True:
            with self._lock:
                db = self._connect()
                rolled = self._rolled_to(db)
                today = int(self.clock()) // 86400
                if rolled >= ROLLED:
                    return
                if rolled == 0:  # 初めて: ピックの残る一番古い日から
                    first = db.execute("SELECT MIN(started) FROM picks").fetchone()[0]
                    rolled = int(first) // 86400 if first else today
                if rolled > today:
                    db.execute("INSERT OR REPLACE INTO facts VALUES ('rolled', ?)", (ROLLED,))
                    db.commit()
                    return
                start, end = rolled * 86400, (rolled + 1) * 86400
                for table in ("pick_days", "game_days", "comp_days"):
                    db.execute(f"DELETE FROM {table} WHERE day = ?", (rolled,))
                db.execute(
                    f"INSERT INTO pick_days SELECT queue, ?, agent, map, {BAND_SQL} AS named, COUNT(*), SUM(won)"
                    " FROM picks WHERE started >= ? AND started < ? GROUP BY queue, agent, map, named",
                    (rolled, start, end),
                )
                db.execute(
                    f"INSERT INTO game_days SELECT queue, ?, map, {BAND_SQL} AS named, COUNT(DISTINCT match)"
                    " FROM picks WHERE started >= ? AND started < ? GROUP BY queue, map, named",
                    (rolled, start, end),
                )
                db.execute(
                    f"INSERT INTO comp_days SELECT queue, ?, map, comp, COUNT(*), SUM(won) FROM"
                    f" (SELECT queue, map, {ORDERED_AGENTS} AS comp, MAX(won) AS won FROM"
                    " (SELECT match, team, agent, won, map, queue FROM picks WHERE started >= ? AND started < ?"
                    " ORDER BY match, team, agent) GROUP BY match, team HAVING COUNT(*) = 5) GROUP BY queue, map, comp",
                    (rolled, start, end),
                )
                db.execute("INSERT OR REPLACE INTO facts VALUES ('rolled', ?)", (rolled + 1,))
                db.commit()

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
        for table in ("pick_days", "game_days", "comp_days", "walk_pairs", "walk_people"):
            db.execute(f"DELETE FROM {table} WHERE day < ?", (oldest // 86400,))

    # -- ページに出すもの -------------------------------------------------------------------------------

    def _select(self, query: str, params: tuple | dict):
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

    def _summarize(self, key: tuple, build: Callable[[], dict], seconds: float = SUMMARY_SECONDS) -> dict:
        """しばらく持つ集計。無ければ作る（同じものを何人も同時に作らない: 作るのは 1 つずつ）。古ければ
        サイトでは裏のスレッドが作り直し、その間は前の数字で答える（試合が入るたびに捨てて作り直していたので、
        エージェントのページは 1 枚ごとに 50 万行を読み、VM では 1 分待っても開かなかった。2026-12-01）。"""
        kept = self._summary.get(key)
        if kept is not None and not self._due(kept, seconds):
            return kept[2]
        if kept is not None and self.behind:
            self._rebuild_later(key, build)
            return kept[2]
        with self._building:
            kept = self._summary.get(key)
            if kept is None or self._due(kept, seconds):
                kept = self._build(key, build)
        return kept[2]

    def ready(self, key: tuple) -> bool:
        """この集計（_summarize のキー）で今すぐ答えられるか。サイトでは作り終わるまで False（起動直後）、テストでは
        その場で作るのでいつも True。待たせられないトップページ（home.py）用。"""
        return not self.behind or key in self._summary

    def sticks_ready(self) -> bool:
        """物差し（yardstick）で今すぐ答えられるか。まだなら裏で読み始める。"""
        if self.ready(("sticks",)):
            return True
        self.warm()
        return False

    def _due(self, kept: tuple, seconds: float) -> bool:
        age = self.clock() - kept[0]
        if age >= seconds or age < 0:
            return True
        # 新しい試合が入った: テストと PC アプリはすぐ、サイトは少し待ってから、すぐ作れるものだけ
        return kept[1] not in (None, self._version) and (not self.behind or age >= FRESH_SECONDS)

    def _build(self, key: tuple, build: Callable[[], dict]) -> tuple:
        """``_building`` を持って呼ぶ。"""
        version, began = self._version, time.thread_time()
        found = build()
        if self.behind and time.thread_time() - began > QUICK_SECONDS:
            version = None
        kept = self._summary[key] = (self.clock(), version, found)
        return kept

    def _rebuild_later(self, key: tuple, build: Callable[[], dict]) -> None:
        with self._waiting_lock:
            if key in self._waiting:
                return
            self._waiting[key] = build
            if self._rebuilder is not None and self._rebuilder.is_alive():
                return
            self._rebuilder = threading.Thread(target=self._rebuild, name="summaries", daemon=True)
            self._rebuilder.start()

    def _rebuild(self) -> None:
        while True:
            with self._waiting_lock:
                done = not self._waiting
                if done:
                    self._rebuilder = None
            if done:
                self.save_summaries()  # 作り直しが一段落: 次の再起動のために
                return
            with self._waiting_lock:
                if not self._waiting:
                    continue
                key, build = next(iter(self._waiting.items()))
            try:
                with self._building:
                    self._build(key, build)
            except Exception as error:  # 1 つの集計が壊れても、ほかの集計と前の数字は残す
                print(f"VAL Tracker: 集計 {key[0]} を作り直せませんでした: {error!r}", flush=True)
            finally:
                with self._waiting_lock:
                    self._waiting.pop(key, None)

    def wait_rebuilt(self, timeout: float = 10) -> None:
        """裏の作り直しが終わるまで待つ（テスト用）。"""
        thread = self._rebuilder
        if thread is not None:
            thread.join(timeout)

    def servers(self, region: str, offset_hours: float = 9) -> dict:
        """リージョンの直近 WINDOW_DAYS
        日の ``{"servers": [{"name", "matches", "hours": [24 個の割合], "now": 割合, "level", "peak", "quiet", "tier"}], "waits": [{"queue", "band", "seconds", "samples"}], "lengths": [{"queue", "seconds", "samples"}], "matches",
        "hour_now"}``。時間は訪問者の時刻（UTC から ``offset_hours``、15 分単位）。試合が ENOUGH 未満のサーバーは
        level "few" で、ピークも静かな時間も無し。持っている間も「いま」は動く（15 分ごとに数えてあり、時刻にずらすだけ）。"""
        shared = self._ask("servers", {"region": region, "offset": offset_hours})
        if shared is not None:
            return shared
        found = self._summarize(("servers", region), lambda: self._read_servers(region))
        shift = round(offset_hours * 4)
        now = self.clock()
        hour_now = int((now / 3600 + shift / 4) % 24)
        servers = []
        for name, (quarters, tier, total) in found["clusters"].items():
            counts = [0] * 24
            for slot, count in enumerate(quarters):
                counts[((slot + shift) // 4) % 24] += count
            shares = [round(100 * count / total, 1) for count in counts]
            # サーバーの平均の 1 時間（試合の 100/24 %）と比べた今の時間
            level = shares[hour_now] / (100 / 24)
            enough = total >= ENOUGH
            servers.append(
                {
                    "name": name,
                    "matches": total,
                    "hours": shares,
                    "now": shares[hour_now],
                    "level": ("busy" if level >= 1.3 else "quiet" if level <= 0.7 else "usual") if enough else "few",
                    "peak": shares.index(max(shares)) if enough else None,
                    "quiet": quiet_hours(shares) if enough else None,
                    "tier": tier,
                }
            )
        servers.sort(key=lambda server: -server["matches"])
        return {
            "servers": servers,
            "lengths": found["lengths"],
            "waits": found["waits"],
            "matches": found["matches"],
            "hour_now": hour_now,
        }

    def _read_servers(self, region: str) -> dict:
        """サーバーごとの UTC の 15 分（96 個）ごとの試合数・平均ランク・試合数、待ちと長さの中央値。"""
        since = int(self.clock() - WINDOW_DAYS * 86400)
        clusters: dict[str, tuple[list[int], int, int]] = {}
        for cluster, slot, count, tiers, ranked in self._select(
            "SELECT cluster, (started / 900) % 96, COUNT(*), SUM(tier), COUNT(NULLIF(tier, 0)) FROM matches"
            " WHERE region = ? AND +started >= ? AND cluster != '' GROUP BY cluster, 2",
            (region, since),
        ):
            quarters, tier_sum, ranked_sum = clusters.get(cluster, ([0] * 96, 0, 0))
            quarters[to_int(slot) % 96] += count
            clusters[cluster] = (quarters, tier_sum + to_int(tiers), ranked_sum + ranked)
        shaped = {
            name: (quarters, round(tiers / ranked) if ranked else 0, sum(quarters))
            for name, (quarters, tiers, ranked) in clusters.items()
        }
        grouped: dict[tuple[str, str], list[int]] = {}
        for queue, tier, seconds in self._select(
            "SELECT queue, tier, seconds FROM gaps WHERE region = ? AND at >= ? AND queue != ''", (region, since)
        ):
            queue = stats.SAME_QUEUES.get(queue, queue)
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
            "SELECT queue, length FROM matches WHERE region = ? AND +started >= ? AND length > 0 AND queue != ''",
            (region, since),
        ):
            by_queue.setdefault(stats.SAME_QUEUES.get(queue, queue), []).append(length)
        return {
            "clusters": shaped,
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
            "matches": sum(total for _, _, total in shaped.values()),
        }

    def _picked(self, queue: str) -> dict:
        """キューの直近 WINDOW_DAYS 日のピックをまとめたもの（エージェント・構成のページはどれもここから）:
        ``{"cells": {(agent, map, tier): [ピック, 勝ち]}, "games": {(map, tier): 試合数}, "comps": {map（"*" は
        全マップ）: {5 体の uuid（並べ替え済み）: [試合, 勝ち]}}（COMPS_MIN 試合から）, "teams": {map: 5 体の
        そろったチームの数}}``。数えるのは SQLite（行を Python に持ってこない）。"""
        return self._summarize(("picked", queue), lambda: self._read_picked(queue))

    def _read_picked(self, queue: str) -> dict:
        if self.rolled():
            return self._read_rolled(queue)
        return self._read_picks(queue)

    def _read_rolled(self, queue: str) -> dict:
        """_picked を日ごとの表から（直近 WINDOW_DAYS 日にかかる日の分）。"""
        day = int(self.clock() - WINDOW_DAYS * 86400) // 86400
        found: dict = {"cells": {}, "games": {}, "comps": {"*": {}}, "teams": {}}
        for agent, place, named, picks, wins in self._select(
            "SELECT agent, map, band, SUM(picks), SUM(wins) FROM pick_days WHERE queue = ? AND day >= ?"
            " GROUP BY agent, map, band",
            (queue, day),
        ):
            found["cells"][(agent, place or "", str(named or ""))] = [to_int(picks), to_int(wins)]
        for place, named, games in self._select(
            "SELECT map, band, SUM(games) FROM game_days WHERE queue = ? AND day >= ? GROUP BY map, band", (queue, day)
        ):
            key = (place or "", str(named or ""))
            found["games"][key] = found["games"].get(key, 0) + to_int(games)
        for place, comp, games, wins in self._select(
            f"SELECT '*', comp, SUM(games), SUM(wins) FROM comp_days WHERE queue = :queue AND day >= :day GROUP BY comp"
            f" HAVING SUM(games) >= {COMPS_MIN}"
            f" UNION ALL SELECT map, comp, SUM(games), SUM(wins) FROM comp_days WHERE queue = :queue AND day >= :day"
            f" GROUP BY map, comp HAVING SUM(games) >= {COMPS_MIN}"
            " UNION ALL SELECT map, NULL, SUM(games), 0 FROM comp_days WHERE queue = :queue AND day >= :day GROUP BY map",
            {"queue": queue, "day": day},
        ):
            self._count_comp(found, place, comp, to_int(games), to_int(wins))
        return found

    @staticmethod
    def _count_comp(found: dict, place, comp, games: int, wins: int) -> None:
        if comp is None:
            found["teams"][place or ""] = found["teams"].get(place or "", 0) + games
            return
        agents = tuple(sorted(str(comp).split(" ")))
        counted = found["comps"].setdefault(place if place == "*" else place or "", {}).setdefault(agents, [0, 0])
        counted[0] += games
        counted[1] += wins

    def _read_picks(self, queue: str) -> dict:
        """_picked をピックの行から直接（日ごとの表がそろうまで）。"""
        since = int(self.clock() - WINDOW_DAYS * 86400)
        found: dict = {"cells": {}, "games": {}, "comps": {"*": {}}, "teams": {}}
        for agent, place, tier, picks, wins in self._select(
            "SELECT agent, map, tier, COUNT(*), SUM(won) FROM picks WHERE queue = ? AND +started >= ?"
            " GROUP BY agent, map, tier",
            (queue, since),
        ):
            counted = found["cells"].setdefault((agent, place or "", band(to_int(tier))), [0, 0])
            counted[0] += picks
            counted[1] += to_int(wins)
        # 試合の map と tier はその試合のどの行でも同じ
        for place, tier, games in self._select(
            "SELECT map, tier, COUNT(DISTINCT match) FROM picks WHERE queue = ? AND +started >= ? GROUP BY map, tier",
            (queue, since),
        ):
            key = (place or "", band(to_int(tier)))
            found["games"][key] = found["games"].get(key, 0) + games
        for place, comp, games, wins in self._select(
            # 5 体のそろったチーム（並べた uuid）を 1 度だけ作り、全体・マップ別の構成と、マップ別のチーム数を数える
            f"WITH teams AS MATERIALIZED (SELECT map, {ORDERED_AGENTS} AS comp, MAX(won) AS won FROM"
            " (SELECT match, team, agent, won, map FROM picks WHERE queue = ? AND +started >= ?"
            " ORDER BY match, team, agent) GROUP BY match, team HAVING COUNT(*) = 5)"
            f" SELECT '*', comp, COUNT(*), SUM(won) FROM teams GROUP BY comp HAVING COUNT(*) >= {COMPS_MIN}"
            f" UNION ALL SELECT map, comp, COUNT(*), SUM(won) FROM teams GROUP BY map, comp"
            f" HAVING COUNT(*) >= {COMPS_MIN}"
            " UNION ALL SELECT map, NULL, COUNT(*), 0 FROM teams GROUP BY map",
            (queue, since),
        ):
            self._count_comp(found, place, comp, games, to_int(wins))
        return found

    def _shares(self) -> dict[str, float]:
        """帯 -> そこにいる人の割合: ランク分布（ranks）を全リージョンまとめたもの。まだ出せなければ、おおよその割合。"""
        kept = self._summary.get(("ranks",))
        people: Counter = Counter()
        for region in kept[2].values() if kept else ():
            for tier, count in as_dict(as_dict(region).get("tiers")).items():
                people[band(tier)] += count
        people.pop("", None)
        return dict(people) if people.total() else TYPICAL_BANDS

    def _weights(self, queue: str, seen: dict[str, int]) -> dict[str, float]:
        """「全ランク」の数字での、帯 -> その帯の 1 試合の重み（平均 1）。``seen``: 帯 -> 見た試合の数。

        読む試合は上のランクに寄る: 持ち主のリージョンの道はどの帯も同じくらい見て（EVENLY）、訪問者が調べる人も上のランクが
        多い。そのまま足すと、全体の 66% いるアイアン〜ゴールドの試合が 23% しか無く、ピック率が上のランクのものになった
        （クローヴ 68%。その帯だけなら 52%。2026-12-31）。帯ごとの試合が、そこにいる人の割合だけ数えられるようにする。"""
        if queue != "competitive":
            return {}
        shares = {name: share for name, share in self._shares().items() if seen.get(name)}
        every, people = sum(seen[name] for name in shares), sum(shares.values())
        return {name: min(HEAVIEST, share / people * every / seen[name]) for name, share in shares.items()}

    @staticmethod
    def _by_band(games: dict[tuple, int]) -> dict[str, int]:
        """_picked の games から、帯 -> 試合の数（全マップ）。"""
        seen: Counter = Counter()
        for (_, named), count in games.items():
            seen[named] += count
        return seen

    def agents(self, queue: str = "competitive", band_name: str = "", map_id: str = "") -> dict:
        """直近 WINDOW_DAYS 日に見た試合での各エージェントのピック率とチームの勝率:
        ``{"matches", "agents": [{"agent", "picks", "wins", "pick"（チームに対する %）, "win"（%）
        }], "maps": {map: 試合数}}``（ピック率の高い順）。キュー、ランク帯（BANDS の名前）、マップで絞る。
        率だけは帯の人数の割合に合わせる（_weights）。試合とピックの数は、見たまま。"""
        shared = self._ask("agents", {"queue": queue, "band": band_name, "map": map_id})
        if shared is not None:
            return shared
        found = self._picked(queue)
        weights = {} if band_name else self._weights(queue, self._by_band(found["games"]))
        maps: dict[str, int] = {}
        matches, heavy = 0, 0.0
        for (place, named), games in found["games"].items():
            if band_name and named != band_name:
                continue
            if place:
                maps[place] = maps.get(place, 0) + games
            if not map_id or place == map_id:
                matches += games
                heavy += games * weights.get(named, 1.0)
        counts: dict[str, list[float]] = {}
        for (agent, place, named), (picks, wins) in found["cells"].items():
            if (band_name and named != band_name) or (map_id and place != map_id):
                continue
            weight = weights.get(named, 1.0)
            counted = counts.setdefault(agent, [0, 0, 0.0, 0.0])
            for index, value in enumerate((picks, wins, picks * weight, wins * weight)):
                counted[index] += value
        listed = [
            {"agent": agent, "picks": picks, "wins": wins, **_rates(picked, won, heavy)}
            for agent, (picks, wins, picked, won) in counts.items()
        ]
        listed.sort(key=lambda item: (-item["pick"], -item["picks"], item["agent"]))
        return {"matches": matches, "agents": listed, "maps": maps}

    def maps(self, queue: str = "competitive") -> dict:
        """直近 WINDOW_DAYS 日のマップごとの攻守とサイト（ラウンドまで読んだ試合から）: ``{"matches", "maps": {map:
        {"matches", "atk": [攻撃側が取ったラウンド, ラウンド], "sites": {"A": [設置, そのうち攻撃側が取った]}}}}``。率はここから
        ではなく ``"shares": {"atk": 攻撃側の勝率, "sites": {"A": [設置の割合, 設置後の勝率]}}``（%。_weights で帯の人数の割合に
        合わせたもの）から。"""
        shared = self._ask("maps", {"queue": queue})
        if shared is not None:
            return shared
        return self._summarize(("maps", queue), lambda: self._read_maps(queue))

    def _read_maps(self, queue: str) -> dict:
        since = int(self.clock() - WINDOW_DAYS * 86400)
        rows = self._select(
            "SELECT map, tier, atk, rounds, sites FROM sides WHERE queue = ? AND +started >= ?", (queue, since)
        )
        by_band: dict[tuple, dict] = {}
        seen: Counter = Counter()
        for map_id, tier, won, played, sites in rows:
            named = band(to_int(tier))
            seen[named] += 1
            item = by_band.setdefault((map_id, named), {"matches": 0, "atk": [0, 0], "sites": {}})
            item["matches"] += 1
            item["atk"][0] += won
            item["atk"][1] += played
            try:
                planted = json.loads(sites or "{}")
            except ValueError:
                planted = {}
            for site, counted in as_dict(planted).items():
                if isinstance(counted, list) and len(counted) == 2:
                    total = item["sites"].setdefault(str(site), [0, 0])
                    total[0] += to_int(counted[0])
                    total[1] += to_int(counted[1])
        weights = self._weights(queue, seen)
        maps: dict[str, dict] = {}
        heavy: dict[str, dict] = {}
        for (map_id, named), item in by_band.items():
            for into, weight in ((maps, 1), (heavy, weights.get(named, 1.0))):
                whole = into.setdefault(map_id, {"matches": 0, "atk": [0, 0], "sites": {}})
                whole["matches"] += item["matches"] * weight
                for total, counted in [(whole["atk"], item["atk"])] + [
                    (whole["sites"].setdefault(site, [0, 0]), counted) for site, counted in item["sites"].items()
                ]:
                    total[0] += counted[0] * weight
                    total[1] += counted[1] * weight
        for map_id, whole in heavy.items():
            planted = sum(total[0] for total in whole["sites"].values())
            maps[map_id]["shares"] = {
                "atk": _percent(*whole["atk"]),
                "sites": {
                    site: [_percent(total[0], planted), _percent(total[1], total[0])]
                    for site, total in whole["sites"].items()
                },
            }
        return {"matches": seen.total(), "maps": maps}

    def comps(self, queue: str = "competitive", map_id: str = "", agent: str = "") -> dict:
        """直近 WINDOW_DAYS 日の 5 体の構成ごとの試合数と勝率: ``{"teams": 5 体がそろったチームの数, "comps":
        [{"agents": [uuid × 5、並べ替え済み], "games", "wins", "win"（%）}]}``（多い順に COMPS_SHOWN まで、
        COMPS_MIN 試合から）。マップと、構成に入っているエージェントで絞る。"""
        shared = self._ask("comps", {"queue": queue, "map": map_id, "agent": agent})
        if shared is not None:
            return shared
        found = self._picked(queue)
        teams = found["teams"].get(map_id, 0) if map_id else sum(found["teams"].values())
        listed = [
            {"agents": list(agents), "games": games, "wins": wins, "win": round(100 * wins / games, 1)}
            for agents, (games, wins) in found["comps"].get(map_id or "*", {}).items()
            if not agent or agent in agents
        ]
        listed.sort(key=lambda item: (-item["games"], -item["win"], item["agents"]))
        return {"teams": teams, "comps": listed[:COMPS_SHOWN]}

    def agent(self, uuid: str, queue: str = "competitive") -> dict:
        """1 体のエージェントの直近 WINDOW_DAYS 日: ``{"matches"（全試合）, "picks", "wins", "maps": {map: [ピック, 勝ち,
        そのマップの試合]}, "bands": {帯: [ピック, 勝ち, その帯の試合]}}``。帯のピック率はピック ÷ (2 × 試合)。全体とマップの率は
        ``"rates": {map（"" は全体）: {"pick", "win"}}``（%。帯の人数の割合に合わせたもの: _weights）。"""
        shared = self._ask("agent", {"queue": queue, "agent": uuid})
        if shared is not None:
            return shared
        picked = self._picked(queue)
        by_map: dict[str, int] = {}
        by_band: dict[str, int] = {}
        weights = self._weights(queue, self._by_band(picked["games"]))
        heavy: dict[str, list[float]] = {}  # マップ（"" は全体） -> 重みをかけた [ピック, 勝ち, 試合]
        found: dict = {"matches": 0, "picks": 0, "wins": 0, "maps": {}, "bands": {}}
        for (place, named), games in picked["games"].items():
            found["matches"] += games
            for part in {"", place}:
                heavy.setdefault(part, [0.0, 0.0, 0.0])[2] += games * weights.get(named, 1.0)
            named = named if queue == "competitive" else ""
            if place:
                by_map[place] = by_map.get(place, 0) + games
            if named:
                by_band[named] = by_band.get(named, 0) + games
        for (picked_agent, place, named), (picks, wins) in picked["cells"].items():
            if picked_agent != uuid:
                continue
            found["picks"] += picks
            found["wins"] += wins
            for part in {"", place}:
                counted = heavy.setdefault(part, [0.0, 0.0, 0.0])
                counted[0] += picks * weights.get(named, 1.0)
                counted[1] += wins * weights.get(named, 1.0)
            named = named if queue == "competitive" else ""
            for part, name in (("maps", place), ("bands", named)):
                if name:
                    counted = found[part].setdefault(name, [0, 0, 0])
                    counted[0] += picks
                    counted[1] += wins
        for part, seen in (("maps", by_map), ("bands", by_band)):
            for name, counted in found[part].items():
                counted[2] = seen.get(name, 0)
        found["rates"] = {
            place: _rates(*counted) for place, counted in heavy.items() if not place or place in found["maps"]
        }
        return found

    def ranks(self, region: str) -> dict:
        """リージョンのコンペティティブのランク分布: ``{"lines": 試合を読んだ人の数（直近 RANK_DAYS 日）,
        "tiers": {tier: そのうちの人数}}``。くじで選んだ人の試合からの推定（walk.py、spread.py）なので、tiers は小数になる。
        よく遊ぶ人もたまに遊ぶ人も 1 人。まだ出せなければ 0 と {} と、全リージョンで読んだ人の数 ``read``。"""
        shared = self._ask("ranks", {"region": region})
        if shared is not None:
            return shared
        kept = self._summary.get(("ranks",))
        waiting = kept is not None and not kept[2].keys() - {"read"}
        found = self._summarize(("ranks",), self._read_ranks, COUNT_SECONDS if waiting else STICK_SECONDS)
        return found.get(region) or {"lines": 0, "tiers": {}, "read": found.get("read", 0)}

    def _read_ranks(self) -> dict:
        """全リージョンの ranks。そのリージョンで読んだ人が少ないうちは、ほかのリージョンの人も BORROWED 人分まで足して見る。"""
        since = (int(self.clock()) // 86400 - RANK_DAYS,)
        met: dict[str, Counter] = {}
        for region, via, tier, count in self._select(
            "SELECT region, via, tier, SUM(met) FROM walk_pairs WHERE day > ? GROUP BY region, via, tier", since
        ):
            met.setdefault(region, Counter())[via, tier] = count
        read, rests = Counter(), {}
        for region, tier, people, weight, rest in self._select(
            "SELECT region, tier, SUM(people), SUM(weight), SUM(rest) FROM walk_people WHERE day > ? GROUP BY region, tier",
            since,
        ):
            read[region] += people
            before = rests.get(tier, (0.0, 0.0))
            rests[tier] = (before[0] + weight, before[1] + rest)
        found: dict = {"read": read.total()}
        if read.total() < WALKED:
            return found
        every: Counter = sum(met.values(), Counter())
        for region, own in met.items():
            others = read.total() - read[region]
            part = min(1.0, BORROWED / others) if others else 0.0
            pairs = {pair: own[pair] + part * (count - own[pair]) for pair, count in every.items()}
            shares = spread.people(spread.shares(pairs), rests)
            found[region] = {
                "lines": read[region],
                "tiers": {tier: read[region] * share for tier, share in shares.items()},
            }
        return found

    def yardstick(self, tier: int) -> tuple[dict, int, str]:
        """直近 WINDOW_DAYS 日の ``tier`` のランク帯の成績。数値ごとに並べたもの（``{stat: [値]}``）、成績の数、
        帯の名前（全帯が物差しのときは ""。帯の成績が LINES_ENOUGH 未満のときなど）。
        全体で LINES_ENOUGH 未満なら何も無し（``{}, 0, ""``）。"""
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
        """ランク帯 ``name``（"" は全帯）の物差し。サイトがまだ 1 度も読んでいなければ、今回は物差し無しで答える（保存した
        物差しも無い起動直後、戦績ページが 77 秒待った。2026-12-07）。"""
        if not self.sticks_ready():
            return {}, 0
        return self._summarize(("sticks",), self._read_sticks, STICK_SECONDS).get(name, ({}, 0))

    def warm(self) -> None:
        """サイト: よく開く集計のうち、まだ無いものを裏で作る（再起動のあと最初に開く人が、/maps で 18 秒、/servers で
        22 秒、戦績ページで 30 秒待っていた。2026-12-07）。日ごとの表の数え直しも、1 度だけ始める。"""
        if not self.behind:
            return
        if not self._backfilling.locked() and self._backfilling.acquire(blocking=False):

            def fill() -> None:
                try:
                    self.backfill()
                except sqlite3.Error as error:
                    print(f"VAL Tracker: 日ごとの集計表を作れませんでした: {error!r}", flush=True)
                    self._backfilling.release()  # 次の warm でもう一度

            threading.Thread(target=fill, name="backfill", daemon=True).start()
        for key, build in self._warm_list():
            if key not in self._summary:
                self._rebuild_later(key, build)

    def _warm_list(self) -> list[tuple[tuple, Callable[[], dict]]]:
        """起動時に裏で作る集計（エージェント・マップ・物差し・ランク分布・よく見られる地域のサーバー）。"""
        found: list[tuple[tuple, Callable[[], dict]]] = [
            (("picked", "competitive"), lambda: self._read_picked("competitive")),
            (("maps", "competitive"), lambda: self._read_maps("competitive")),
            (("sticks",), self._read_sticks),
            (("ranks",), self._read_ranks),
        ]
        for region in WARM_REGIONS:
            found.append((("servers", region), lambda region=region: self._read_servers(region)))
        return found

    def _read_sticks(self) -> dict[str, tuple[dict, int]]:
        """直近 WINDOW_DAYS 日の成績から、全帯（""）と各ランク帯の物差し ``{帯: ({stat: 間引いて並べた値}, 成績の数)}``。
        成績は 1 度だけ流し読み、数値ごとに（ランク, 値）の件数を数える（どの値も丸めてあり、メモリは件数によらない）。"""
        since = int(self.clock() - WINDOW_DAYS * 86400)
        counts: list[Counter] = [Counter() for _ in LINE_STATS]
        # +started: 索引で 50 万行を飛び飛びに読むより、表を順に読むほうがずっと速い
        rows = self._select(f"SELECT tier, {', '.join(LINE_STATS)} FROM lines WHERE +started >= ?", (since,))
        for some in itertools.batched(rows, 2000, strict=False):
            for index, counted in enumerate(counts, start=1):
                counted.update(map(itemgetter(0, index), some))
        lines: Counter = Counter()
        values: dict[str, dict[str, Counter]] = {}
        for stat, counted in zip(LINE_STATS, counts, strict=True):
            for (tier, value), count in counted.items():
                for name in {"", band(tier)}:
                    if stat == LINE_STATS[0]:
                        lines[name] += count
                    if value is not None:
                        values.setdefault(name, {}).setdefault(stat, Counter())[float(value)] += count
        return {
            name: ({stat: _thinned(found) for stat, found in values.get(name, {}).items()}, count)
            for name, count in lines.items()
        }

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
    """専用のスレッドで COLLECT_SECONDS ごとに、試合の中の道（walk.py）を 1 人ずつ進める。道はリージョンごと。"""

    def __init__(self, activity: Activity, henrik, seconds: float = COLLECT_SECONDS, riot=None, maps=None):
        self.activity, self.henrik, self.seconds = activity, henrik, seconds
        #: ゲーム自身の記録用の、持ち主の Riot アカウント（riot.Riot）とマップの索引（呼び出せるもの）
        self.riot, self.maps = riot, maps
        #: ゲーム自身の記録から読んだ、コンペティティブでない試合。もう読まない
        self.read: set[str] = set()
        self._started = False
        self._lock = threading.Lock()
        #: リージョンごとに見たプレイヤーの数
        self.regions: dict[str, int] = {}
        #: 持ち主から歩き始めてみたか（コンペティティブを遊んでいなければ、ランキングの人から）
        self._from_owner = False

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

    def once(self) -> int:
        """何人かの最新の試合を読む: 持ち主のリージョンの 1 人をゲーム自身の記録から（_riot）、ほかのリージョンの READ_PEOPLE 人を
        HenrikDev から（_henrik。読んだ人の少ないリージョンから）。新しかった試合数を返す。前は持ち主のリージョンだけを読み、
        ほかのリージョンのページがいつも空だった（2026-12-31）。HenrikDev の 2 人目からはランク分布にだけ数える: 成績の表を
        大きくすると、VM での集計が重くなる。"""
        home = self._home()
        own = self._step(home, self._riot) if home else None
        new = own or 0
        left = [region for region in REGIONS if region != home or own is None]
        for number in range(READ_PEOPLE if self.henrik.key() else 0):
            region = min(left, key=lambda key: (self.regions.get(key, 0), random.random()))
            found = self._step(region, self._henrik, kept=not number)
            if found is None:  # 断られた、答えが無い: 残りは次の回に
                break
            new += found
        return new

    def _home(self) -> str:
        """ゲーム自身の記録を読めるリージョン（持ち主の連携アカウントのもの。記録はリージョンごと）。無ければ ""。"""
        if self.riot is None or self.maps is None:
            return ""
        status = self.riot.status()
        usable = status["linked"] and not status["signed_out"] and status["shard"] in REGIONS
        return status["shard"] if usable else ""

    def _step(self, region: str, read: Callable[[str, str], tuple[list, list[int]] | None], kept: bool = True):
        """リージョンの道を 1 人進め、その人の試合を数字に入れる（``kept`` でなければ、ランク分布にだけ）。新しかった試合数、
        読めなかった（道はそのまま）なら None。"""
        way = self.activity.walk_of(region, EVENLY if read == self._riot else walk.GENTLE)
        puuid = way.pick() or self._first(region, read)
        if not puuid:
            return None
        self.regions[region] = self.regions.get(region, 0) + 1
        found = read(region, puuid)
        if found is None:
            return None
        matches, starts = found
        self.activity.walked(region, way, puuid, matches, starts)
        return self.activity.seen(matches, puuid) if kept else 0

    def _first(self, region: str, read) -> str:
        """歩き始めの人: ゲーム自身の記録なら持ち主、ほかはリージョンのランキングから。"""
        if read == self._riot and not self._from_owner:
            self._from_owner = True
            return self.riot.me()
        if not self.henrik.key():
            return ""
        players = as_list(self.henrik.leaderboard(region).get("players"))
        shown = [item["puuid"] for item in players if item.get("puuid") and not item.get("hidden")]
        return random.choice(shown) if shown else ""

    def _riot(self, region: str, puuid: str) -> tuple[list, list[int]] | None:
        """ゲーム自身の記録（PD の試合履歴と試合詳細、持ち主の連携アカウント）からの 1 人の最新の試合と、最近の
        コンペティティブの開始時刻: 持ち主が会ったことのない人のまるごとの試合を、HenrikDev のキーも予算も使わずに。
        名前は読まない（pdmatch）。None: Riot が断った。"""
        try:
            history = self.riot.history(region, puuid)["matches"]
            ranked = [item for item in history if item["queue"] == "competitive"]
            # ほかのキューの数字用に、コンペティティブでない試合も 1 つ
            others = [item for item in history if item not in ranked and item["id"] not in self.read][:1]
            self.read |= {item["id"] for item in others}
            matches = []
            for item in ranked[:READ_MATCHES] + others:
                raw = pdmatch.to_v4(self.riot.match_details(region, item["id"]), region, self.maps())
                if raw and raw["metadata"].get("is_completed", True):
                    matches.append(slim_match(raw))
        except RiotError:
            return None
        if len(self.read) > 5000:
            self.read.clear()
        return matches, [item["at"] for item in ranked]

    def _henrik(self, region: str, puuid: str) -> tuple[list, list[int]] | None:
        """HenrikDev からの 1 人の最新のコンペティティブの試合。その人の記録が無ければ、試合無し。"""
        try:
            return self.henrik.matches_by_puuid(region, puuid, READ_MATCHES, "competitive"), []
        except HenrikError as error:
            return ([], []) if error.kind == "notfound" else None
