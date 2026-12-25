"""戦績ページの「次の試合の目標」: 直近の試合から、直すと一番効くものを 3 つまで選び、次の 1 試合で「できた」と言える
目標にする。tracker.gg などは弱い数字に色を付けるだけで、何をどこまですればよいかは言わない。

選ぶ材料はページにもう出ている数字だけ（新しく何も読まない）:
- 同じ試合の人の平均より悪い数字（stats._versus_lobby）。目標は自分と平均の真ん中（いきなり平均は遠い）
- 攻守の片寄り、続けて遊ぶと落ちる勝率・負けた直後の勝率（habits.py）、同じ場所で繰り返すデス（heatmap.py）
できたかどうかは直近 TRACKED 回の試合から自動で数える。平均に追いつけば材料から外れ、次の目標に替わる。

文は（日本語, 埋める値）の組で返し、テンプレートが訳す（locale.py）。"""

from __future__ import annotations

import math
from datetime import datetime

from valtracker.habits import BREAK
from valtracker.insights import DRILLS
from valtracker.util import as_dict, as_list

#: 出す目標の数、少なくともこれだけは出す数、できたかどうかを見る回数、比べるのに要る試合数。
SHOWN = 3
FILLED = 2
TRACKED = 5
ENOUGH = 5
#: 数字ごとの差の重み（FK・FD は回数が少なくて割合が大きく揺れ、KAST は 1 割の差でも大きい）。
WEIGHTS = {"hs": 0.7, "kd": 1.0, "acs": 1.2, "adr": 1.2, "kast": 2.5, "fk": 0.35, "fd": 0.35}
#: どれも「撃ち合いの量」を表す数字: このうち一番悪いものだけを目標にする。
SAME = {"kd", "acs", "adr"}
#: 攻守の差（ポイント）がこれ以上なら片寄り。片側で取るラウンドの目標。
LEAN = 10
SIDE_GOAL = 6
#: 同じ場所のデスを目標にする回数と、キルとの差。
PLACE_DEATHS, PLACE_BEHIND = 5, 3
#: 負けたあとにあける時間（秒）。
REST = 600

#: 数字 -> （何の数字か, 目標）。
STATS = {
    "hs": ("弾が頭に当たった割合。同じ試合の人の平均は {other}", "HS率 {goal}% 以上"),
    "kd": ("1 デスあたりのキル。同じ試合の人の平均は {other}", "K/D {goal} 以上"),
    "acs": ("1 ラウンドあたりのスコア（ACS）。同じ試合の人の平均は {other}", "ACS {goal} 以上"),
    "adr": ("1 ラウンドあたりのダメージ。同じ試合の人の平均は {other}", "1 ラウンド平均 {goal} ダメージ以上"),
    "kast": (
        "キル・アシスト・生存・トレードのどれかがあったラウンド。同じ試合の人の平均は {other}",
        "KAST {goal}% 以上",
    ),
    "fk": ("最初のキルを取ったラウンド。同じ試合の人の平均は {other}", "ファーストキル {goal} 回以上"),
    "fd": ("最初に倒されたラウンド。同じ試合の人の平均は {other}", "ファーストデス {goal} 回以下"),
}
SIDES = {
    "atk": ("攻撃側のラウンド勝率。防衛側は {other}", "攻撃側で {goal} ラウンド以上取る"),
    "def": ("防衛側のラウンド勝率。攻撃側は {other}", "防衛側で {goal} ラウンド以上取る"),
}
DROP = ("続けて遊んだときの {count} 試合目の勝率。全体は {other}", "{count} 試合目の前に 1 時間あける")
TILT = ("負けた直後の試合の勝率。勝った直後は {other}", "負けたら 10 分あけてから次を始める")
PLACE = ("{place}（{map}）で倒された回数。そこで取ったキルは {other}", "次の{map}では、{place}で立つ位置を変える")
#: 片寄り・習慣・場所の直し方（数字のものは insights.DRILLS）。
HOW = {
    "drop": "続けるほど判断が雑になりやすい。先に終わる時刻を決めておく。",
    "tilt": "取り返そうとして急ぐと連敗しやすい。席を立ってから次へ。",
    "place": "毎回同じ角度で待つと先に撃たれる。一拍遅れて出るか、アビリティで確認してから。",
}
#: ページの文（tests/test_i18n.py が使う）。
WORDS = (*(text for pair in (*STATS.values(), *SIDES.values(), DROP, TILT, PLACE) for text in pair), *HOW.values())


