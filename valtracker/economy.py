"""試合の経済の目安（/economy）: ラウンドの勝ち負けとスパイクの設置から、次のラウンドの初めに両チームが最低限
受け取るクレジット（キルの分を除く）。ゲームのルール（Riot のパッチノート）どおり:

- 勝ち 3,000。負けは連敗の数で 1,900 → 2,400 → 2,900（3 連敗から）。勝つと連敗は 0 に戻る
- スパイクを設置したラウンドは攻撃側の全員に +300（勝っても負けても）
- 1 ラウンド目と 13 ラウンド目（攻守交代）は全員 800 から。前半の連敗は持ち越さない
- 12 対 12 のあとの延長は毎ラウンド全員 5,000 から（受け取りは関係ない）。攻守は毎ラウンド入れ替わる
- 持てるのは 9,000 まで。キル 1 つ 200
- 負けたチームで生き残った人の例外（設置されずに生き残った攻撃側・爆発後に生き残った防衛側は負けボーナスの代わりに
  1,000）は人ごとなので数えない（ページに書く）

勝ち負けは訪問者のチームから見た並び（``W``・``L``）、設置は各ラウンド ``1``・``0``。"""

from __future__ import annotations

import re

WIN = 3000
LOSS = (1900, 2400, 2900)
PLANT = 300
KILL = 200
PISTOL = 800
OVERTIME = 5000
MOST = 9000
SAVED = 1000
HALF = 12
#: 延長なしで勝つラウンド数。
TO_WIN = 13
#: 受け付けるラウンド数（延長が長くても足りる数）。
MOST_ROUNDS = 40
RESULTS = re.compile(r"[WL]{0,40}")
PLANTS = re.compile(r"[01]{0,40}")


def loss_bonus(streak: int) -> int:
    """``streak`` 連敗目の負けボーナス。"""
    return LOSS[min(max(streak, 1), len(LOSS)) - 1]


def side_of(number: int, first: str) -> str:
    """``number`` ラウンド目（1 から）の、最初に ``first``（"attack" / "defend"）だったチームの攻守。"""
    other = "defend" if first == "attack" else "attack"
    if number <= HALF:
        return first
    if number <= 2 * HALF:
        return other
    # 延長: 25 ラウンド目は前半の攻守、その後は毎ラウンド入れ替わる
    return first if (number - 2 * HALF) % 2 == 1 else other


def reset_after(number: int) -> int | None:
    """``number`` ラウンド目のあと、次のラウンドに全員がそろえられる額（無ければ None）。"""
    if number == HALF:
        return PISTOL
    if number >= 2 * HALF:
        return OVERTIME
    return None


def over(results: str) -> bool:
    """試合が終わっているか（13 先取、12 対 12 からは 2 ラウンド差）。"""
    won, lost = results.count("W"), results.count("L")
    if won + lost <= 2 * HALF:
        return max(won, lost) >= TO_WIN and not (won == lost == HALF)
    return abs(won - lost) >= 2


def _income(won: bool, streak: int, attacking: bool, planted: bool) -> int:
    return (WIN if won else loss_bonus(streak)) + (PLANT if attacking and planted else 0)


def plan(results: str, plants: str, first: str) -> dict:
    """ラウンドごとの両チームの受け取りと連敗、次のラウンドの見込み。

    ``rounds``: [{number, side, won, planted, mine, theirs, my_streak, their_streak, reset}]（``mine`` / ``theirs`` は
    そのラウンドのあとに受け取る額。次のラウンドが全員同じ額から始まるなら ``reset`` にその額）。
    ``next``: 次のラウンドの番号・攻守・始まりの額か、勝ったとき / 負けたときの受け取り（自分・相手）。"""
    results = results[:MOST_ROUNDS] if RESULTS.fullmatch(results or "") else ""
    plants = (plants or "") if PLANTS.fullmatch(plants or "") else ""
    plants = plants[: len(results)].ljust(len(results), "0")
    first = first if first in ("attack", "defend") else "attack"
    rounds = []
    mine = theirs = 0  # 連敗の数
    for index, result in enumerate(results):
        number = index + 1
        if number == HALF + 1:
            mine = theirs = 0
        side = side_of(number, first)
        won = result == "W"
        planted = plants[index] == "1"
        mine = 0 if won else mine + 1
        theirs = theirs + 1 if won else 0
        rounds.append(
            {
                "number": number,
                "side": side,
                "won": won,
                "planted": planted,
                "mine": _income(won, mine, side == "attack", planted),
                "theirs": _income(not won, theirs, side == "defend", planted),
                "my_streak": mine,
                "their_streak": theirs,
                "reset": reset_after(number),
            }
        )
        if over(results[:number]):
            results = results[:number]
            break
    score = (results.count("W"), results.count("L"))
    if over(results):
        return {"rounds": rounds, "score": score, "over": True, "next": None}
    number = len(results) + 1
    side = side_of(number, first)
    starts = PISTOL if number in (1, HALF + 1) else OVERTIME if number > 2 * HALF else None
    mine_now = 0 if number == HALF + 1 else mine
    theirs_now = 0 if number == HALF + 1 else theirs
    coming = {
        "number": number,
        "side": side,
        "starts": starts,
        # このラウンドのあとに受け取る額（設置なし / 攻撃側が設置）: 勝ったとき・負けたとき
        "if_won": (WIN, WIN + (PLANT if side == "attack" else 0)),
        "if_lost": (loss_bonus(mine_now + 1), loss_bonus(mine_now + 1) + (PLANT if side == "attack" else 0)),
        "they_if_won": (WIN, WIN + (PLANT if side == "defend" else 0)),
        "they_if_lost": (loss_bonus(theirs_now + 1), loss_bonus(theirs_now + 1) + (PLANT if side == "defend" else 0)),
        "last": reset_after(number) is not None,
    }
    return {"rounds": rounds, "score": score, "over": False, "next": coming}
