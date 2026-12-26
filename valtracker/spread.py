"""ランクの本当の分布を、偏った標本から求める（/ranks と、戦績ページの「この地域で上位 X%」）。

このサイトが読む試合は、どのランク帯も同じくらい見えるように選んだ人のもの（activity.Collector）と、訪問者が調べた人の
もの（上のランクが多い）。読んだ試合のランクをそのまま数えると、上のランクが実際の何倍にもなる: アジア太平洋で「ダイヤモンド 1
以上が 62%」と出ていた（2026-12-26）。

偏っているのは「だれの試合を読んだか」だけで、あるランクの人が試合で何ランクの人と会うかは偏らない。ランク i の人が会った
相手のうちランク j の割合を P(i→j)、本当の人数を n とすると、i と j が会った組の数はどちらから数えても同じなので
n(i)·P(i→j) = n(j)·P(j→i)。これを満たす n は、だれの試合を読んだかに左右されない。組ごとに比を取ると数の少ない組で大きく
ぶれるので、全部の組に一番よく合う n を、繰り返し計算で求める（可逆なマルコフ連鎖の最尤推定）。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from itertools import pairwise

#: 隣り合うランクは、会った数が無くてもこれだけ会ったことにする（読んだ試合が少なくて途中で切れると、上と下の比が決まらない）。
NEIGHBOURS = 0.5
#: 繰り返しは、どのランクの割合もこれより動かなくなるまで（多くてもこの回数）。
STILL = 1e-5
ROUNDS = 3000


def shares(met: Mapping[tuple[int, int], float]) -> dict[int, float]:
    """``met``: (試合を読むきっかけになった人のランク, その試合にいたほかの人のランク) -> 人数。
    返すのは ランク -> 全体に占める割合（合計 1、1 試合に 1 人 1 件。よく遊ぶ人ほど多く数える）。"""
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
