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

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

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

    def clear(self) -> None:
        self.light.clear()
        self.heavy_box.clear()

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
        #: この時刻（clock）までは呼ばない: あちら（HenrikDev）が残りは無いと言った（hold）
        self._held = 0.0
        #: あちらが言った残り回数と、それが戻る時刻（note）: こちらの数え方より少なければ room はこちら
        self._remote: tuple[float, float] | None = None

    def note(self, remaining: float, reset: float | None) -> None:
        """HenrikDev が言った残り回数（X-RateLimit-Remaining）と戻るまでの秒数。裏の仕事（room を見るもの）は
        これで、あちらの数え方（試合 1 つごとに Riot への 1 回も数える）で先に引く。"""
        with self._lock:
            self._remote = (max(0.0, float(remaining)), self.clock() + max(1.0, min(float(reset or 60), 3600.0)))

    def hold(self, seconds: float) -> None:
        """``seconds`` 秒は呼ばない（HenrikDev の 429 や「残り 0 回」: こちらの数え方より正しい。HenrikDev は
        1 回の問い合わせに、あちらが Riot に聞いた回数も足して数える）。"""
        with self._lock:
            self._held = max(self._held, self.clock() + max(0.0, min(float(seconds), 3600.0)))

    def take(self) -> bool:
        with self._lock:
            now = self.clock()
            self._calls = [at for at in self._calls if at > now - self.seconds]
            if now < self._held or len(self._calls) >= self.count:
                return False
            self._calls.append(now)
            if self._remote and now < self._remote[1]:
                self._remote = (max(0.0, self._remote[0] - 1), self._remote[1])
            return True

    def wait(self) -> float:
        """次の 1 回が呼べるまでの秒数（今呼べれば 0）。"""
        with self._lock:
            now = self.clock()
            self._calls = [at for at in self._calls if at > now - self.seconds]
            held = max(0.0, self._held - now)
            if len(self._calls) < self.count:
                return held
            return max(held, self._calls[0] + self.seconds - now)

    def room(self) -> int:
        """今あと何回呼べるか。"""
        with self._lock:
            now = self.clock()
            self._calls = [at for at in self._calls if at > now - self.seconds]
            if now < self._held:
                return 0
            mine = self.count - len(self._calls)
            if self._remote and now < self._remote[1]:
                return min(mine, int(self._remote[0]))
            return mine
