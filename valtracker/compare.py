"""2〜3 人の比較（/compare?a=Name%23TAG&b=Name%23TAG[&c=Name%23TAG]）: ランクと、1 つのモードの最近の試合の成績。
行ごとに良い方に印を付ける。各プレイヤーは本人のページと同じように読む（views.player_page）ので、
見たばかりの人なら追加の呼び出しは無い。"""

from __future__ import annotations

from flask import Flask, render_template, request, url_for

from valtracker.henrik import MODES as HENRIK_MODES
from valtracker.henrik import RECENT, split_riot_id
from valtracker.views import MODE_FILTER, QUEUES, from_link, player_page, tr

#: 比べる意味のあるモード: チームで勝ち負けがあるもの（デスマッチ以外）。
MODES = tuple(mode for mode in MODE_FILTER if mode and mode != "deathmatch")
#: 試合から出す行: （stats.summary のキー, 名前, 大きい方が良いか（None はどちらでもない）, 単位）。
LINES = (
    ("games", "試合数", None, ""),
    ("win_rate", "勝率", True, "%"),
    ("kd", "K/D", True, ""),
    ("kills", "平均キル", True, ""),
    ("deaths", "平均デス", False, ""),
    ("acs", "ACS", True, ""),
    ("adr", "ADR", True, ""),
    ("hs", "HS率", True, "%"),
    ("kast", "KAST", True, "%"),
    ("dd", "DDΔ", True, ""),
    ("kad", "KAD", True, ""),
    ("kpr", "キル / ラウンド", True, ""),
    ("fk_rate", "ファーストキル率", True, "%"),
    ("clutch_rate", "クラッチ成功率", True, "%"),
    ("econ", "経済効率", True, ""),
)


def _side(asked: str, mode: str, span: str = "") -> dict:
    """1 人分: ``{"asked", "found": プレイヤーページの値か None, "problem"}``。 ``span`` "all": 通算（views._lifetime）
    、"act": 今のアクト。"""
    asked = from_link(" ".join(asked.split()))[:40]
    parts = split_riot_id(asked)
    if not parts:
        problem = tr("「名前#タグ」の形式で入力してください（例: Name#JP1）。") if asked else ""
        return {"asked": asked, "found": None, "problem": problem, "status": 400 if asked else 200}
    values, status = player_page(parts[0], parts[1], mode, span=span)
    if not values.get("account"):
        return {"asked": asked, "found": None, "problem": values.get("problem") or "", "status": status}
    return {"asked": f"{values['name']}#{values['tag']}", "found": values, "problem": "", "status": 200}


def _life_notes(sides: list[dict]) -> list[dict]:
    """通算（とアクト）で、数値が全部の試合のものでない人: まだ裏で読んでいる（``reading``、archive.progress）か、
    一部が簡易データ（``thin``、``whole``）。ページは人ごとに 1 行ずつ言う。でないと片方だけ数が少ない・
    KAST などの元が違う理由がわからない。"""
    notes = []
    for side in sides:
        life = (side["found"] or {}).get("life") or {}
        reading = life.get("reading") or {}
        if reading.get("busy") or life.get("thin"):
            notes.append(
                {
                    "name": side["asked"],
                    "reading": reading if reading.get("busy") else None,
                    "thin": life.get("thin", 0),
                    "whole": life.get("whole", 0),
                }
            )
    return notes


def _number(value):
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _best(numbers: list, more: bool | None) -> int | None:
    """どれ（0 から）が一番良いか。一番が並ぶ・数値が無い・良し悪しの無い行は None。"""
    if more is None or any(number is None for number in numbers):
        return None
    top = max(numbers) if more else min(numbers)
    leaders = [index for index, number in enumerate(numbers) if number == top]
    return leaders[0] if len(leaders) == 1 else None


def _rows(found: list[dict]) -> list[dict]:
    tiers = [_number((values.get("rank") or {}).get("tier")) for values in found]
    peaks = [_number((values.get("peak") or {}).get("tier")) for values in found]
    rows = [
        {
            "name": tr("現在のランク"),
            "kind": "rank",
            "values": [v.get("rank") for v in found],
            "best": _best(tiers, True),
        },
        {
            "name": tr("今アクト最高"),
            "kind": "rank",
            "values": [v.get("act_peak") for v in found],
            "best": _best([_number((values.get("act_peak") or {}).get("tier")) for values in found], True),
        },
        {
            "name": tr("通算最高"),
            "kind": "rank",
            "values": [v.get("peak") for v in found],
            "best": _best(peaks, True),
        },
        {
            "name": tr("アカウントレベル"),
            "kind": "number",
            "values": [_number((v.get("account") or {}).get("account_level")) for v in found],
            "unit": "",
            "best": None,
        },
    ]
    summaries = [values.get("summary") or {} for values in found]
    for key, name, more, unit in LINES:
        numbers = [_number(summary.get(key)) for summary in summaries]
        if all(number is None for number in numbers):
            continue
        rows.append(
            {
                "name": tr(name),
                "kind": "number",
                "values": numbers,
                "unit": unit,
                "signed": key == "dd",
                "best": _best(numbers, more),
            }
        )
    rows.append(
        {
            "name": tr("よく使うエージェント"),
            "kind": "agents",
            "values": [summary.get("agents") or [] for summary in summaries],
            "best": None,
        }
    )
    return rows


def page() -> tuple[dict, int]:
    mode = request.args.get("mode", "competitive")
    mode = mode if mode in MODES else "competitive"
    span = request.args.get("span") if request.args.get("span") in ("all", "act") else ""
    keys = ("a", "b", "c") if request.args.get("c", "").strip() else ("a", "b")
    sides = [_side(request.args.get(key, ""), mode, span) for key in keys]
    found = [side["found"] for side in sides]
    both = all(found)
    status = max(side["status"] for side in sides) if not both else 200
    wins = [0] * len(sides)
    rows = _rows(found) if both else []
    for row in rows:
        if row["best"] is not None:
            wins[row["best"]] += 1
    link = {
        "a": sides[0]["asked"],
        "b": sides[1]["asked"],
        "c": sides[2]["asked"] if len(sides) > 2 else None,
        "mode": mode if mode != "competitive" else None,
        "span": span or None,
    }
    return {
        "sides": sides,
        "rows": rows,
        "wins": wins,
        "life_notes": _life_notes(sides) if both and span else [],
        "again_url": url_for("compare", **link) if both else "",
        "recent": RECENT,
        "mode": mode,
        "modes": [{"key": key, "name": tr(QUEUES[HENRIK_MODES[key]])} for key in MODES],
        "span": span,
        "spans": [
            {"key": "", "name": tr("直近 15 試合")},
            {"key": "act", "name": tr("今のアクト")},
            {"key": "all", "name": tr("通算")},
        ],
        # 3 人: 順に回す（左の人が右端へ）
        "swap_url": url_for(
            "compare",
            **link
            | ({"a": link["b"], "b": link["c"], "c": link["a"]} if link["c"] else {"a": link["b"], "b": link["a"]}),
        )
        if both
        else "",
        "third": len(sides) > 2,
    }, status


def register(app: Flask) -> None:
    @app.get("/compare")
    def compare():
        values, status = page()
        return render_template("compare.html", **values), status
