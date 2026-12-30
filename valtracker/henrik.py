"""プレイヤーと試合を HenrikDev API（https://docs.henrikdev.xyz）から: どの Riot ID にも答える非公式 API。
キーは持ち主がダッシュボードで作る無料のもの（settings.py が持つ）。

Riot 自身の API は VALORANT の試合に答える前に本番審査が必要なので、こちらを使う。
キーの呼び出し回数は訪問者全員で分け合うので、答えはしばらく持ち（TTLCache）、呼び出しは 1 つの予算を分け合う（Budget）
。"""

from __future__ import annotations

import atexit
import contextlib
import json
import pickle
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from valtracker import answers, net, rounds, stats, store
from valtracker.cache import Budget, SplitCache, TTLCache
from valtracker.util import LAST_MOMENT, UUID, as_dict, as_list, to_int

BASE = "https://api.henrikdev.xyz"
PLATFORM = "pc"
#: 答えの種類ごとに持つ秒数。終わった試合は変わらない。
KEEP = {
    "account": 6 * 3600,
    "mmr": 300,
    "rr": 180,
    "matches": 180,
    "match": 7 * 24 * 3600,
    "leaderboard": 600,
    "status": 300,
    "featured": 1800,
    "news": 1800,
    "esports": 300,
    # HenrikDev が持つ、プレイヤーのそのモードの全試合（seasons.py）: そのページでだけ頼む
    "stored": 1800,
}
#: プレイヤーのシーズンを数えるモード（保存済み試合。デスマッチには数えるラウンドもチームも無い）。
STORED_MODES = ("competitive", "unrated", "swiftplay", "premier")
#: 保存済み試合のモード（``meta.mode``、小文字）-> v4 の試合のキュー ID。
STORED_QUEUES = {
    "spike rush": "spikerush",
    "team deathmatch": "hurm",
    "escalation": "ggteam",
    "replication": "onefa",
    "snowball fight": "snowball",
}
#: プレイヤーページは読んでからこの秒数が過ぎたら読み直せる（「データを更新」）。
FRESH_AFTER = 60
#: 新しい呼び出しが失敗したとき用に、「データを更新」で捨てたものを手元に置く秒数。
SPARE_KEEP = 120
#: 各呼び出しの最後の答えを置く秒数: 最後に使われてから 7 日（store.py。VM のディスクに残し、どの端末からもすぐ出す）。
LAST_KEEP = store.KEEP_SECONDS
#: 試合のまるごとを持つ答えの種類（キーの先頭）: 1 件が数百 KB になるので件数を絞る（cache.SplitCache）
HEAVY = ("match", "matches", "older", "stored")
#: その手元の件数（試合 1 個のものも 20 個のものも 1 件）と、HenrikDev が答えないときの控えの件数
HEAVY_SIZE = 96
HEAVY_LASTS = 16
#: HenrikDev 全体が答えない（10 秒の無応答、Cloudflare の 520〜526: あちらのサーバーに届かない）とわかってから、
#: 聞かずにすぐ「down」と答える秒数。落ちている間に 1 ページで何回も 10 秒待たせず、こちらのサーバーの
#: スレッドも待ちで埋めない（2026-11-15、HenrikDev の API が 1 時間以上無応答）。
DOWN_WAIT = 60
#: 持っている答えの期限が切れても、最後の答え（lasts）がこの秒数より新しければすぐそれを出し、裏で読み直す
#: （stale-while-revalidate）。訪問者は HenrikDev の数秒（あちらが Riot に聞く試合 1 個ごとに増える）を待たない。
#: ここに無い種類は今までどおり待つ。プレイヤーの部分（/part）は新しいものを待つ（``fresh``）。アカウント
#: （puuid とリージョン）はめったに変わらないので、そこでも最後の答えを使う。
STALE = {
    "account": LAST_KEEP,
    "mmr": 900,
    "rr": 900,
    "matches": 900,
    "leaderboard": 3600,
    "status": 900,
    "featured": 6 * 3600,
    "news": 6 * 3600,
    "stored": 3600,
}
#: ``fresh`` の中でも最後の答えをすぐ使う種類。
STALE_ALWAYS = ("account",)
#: 裏の読み直しは、分け合う呼び出し回数がこれより多く残っているときだけ（訪問者が待つ呼び出しを先に）。
BACKGROUND_ROOM = 8
#: HenrikDev の残り回数（X-RateLimit-Remaining）がこれ以下になったら、窓が戻るまで（X-RateLimit-Reset）呼ばない:
#: 429 を受けてから止まるより先に。PC アプリなど同じキーを使うほかの呼び出しの分も残す。
RESERVE = 2
#: 残り回数が少ないのに戻るまでの秒数が書いていないとき。
BUSY_SECONDS = 20
#: ディスクに残す最後の答えの種類（再起動のあとも、ほかの端末から開いても待たない）。
PERSIST = ("account", "mmr", "rr", "matches", "match", "stored", "leaderboard", "status", "featured", "news")
#: ランキング 1 ページの人数。
BOARD_PAGE = 50
#: Riot ID: 名前（3〜16 文字、空白可）とタグ（英数字 3〜5 文字）。
NAME = re.compile(r"[^#/\\?<>\x00-\x1f]{1,16}")
TAG = re.compile(r"[^\W_]{2,5}")
#: 全角の ０-９、Ａ-Ｚ、ａ-ｚ -> 半角。
HALF_WIDTH = {
    code: code - 0xFEE0
    for start, end in ((0xFF10, 0xFF19), (0xFF21, 0xFF3A), (0xFF41, 0xFF5A))
    for code in range(start, end + 1)
}
MATCH_ID = UUID
REGIONS = ("ap", "br", "eu", "kr", "latam", "na")
#: プレイヤーページに並べる試合数: ゲーム自身のキャリアページと同じ。
RECENT = 15
#: 1 回の答えの最大試合数。一覧は 2 回に分けて同時に頼む。
PAGE = 10
#: プレイヤーの試合を絞れるモード: HenrikDev の名前 -> その試合のキュー ID。
MODES = {
    "competitive": "competitive",
    "unrated": "unrated",
    "swiftplay": "swiftplay",
    "spikerush": "spikerush",
    "deathmatch": "deathmatch",
    "teamdeathmatch": "hurm",
    "escalation": "ggteam",
    "premier": "premier",
}
#: ページが使う試合の部分。全ラウンド・全キル（1 試合 0.5 MB ほど）は ``digest``（rounds.py）
#: にまとめてから捨てて保存するので、小さな VM のメモリに何百試合も入る。
METADATA = (
    "match_id",
    "map",
    "game_length_in_ms",
    "started_at",
    "is_completed",
    "queue",
    "season",
    "region",
    "cluster",
)
PLAYER = (
    "puuid",
    "name",
    "tag",
    "team_id",
    "party_id",
    "agent",
    "stats",
    "tier",
    "account_level",
    "economy",
    "ability_casts",
)
TEAM = ("team_id", "rounds", "won")


