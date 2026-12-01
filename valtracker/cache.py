"""最近の答えを置いておく小さなメモリ上の入れ物。項目ごとに秒数を決めて持つ。"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

#: 期限切れを掃除する間隔（秒）: 期限切れは get されるまで残るので、だれも聞かない答えが size 件まで溜まっていた
#: （2026-11-30: アーカイブが読んだ試合の束で、サーバーが 9 時間で RAM+スワップ 700 MB）
SWEEP_SECONDS = 60


class TTLCache:
    """最大 ``size`` 件。いっぱいになったら一番長く使われていないものから捨てる。期限切れは put のついでに捨てる。"""

    def __init__(self, size: int = 512, clock=time.monotonic):
        self.size, self.clock = size, clock
        self._items: OrderedDict[object, tuple[float, object]] = OrderedDict()
        self._lock = threading.Lock()
        self._swept = clock()

    def get(self, key, default=None):
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return default
            if item[0] < self.clock():
                del self._items[key]
                return default
            self._items.move_to_end(key)
            return item[1]

    def drop(self, key) -> None:
        with self._lock:
            self._items.pop(key, None)

    def __len__(self) -> int:
        return len(self._items)

    def put(self, key, value, seconds: float) -> None:
        with self._lock:
            now = self.clock()
            if now - self._swept >= SWEEP_SECONDS:
                self._swept = now
                for old in [old for old, (until, _) in self._items.items() if until < now]:
                    del self._items[old]
            self._items[key] = (now + seconds, value)
            self._items.move_to_end(key)
            while len(self._items) > self.size:
                self._items.popitem(last=False)


class SplitCache:
    """TTLCache と同じ使い方で、試合の束のような重い答え（キーの先頭が ``heavy`` のどれか）だけ小さい別の入れ物に置く。

    件数だけで数えると、1 件が試合 10〜20 個（ラウンドとキルのダイジェスト付き）の答えも 1 件で、
    1024 件ぶん溜まってサーバーが RAM+スワップ 600 MB を超えた（2026-11-30）。"""

    def __init__(self, size: int = 512, heavy_size: int = 96, heavy: tuple = (), clock=time.monotonic):
        self.heavy = frozenset(heavy)
        self.light = TTLCache(size, clock)
        self.heavy_box = TTLCache(heavy_size, clock)

    def _box(self, key) -> TTLCache:
        kind = key[0] if isinstance(key, tuple) and key else key
        return self.heavy_box if kind in self.heavy else self.light

    def get(self, key, default=None):
        return self._box(key).get(key, default)

    def drop(self, key) -> None:
        self._box(key).drop(key)

    def put(self, key, value, seconds: float) -> None:
        self._box(key).put(key, value, seconds)

    def keys(self) -> list:
        return list(self.light._items) + list(self.heavy_box._items)

    def __len__(self) -> int:
        return len(self.light) + len(self.heavy_box)


class Budget:
    """``seconds`` 秒の間に最大 ``count`` 回: HenrikDev キーの呼び出し回数は訪問者全員で分け合うので、
    検索が集中したら全員の分を使い切る前に待ってもらう。"""

    def __init__(self, count: int, seconds: float, clock=time.monotonic):
        self.count, self.seconds, self.clock = count, seconds, clock
        self._calls: list[float] = []
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            now = self.clock()
            self._calls = [at for at in self._calls if at > now - self.seconds]
            if len(self._calls) >= self.count:
                return False
            self._calls.append(now)
            return True

    def wait(self) -> float:
        """次の 1 回が呼べるまでの秒数（今呼べれば 0）。"""
        with self._lock:
            now = self.clock()
            self._calls = [at for at in self._calls if at > now - self.seconds]
            if len(self._calls) < self.count:
                return 0.0
            return max(0.0, self._calls[0] + self.seconds - now)

    def room(self) -> int:
        """今あと何回呼べるか。"""
        with self._lock:
            now = self.clock()
            self._calls = [at for at in self._calls if at > now - self.seconds]
            return self.count - len(self._calls)