def _shown(key: str, value: float) -> str:
    if key in ("fk", "fd"):
        return f"{100 * value:.0f}%"  # ラウンドあたりの回数 -> ラウンドの割合
    return f"{value:.2f}" if key == "kd" else f"{value:.0f}%" if key in ("hs", "kast") else f"{value:.0f}"


def _goal(key: str, mine: float, lobby: float, rounds: float) -> float:
    """自分と平均の真ん中。1 試合で確かめられる形に丸める（回数は 1 以上）。"""
    middle = (mine + lobby) / 2
    if (mine >= lobby) != (key == "fd"):  # もう平均より良い: 自分より 1 割上
        middle = mine * (0.9 if key == "fd" else 1.1)
    if key == "fd":
        return max(1, math.floor(middle * rounds))
    if key == "fk":
        return max(1, math.ceil(middle * rounds))
    return round(middle, 2) if key == "kd" else math.ceil(middle)


def _stats(rows: list[dict], lobby: list[dict], ahead: bool = False) -> list[dict]:
    """平均より悪い数字（差の大きい順）。``ahead``: 平均より悪くない数字（差の小さい順）。"""
    if len(rows) < ENOUGH:
        return []
    rounds = sum(row["rounds"] for row in rows) / len(rows)
    weak = [item for item in lobby if bool(item.get("worse")) != ahead and item["key"] in STATS]
    weak.sort(key=lambda item: item["score"] * WEIGHTS[item["key"]])
    found, taken = [], set()
    for item in weak:
        key = item["key"]
        if key in SAME and taken & SAME:
            continue
        taken.add(key)
        goal = _goal(key, item["mine"], item["lobby"], rounds)
        met = []
        for row in rows[:TRACKED]:
            value = row["line"].get(key)
            met.append(None if value is None else value <= goal if key == "fd" else value >= goal)
        what, aim = STATS[key]
        found.append(
            {
                "key": key,
                "big": _shown(key, item["mine"]),
                "what": (what, {"other": _shown(key, item["lobby"])}),
                "goal": (aim, {"goal": f"{goal:.2f}" if key == "kd" else goal}),
                "how": DRILLS[key][1],
                "met": met,
                "ahead": ahead,
                "stat": True,
            }
        )
    return found


def _side(rows: list[dict], sides: dict) -> dict | None:
    """攻守のどちらかが LEAN ポイント以上低い。"""
    atk, defence = sides.get("atk_rate"), sides.get("def_rate")
    if atk is None or defence is None or abs(atk - defence) < LEAN or len(rows) < ENOUGH:
        return None
    key = "atk" if atk < defence else "def"
    met = []
    for row in rows[:TRACKED]:
        won = (as_dict(row.get("side")).get(key) or (None,))[0]
        met.append(None if won is None else won >= SIDE_GOAL)
    what, aim = SIDES[key]
    return {
        "key": key,
        "big": f"{min(atk, defence)}%",
        "what": (what, {"other": f"{max(atk, defence)}%"}),
        "goal": (aim, {"goal": SIDE_GOAL}),
        "how": DRILLS[key][1],
        "met": met,
    }


def _gaps(rows: list[dict]) -> list[tuple[dict, float | None]]:
    """新しい順の（試合, その前の試合の終わりからの秒数）。"""
    found = []
    timed = [row for row in rows if isinstance(row.get("started"), datetime)]
    for row, before in zip(timed, [*timed[1:], None], strict=True):
        if before is None:
            found.append((row, None))
            continue
        ended = before["started"].timestamp() + (before.get("length") or 0) / 1000
        found.append((row, row["started"].timestamp() - ended))
    return found


