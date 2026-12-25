"""プレイヤーの分析ページ（/p/<name>/<tag>/analysis）と、試合の書き出し（CSV / JSON）。

プレイヤーページと同じ答え（views.player_page）を、なるべく期限切れのもので使う（HenrikDev の予算を使わない）。
数値は insights.py。クローラーには出さない（robots でも /p/ は断っている）。"""

from __future__ import annotations

from flask import Flask, abort, current_app, g, make_response, render_template, request

from valtracker import insights
from valtracker.henrik import split_riot_id
from valtracker.util import as_dict, as_list
from valtracker.views import _act, _mode, _modes, _span, player_page, tr

#: 練習メニューの、ロビーと比べない数値の呼び名。
LABELS = {"atk": "攻撃側の勝率", "def": "防衛側の勝率", "clutch": "クラッチ成功率", "eco": "エコラウンドの勝率"}
#: 購入の種類の呼び名（views.BUYS と同じ語）。
BUY_NAMES = {"pistol": "ピストル", "eco": "エコ", "semi-eco": "セミエコ", "semi-buy": "セミバイ", "full": "フルバイ"}
#: ハイライトの種類。
HIGHLIGHT_NAMES = {
    "ace": "エース ×{count}",
    "4k": "4 キル ×{count}",
    "clutch": "1 対 {count} のクラッチ",
    "kills": "{count} キル",
}


def _crawler() -> bool:
    return request.environ.get("homepage.client") == "crawler"


def _values(name: str, tag: str) -> tuple[dict, int]:
    henrik = current_app.config["VAL_HENRIK"]
    with henrik.asking("stale"):  # 前に読んだ答えで足りる: ここで HenrikDev を待たせない
        return player_page(name, tag, _mode(), False, _span(), 1, _act())


def _ability_names(found: list[dict]) -> None:
    """アビリティの枠に、訪問者の言語の名前と絵を付ける（valorant-api.com）。"""
    content = current_app.config["VAL_CONTENT"]
    for agent in found:
        known = as_dict(content.agent(g.lang, agent["agent_id"])) if agent["agent_id"] else {}
        by_slot = {item.get("slot"): item for item in as_list(known.get("abilities")) if isinstance(item, dict)}
        for slot in agent["slots"]:
            item = as_dict(by_slot.get(slot["slot"]))
            slot["name"] = str(item.get("displayName") or slot["key"])
            slot["icon"] = item.get("displayIcon")


def register(app: Flask) -> None:
    @app.get("/p/<name>/<tag>/analysis")
    def analysis(name: str, tag: str):
        if not split_riot_id(f"{name}#{tag}") or _crawler():
            abort(404)
        values, status = _values(name, tag)
        if status != 200:
            return render_template("analysis.html", **values), status
        rows, summary = values["rows"], values["summary"] or {}
        econ = insights.economy(rows)
        if econ:
            for item in econ["kinds"]:
                item["name"] = tr(BUY_NAMES[item["kind"]])
        drills = insights.practice(summary, econ)
        for item in drills:
            item["title"], item["body"] = tr(item["title"]), tr(item["body"])
            if item["key"] in LABELS:
                item["label"] = tr(LABELS[item["key"]])
        found_abilities = insights.abilities(rows)
        _ability_names(found_abilities)
        shown_highlights = [
            dict(item, said=[tr(HIGHLIGHT_NAMES[kind], count=count) for kind, count in item["kinds"]])
            for item in insights.highlights(rows)
        ]
        values.update(
            grid=insights.grid(rows),
            aim=insights.aim_trend(rows),
            forecast=insights.forecast(rows),
            economy=econ,
            abilities=found_abilities,
            highlights=shown_highlights,
            chemistry=insights.chemistry(rows),
            drills=drills,
            modes=_modes(values["mode"]),
            goal_data={
                "player": f"{values['name']}#{values['tag']}".lower(),
                "now": {
                    "hs": summary.get("hs"),
                    "kd": summary.get("kd"),
                    "acs": summary.get("acs"),
                    "win_rate": summary.get("win_rate") if summary.get("decided") else None,
                    "kast": summary.get("kast"),
                    "adr": summary.get("adr"),
                },
            },
        )
        response = make_response(render_template("analysis.html", **values))
        response.headers["X-Robots-Tag"] = "noindex"
        return response

    @app.get("/p/<name>/<tag>/export.<kind>")
    def export(name: str, tag: str, kind: str):
        if kind not in ("csv", "json") or not split_riot_id(f"{name}#{tag}") or _crawler():
            abort(404)
        values, status = _values(name, tag)
        if status != 200:
            abort(status if status in (404, 503) else 502)
        rows = values["rows"]
        stem = f"valtracker-{values['name']}-{values['tag']}".replace('"', "")
        if kind == "csv":
            response = make_response(insights.to_csv(rows))
            response.headers["Content-Type"] = "text/csv; charset=utf-8"
        else:
            response = make_response(insights.to_json(values["name"], values["tag"], rows))
            response.headers["Content-Type"] = "application/json; charset=utf-8"
        response.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{_quote(stem)}.{kind}"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex"
        return response


def _quote(text: str) -> str:
    from urllib.parse import quote

    return quote(text, safe="")
