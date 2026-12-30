"""ランクの分布を、読んだ試合から求める（/ranks と、戦績ページの「この地域で上位 X%」）。

だれの試合を読むかは、試合にいた人をくじでたどって決める（walk.py）。どのランク帯にも同じくらい行くので、読んだ人のランクを
そのまま数えると上のランクが何倍にもなるが、あるランクの人が試合で何ランクの人と会うかは偏らない。ランク i の人が会った相手の
うちランク j の割合を P(i→j)、試合に出た数を n とすると、i と j が会った組の数はどちらから数えても同じなので
n(i)·P(i→j) = n(j)·P(j→i)。これを満たす n は、どのランクの人を多く読んだかに左右されない。組ごとに比を取ると数の少ない組で
大きくぶれるので、全部の組に一番よく合う n を、繰り返し計算で求める（可逆なマルコフ連鎖の最尤推定: shares）。

試合に出た数では、よく遊ぶ人ほど多く数えることになる。上のランクほどよく遊ぶので、読んだ人の試合の間隔から人の数に直す
（people）。"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping
from itertools import pairwise

#: 隣り合うランクは、会った数が無くてもこれだけ会ったことにする（読んだ試合が少なくて途中で切れると、上と下の比が決まらない）。
NEIGHBOURS = 0.5
#: 繰り返しは、どのランクの割合もこれより動かなくなるまで（多くてもこの回数）。
STILL = 1e-5
ROUNDS = 3000


def shares(met: Mapping[tuple[int, int], float]) -> dict[int, float]:
    """``met``: (試合を読んだ人のランク, その試合にいたほかの人のランク) -> 人数。
    返すのは ランク -> 試合に出た数のうちの割合（合計 1。よく遊ぶ人ほど多く数える）。"""
    counts = Counter({pair: float(count) for pair, count in met.items() if count > 0})
    if not counts:
        return {}
    tiers = sorted({tier for pair in counts for tier in pair})
    for low, high in pairwise(tiers):
        counts[low, high] += NEIGHBOURS
        counts[high, low] += NEIGHBOURS
    asked, pairs = Counter(), Counter()
    for (via, tier), count in counts.items():
        if not count:
            continue
        asked[via] += count
        pairs[via, tier] += count
        pairs[tier, via] += count
    found = Counter()
    for (tier, _), count in pairs.items():
        found[tier] += count
    for _ in range(ROUNDS):
        rate = {tier: asked[tier] / found[tier] for tier in tiers}
        fresh = Counter()
        for (tier, other), count in pairs.items():
            fresh[tier] += count / (rate[tier] + rate[other])
        total = fresh.total()
        moved = max(abs(fresh[tier] / total - found[tier]) / found[tier] for tier in tiers)
        found = Counter({tier: fresh[tier] / total for tier in tiers})
        if moved < STILL:
            break
    return dict(found)


def people(shares: Mapping[int, float], rests: Mapping[int, tuple[float, float]]) -> dict[int, float]:
    """``shares``（試合に出た数での割合）を、人の数での割合に直す。``rests``: ランク -> (読んだ人の数, その人たちの試合の間隔
    （日）の合計)。1 人の試合の数は間隔に反比例する。ランクごとの平均はぶれるので、ランクに沿ったなめらかな線（対数の直線）に
    してから使う。"""
    points = [(tier, count, math.log(total / count)) for tier, (count, total) in rests.items() if count and total > 0]
    weight = sum(count for _, count, _ in points)
    if not weight:
        return dict(shares)
    middle = sum(tier * count for tier, count, _ in points) / weight
    level = sum(value * count for _, count, value in points) / weight
    wide = sum(count * (tier - middle) ** 2 for tier, count, _ in points)
    slope = sum(count * (tier - middle) * (value - level) for tier, count, value in points) / wide if wide else 0.0
    found = {tier: share * math.exp(slope * (tier - middle)) for tier, share in shares.items()}
    total = sum(found.values())
    return {tier: share / total for tier, share in found.items()}