def _habit(rows: list[dict], habits: dict | None) -> dict | None:
    """続けて遊ぶと落ちる、または負けた直後に落ちる。"""
    if not habits:
        return None
    gaps = _gaps(rows)
    if habits.get("drop"):
        count = habits["drop"]
        runs, length = [], 0  # 続けて遊んだ試合数（新しい順）
        for _, gap in gaps:
            length += 1
            if gap is None or gap > BREAK:
                runs.append(length)
                length = 0
        return {
            "key": "drop",
            "big": f"{habits['nth'][count - 1]['win_rate']}%",
            "what": (DROP[0], {"count": count, "other": f"{habits['win_rate']}%"}),
            "goal": (DROP[1], {"count": count}),
            "how": HOW["drop"],
            "met": [run < count for run in runs[:TRACKED]],
            "runs": True,
        }
    if habits.get("tilt"):
        after = habits["after"]
        lost = {id(row) for row in rows if as_dict(row.get("result")).get("won") is False}
        met = [
            gap >= REST
            for (_, gap), (before, _) in zip(gaps, gaps[1:], strict=False)
            if gap is not None and id(before) in lost
        ]
        return {
            "key": "tilt",
            "big": f"{after['loss']['win_rate']}%",
            "what": (TILT[0], {"other": f"{after['win']['win_rate']}%"}),
            "goal": (TILT[1], {}),
            "how": HOW["tilt"],
            "met": met[:TRACKED],
            "runs": True,
        }
    return None


def _place(heat_maps: list[dict]) -> dict | None:
    """デスを繰り返している場所のうち、キルとの差が一番大きいもの。"""
    worst = [
        (heat["worst"]["deaths"] - heat["worst"]["kills"], heat)
        for heat in heat_maps
        if heat.get("worst") and heat["worst"]["deaths"] >= PLACE_DEATHS
    ]
    if not worst:
        return None
    behind, heat = max(worst, key=lambda item: item[0])
    if behind < PLACE_BEHIND:
        return None
    place = heat["worst"]
    named = {"map": heat["name"], "place": place["name"]}
    return {
        "key": "place",
        "big": str(place["deaths"]),
        "what": (PLACE[0], named | {"other": place["kills"]}),
        "goal": (PLACE[1], named),
        "how": HOW["place"],
        "met": [],
        "to": "heat-title",
    }


def points(rows: list[dict], summary: dict, heat_maps: list[dict]) -> list[dict]:
    """目標（最大 SHOWN）: ``[{"key", "big", "what", "goal", "how", "met": [できたか（新しい順）], "hit", "of",
    "stat": 数字の目標か, "ahead": もう平均以上か}]``。
    数字 → 片寄り・習慣・場所 → 数字 の順に混ぜる（同じ種類ばかりにしない）。"""
    if not summary:
        return []
    counted = [
        row for row in rows if row.get("line") and row.get("standard", True) and row.get("rounds") and row.get("lobby")
    ]
    numbers = _stats(counted, as_list(summary.get("lobby")))
    others = [
        found
        for found in (
            _side(counted, as_dict(summary.get("sides"))),
            _habit([row for row in rows if row.get("standard", True)], summary.get("habits")),
            _place(heat_maps)
            if any(row.get("standard", True) for row in rows)
            else None,  # デスマッチは湧く場所が毎回違う
        )
        if found
    ]
    mixed = [*numbers[:1], *others[:1], *numbers[1:2], *others[1:], *numbers[2:]]
    if len(mixed) < FILLED:  # 弱いところが少ない人には、平均との差が小さい数字を伸ばす目標で足す
        same = any(found["key"] in SAME for found in mixed)
        more = _stats(counted, as_list(summary.get("lobby")), ahead=True)
        mixed += [found for found in more if not (same and found["key"] in SAME)][: FILLED - len(mixed)]
    for found in mixed:
        met = [value for value in found["met"] if value is not None]
        found["met"], found["hit"], found["of"] = met, sum(met), len(met)
        found.setdefault("ahead", False)
        found.setdefault("stat", False)
    return mixed[:SHOWN]
