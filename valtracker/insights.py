"""プレイヤーの「分析」ページ（/p/<name>/<tag>/analysis）の数値。プレイヤーページと同じ試合の行（views.match_row）
から計算する: HenrikDev や Riot にはもう頼まない（ページを開いた人の分だけ CPU を少し使う）。

- エージェント × マップの勝率の表（ヒートマップ）
- 命中部位（頭・体・脚）の試合ごとの推移
- マップ別の勝率の見込み（少ない試合の勝率は全体の勝率に寄せる: ベイズの平均）
- 購入（エコ・フルバイなど）ごとのラウンド勝率と、試合ごとのエコレーティング
- アビリティの使用回数（ラウンドあたり）とアビリティでのキル
- ハイライト（エース、4 キル、1v3 以上のクラッチ、30 キル以上）
- 一緒に並んだ人との相性（一緒のときの勝率と ACS を、そうでないときと比べる）
- 練習メニュー（ロビーより弱い数字から）

どれも「行が足りなければ出さない」。保存した薄い成績（``row["thin"]``）にはラウンド・キル・購入が無い。"""

from __future__ import annotations

import csv
import io
import json

from valtracker.util import as_dict, as_list, to_int

#: 見込みで全体の勝率に寄せる重さ（この数の試合を全体の勝率で戦ったとみなす）。
PRIOR_GAMES = 6
#: 表に出すエージェントとマップの最大数。
GRID_AGENTS, GRID_MAPS = 8, 12
#: 推移の線の最大の点数（古いものから平均してまとめる）。
TREND_POINTS = 40
#: ハイライトの最大数。
HIGHLIGHTS = 12
#: 相性: 一緒に並んだ回数がこれ未満の人は出さない。
MATE_GAMES = 2

#: アビリティの枠（valorant-api.com の slot）と HenrikDev / Riot の名前。
SLOTS = {
    "Grenade": ("grenade", "c", "c_cast", "grenadeCasts"),
    "Ability1": ("ability1", "q", "q_cast", "ability1Casts"),
    "Ability2": ("ability2", "e", "e_cast", "ability2Casts"),
    "Ultimate": ("ultimate", "x", "x_cast", "ultimateCasts"),
}
#: キーボードのキー（ゲームの初期設定）。
KEYS = {"Grenade": "C", "Ability1": "Q", "Ability2": "E", "Ultimate": "X"}

#: 購入の種類（views.ECONOMY と同じ順）。
BUY_KINDS = ("pistol", "eco", "semi-eco", "semi-buy", "full")

#: 練習メニュー: 弱点 -> （見出し, 説明）。訳は locale.py。
DRILLS = {
    "hs": ("頭を狙う練習", "射撃場のボットを頭だけで 100 体（ミディアム、ストレイフ有り）。照準は常に頭の高さに置く。"),
    "kd": ("撃ち合いの練習", "デスマッチを 1 日 2 回。撃つ前に止まり、1 回の撃ち合いで 1 人だけを相手にする。"),
    "acs": ("試合への関わり", "ラウンドの最初の 20 秒で味方の近くにいて、トレードできる距離を保つ。"),
    "adr": ("ダメージを出す", "当てたら下がる（ピークして撃ち、すぐ戻る）練習をスカーミッシュで。"),
    "kast": ("生き残る・つなぐ", "負けそうな撃ち合いを避け、味方がトレードできる位置でだけ撃ち合う。"),
    "fd": ("先に死なない", "ラウンド序盤の単独ピークをやめ、アビリティで確認してから出る。"),
    "fk": ("先に取る", "エントリーの練習: フラッシュやドローンに合わせて 1 秒以内に出る。"),
    "atk": ("攻撃の組み立て", "攻撃側でサイトに入る前に、味方とアビリティを合わせる（使う順を決めておく）。"),
    "def": ("守りの位置", "防衛側で毎ラウンド同じ場所に立たない。最初のキル・デスの後は位置を変える。"),
    "clutch": ("クラッチの練習", "1 対多では一度に 1 人だけと撃ち合える位置へ動き、時間とスパイクの音を使う。"),
    "eco": ("エコラウンドの使い方", "エコでは固まって近距離で撃ち合い、武器を拾う。半端に買わずに次で揃える。"),
}

#: ページの文（tests/test_i18n.py が使う）。
WORDS = tuple(text for pair in DRILLS.values() for text in pair)


def _won(row: dict):
    return as_dict(row.get("result")).get("won")


def _rate(won: int, played: int) -> int | None:
    return round(100 * won / played) if played else None


