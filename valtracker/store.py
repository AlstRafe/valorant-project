"""検索された答えを VM のディスクに残す（instance/kept.sqlite）: どの端末・どの訪問者が開いても、
前に誰かが検索したプレイヤーはすぐ出る（ブラウザーではなくサーバーが持つ）。

最後に使われて（検索されて、ページに出して）から KEEP_DAYS 日経った答えは消す（開くたびに期限が延びる）。
合計が MAX_BYTES を超えたら、一番長く使われていないものから消す。消すのは裏の 1 本のスレッドが SWEEP_SECONDS ごと。

手前にはメモリの小さな入れ物（cache.SplitCache）を置き、ディスクを読むのはそこに無いときだけ。
書き込みと「使った」印は裏のスレッドがまとめて書く（ページはディスクを待たない）。"""

from __future__ import annotations

import contextlib
import json
import pickle
import queue
import sqlite3
import threading
import time
import zlib
from compression import zstd
from pathlib import Path

from valtracker.cache import SplitCache

#: 最後に使われてからこの日数で消す（ユーザーの決め: 2026-12-07「最後に検索されてから 7 日」）。
KEEP_DAYS = 7
KEEP_SECONDS = KEEP_DAYS * 24 * 3600
#: ディスクの上限（バイト、圧縮後）: 小さな VM のディスクを埋めない。
MAX_BYTES = 300 * 1024 * 1024
#: 期限切れを消す間隔（7 日を数時間ずれて消しても困らない）と、起動から最初に消すまで: 消すのはアーカイブの表を
#: まるごと見て CPU 数秒、その間は試合ページの書き込みが待つ。起動直後は物差しや集計の読み込みと重なっていた（2026-12-14）
SWEEP_SECONDS = 6 * 3600
SWEEP_FIRST = 20 * 60
#: 「使った」印をディスクに書き直すのは、前の印からこれだけ経ったときだけ（1 ページで何十回も書かない）。
TOUCH_SECONDS = 600
#: 裏の書き込みの待ち行列: いっぱいなら今回の分はメモリにだけ置く（次に読んだときにまた書く）。
QUEUE_SIZE = 256
#: 裏で書き始めるのを遅らせる秒数: 答えを読んだページを先に返す。Python は 1 度に 1 つのスレッドしか進まず、VM は
#: CPU を半分しか使えない: 同時に書くと、その分だけページが遅れる（2026-12-25）。
AFTER_PAGE = 1.0


def _key_text(key) -> str:
    return json.dumps(list(key) if isinstance(key, tuple) else key, ensure_ascii=False, separators=(",", ":"))


def squeeze(data: bytes) -> bytes:
    """ディスクに残すものの圧縮: zlib の 6 より少し小さく、CPU は 1/8（試合の一覧で 7.3 → 0.9 ms、2026-12-25）。"""
    return zstd.compress(data, level=3)


def unsqueeze(blob: bytes) -> bytes:
    """``squeeze`` の前の形。2026-12-25 より前に残したもの（zlib）も読む。壊れていれば ValueError。"""
    try:
        return zstd.decompress(blob) if blob[:4] == b"\x28\xb5\x2f\xfd" else zlib.decompress(blob)
    except (zstd.ZstdError, zlib.error) as error:
        raise ValueError(str(error)) from None


def _pack(value) -> bytes:
    return squeeze(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL))


def _unpack(blob):
    return pickle.loads(unsqueeze(blob))  # noqa: S301 - このサーバー自身が instance/ に書いたもの