class HenrikError(Exception):
    """答えが無い理由: ``kind`` は nokey（API キー未設定）、badkey（キーを断られた）、notfound、
    busy（今は呼び出しが多すぎる。こちらかあちらか）、down（答えが無い、または読めない）のどれか。"""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(kind)
        self.kind = kind
        #: 返ってきたもの（持ち主に見せる用。``HTTP 500``、``no answer`` など）。
        self.detail = detail


def split_riot_id(text: str) -> tuple[str, str] | None:
    """``Name#TAG``（全角の ＃ も、前後の空白も可）-> (name, tag)、または None。日本語キーボードの全角文字（ＪＰ１）
    で入れたタグも同じタグ: Riot のタグは半角。"""
    name, mark, tag = text.strip().replace("＃", "#").rpartition("#")
    name, tag = name.strip(), tag.strip().translate(HALF_WIDTH)
    if not mark or not NAME.fullmatch(name) or not TAG.fullmatch(tag):
        return None
    return name, tag


class Henrik:
    def __init__(self, key, fetch: net.Fetch = net.fetch, budget: Budget | None = None):
        #: () -> API キー（未設定なら ""）: 呼び出しのたびに読むので、設定で保存したキーがすぐ効く。
        self.key = key
        self.fetch = fetch
        self.budget = budget or Budget(25, 60.0)
        #: この時刻（unix 秒）までは HenrikDev に聞かない（DOWN_WAIT）と、そのときの理由。
        self.down_until, self.down_detail = 0.0, ""
        #: 試合を持つ答え（1 件が重い）は HEAVY_SIZE 件まで、ほかは 1024 件まで
        self.cache = SplitCache(1024, HEAVY_SIZE, HEAVY)
        #: キャッシュのキー -> 答えを読んだ時刻（unix 秒）。答えと同じ間持つ。
        self.read_times = TTLCache(1024)
        #: キャッシュのキー -> 「データを更新」で捨てた (答え, 読んだ時刻): HenrikDev が答えられなければまた出す。
        self.spares = TTLCache(64)
        #: 各呼び出しの最後の答え（VM のディスクにも: store.Kept）。ほかの端末から開いたときと
        #: HenrikDev が答えないときに出す（LAST_KEEP）
        self.lasts = store.Kept(128, HEAVY_LASTS, HEAVY, PERSIST)
        #: サイトと PC アプリ（テストではない）: 期限切れの答えを出して裏で読み直す（STALE）、最後の答えをディスクに
        self.background = False
        #: 同じものを同時に何人が頼んでも HenrikDev には 1 回（キャッシュのキー -> [ロック, 待っている数]）
        self._flights: dict = {}
        self._flights_lock = threading.Lock()
        #: 裏で読み直している最中のキー
        self._refreshing: set = set()
        #: このスレッドの頼み方: "fresh"（新しいものを待つ）、"stale"（最後の答えなら何でもすぐ）、None（STALE のとおり）
        self._mode = threading.local()
        #: HenrikDev が最後に言った残り回数: {"limit", "remaining", "reset", "at"}（持ち主の確認用）
        self.limits: dict = {}
        self._said_limit = 0
        self._busy_said = 0.0

    @contextlib.contextmanager
    def asking(self, mode: str | None):
        """このスレッドの間の頼み方（``self._mode`` を見よ）。"""
        before = getattr(self._mode, "value", None)
        self._mode.value = mode
        try:
            yield
        finally:
            self._mode.value = before

    def carry(self, function):
        """``function`` をほかのスレッド（ThreadPoolExecutor）で呼んでも、このスレッドの頼み方のままにする。"""
        mode = getattr(self._mode, "value", None)

        def run(*args):
            with self.asking(mode):
                return function(*args)

        return run

    @contextlib.contextmanager
    def _flight(self, cache_key):
        """同じキーの呼び出しは 1 つずつ: 2 人目はその答え（キャッシュに入る）を待つ。"""
        with self._flights_lock:
            entry = self._flights.setdefault(cache_key, [threading.Lock(), 0])
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._flights_lock:
                entry[1] -= 1
                if not entry[1]:
                    self._flights.pop(cache_key, None)

    def _stale(self, cache_key):
        """出してよい最後の答え（と読んだ時刻）、または None。"""
        if not self.background or not isinstance(cache_key, tuple) or not cache_key:
            return None
        kind = cache_key[0]
        window = STALE.get(kind)
        mode = getattr(self._mode, "value", None)
        if not window or (mode == "fresh" and kind not in STALE_ALWAYS):
            return None
        if mode == "stale":
            window = max(window, LAST_KEEP)
        kept = self.lasts.get(cache_key)
        if not kept or time.time() - kept[1] > window:
            return None
        return kept

    def _refresh_later(self, cache_key, path: str, seconds: float, shape, trip: bool) -> None:
        """期限切れのものを裏で読み直す（同じものを 2 度は頼まない。呼び出し回数に余裕が無ければやめる）。"""
        with self._flights_lock:
            if cache_key in self._refreshing or self.budget.room() < BACKGROUND_ROOM:
                return
            self._refreshing.add(cache_key)

        def run() -> None:
            try:
                with self._flight(cache_key):
                    if self.cache.get(cache_key) is None:
                        self._ask(cache_key, path, seconds, shape, trip)
            except HenrikError:
                pass  # 次の訪問者がまた試す。それまで最後の答えを出し続ける
            except Exception as error:  # 裏のスレッド: 何があってもサーバーは止めない
                print(f"VAL Tracker: HenrikDev の読み直しに失敗しました: {error!r}", flush=True)
            finally:
                with self._flights_lock:
                    self._refreshing.discard(cache_key)

        threading.Thread(target=run, name="henrik-refresh", daemon=True).start()

    def keep_on_disk(self, path) -> None:
        """最後の答えを ``path``（SQLite）に残す（store.Kept）: 再起動のあとも、ほかの端末から開いても、
        7 日以内に誰かが検索したプレイヤーはすぐ出る。前の版のファイル（henrik-lasts.pickle）があれば読んで消す。"""
        path = Path(path)
        self.lasts.open(path)
        atexit.register(self.lasts.flush)  # 更新で再起動するときも、書きかけを書き終える
        old = path.with_name("henrik-lasts.pickle")
        try:
            with open(old, "rb") as file:
                saved = pickle.load(file)  # noqa: S301 - このサーバー自身が instance/ に書いたもの
        except FileNotFoundError:
            return
        except OSError, pickle.PickleError, EOFError, AttributeError, ImportError, IndexError, ValueError, TypeError:
            saved = []
        now = time.time()
        for item in saved if isinstance(saved, list) else []:
            try:
                key, data, at = item
            except TypeError, ValueError:
                continue
            if isinstance(key, tuple) and key and key[0] in PERSIST and now - float(at) < LAST_KEEP:
                self.lasts.put(key, (data, float(at)), LAST_KEEP)
        with contextlib.suppress(OSError):
            old.unlink()

    def save(self) -> None:
        """裏で書いている最後の答えを書き終える（テストと終わるとき）。"""
        self.lasts.flush()

    def _rate(self, status: int, headers: dict) -> None:
        """HenrikDev の残り回数を見て、使い切る前に止まる（cache.Budget.hold）。HenrikDev は 1 回の問い合わせに、
        あちらが Riot に聞いた回数（まだ持っていない試合ごとに 1）も足すので、こちらの 1 回 = 1 の数え方では足りない。"""

        def number(name: str) -> float | None:
            try:
                return float(str(headers.get(name, "")).split(",")[0].strip())
            except ValueError:
                return None

        limit, remaining, reset = (
            number("x-ratelimit-limit"),
            number("x-ratelimit-remaining"),
            number("x-ratelimit-reset"),
        )
        if remaining is not None:
            self.budget.note(remaining, reset)
            self.limits = {"limit": limit, "remaining": remaining, "reset": reset, "at": time.time()}
            if limit and int(limit) != self._said_limit:
                self._said_limit = int(limit)
                print(
                    f"VAL Tracker: HenrikDev のキーは {int(limit)} 回まで（{int(reset or 0)} 秒後に戻る）", flush=True
                )
        if status == 429:
            wait = number("retry-after") or reset
            if wait:  # 書いていなければ止めない（そのページ 1 つが大きすぎただけのことも）
                self.budget.hold(wait)
            if time.time() - self._busy_said > 60:
                self._busy_said = time.time()
                print(f"VAL Tracker: HenrikDev が混雑を返しました（429、{wait or 0:.0f} 秒待つ）", flush=True)
        elif remaining is not None and remaining <= RESERVE:
            self.budget.hold(reset if reset is not None else BUSY_SECONDS)

    def account(self, name: str, tag: str) -> dict:
        """``{"puuid", "region", "account_level", "name", "tag", "card", "title"}``。"""
        path = f"/valorant/v2/account/{_part(name)}/{_part(tag)}"
        return self._get(("account", name.lower(), tag.lower()), path, KEEP["account"], _slim_account)

    def mmr(self, region: str, name: str, tag: str) -> dict:
        """``{"current": {"tier": {"id", "name"}, "rr", "last_change", "games_needed_for_rating", "leaderboard_placement", ...}, "peak": ..., "seasons": プレイした全アクト、新しい順（_slim_act）
        }``。"""
        path = f"/valorant/v3/mmr/{known_region(region)}/{PLATFORM}/{_part(name)}/{_part(tag)}"
        return self._get(("mmr", region, name.lower(), tag.lower()), path, KEEP["mmr"], _slim_mmr)

    def rr_changes(self, region: str, name: str, tag: str) -> dict:
        """最近のコンペティティブの試合の
        RR: ``{試合 ID: {"change": +18, "tier": 21, "rr": 42, "elo": 1842, "at": unix 秒}}``（elo: ランクと RR を 1
        つの数にしたもの。1 ランク 100）。"""
        path = f"/valorant/v1/mmr-history/{known_region(region)}/{_part(name)}/{_part(tag)}"
        return self._get(("rr", region, name.lower(), tag.lower()), path, KEEP["rr"], _slim_rr)

    def matches(self, region: str, name: str, tag: str, mode: str = "") -> list:
        """最新 RECENT 試合（MODES のどれか、または全部）、新しい順。どれも ``match`` が返す形。
        新しい方の部分が無ければ一覧は無し（HenrikError）、古い方が無ければ短くなる。"""
        with ThreadPoolExecutor(2, thread_name_prefix="henrik-matches") as pool:
            asked = self.carry(self._matches)
            parts = [pool.submit(asked, region, name, tag, mode, start) for start in (0, PAGE)]
        found = parts[0].result()
        with contextlib.suppress(HenrikError):
            found = found + parts[1].result()
        wanted = MODES.get(mode)
        seen, kept = set(), []
        for match in found:
            metadata = match["metadata"]
            match_id = str(metadata.get("match_id") or "")
            if match_id in seen:  # 古い方の部分が新しい方と同じものを返してきた
                continue
            seen.add(match_id)
            if wanted and stats.queue_id(metadata) != wanted:
                continue
            if match_id and metadata.get("is_completed", True):  # どれもまるごとの試合: 開いても呼び出しは要らない
                self.cache.put(("match", match_id), match, KEEP["match"])
            kept.append(match)
        return kept[:RECENT]

    def _matches(self, region: str, name: str, tag: str, mode: str, start: int) -> list:
        size = min(PAGE, RECENT - start)
        query = {"size": size} | ({"start": start} if start else {}) | ({"mode": mode} if mode in MODES else {})
        path = f"/valorant/v4/matches/{known_region(region)}/{PLATFORM}/{_part(name)}/{_part(tag)}?" + urlencode(query)
        key = _matches_key(region, name, tag, mode, start)
        return self._get(key, path, KEEP["matches"], _slim_matches)

    def stored(self, region: str, name: str, tag: str, mode: str = "competitive") -> list:
        """HenrikDev が持つプレイヤーのそのモードの全試合、新しい順（v1 stored-matches: 読んだ試合だけで、
        履歴の一部が増えていく。全部ではない）。どれも ``_slim_stored`` の形。"""
        mode = mode if mode in STORED_MODES else "competitive"
        query = urlencode({"mode": mode})
        path = f"/valorant/v1/stored-matches/{known_region(region)}/{_part(name)}/{_part(tag)}?{query}"
        key = ("stored", known_region(region), name.lower(), tag.lower(), mode)
        return self._get(key, path, KEEP["stored"], _slim_stored)

    def older(self, region: str, name: str, tag: str, start: int, keep: bool = True) -> list:
        """プレイヤーの ``start`` からの PAGE 試合（新しい順、全モード）。
        どれも ``match`` が返す形: Riot に聞けないときのアーカイブ用（archive.py）。"""
        query = urlencode({"size": PAGE, "start": max(0, int(start))})
        path = f"/valorant/v4/matches/{known_region(region)}/{PLATFORM}/{_part(name)}/{_part(tag)}?{query}"
        key = ("older", known_region(region), name.lower(), tag.lower(), max(0, int(start)))
        found = self._get(key, path, KEEP["matches"], _slim_matches, keep=keep)
        return [match for match in found if match["metadata"].get("is_completed", True)]

    def stored_all(self, region: str, name: str, tag: str, keep: bool = True) -> list:
        """HenrikDev が持つプレイヤーの全モードの全試合（モード無しの ``stored``）: Riot がもう出さない試合のための、
        アーカイブの薄い成績。"""
        path = f"/valorant/v1/stored-matches/{known_region(region)}/{_part(name)}/{_part(tag)}"
        key = ("stored", known_region(region), name.lower(), tag.lower(), "")
        return self._get(key, path, KEEP["stored"], _slim_stored, keep=keep)

    def has_player(self, name: str, tag: str, mode: str = "") -> bool:
        """プレイヤーのアカウント・ランク・試合が全部手元にあるか: あればページに呼び出しは要らない。"""
        return self.player_state(name, tag, mode) == "kept"

    def player_state(self, name: str, tag: str, mode: str = "") -> str:
        """ "kept": プレイヤーページに要るものが全部手元にある。"stale": 全部あるが、どれかは期限切れの最後の答え
        （ページはそれですぐ出して、新しいものをあとで差し込む）。"": どれか無い（HenrikDev を待つ）。"""

        def find(key):
            kept = self.cache.get(key)
            if kept is not None:
                return kept, True
            if self.background:
                last = self.lasts.get(key)
                if last:
                    return last[0], False
            return None, False

        account, fresh = find(("account", name.lower(), tag.lower()))
        if not isinstance(account, dict):
            return ""
        region = str(account.get("region") or "ap")
        name, tag = str(account.get("name") or name), str(account.get("tag") or tag)
        keys = [("mmr", region, name.lower(), tag.lower())]
        keys += [_matches_key(region, name, tag, mode, start) for start in (0, PAGE)]
        if shows_rr(mode):
            keys.append(("rr", region, name.lower(), tag.lower()))
        found = [find(key) for key in keys]
        if any(data is None for data, _ in found):
            return ""
        return "kept" if all(ok for _, ok in found) else "stale"

    def player_keys(self, region: str, name: str, tag: str, mode: str = "") -> list:
        """試合ごとに変わる、プレイヤーページが持つもの: ランク、RR、試合。"""
        keys = [("mmr", region, name.lower(), tag.lower()), ("rr", region, name.lower(), tag.lower())]
        return keys + [_matches_key(region, name, tag, mode, start) for start in (0, PAGE)]

    def read_at(self, region: str, name: str, tag: str, mode: str = "") -> float:
        """プレイヤーの最新の試合を読んだ時刻（0: 持っていない）。"""
        return float(self.read_times.get(_matches_key(region, name, tag, mode, 0)) or 0)

    def forget_player(self, region: str, name: str, tag: str, mode: str = "") -> bool:
        """プレイヤーのランク・RR・試合を HenrikDev に聞き直す（ページの「データを更新」）。
        読んでから FRESH_AFTER 経っていなければしない: 1 回押すと、訪問者全員で分け合うキーを最大 4 回使う。"""
        if time.time() - self.read_at(region, name, tag, mode) < FRESH_AFTER:
            return False
        for key in self.player_keys(region, name, tag, mode):
            kept, at = self.cache.get(key), self.read_times.get(key)
            if kept is not None and at:
                self.spares.put(key, (kept, at), SPARE_KEEP)
            self.cache.drop(key)
            self.read_times.drop(key)
        return True

    def match(self, region: str, match_id: str) -> dict:
        """``{"metadata", "players", "teams", "rounds", "kills", ...}``。"""
        if not MATCH_ID.fullmatch(match_id):
            raise HenrikError("notfound")
        kept = self.cache.get(("match", match_id))
        if kept is not None:
            return kept
        if self.background:  # 終わった試合は変わらない: 誰かが前に開いたもの（ディスク）をそのまま
            last = self.lasts.get(("match", match_id))
            if last:
                self.cache.put(("match", match_id), last[0], KEEP["match"])
                return last[0]
        path = f"/valorant/v4/match/{known_region(region)}/{match_id}"
        return self._get(("match", match_id), path, KEEP["match"], slim_match)

    def leaderboard(self, region: str, start: int = 0, name: str = "", tag: str = "") -> dict:
        """リージョンのランク戦ランキングの 1 ページ:
        ``{"players": [{"rank", "name", "tag", "puuid", "card", "tier", "rr", "wins", "hidden"}], "thresholds":
        [{"tier", "rr", "from"}], "total",
        "updated"}``。``name``（と ``tag``）: そのプレイヤーだけ（どこにいても）。"""
        start = max(0, int(start))
        # v3 のドキュメントはページ番号（1 から）、古い答えは start_index だった: どちらも同じページ
        asked = {"size": BOARD_PAGE, "start_index": start, "page": start // BOARD_PAGE + 1}
        if name:
            asked |= {"name": name} | ({"tag": tag} if tag else {})
        path = f"/valorant/v3/leaderboard/{known_region(region)}/{PLATFORM}?{urlencode(asked)}"
        key = ("leaderboard", known_region(region), start) + ((name.casefold(), tag.casefold()) if name else ())
        return self._get(key, path, KEEP["leaderboard"], _slim_board)

    def matches_by_puuid(self, region: str, puuid: str, size: int, queue: str) -> list:
        """puuid でのプレイヤーの、そのキュー（``competitive`` など）の最新の試合。activity.py が残す部分だけ（開始、
        サーバー、キュー、長さ、各プレイヤーの puuid とランク）: 名前を持たない裏のコレクター用。"""
        query = urlencode({"mode": queue, "size": size})
        path = f"/valorant/v4/by-puuid/matches/{known_region(region)}/{PLATFORM}/{_part(puuid)}?{query}"
        return self._get(("by-puuid", puuid), path, KEEP["matches"], _slim_collected)

    def has_board(self, region: str, start: int = 0, name: str = "", tag: str = "") -> bool:
        """ランキングのそのページ（または探したプレイヤー）が手元にあるか: あれば呼び出しは要らない。"""
        key = ("leaderboard", known_region(region), max(0, int(start))) + (
            (name.casefold(), tag.casefold()) if name else ()
        )
        return self.cache.get(key) is not None

    def status(self, region: str) -> dict:
        """リージョンの Riot のお知らせ: ``{"maintenances": [...], "incidents": [...]}``（slim_status）。"""
        path = f"/valorant/v1/status/{known_region(region)}"
        return self._get(("status", known_region(region)), path, KEEP["status"], slim_status)

    def featured(self) -> list:
        """ストアのおすすめバンドル（全員同じ）: ``[{"uuid", "price", "until", "items"}]``。"""
        return self._get(("featured",), "/valorant/v2/store-featured", KEEP["featured"], _slim_featured)

    def news(self, country: str) -> list:
        """その言語（``ja-jp``、``en-gb`` など）
        の Riot の VALORANT ニュース: ``[{"title", "at", "category", "url", "banner"}]``、新しい順。"""
        if self.cache.get(("no-news", country)):
            raise HenrikError("notfound")  # 少し前に聞いたら無かった: しばらく聞かない
        try:
            return self._get(("news", country), f"/valorant/v1/website/{_part(country)}", KEEP["news"], _slim_news)
        except HenrikError as error:
            if error.kind in ("down", "notfound"):
                self.cache.put(("no-news", country), True, KEEP["news"])
            raise

    def esports(self) -> tuple[list, float | None]:
        """eスポーツの予定（全リーグ）
        : ``[{"at", "state", "league": {"name", "region", "icon"}, "tournament", "best_of", "vod", "teams": [{"name",
        "code", "icon", "won",
        "wins"}]}]``（時刻順）と、``None`` か、新しいものが来ないときに最後に来た予定の時刻（``time.time()``）
        : 何も出さないより、それを出す（1 日まで）。失敗したらしばらく何も聞かない（1 回で分け合う呼び出し回数を最大
        2 回使う）。"""
        fresh = self.cache.get(("esports",))
        if fresh is not None:
            return fresh, None
        last = self.cache.get(("esports-last",))
        waiting = self.cache.get(("esports-wait",))
        if waiting:
            if last:
                return last["games"], last["at"]
            raise HenrikError(*waiting)
        try:
            games = self._esports()
        except HenrikError as error:
            if error.kind in ("nokey", "badkey"):
                raise
            self.cache.put(("esports-wait",), (error.kind, error.detail), ESPORTS_WAIT.get(error.kind, 120))
            if last:
                return last["games"], last["at"]
            raise
        self.cache.put(("esports-last",), {"games": games, "at": time.time()}, ESPORTS_LAST)
        return games, None

    def _esports(self) -> list:
        """新しい予定: 全部、来なければ主要リーグのもの（1 回の呼び出し）。全部は大きい: タイムアウト、エラー、
        または HenrikDev からの HTTP 429（HenrikDev はそのために Riot に出す各リクエストをキーに数える、
        docs.henrikdev.xyz/general/rate-limiting）。本番では毎回断られた。"""
        path = "/valorant/v1/esports/schedule"
        if not self.cache.get(("no-esports",)):
            try:
                # 全部の予定の無応答は大きさのせいのことが多い: HenrikDev 全体が落ちたとはしない（trip）
                return self._get(("esports",), path, KEEP["esports"], _slim_esports, last=False, trip=False)
            except HenrikError as error:
                if not (error.kind == "down" or _refused(error)):
                    raise
                first = error
                self.cache.put(("no-esports",), True, KEEP["news"])
        else:
            first = HenrikError("down", "the whole schedule did not come a while ago")
        failed = self.cache.get(("no-esports", "leagues"))
        if failed:  # 少し前に失敗した: しばらく聞かない（訪問のたびに予算を使ってしまう）
            raise HenrikError("down", f"{first.detail or first.kind}; leagues: {failed}")
        try:
            games = self._get(
                ("esports", "leagues"), f"{path}?league={ESPORTS_LEAGUES}", KEEP["esports"], _slim_esports
            )
        except HenrikError as error:
            if error.kind in ("nokey", "badkey"):
                raise
            detail = f"{first.detail or first.kind}; leagues: {error.detail or error.kind}"
            if error.kind == "busy":  # 今は呼び出し回数を使い切っている: また今度
                raise HenrikError("busy", detail) from None
            self.cache.put(("no-esports", "leagues"), error.detail or error.kind, KEEP["news"])
            raise HenrikError("down", detail) from None
        if not games:
            raise HenrikError("down", f"{first.detail or first.kind}; leagues: no matches")
        return games

    def _get(
        self, cache_key, path: str, seconds: float, shape=None, last: bool = True, trip: bool = True, keep: bool = True
    ):
        """``keep=False``: 答えを手元に残さない（裏のアーカイブが 1 度だけ読むページ。残すと試合の束が溜まる）。"""
        kept = self.cache.get(cache_key)
        if kept is not None:
            return kept
        stale = self._stale(cache_key) if keep and last else None
        if stale is not None:
            data, at = stale
            self.read_times.put(cache_key, at, FRESH_AFTER)  # ページの「N 分前のデータ」
            self._refresh_later(cache_key, path, seconds, shape, trip)
            return data
        with self._flight(cache_key):
            kept = self.cache.get(cache_key)  # 待っている間にほかの人が読んだ
            if kept is not None:
                return kept
            try:
                return self._ask(cache_key, path, seconds, shape, trip, keep)
            except HenrikError as error:
                # HenrikDev が今は答えられない: エラーにせず、
                # ページは前に出したものを出し続ける（「データを更新」を押した場合）か、その日の最後の答えを出す（``last``。
                # 古さはページに出す）
                spare = None
                if error.kind in ("busy", "down"):
                    spare = self.spares.get(cache_key) or (self.lasts.get(cache_key) if last else None)
                if spare is None:
                    raise
                data, at = spare
                self.cache.put(cache_key, data, FRESH_AFTER)
                self.read_times.put(cache_key, at, FRESH_AFTER)
                return data

    def _ask(self, cache_key, path: str, seconds: float, shape, trip: bool = True, keep: bool = True):
        """``trip``: 無応答と 520〜526 を HenrikDev 全体の問題とみなし、DOWN_WAIT の間ほかの呼び出しも止める。"""
        key = self.key()
        if not key:
            raise HenrikError("nokey")
        if time.time() < self.down_until:
            raise HenrikError("down", self.down_detail)
        if not self.budget.take():
            raise HenrikError("busy")
        answer = self.fetch(BASE + path, {"Authorization": key, "Accept": "application/json"})
        status, body = answer
        self._rate(status, net.headers_of(answer))
        if 500 <= status < 520 and self.budget.take():
            # HenrikDev 自身の一時的な問題（502、503、504 は出たり消えたりする）: もう 1 回聞く。
            # 10 秒の無応答と 520〜526 のあとは聞き直さない（2 回目の 10 秒で倍になるだけ）
            answer = self.fetch(BASE + path, {"Authorization": key, "Accept": "application/json"})
            status, body = answer
            self._rate(status, net.headers_of(answer))
        if trip and (status == 0 or 520 <= status <= 526):
            # 1 人のプレイヤーではなく HenrikDev 全体の問題: しばらく誰の分も聞かない
            self.down_until = time.time() + DOWN_WAIT
            self.down_detail = f"HTTP {status}" if status else "no answer within 10 s"
        if status in (401, 403):
            raise HenrikError("badkey")
        if status == 404:
            raise HenrikError("notfound", "HTTP 404")
        if status == 429:
            raise HenrikError("busy", "HTTP 429")
        if status != 200:
            raise HenrikError("down", f"HTTP {status}" if status else "no answer within 10 s")
        data = self._matches_in(body, shape, cache_key)
        if data is None:
            try:
                data = json.loads(body.decode("utf-8")).get("data")
            except ValueError, AttributeError, UnicodeDecodeError:
                raise HenrikError("down", f"an answer that is not JSON ({len(body):,} bytes)") from None
            if data is None:
                raise HenrikError("notfound")
            if shape is not None:
                data = shape(data)
        if not keep:
            return data
        self.cache.put(cache_key, data, seconds)
        self.read_times.put(cache_key, time.time(), seconds)  # 読んだ時刻: プレイヤーページに出す
        # 横にも残す: あとで HenrikDev が答えないとき、エラーの代わりにこれを出す
        self.lasts.put(cache_key, (data, time.time()), LAST_KEEP)
        return data

    def _matches_in(self, body: bytes, shape, cache_key):
        """試合の答え（1 試合 0.5 MB）を ``shape`` の形に、使う部分だけ読んで（answers.py）。
        ほかの答えと、そう読めない答えは None（全部を読む）。"""
        if shape not in (_slim_matches, slim_match, _slim_collected):
            return None
        found = answers.parts(body, many=shape is not slim_match)
        if not found:
            return None
        try:
            if shape is _slim_collected:
                return _slim_collected([answers.whole(part, ("players", "teams")) for part in found])
            if shape is slim_match:
                return slim_match(answers.whole(found[0]))
            ids = [str(part["metadata"].get("match_id") or "") for part in found]
            known = self._known(cache_key, ids)
            return [
                known.get(match_id) or slim_match(answers.whole(part))
                for match_id, part in zip(ids, found, strict=True)
            ]
        except ValueError:
            return None

    def _known(self, cache_key, ids: list[str]) -> dict[str, dict]:
        """``ids`` のうち前に読んだ試合（ID -> slim_match の形）: その一覧の前の答えと、ほかの人の一覧（一緒に遊んだ人）から。
        終わった試合はもう変わらないので、戦績を見に戻った人の 15 試合のうち、新しい 1〜2 試合だけを読めばよい。"""
        last = self.lasts.get(cache_key)
        kept = [*(last[0] if last else []), *(self.cache.get(("match", match_id)) for match_id in ids if match_id)]
        return {
            str(match["metadata"].get("match_id")): match
            for match in kept
            if match and match.get("made") == SLIM and match["digest"] and match["metadata"].get("is_completed")
        }


#: eスポーツの予定全体が来ないときに（1 回の呼び出しで）頼むリーグ。 HenrikDev のドキュメントの名前で（カンマ区切り、
#: docs.henrikdev.xyz/valorant/api-reference/esports）。
ESPORTS_LEAGUES = "vct-international,vct-americas,vct-emea,vct-pacific,vct-china"
#: 新しい予定が来ないとき、最後に来た予定を出す秒数と、
#: 失敗したあと何も聞かない秒数: 呼び出し回数を使い切ったときは短く、HenrikDev が答えなかったときは長く。
ESPORTS_LAST = 24 * 3600
ESPORTS_WAIT = {"busy": 20, "down": 120}


def _refused(error: HenrikError) -> bool:
    """このサイト自身の予算ではなく、HenrikDev 自身がキーの使いすぎと言った（HTTP 429）。"""
    return error.kind == "busy" and error.detail == "HTTP 429"


def shows_rr(mode: str) -> bool:
    """このモードの一覧にコンペティティブの試合があるか（RR の変化を呼び出す価値がある）。"""
    return mode in ("", "competitive") or mode not in MODES


def _slim_mmr(data) -> dict:
    slim = _pick(data, ("current", "peak"))
    data = as_dict(data)
    if isinstance(slim.get("peak"), dict):  # 今までの最高ランク: アセンダント以前のアクトのもの。その頃の番号で
        slim["peak"] = slim["peak"] | {"old": _old_ranks(slim["peak"])}
    seasons = [_slim_act(season) for season in as_list(data.get("seasonal")) if isinstance(season, dict)]
    slim["seasons"] = sorted(
        (act for act in seasons if act["games"]), key=lambda act: _act_order(act["short"]), reverse=True
    )
    return slim


#: アクトランクのバッジ（三角、「おにぎり」）が出す勝利の数: 良いもの。
BADGE_WINS = 9


def _slim_act(season: dict) -> dict:
    """v3 mmr の ``seasonal`` のアクト 1 つ: 戦績、最終ランク、良い勝利のランク（``act_wins``）。"""

    def tier(value) -> int:
        return to_int(value.get("id") if isinstance(value, dict) else value)

    short = str(as_dict(season.get("season")).get("short") or "") if isinstance(season.get("season"), dict) else ""
    board = season.get("leaderboard_placement")
    wins = sorted((tier(win) for win in as_list(season.get("act_wins"))), reverse=True)
    return {
        "short": short.lower(),
        "games": to_int(season.get("games")),
        "wins": to_int(season.get("wins")),
        "end_tier": tier(season.get("end_tier")),
        "old": _old_ranks(season),
        "board": to_int(board.get("rank")) if isinstance(board, dict) else 0,
        "best": [win for win in wins if win > 2][:BADGE_WINS],
    }


def _old_ranks(item: dict) -> bool:
    """v3 mmr のアクト（または最高ランクのアクト）のランク番号がエピソード 5 より前のものか:
    アセンダントが無かったので、同じ番号でも別のランクだった。"""
    season = as_dict(item.get("season"))
    episode = (_act_order(str(season.get("short") or ""))[:1] or (99,))[0]
    return str(item.get("ranking_schema") or "") == "base" or episode < 5


def _act_order(short: str) -> tuple:
    """ "e9a3" -> (9, 3): 一覧がどんな順でも、最新のアクトが一番大きい。"""
    return tuple(int(number) for number in re.findall(r"\d+", str(short or "")))


def _slim_rr(data) -> dict:
    """v1 の一覧（または v2 の ``{"history": [...]}``）-> ``{試合 ID: {"change", "tier", "rr"}}``。"""
    items = data.get("history") if isinstance(data, dict) else data
    found = {}
    for item in as_list(items):
        if not isinstance(item, dict) or not item.get("match_id"):
            continue
        change = item.get("mmr_change_to_last_game", item.get("last_change"))
        tier = item.get(
            "currenttier", as_dict(item.get("tier")).get("id") if isinstance(item.get("tier"), dict) else None
        )
        try:
            found[str(item["match_id"])] = {
                "change": int(change),
                "tier": int(tier or 0),
                "rr": int(item.get("ranking_in_tier", item.get("rr")) or 0),
                "elo": int(item.get("elo") or 0),
                "at": _moment(item.get("date_raw") or item.get("date")),
            }
        except TypeError, ValueError, OverflowError:  # OverflowError: JSON の Infinity
            continue
    return found


def _moment(value) -> int:
    """数（v1 の date_raw）か ISO 時刻（v2 の date）からの unix 秒。どちらでもないか、1970〜3000 年の外なら 0
    （ページで日付にすると OverflowError）。"""
    if isinstance(value, int | float):
        number = to_int(value)
    else:
        try:
            number = int(datetime.fromisoformat(str(value)).timestamp())
        except ValueError, OverflowError, OSError:  # 範囲外の年（Windows の timestamp() は OSError）
            return 0
    return number if 0 <= number <= LAST_MOMENT else 0


def _slim_stored(matches) -> list:
    """v1 の保存済み試合: 試合ごとにアクト（"e9a3"）、開始、マップ、エージェント、ランク、
    プレイヤーのチームが勝ったか（None: 引き分け）、ラウンド、プレイヤーのキル・デス・アシスト・スコア・命中・ダメージ。"""
    if not isinstance(matches, list):
        raise HenrikError("down")
    found = []
    for match in matches:
        if not isinstance(match, dict):
            continue
        meta, line, teams = (as_dict(match.get(key)) for key in ("meta", "stats", "teams"))
        side = str(line.get("team") or "").lower()
        red, blue = to_int(teams.get("red")), to_int(teams.get("blue"))
        mine, theirs = (red, blue) if side == "red" else (blue, red)
        season = as_dict(meta.get("season"))
        shots = as_dict(line.get("shots"))
        damage = as_dict(line.get("damage"))
        agent = as_dict(line.get("character"))
        place = as_dict(meta.get("map"))
        mode = str(meta.get("mode") or "").strip().lower()
        found.append(
            {
                "id": str(meta.get("id") or ""),
                "season": str(season.get("short") or "").lower(),
                "started": str(meta.get("started_at") or ""),
                "at": _moment(meta.get("started_at")) if meta.get("started_at") else 0,
                "queue": STORED_QUEUES.get(mode, mode.replace(" ", "")),
                "cluster": str(meta.get("cluster") or ""),
                "map": str(place.get("name") or ""),
                "map_id": str(place.get("id") or "").lower(),
                "us": mine,
                "them": theirs,
                "agent": str(agent.get("id") or "").lower(),
                "tier": to_int(line.get("tier")),
                "won": (mine > theirs) if side in ("red", "blue") and mine != theirs else None,
                "rounds": red + blue,
                "kills": to_int(line.get("kills")),
                "deaths": to_int(line.get("deaths")),
                "assists": to_int(line.get("assists")),
                "score": to_int(line.get("score")),
                "head": to_int(shots.get("head")),
                "body": to_int(shots.get("body")),
                "leg": to_int(shots.get("leg")),
                "made": to_int(damage.get("made")),
                "received": to_int(damage.get("received")),
            }
        )
    return found


def from_first_place(thresholds: list[dict]) -> list[dict]:
    """ランキングの各ランクが始まる順位（``from``）を、一番上のランクが 1 位からになるようにそろえる。答えの番号は 1 から
    数えたもの（本番の Riot と HenrikDev。2026-12-26）と 0 から数えたもの（前の HenrikDev）がある: 1 からのものに 1 を
    足していて、レディアントが「2 位から」、イモータル 3 が「502 位から」だった。"""
    top = max(thresholds, key=lambda item: item["tier"], default=None)
    shift = 1 if top is not None and top["from"] == 0 else 0
    return [item | {"from": item["from"] + shift} for item in thresholds]


def _slim_board(data) -> dict:
    """v3 のランキング（または名前の違う v2 のもの）-> ページに出すもの。"""
    if not isinstance(data, dict):
        raise HenrikError("down")
    players = []
    for item in as_list(data.get("players")):
        if not isinstance(item, dict):
            continue
        tier = item.get("tier", item.get("competitiveTier"))
        players.append(
            {
                "rank": to_int(item.get("leaderboard_rank", item.get("leaderboardRank"))),
                "name": str(item.get("name", item.get("gameName")) or ""),
                "tag": str(item.get("tag", item.get("tagLine")) or ""),
                "puuid": str(item.get("puuid") or ""),
                "card": str(item.get("card", item.get("PlayerCardID")) or "").lower(),
                "tier": to_int(tier.get("id") if isinstance(tier, dict) else tier),
                "rr": to_int(item.get("rr", item.get("rankedRating"))),
                "wins": to_int(item.get("wins", item.get("numberOfWins"))),
                "hidden": bool(item.get("is_anonymized", item.get("IsAnonymized"))),
            }
        )
    thresholds: list[dict] = []
    for item in as_list(data.get("thresholds")):
        if isinstance(item, dict):
            tier = item.get("tier")
            thresholds.append(
                {
                    "tier": to_int(tier.get("id") if isinstance(tier, dict) else tier),
                    "rr": to_int(item.get("threshold")),
                    "from": to_int(item.get("start_index")),
                }
            )
    thresholds = from_first_place(thresholds)
    for tier, key in ((27, "radiant_threshold"), (26, "immortal_3_threshold"), (25, "immortal_2_threshold")):
        if not thresholds and data.get(key) is not None:  # v2
            thresholds.append({"tier": tier, "rr": to_int(data[key]), "from": 0})
    results = as_dict(data.get("results"))
    return {
        "players": players,
        "thresholds": sorted(thresholds, key=lambda item: -item["tier"]),
        "total": to_int(results.get("total", data.get("total_players"))),
        "updated": str(data.get("updated_at") or data.get("last_update") or ""),
    }


def https_only(value) -> str:
    """https のアドレス、または ""（それ以外はリンクも表示もしない）。"""
    value = str(value or "")
    return value if value.startswith("https://") else ""


def _slim_news(data) -> list:
    articles = []
    for item in as_list(data):
        if not isinstance(item, dict) or not item.get("title"):
            continue
        articles.append(
            {
                "title": str(item["title"])[:200],
                "at": str(item.get("date") or ""),
                "category": str(item.get("category") or "").lower(),
                "url": https_only(item.get("external_link")) or https_only(item.get("url")),
                "banner": https_only(item.get("banner_url")),
            }
        )
    return sorted(articles, key=lambda item: item["at"], reverse=True)


def _slim_esports(data) -> list:
    games = []
    for item in as_list(data):
        if not isinstance(item, dict):
            continue
        match = as_dict(item.get("match"))
        teams = [team for team in as_list(match.get("teams")) if isinstance(team, dict) and team.get("name")]
        if len(teams) != 2:
            continue
        league = as_dict(item.get("league"))
        tournament = as_dict(item.get("tournament"))
        kind = as_dict(match.get("game_type"))
        games.append(
            {
                "at": str(item.get("date") or ""),
                "state": str(item.get("state") or ""),
                "league": {
                    "name": str(league.get("name") or ""),
                    "id": str(league.get("identifier") or league.get("name") or "").lower(),
                    "region": str(league.get("region") or ""),
                    "icon": https_only(league.get("icon")),
                },
                "tournament": str(tournament.get("name") or ""),
                # isdigit() は "²" も通す（int() で落ちる）: to_int で読む
                "best_of": max(0, to_int(kind.get("count"))),
                "vod": https_only(item.get("vod")),
                "teams": [
                    {
                        "name": str(team.get("name"))[:60],
                        "code": str(team.get("code") or "")[:8],
                        "icon": https_only(team.get("icon")),
                        "won": bool(team.get("has_won")),
                        "wins": max(0, to_int(team.get("game_wins"))),
                    }
                    for team in teams
                ],
            }
        )
    return sorted(games, key=lambda item: item["at"])


def slim_status(data) -> dict:
    """お知らせ 1 つずつ:
    ``{"kind": maintenance / incident, "severity", "status", "titles": {locale: 文}, "updates": [{"at", "words": {locale: 文}}]（新しい順）
    , "at"}``。"""

    def words(items) -> dict:
        return {
            str(item.get("locale") or "").replace("-", "_").lower(): str(item.get("content") or "")
            for item in as_list(items)
            if isinstance(item, dict) and item.get("content")
        }

    found = {}
    for kind in ("maintenances", "incidents"):
        notices = []
        for item in as_list(as_dict(data).get(kind)):
            if not isinstance(item, dict):
                continue
            updates = [
                {"at": str(update.get("created_at") or ""), "words": words(update.get("translations"))}
                for update in as_list(item.get("updates"))
                if isinstance(update, dict)
            ]
            notices.append(
                {
                    "kind": "incident" if kind == "incidents" else "maintenance",
                    "severity": str(item.get("incident_severity") or ""),
                    "status": str(item.get("maintenance_status") or ""),
                    "titles": words(item.get("titles")),
                    "updates": sorted(updates, key=lambda update: update["at"], reverse=True)[:3],
                    "at": str(item.get("created_at") or ""),
                    "platforms": [str(name).lower() for name in as_list(item.get("platforms"))],
                }
            )
        found[kind] = notices
    return found


def _slim_featured(data) -> list:
    """v2 の store-featured: 各バンドルの uuid、値段、残り時間、アイテム（uuid、種類、名前、値段）。"""
    bundles = as_list(data)
    found = []
    for bundle in bundles:
        if not isinstance(bundle, dict) or not bundle.get("bundle_uuid"):
            continue
        items = [
            {
                "uuid": str(item.get("uuid") or "").lower(),
                "type": str(item.get("type") or ""),
                "name": str(item.get("name") or ""),
                "image": str(item.get("image") or ""),
                "amount": to_int(item.get("amount"), 1),
                "price": to_int(item.get("discounted_price", item.get("base_price"))),
                "base": to_int(item.get("base_price")),
            }
            for item in as_list(bundle.get("items"))
            if isinstance(item, dict)
        ]
        found.append(
            {
                "uuid": str(bundle["bundle_uuid"]).lower(),
                "price": to_int(bundle.get("bundle_price")),
                "until": time.time() + to_int(bundle.get("seconds_remaining")),  # しばらく持つ: 終わるときまで
                "whole": bundle.get("whole_sale_only") is True,
                "items": items,
            }
        )
    return found


def _matches_key(region: str, name: str, tag: str, mode: str, start: int) -> tuple:
    return ("matches", region, name.lower(), tag.lower(), mode if mode in MODES else "", start)


#: 試合の部分（METADATA、PLAYER、TEAM）の型。違う型のもの（壊れた答え）は None にする:
#: ページは None を「無い」として読む（``or {}``）が、文字列や数の .get、辞書の dict キーでは落ちる。
SHAPES = {
    **dict.fromkeys(
        ("map", "queue", "season", "agent", "stats", "economy", "rounds", "current", "peak", "ability_casts"), dict
    ),
    **dict.fromkeys(
        ("match_id", "started_at", "region", "cluster", "puuid", "name", "tag", "team_id", "party_id"), str
    ),
}


def _pick(item, keys) -> dict:
    if not isinstance(item, dict):
        return {}
    picked = {key: item.get(key) for key in keys}
    return {
        key: None if key in SHAPES and not isinstance(value, SHAPES[key]) else value for key, value in picked.items()
    }


def _slim_account(data) -> dict:
    """v2 の account は辞書のはず: ほかのもの（壊れた答え）は「答えが読めない」に。"""
    if not isinstance(data, dict):
        raise HenrikError("down", "account: not an object")
    return data


#: slim_match（と rounds.digest）が残すものの版。残すものを変えたら 1 増やす: 前に読んだ試合（_known）も読み直す。
SLIM = 1


def slim_match(match) -> dict:
    """ページが使う部分だけの試合（METADATA、PLAYER、TEAM）。"""
    if not isinstance(match, dict) or not isinstance(match.get("metadata"), dict):
        raise HenrikError("down")
    return {
        "metadata": _pick(match["metadata"], METADATA),
        # 試合自身の一覧の順で: ダイジェストはその中の位置でプレイヤーを指す
        "players": [_pick(player, PLAYER) for player in as_list(match.get("players")) if isinstance(player, dict)],
        "teams": [_pick(team, TEAM) for team in as_list(match.get("teams")) if isinstance(team, dict)],
        "digest": rounds.digest(match),
        "made": SLIM,
    }


def _slim_collected(matches) -> list:
    if not isinstance(matches, list):
        raise HenrikError("down")
    return [
        {
            "metadata": _pick(match["metadata"], METADATA),
            "players": [
                _pick(player, ("puuid", "tier", "team_id", "agent"))
                for player in as_list(match.get("players"))
                if isinstance(player, dict)
            ],
            # どのチームが勝ったか: エージェントの勝率（activity.py）
            "teams": [
                _pick(team, ("team_id", "won")) for team in as_list(match.get("teams")) if isinstance(team, dict)
            ],
        }
        for match in matches
        if isinstance(match, dict) and isinstance(match.get("metadata"), dict)
    ]


def _slim_matches(matches) -> list:
    if not isinstance(matches, list):
        raise HenrikError("down")
    # metadata が辞書でない試合は飛ばす（slim_match は HenrikError: 1 試合のせいで一覧全体が出なくなる）
    return [
        slim_match(match) for match in matches if isinstance(match, dict) and isinstance(match.get("metadata"), dict)
    ]


def _part(text: str) -> str:
    return quote(text, safe="")


def known_region(region: str) -> str:
    region = str(region or "").lower()
    return region if region in REGIONS else "ap"