def _standard(rows: list[dict]) -> list[dict]:
    """まとめと同じ試合: 通常の試合（あればそれだけ）で、成績のあるもの。"""
    played = [row for row in rows if row.get("line")]
    return [row for row in played if row.get("standard", True)] or played


def casts(player: dict) -> dict:
    """試合のプレイヤーのアビリティの使用回数: ``{"Grenade": 回数, ...}``（無ければ {}）。"""
    found = as_dict(player.get("ability_casts")) or as_dict(as_dict(player.get("stats")).get("ability_casts"))
    if not found:
        return {}
    counted = {}
    for slot, names in SLOTS.items():
        value = next((found[name] for name in names if name in found), None)
        if value is not None:
            counted[slot] = max(0, to_int(value))
    return counted if any(counted.values()) else {}


def buys(match: dict, player: dict, half: int) -> dict:
    """試合でのプレイヤーのチームの購入ごとのラウンド: ``{種類: [勝ち, 回数]}``（ロードアウトが無ければ {}）。"""
    team = str(player.get("team_id") or "")
    size = sum(1 for other in as_list(match.get("players")) if isinstance(other, dict) and other.get("team_id") == team)
    rounds = as_list(as_dict(match.get("digest")).get("rounds"))
    if not team or not size or not rounds:
        return {}
    found: dict[str, list] = {}
    for number, item in enumerate(rounds):
        spent = to_int(as_dict(as_dict(item).get("l")).get(team))
        if not spent:
            continue
        pistol = number == 0 or (bool(half) and number == half)
        each = spent / size
        kind = (
            "pistol"
            if pistol
            else "eco"
            if each < 1000
            else "semi-eco"
            if each < 2000
            else "semi-buy"
            if each < 3900
            else "full"
        )
        counted = found.setdefault(kind, [0, 0])
        counted[1] += 1
        counted[0] += as_dict(item).get("w") == team
    return found


