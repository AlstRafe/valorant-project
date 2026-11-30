"""リリースノート: リポジトリの最上位の ``changes.json`` を読む。

4 つのリポジトリで同じ形（docs/CONVENTIONS.md「リリースノート」）。このファイルは Home Page・News Site・
VAL Tracker で同じ中身（CoreLab は同じ決まりの JavaScript 版 js/ui/changes.js）。直すときは 3 つともそろえる。

    {"changes": [{"day": "2026-11-30", "kind": "new", "pr": [36],
                  "ja": "…", "ko": "…", "en-GB": "…", "zh-TW": "…"}, …]}

- 新しい順。1 行 = 訪問者に見える変更 1 つ（CI・整形・保守だけの変更は書かない）
- kind: new（できるようになったこと）・better（良くなったこと）・fix（直した不具合）
- 4 言語とも書く（読むときは無い言語を日本語で出すが、テストが落ちる）
- pr: その変更の PR 番号（省略可）。app: VAL Tracker の PC アプリに関わる変更（省略可）
"""

from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path

LANGS = ("ja", "ko", "en-GB", "zh-TW")
KINDS = ("new", "better", "fix")
FILE = "changes.json"
#: 種類の名前（ページの言語で）。
KIND_NAMES = {
    "new": {"ja": "新機能", "ko": "새 기능", "en-GB": "New", "zh-TW": "新功能"},
    "better": {"ja": "改善", "ko": "개선", "en-GB": "Improved", "zh-TW": "改進"},
    "fix": {"ja": "修正", "ko": "수정", "en-GB": "Fixed", "zh-TW": "修正"},
}
#: ページの名前（ページの言語で）。
TITLE = {"ja": "リリースノート", "ko": "릴리스 노트", "en-GB": "Release notes", "zh-TW": "版本資訊"}

_kept: dict = {}
_lock = threading.Lock()


def problems(data: object) -> list[str]:
    """``changes.json`` の中身の誤り（テスト用）。空なら正しい。"""
    if not isinstance(data, dict) or not isinstance(data.get("changes"), list):
        return ['{"changes": [...]} の形ではありません。']
    found = []
    last = None
    for number, entry in enumerate(data["changes"], 1):
        where = f"{number} 番目"
        if not isinstance(entry, dict):
            found.append(f"{where}: {{...}} ではありません。")
            continue
        unknown = set(entry) - {"day", "kind", "pr", "app", *LANGS}
        if unknown:
            found.append(f"{where}: 知らない項目 {sorted(unknown)}")
        day = _day(entry.get("day"))
        if day is None:
            found.append(f"{where}: day は 2026-11-30 の形の日付です。")
        elif last is not None and day > last:
            found.append(f"{where}: 新しい順に並べてください（{day} が {last} の後にあります）。")
        else:
            last = day
        if entry.get("kind") not in KINDS:
            found.append(f"{where}: kind は {' / '.join(KINDS)} のどれかです。")
        for lang in LANGS:
            text = entry.get(lang)
            if not isinstance(text, str) or not text.strip():
                found.append(f"{where}: {lang} の文がありません。")
            elif text != text.strip() or "\n" in text:
                found.append(f"{where}: {lang} の文の前後の空白・改行を取ってください。")
        pr = entry.get("pr", [])
        if not isinstance(pr, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in pr):
            found.append(f"{where}: pr は PR 番号の並び（[12, 13]）です。")
        if not isinstance(entry.get("app", False), bool):
            found.append(f"{where}: app は true / false です。")
    return found


def read(folder: Path | None) -> list[dict]:
    """``folder/changes.json`` の行（新しい順）: {"day": date, "kind", "texts": {lang: 文}, "pr": [...], "app"}。
    ファイルが無い・壊れているなら []（変わったときだけ読み直す）。形の合わない行は飛ばす。"""
    if folder is None:
        return []
    file = Path(folder) / FILE
    try:
        info = file.stat()
    except OSError:
        return []
    stamp = (info.st_mtime_ns, info.st_size)
    with _lock:
        kept = _kept.get(file)
        if kept and kept[0] == stamp:
            return kept[1]
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    found = lines(data)
    with _lock:
        _kept[file] = (stamp, found)
    return found


def lines(data: object) -> list[dict]:
    """読んだ changes.json（または同じ形の答え）の行を新しい順に。形の合わない行は飛ばす。"""
    entries = data.get("changes") if isinstance(data, dict) else None
    found = [line for line in map(_line, entries if isinstance(entries, list) else []) if line]
    found.sort(key=lambda line: line["day"], reverse=True)
    return found


def text(line: dict, lang: str) -> str:
    """その行のページの言語の文（無ければ日本語）。"""
    return line["texts"].get(lang) or line["texts"]["ja"]


def by_day(lines: list[dict]) -> list[tuple[date, list[dict]]]:
    """日ごとにまとめる（新しい日から。同じ日の中は new → better → fix）。"""
    days: dict = {}
    for line in lines:
        days.setdefault(line["day"], []).append(line)
    return [
        (day, sorted(found, key=lambda line: KINDS.index(line["kind"])))
        for day, found in sorted(days.items(), reverse=True)
    ]


def _day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _line(entry: object) -> dict | None:
    if not isinstance(entry, dict):
        return None
    day = _day(entry.get("day"))
    texts = {lang: entry[lang].strip() for lang in LANGS if isinstance(entry.get(lang), str) and entry[lang].strip()}
    if day is None or "ja" not in texts:
        return None
    kind = entry.get("kind") if entry.get("kind") in KINDS else "better"
    pr = entry.get("pr")
    pr = [n for n in pr if isinstance(n, int) and not isinstance(n, bool)] if isinstance(pr, list) else []
    return {"day": day, "kind": kind, "texts": texts, "pr": pr, "app": entry.get("app") is True}
