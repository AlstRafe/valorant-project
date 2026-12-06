"""プレイの時間帯と連戦（プレイヤーページ「時間帯と連戦」）: 勝ち負けの付いた試合を、訪問者の時計の時間帯・曜日、
その日の何試合目（1 時間あいたら別の続け遊び）、前の試合の勝ち負けで分けて、勝率と K/D を出す。

tracker.gg などは時間帯をグラフにするだけで、続けて遊ぶと勝てなくなるか（何試合目から落ちるか）・負けの直後に
崩れるかは出さない。数が少ない欄は勝率を言わない（FEW 未満は試合数だけ）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

#: 全体でこれだけ勝ち負けのある試合が無ければ出さない
ENOUGH = 10
#: 1 欄で勝率を言う試合数
FEW = 3
#: これ以上あいたら別の続け遊び（秒）
BREAK = 3600
#: 時間帯（訪問者の時計の時、始まり〜終わり）
SLOTS = ((0, 6), (6, 12), (12, 18), (18, 24))
#: 何試合目（最後は「以上」）
NTH = 5


def _cell(results: list[tuple[bool, int, int]]) -> dict:
    games = len(results)
    wins = sum(1 for won, _, _ in results if won)
    kills = sum(kills for _, kills, _ in results)
    deaths = sum(deaths for _, _, deaths in results)
    return {
        "games": games,
        "wins": wins,
        "losses": games - wins,
        "win_rate": round(100 * wins / games) if games >= FEW else None,
        "kd": (round(kills / deaths, 2) if deaths else float(kills)) if games >= FEW else None,
    }


def _best(cells: list[dict]) -> int | None:
    """勝率がいちばん高い欄（FEW 以上で、ほかと差があるときだけ）。"""
    rated = [(cell["win_rate"], index) for index, cell in enumerate(cells) if cell["win_rate"] is not None]
    if len(rated) < 2 or max(rated)[0] == min(rated)[0]:
        return None
    return max(rated)[1]


def habits(rows: list[dict], offset_hours: float) -> dict | None:
    """``rows``（views.match_row の行、新しい順）から。勝ち負けのある試合が ENOUGH 未満なら None。
    ``{"games", "slots": [欄 × 4], "days": [月〜日], "nth": [1〜NTH 試合目], "after": {"win", "loss"}, "best_slot",
    "best_day", "drop"（何試合目から勝率が全体より 10 点以上落ちるか、なければ None）, "tilt"（負けの直後の勝率が
    勝ちの直後より 10 点以上低い）}``。欄は ``{"games", "wins", "losses", "win_rate", "kd"}``。"""
    zone = timezone(timedelta(hours=offset_hours))
    played = [
        row
        for row in rows
        if row.get("standard", True)
        and isinstance(row.get("started"), datetime)
        and row.get("line")
        and row.get("result", {}).get("won") in (True, False)
    ]
    if len(played) < ENOUGH:
        return None
    played.sort(key=lambda row: row["started"])
    slots: list[list] = [[] for _ in SLOTS]
    days: list[list] = [[] for _ in range(7)]
    nth: list[list] = [[] for _ in range(NTH)]
    after: dict[str, list] = {"win": [], "loss": []}
    count = 0
    last_end: float | None = None
    last_won: bool | None = None
    for row in played:
        moment = row["started"].astimezone(zone)
        result = (bool(row["result"]["won"]), int(row["line"].get("kills") or 0), int(row["line"].get("deaths") or 0))
        hour = moment.hour
        slots[next(index for index, (low, high) in enumerate(SLOTS) if low <= hour < high)].append(result)
        days[moment.weekday()].append(result)
        begin = row["started"].timestamp()
        if last_end is None or begin - last_end > BREAK:
            count = 0
            last_won = None
        count += 1
        nth[min(count, NTH) - 1].append(result)
        if last_won is not None:
            after["win" if last_won else "loss"].append(result)
        last_won = result[0]
        last_end = begin + (row.get("length") or 0) / 1000
    total = _cell([result for cell in slots for result in cell])
    nth_cells = [_cell(cell) for cell in nth]
    drop = next(
        (
            number
            for number, cell in enumerate(nth_cells, 1)
            if number > 1 and cell["win_rate"] is not None and cell["win_rate"] <= total["win_rate"] - 10
        ),
        None,
    )
    after_cells = {key: _cell(value) for key, value in after.items()}
    tilt = (
        after_cells["win"]["win_rate"] is not None
        and after_cells["loss"]["win_rate"] is not None
        and after_cells["loss"]["win_rate"] <= after_cells["win"]["win_rate"] - 10
    )
    slot_cells = [_cell(cell) for cell in slots]
    day_cells = [_cell(cell) for cell in days]
    return {
        "games": total["games"],
        "win_rate": total["win_rate"],
        "slots": slot_cells,
        "days": day_cells,
        "nth": nth_cells,
        "after": after_cells,
        "best_slot": _best(slot_cells),
        "best_day": _best(day_cells),
        "drop": drop,
        "tilt": tilt,
    }