class Kept:
    """``cache.SplitCache`` と同じ使い方（get/put/drop/clear/keys）の、ディスクに残る答えの入れ物。
    値は (答え, 読んだ時刻)。``open`` するまではメモリだけ（テスト）。"""

    def __init__(self, size: int, heavy_size: int, heavy: tuple, kinds: tuple = (), clock=time.time):
        self.memory = SplitCache(size, heavy_size, heavy)
        #: ディスクに残す種類（キーの先頭）: 空なら全部
        self.kinds = frozenset(kinds)
        self.clock = clock
        self.path: Path | None = None
        self._db: sqlite3.Connection | None = None
        self._lock = threading.Lock()
        #: キー -> 最後に「使った」と書いた時刻
        self._touched: dict[str, float] = {}
        self._jobs: queue.Queue = queue.Queue(maxsize=QUEUE_SIZE)
        self._worker: threading.Thread | None = None
        #: 裏のスレッドで書く（サイトと PC アプリ）。False ならその場で（テスト）
        self.behind = False
        #: AFTER_PAGE を待たずに書く（flush）
        self._hurry = threading.Event()

    # -- ディスク ---------------------------------------------------------------------------------------

    def open(self, path) -> None:
        self.path = Path(path)  # 開くのは最初に読み書きするとき

    def _connect(self) -> sqlite3.Connection | None:
        if self._db is None and self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(self.path, check_same_thread=False, timeout=5)
                try:
                    db.execute("PRAGMA auto_vacuum = INCREMENTAL")  # 新しいファイルだけに効く: 消した分を返せる
                    db.execute("PRAGMA journal_mode = WAL")
                    db.execute("PRAGMA synchronous = NORMAL")  # WAL では壊れない。書くたびの fsync をやめる
                    db.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS kept (
                            key TEXT PRIMARY KEY, kind TEXT, data BLOB, read REAL, used REAL, size INTEGER);
                        CREATE INDEX IF NOT EXISTS kept_used ON kept (used);
                        """
                    )
                except sqlite3.Error:
                    db.close()
                    raise
                self._db = db
            except sqlite3.DatabaseError as error:
                # 壊れたファイル: 横に除けて作り直す（残した答えは HenrikDev からまた読める）
                print(f"VAL Tracker: {self.path} を開けません: {error!r}", flush=True)
                broken, self.path = self.path, None
                with contextlib.suppress(OSError):
                    broken.replace(broken.with_name(broken.name + ".broken"))
                    self.path = broken
                    return self._connect()
        return self._db

    def close(self) -> None:
        self.flush()
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def _wanted(self, key) -> bool:
        kind = key[0] if isinstance(key, tuple) and key else key
        return not self.kinds or kind in self.kinds

    def _do(self, job) -> None:
        if self.behind:
            self._start()
            with contextlib.suppress(queue.Full):
                self._jobs.put_nowait(job)
            return
        self._run_job(job)

    def _start(self) -> None:
        with self._lock:
            if self._worker is not None:
                return
            self._worker = threading.Thread(target=self._loop, name="kept-writer", daemon=True)
            self._worker.start()

    def _loop(self) -> None:
        while True:
            rested = self._jobs.empty()
            job = self._jobs.get()
            if rested:
                self._hurry.wait(AFTER_PAGE)
            try:
                self._run_job(job)
            except Exception as error:  # 裏のスレッド: 何があってもサーバーは止めない
                print(f"VAL Tracker: 残した答えを書けませんでした: {error!r}", flush=True)
            finally:
                self._jobs.task_done()

    def flush(self, timeout: float = 10) -> None:
        """裏で書いているものを書き終えるまで待つ（テストと終わるとき）。"""
        if self._worker is None:
            return
        end = time.monotonic() + timeout
        self._hurry.set()
        while self._jobs.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.01)
        self._hurry.clear()

    def _run_job(self, job) -> None:
        kind, args = job
        with self._lock:
            db = self._connect()
            if db is None:
                return
            try:
                if kind == "put":
                    key, data, read, used = args
                    blob = _pack(data)
                    db.execute(
                        "INSERT OR REPLACE INTO kept VALUES (?, ?, ?, ?, ?, ?)",
                        (key, json.loads(key)[0] if key.startswith("[") else key, blob, read, used, len(blob)),
                    )
                elif kind == "touch":
                    db.executemany("UPDATE kept SET used = MAX(used, ?) WHERE key = ?", [(args[1], args[0])])
                elif kind == "drop":
                    db.execute("DELETE FROM kept WHERE key = ?", (args,))
                elif kind == "clear":
                    db.execute("DELETE FROM kept")
                db.commit()
            except (sqlite3.Error, pickle.PickleError, TypeError, AttributeError, OverflowError) as error:
                print(f"VAL Tracker: 残した答えを書けませんでした: {error!r}", flush=True)

    def _read(self, key: str):
        with self._lock:
            db = self._connect()
            if db is None:
                return None
            try:
                row = db.execute(
                    "SELECT data, read, used FROM kept WHERE key = ? AND used >= ?",
                    (key, self.clock() - KEEP_SECONDS),
                ).fetchone()
            except sqlite3.Error:
                return None
        if row is None:
            return None
        try:
            return _unpack(row[0]), float(row[1]), float(row[2])
        except Exception:  # 壊れた行・前の版の形: 無いものとして読み直す
            self._do(("drop", key))
            return None

    def sweep(self) -> int:
        """最後に使われてから KEEP_SECONDS を過ぎたものと、MAX_BYTES を超えた分（使われていない順）を消す。消した数。"""
        with self._lock:
            db = self._connect()
            if db is None:
                return 0
            try:
                before = db.total_changes
                db.execute("DELETE FROM kept WHERE used < ?", (self.clock() - KEEP_SECONDS,))
                total = db.execute("SELECT COALESCE(SUM(size), 0) FROM kept").fetchone()[0]
                if total > MAX_BYTES:
                    over, cut = total - MAX_BYTES, None
                    for used, size in db.execute("SELECT used, size FROM kept ORDER BY used"):
                        over -= size
                        if over <= 0:
                            cut = used
                            break
                    if cut is not None:
                        db.execute("DELETE FROM kept WHERE used <= ?", (cut,))
                gone = db.total_changes - before
                db.commit()
                if gone:
                    db.execute("PRAGMA incremental_vacuum")
                    db.commit()
            except sqlite3.Error as error:
                print(f"VAL Tracker: 古い答えを消せませんでした: {error!r}", flush=True)
                return 0
        # list(): ページのスレッドが同時に足しても「dictionary changed size during iteration」にしない（2026-12-14 の VM）
        self._touched = {key: at for key, at in list(self._touched.items()) if at >= self.clock() - KEEP_SECONDS}
        return gone

    def stats(self) -> dict:
        """持ち主の確認用: 件数、バイト数、一番古い「使った」時刻。"""
        with self._lock:
            db = self._connect()
            if db is None:
                return {"count": len(self.memory), "bytes": 0, "oldest": 0}
            try:
                count, size, oldest = db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(size), 0), MIN(used) FROM kept"
                ).fetchone()
            except sqlite3.Error:
                return {"count": 0, "bytes": 0, "oldest": 0}
        return {"count": count, "bytes": size, "oldest": oldest or 0}

    # -- SplitCache と同じ使い方 -------------------------------------------------------------------------

    def _touch(self, text: str) -> None:
        now = self.clock()
        if now - self._touched.get(text, 0) >= TOUCH_SECONDS:
            self._touched[text] = now
            self._do(("touch", (text, now)))

    def get(self, key, default=None):
        found = self.memory.get(key)
        if found is not None:
            if self.path is not None and self._wanted(key):
                self._touch(_key_text(key))
            return found
        if self.path is None or not self._wanted(key):
            return default
        text = _key_text(key)
        read = self._read(text)
        if read is None:
            return default
        data, at, _ = read
        self.memory.put(key, (data, at), KEEP_SECONDS)
        self._touch(text)
        return data, at

    def put(self, key, value, seconds: float) -> None:
        self.memory.put(key, value, seconds)
        if self.path is None or not self._wanted(key):
            return
        text, now = _key_text(key), self.clock()
        self._touched[text] = now
        self._do(("put", (text, value[0], float(value[1]), now)))

    def drop(self, key) -> None:
        self.memory.drop(key)
        if self.path is not None and self._wanted(key):
            self._do(("drop", _key_text(key)))

    def clear(self) -> None:
        self.memory.clear()
        if self.path is not None:
            self._do(("clear", None))

    def keys(self) -> list:
        return self.memory.keys()

    def __len__(self) -> int:
        return len(self.memory)


class Sweeper:
    """SWEEP_SECONDS ごとに、最後に検索されてから KEEP_DAYS 日経ったものを消す 1 本のスレッド:
    HenrikDev の答え（Kept）とプレイヤーの通算（archive.Archive。持ち主のアカウントは残す）。"""

    def __init__(self, kept: Kept, archive, own=lambda: set(), seconds: float = SWEEP_SECONDS):
        self.kept, self.archive, self.own, self.seconds = kept, archive, own, seconds
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        #: 最後に消した時刻と数（持ち主の確認用）
        self.last: dict = {}

    def once(self) -> dict:
        try:
            own = set(self.own())
        except Exception:  # 持ち主のファイルが読めない: 誰の分も消さないほうが安全
            return {}
        self.last = {"at": time.time(), "answers": self.kept.sweep(), "matches": self.archive.sweep(own)}
        return self.last

    def start(self) -> None:
        with self._lock:
            if self._thread is not None or self.seconds <= 0:
                return
            self._thread = threading.Thread(target=self._run, name="kept-sweeper", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        time.sleep(SWEEP_FIRST)  # 起動直後はページと集計を先に
        while True:
            try:
                self.once()
            except Exception as error:  # 裏のスレッド: 何があってもサーバーは止めない
                print(f"VAL Tracker: 古いものを消せませんでした: {error!r}", flush=True)
            time.sleep(self.seconds)