def grid(rows: list[dict]) -> dict | None:
    """エージェント × マップの勝率: ``{"maps": [名前], "agents": [{"name", "icon", "games", "cells": [{"games",
    "win_rate", "level"} or None]}]}``。勝ち負けのある試合が 3 つ未満なら None。"""
    played = [row for row in _standard(rows) if _won(row) is not None and as_dict(row.get("map")).get("name")]
    if len(played) < 3:
        return None
    map_games: dict[str, int] = {}
    agent_rows: dict[str, list] = {}
    for row in played:
        map_games[row["map"]["name"]] = map_games.get(row["map"]["name"], 0) + 1
        agent_rows.setdefault(row.get("agent_id") or row.get("agent_name") or "", []).append(row)
    maps = [name for name, _ in sorted(map_games.items(), key=lambda item: (-item[1], item[0]))][:GRID_MAPS]
    agents = []
    for found in sorted(agent_rows.values(), key=lambda found: -len(found))[:GRID_AGENTS]:
        cells = []
        for name in maps:
            here = [row for row in found if row["map"]["name"] == name]
            wins = sum(1 for row in here if _won(row) is True)
            rate = _rate(wins, len(here))
            cells.append(
                {"games": len(here), "wins": wins, "win_rate": rate, "level": min(4, (rate or 0) // 20)}
                if here
                else None
            )
        agents.append(
            {
                "name": found[0].get("agent_name") or "",
                "icon": found[0].get("agent_icon"),
                "games": len(found),
                "win_rate": _rate(sum(1 for row in found if _won(row) is True), len(found)),
                "cells": cells,
            }
        )
    return {"maps": maps, "agents": agents}


def _chunks(values: list, most: int) -> list[list]:
    """古い順の値を、``most`` 個以下のまとまりに（新しい側を細かく残すため、端数は古い側に）。"""
    if len(values) <= most:
        return [[value] for value in values]
    size = -(-len(values) // most)
    return [values[start : start + size] for start in range(0, len(values), size)]


def aim_trend(rows: list[dict]) -> dict | None:
    """試合ごとの命中部位の割合（古い順）と、前半と後半の差: ``{"points": [{"head", "body", "leg", "when"}],
    "path": {"head": SVG の線, ...}, "first", "last", "change"}``。命中を数えた試合が 3 未満なら None。"""
    counted = [row for row in reversed(_standard(rows)) if as_dict(row.get("line")).get("shots")]
    if len(counted) < 3:
        return None
    points = []
    for chunk in _chunks(counted, TREND_POINTS):
        heads = sum(row["line"]["headshots"] for row in chunk)
        bodies = sum(row["line"]["bodyshots"] for row in chunk)
        shots = sum(row["line"]["shots"] for row in chunk)
        head, body = round(100 * heads / shots), round(100 * bodies / shots)
        points.append({"head": head, "body": body, "leg": 100 - head - body, "when": chunk[-1].get("when") or ""})
    width, height, pad = 600, 160, 12
    step = (width - 2 * pad) / max(1, len(points) - 1)
    top = max(60, max(max(point["head"], point["body"], point["leg"]) for point in points) + 5)

    def line(key: str) -> str:
        return "M" + " L".join(
            f"{pad + number * step:.1f},{pad + (top - point[key]) * (height - 2 * pad) / top:.1f}"
            for number, point in enumerate(points)
        )

    middle = len(counted) // 2
    early, late = counted[:middle], counted[middle:]

    def head_rate(found: list[dict]) -> float:
        shots = sum(row["line"]["shots"] for row in found)
        return 100 * sum(row["line"]["headshots"] for row in found) / shots if shots else 0.0

    return {
        "points": points,
        "width": width,
        "height": height,
        "path": {key: line(key) for key in ("head", "body", "leg")},
        "first": points[0]["when"],
        "last": points[-1]["when"],
        "change": round(head_rate(late) - head_rate(early), 1),
        "games": len(counted),
    }


def forecast(rows: list[dict]) -> list[dict]:
    """マップごとの勝率の見込み（高い順）: 実際の勝率を、試合が少ないほど全体の勝率に寄せたもの。
    ``[{"name", "image", "games", "win_rate", "chance", "sure": 確かさ "low"/"mid"/"high"}]``。"""
    played = [row for row in _standard(rows) if _won(row) is not None and as_dict(row.get("map")).get("name")]
    if not played:
        return []
    overall = sum(1 for row in played if _won(row) is True) / len(played)
    maps: dict[str, list] = {}
    for row in played:
        maps.setdefault(row["map"]["name"], []).append(row)
    found = []
    for name, here in maps.items():
        wins = sum(1 for row in here if _won(row) is True)
        chance = (wins + PRIOR_GAMES * overall) / (len(here) + PRIOR_GAMES)
        found.append(
            {
                "name": name,
                "image": as_dict(here[0].get("map")).get("image"),
                "games": len(here),
                "win_rate": _rate(wins, len(here)),
                "chance": round(100 * chance),
                "sure": "high" if len(here) >= 15 else "mid" if len(here) >= 6 else "low",
            }
        )
    return sorted(found, key=lambda item: (-item["chance"], -item["games"], item["name"]))


def economy(rows: list[dict]) -> dict | None:
    """購入ごとのラウンド勝率と、試合ごとのエコレーティング（古い順）。どちらも無ければ None。"""
    played = _standard(rows)
    kinds = {kind: [0, 0] for kind in BUY_KINDS}
    for row in played:
        for kind, (won, count) in as_dict(row.get("buys")).items():
            if kind in kinds:
                kinds[kind][0] += won
                kinds[kind][1] += count
    table = [
        {"kind": kind, "won": won, "played": count, "rate": _rate(won, count)}
        for kind, (won, count) in kinds.items()
        if count
    ]
    rated = [row for row in reversed(played) if as_dict(row.get("line")).get("econ") is not None]
    trend = None
    if len(rated) >= 3:
        values = [
            round(sum(row["line"]["econ"] for row in chunk) / len(chunk)) for chunk in _chunks(rated, TREND_POINTS)
        ]
        width, height, pad = 600, 120, 10
        low, high = min(values), max(values)
        if high - low < 10:  # ほぼ同じ値: 線を真ん中に（細かい揺れを大きく見せない）
            low, high = (low + high) / 2 - 5, (low + high) / 2 + 5
        step = (width - 2 * pad) / max(1, len(values) - 1)
        trend = {
            "width": width,
            "height": height,
            "path": "M"
            + " L".join(
                f"{pad + number * step:.1f},{pad + (high - value) * (height - 2 * pad) / (high - low):.1f}"
                for number, value in enumerate(values)
            ),
            "low": min(values),
            "high": max(values),
            "average": round(sum(row["line"]["econ"] for row in rated) / len(rated)),
            "latest": values[-1],
            "games": len(rated),
        }
    if not table and not trend:
        return None
    return {"kinds": table, "trend": trend}


def abilities(rows: list[dict]) -> list[dict]:
    """エージェントごとのアビリティの使用回数（ラウンドあたり）: ``[{"agent_id", "name", "icon", "games", "rounds",
    "slots": [{"slot", "key", "per_round", "total"}]}]``。使用回数のある試合だけ。"""
    agents: dict[str, dict] = {}
    for row in _standard(rows):
        counted = as_dict(row.get("casts"))
        if not counted or not row.get("rounds"):
            continue
        seen = agents.setdefault(
            row.get("agent_id") or row.get("agent_name") or "",
            {
                "agent_id": row.get("agent_id") or "",
                "name": row.get("agent_name") or "",
                "icon": row.get("agent_icon"),
                "games": 0,
                "rounds": 0,
                "totals": dict.fromkeys(SLOTS, 0),
            },
        )
        seen["games"] += 1
        seen["rounds"] += row["rounds"]
        for slot, value in counted.items():
            if slot in seen["totals"]:
                seen["totals"][slot] += to_int(value)
    found = []
    for seen in sorted(agents.values(), key=lambda seen: -seen["games"]):
        totals = seen.pop("totals")
        seen["slots"] = [
            {"slot": slot, "key": KEYS[slot], "total": total, "per_round": round(total / seen["rounds"], 2)}
            for slot, total in totals.items()
        ]
        found.append(seen)
    return found


def highlights(rows: list[dict]) -> list[dict]:
    """目立つ試合（新しい順）: ``[{"row", "kinds": [("ace", 数) ...]}]``。"""
    found = []
    for row in rows:
        adv, line = as_dict(row.get("adv")), as_dict(row.get("line"))
        multi = as_list(adv.get("mk")) + [0, 0, 0, 0]
        kinds = []
        if to_int(multi[3]):
            kinds.append(("ace", to_int(multi[3])))
        if to_int(multi[2]):
            kinds.append(("4k", to_int(multi[2])))
        if to_int(adv.get("clutch_best")) >= 3:
            kinds.append(("clutch", to_int(adv.get("clutch_best"))))
        if to_int(line.get("kills")) >= 30 and row.get("rounds"):  # デスマッチの 30 キルは普通
            kinds.append(("kills", to_int(line.get("kills"))))
        if kinds and row.get("id"):
            found.append({"row": row, "kinds": kinds})
    return found[:HIGHLIGHTS]


def chemistry(rows: list[dict]) -> list[dict]:
    """一緒に並んだ人ごとの相性: 一緒のときと、そうでないときの勝率と ACS の差を 0〜100 の点に。
    ``[{"name", "tag", "games", "win_rate", "apart_rate", "acs", "apart_acs", "score"}]``（点の高い順）。
    名前のある人だけ（名前を隠している人はもともと一覧に入らない: stats.mates）。"""
    played = [row for row in _standard(rows) if _won(row) is not None]
    together: dict[str, dict] = {}
    for row in played:
        for mate in as_list(row.get("mates")):
            if not isinstance(mate, dict) or not mate.get("name"):
                continue
            seen = together.setdefault(str(mate.get("puuid") or mate["name"]), {"mate": mate, "ids": set()})
            seen["ids"].add(row.get("id"))
    found = []
    for seen in together.values():
        with_them = [row for row in played if row.get("id") in seen["ids"]]
        without = [row for row in played if row.get("id") not in seen["ids"]]
        if len(with_them) < MATE_GAMES:
            continue
        rate = 100 * sum(_won(row) is True for row in with_them) / len(with_them)
        apart = 100 * sum(_won(row) is True for row in without) / len(without) if without else 50.0
        acs = [row["line"]["acs"] for row in with_them if row.get("rounds")]
        apart_acs = [row["line"]["acs"] for row in without if row.get("rounds")]
        acs_mean = sum(acs) / len(acs) if acs else None
        apart_mean = sum(apart_acs) / len(apart_acs) if apart_acs else None
        # 少ない試合の差は小さく見る（勝率の差 × 試合数の重み + ACS の差の 1 割）。どちら側の試合が少なくても同じ:
        # 11 試合いっしょで、いない試合が 1 つだけの人が、その 1 敗のために 82 点になっていた（2026-12-26）
        size = len(with_them) * len(without) / len(played) if without else len(with_them)
        weight = size / (size + PRIOR_GAMES)
        gain = (rate - apart) * weight
        if acs_mean is not None and apart_mean:
            gain += (acs_mean - apart_mean) / apart_mean * 100 * 0.1 * weight
        found.append(
            {
                "name": seen["mate"]["name"],
                "tag": seen["mate"].get("tag") or "",
                "games": len(with_them),
                "win_rate": round(rate),
                "apart_rate": round(apart) if without else None,
                "acs": round(acs_mean) if acs_mean is not None else None,
                "apart_acs": round(apart_mean) if apart_mean is not None else None,
                "score": max(0, min(100, round(50 + gain))),
            }
        )
    return sorted(found, key=lambda item: (-item["score"], -item["games"]))[:8]


def practice(summary: dict, econ: dict | None) -> list[dict]:
    """練習メニュー: ロビーより弱い数字、弱い攻守、クラッチ、エコの勝率から最大 4 つ（弱い順）。
    ``[{"key", "title", "body", "why": (数値の名前, 自分, 比べたもの)}]``。"""
    if not summary:
        return []
    weak = []
    for item in as_list(summary.get("lobby")):
        key = item.get("key")
        if key in DRILLS and item.get("worse"):
            weak.append(
                (item.get("score") or 0.0, key, item.get("label") or key, item.get("mine_text"), item.get("lobby_text"))
            )
    sides = as_dict(summary.get("sides"))
    atk, defence = sides.get("atk_rate"), sides.get("def_rate")
    if atk is not None and defence is not None and abs(atk - defence) >= 10:
        side = "atk" if atk < defence else "def"
        weak.append((-abs(atk - defence) / 100, side, side, f"{min(atk, defence)}%", f"{max(atk, defence)}%"))
    if to_int(summary.get("clutch_tried")) >= 5 and (summary.get("clutch_rate") or 0) < 20:
        weak.append((-0.2, "clutch", "clutch", f"{summary.get('clutch_rate') or 0}%", "20%"))
    for item in as_list(as_dict(econ).get("kinds")):
        if item["kind"] == "eco" and item["played"] >= 8 and (item["rate"] or 0) < 15:
            weak.append((-0.15, "eco", "eco", f"{item['rate'] or 0}%", "15%"))
    weak.sort(key=lambda item: item[0])
    shown, seen = [], set()
    for _, key, label, mine, other in weak:
        if key in seen:
            continue
        seen.add(key)
        title, body = DRILLS[key]
        shown.append({"key": key, "title": title, "body": body, "label": label, "mine": mine, "other": other})
    return shown[:4]


#: 書き出す列（CSV の見出しは英語のまま: 表計算ソフトで扱う人が言語を気にしなくてよいように）。
EXPORT_COLUMNS = (
    "match_id",
    "started",
    "queue",
    "map",
    "agent",
    "result",
    "score_us",
    "score_them",
    "rr",
    "kills",
    "deaths",
    "assists",
    "kd",
    "acs",
    "adr",
    "hs",
    "kast",
    "dd",
    "fk",
    "fd",
    "rounds",
)


def export_rows(rows: list[dict]) -> list[dict]:
    found = []
    for row in rows:
        line, result = as_dict(row.get("line")), as_dict(row.get("result"))
        won = result.get("won")
        scored = bool(result.get("us") or result.get("them"))
        # 記録の無い数字は 0 ではなく空に: ラウンドの無いモードの ACS など、命中の記録が無い試合の HS率など
        missing = set() if row.get("rounds") else {"acs", "adr", "dd"}
        missing |= set() if row.get("measured", True) else {"adr", "hs", "dd"}
        found.append(
            {
                "match_id": row.get("id") or "",
                "started": row["started"].isoformat() if row.get("started") else "",
                "queue": row.get("queue_id") or "",
                "map": as_dict(row.get("map")).get("name") or "",
                "agent": row.get("agent_name") or "",
                # デスマッチは勝敗ではなく順位（"#3"）
                "result": "win"
                if won is True
                else "loss"
                if won is False
                else "draw"
                if scored
                else f"#{place}"
                if (place := as_dict(row.get("placing")).get("place"))
                else "",
                "score_us": result.get("us") if scored else None,
                "score_them": result.get("them") if scored else None,
                "rr": row.get("rr"),
                **{key: None if key in missing else line.get(key) for key in EXPORT_COLUMNS[9:20]},
                "rounds": row.get("rounds") or None,
            }
        )
    return found


def to_csv(rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=EXPORT_COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    for row in export_rows(rows):
        # 表計算ソフトが式として読む文字で始まる値は ' を付ける（CSV インジェクション）
        writer.writerow(
            {
                key: "'" + value if isinstance(value, str) and value[:1] in "=+-@\t\r" else value
                for key, value in row.items()
            }
        )
    return "\ufeff" + out.getvalue()  # BOM: Excel が UTF-8 と読む


def to_json(name: str, tag: str, rows: list[dict]) -> str:
    return json.dumps({"player": f"{name}#{tag}", "matches": export_rows(rows)}, ensure_ascii=False, indent=1)
