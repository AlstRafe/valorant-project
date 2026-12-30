"""裏の収集（activity.Collector）が、次にだれの試合を読むか。

試合にいた人から次の人をくじで選び、その人の試合を読み、またそこにいた人から選ぶ……と、地域ごとに 1 本の道を歩く。
しばらく歩くと、ある人に当たる回数はその人が遊んだ試合の数に比例し、だれから歩き始めたかに左右されなくなる。ただ、そのままでは
人の少ない上のランクへほとんど行かないので、人の多いランクへ移るくじを当たりにくくする（メトロポリス法）。上のランクにも
よく行き、それでいて「そのランクの人のうち、だれに当たるか」は偏らない。ランク分布（spread.py）はこれが前提。

前は、訪問者が調べた人の試合と、ランク帯が均等になるように選んだ人の試合から数えていた。どちらも上のランクの試合で見つけた人が
多く、同じゴールドでも「上のランクと当たる強いゴールド」ばかりになって、上のランクが多く出た（プラチナ 1 以上が 67%。
ほかのサイトでは 3〜4 割。2026-12-31）。"""

from __future__ import annotations

import json
import random

#: コンペティティブのランクのおおよその割合（%）。くじの当たりやすさだけに使うので、ずれていても答えは偏らない
#: （ランク帯ごとの行く回数が変わるだけ）。
TYPICAL = dict(
    enumerate(
        (1.0, 2.0, 3.0, 5.5, 6.5, 5.5, 8.5, 7.5, 6.0, 8.5, 7.0, 5.0, 6.8, 5.0, 3.5, 4.6, 3.4, 2.4, 3.2, 2.1, 1.3, 1.4)
        + (0.35, 0.15, 0.05),
        3,
    )
)
#: 歩き始め: 上のランク（ランキングの人）から始めたら MIDDLE までは自分より下の人へ下り、それから YOUNG 人は数えない。
MIDDLE = 14
YOUNG = 40


#: ランク -> くじの引かれやすさ。ランク分布の、偶然のぶれが一番小さくなる（人の数だけ行くのと、どのランクにも同じだけ行くのとの間）
GENTLE = {tier: share**-0.5 for tier, share in TYPICAL.items()}


def evenly(bands) -> dict[int, float]:
    """同じく、``bands``（(名前, 最初, 最後)）のどれにも同じくらい行くもの（ランク帯ごとの数字用。分布は 1.4 倍ほどぶれる）。"""
    return {
        tier: 1 / (share * (last - first + 1))
        for _, first, last in bands
        for tier, share in TYPICAL.items()
        if first <= tier <= last
    }


class Walk:
    """1 つの地域の道。``tier``: いまいる人のランク、``via``: そこへ来た試合、``near``: その人の新しい試合 2 つまで（``[ID,
    ほかの人たち [puuid, ランク]]``。来たのと違う試合が先）、``steps``: 数えた人の数（負: まだ慣らし）。

    くじは試合ごとに引く: 先に来たのと違う試合から、外れたらもう一方から、当たるまで交互に。来た試合へ戻るくじを先に引くと、
    同じ所を行ったり来たりして道が進まない。"""

    def __init__(self, pulls: dict[int, float], steps: int = -YOUNG, tier: int = 0, via: str = "", near=()):
        self.pulls, self.steps, self.tier, self.via, self.near = pulls, steps, tier, via, list(near)

    @classmethod
    def load(cls, pulls: dict[int, float], text: str) -> Walk:
        try:
            steps, tier, via, near = json.loads(text)
            near = [[str(game), [[str(who), int(rank)] for who, rank in others]] for game, others in near]
            if int(tier) not in pulls or not all(others for _, others in near):
                near = []
            return cls(pulls, int(steps), int(tier), str(via), near)
        except TypeError, ValueError:
            return cls(pulls)

    def dump(self) -> str:
        return json.dumps([self.steps, self.tier, self.via, self.near], separators=(",", ":"))

    def _chance(self, tier: int) -> float:
        """いまいる人から ``tier`` の人へ移るくじの当たりやすさ（0〜1）。"""
        return min(1.0, self.pulls[tier] / self.pulls[self.tier])

    def _misses(self) -> list[float]:
        """``near`` の試合ごとの、くじが外れる割合。"""
        return [1 - sum(self._chance(tier) for _, tier in others) / len(others) for _, others in self.near]

    def pick(self) -> str:
        """次に読む人。候補が無ければ ""（歩き始め）。"""
        if not self.near:
            return ""
        if self.steps == -YOUNG and self.tier > MIDDLE:
            self.via, others = self.near[0]
            return random.choice([item for item in others if item[1] < self.tier] or others)[0]
        misses = self._misses()
        first = 1 - misses[0]
        then = misses[0] * (1 - misses[1]) if len(misses) > 1 else 0.0
        self.via, others = self.near[0] if random.random() * (first + then) < first else self.near[1]
        return random.choices(others, [self._chance(tier) for _, tier in others])[0][0]

    def drop(self, puuid: str) -> None:
        """読む試合の無かった人: 候補から外す。だれも残らなければ歩き始めから。"""
        near = [[game, [item for item in others if item[0] != puuid]] for game, others in self.near]
        self.near = [item for item in near if item[1]]
        if not self.near:
            self.steps = -YOUNG

    def arrive(self, tier: int, games: list) -> float:
        """``tier`` の人に着いた。``games``: その人の新しい試合（``near`` と同じ形、新しい順）。この人を何人分に数えるかを返す
        （慣らしの間は 0）: 外れくじは「もう一度この人」なので、くじの当たりにくい人ほど長くいたことになる。"""
        self.tier, self.near = tier, sorted(games, key=lambda item: item[0] == self.via)[:2]
        if self.steps == -YOUNG and tier > MIDDLE:
            return 0.0
        self.steps += 1
        if self.steps <= 0:
            return 0.0
        misses = self._misses()
        both = misses[0] * misses[-1]
        return (1 + misses[0]) / (1 - both) if len(misses) > 1 else 1 / (1 - misses[0])
