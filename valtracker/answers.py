"""HenrikDev の試合の答え（最新 10 試合で約 5 MB の JSON）から、ページが使う部分だけを読む。

中身のほとんどは、キルごとの全員の立ち位置と、そのたびに書かれる名前。``json.loads`` は全部を辞書にしてから捨てること
になり、VM では初めて検索された人のページの CPU の 4 割がそれで、その間はほかのページも待っていた（2026-12-25）。
ここでは henrik.slim_match と rounds.digest が見る項目だけを辞書にし、残りは文字のまま読み飛ばす（msgspec）。
まず試合ごとに分けるだけ（``parts``）なので、前に読んだ試合は中身も読まない。

できる辞書は ``json.loads`` のものから使わない項目を除いたもの。項目の名前や型の違う部分（v2 の答えなど）は全部を読み、
壊れた答えは ValueError か None: 呼ぶ側（henrik.py）が、そのとき ``json.loads`` で読む（または断る）。"""

from __future__ import annotations

from typing import Any, Required, TypedDict

try:
    import msgspec
except ImportError:  # requirements.txt を入れ直していない PC: 遅いだけで、出るものは同じ
    msgspec = None


class _Who(TypedDict, total=False):
    puuid: str | None


class _Stood(TypedDict, total=False):
    player: _Who | None
    location: Any


class _Weapon(TypedDict, total=False):
    id: Any
    name: Any


class _Kill(TypedDict, total=False):
    # Required: この名前の無い答え（v2 の killer_puuid など）は全部を読む（_read）
    killer: Required[_Who | None]
    victim: Required[_Who | None]
    round: Any
    time_in_round_in_ms: Any
    assistants: list[_Who] | None
    location: Any
    weapon: _Weapon | None
    player_locations: list[_Stood] | None


class _Spike(TypedDict, total=False):
    player: _Who | None
    site: Any


class _Shots(TypedDict, total=False):
    headshots: Any
    bodyshots: Any
    legshots: Any


class _Economy(TypedDict, total=False):
    loadout_value: Any


class _Line(TypedDict, total=False):
    player: Required[_Who | None]
    stats: Required[_Shots | None]
    economy: _Economy | None


class _Round(TypedDict, total=False):
    stats: Required[list[_Line] | None]
    result: Any
    ceremony: Any
    winning_team: Any
    plant: _Spike | None
    defuse: _Spike | None


def _decoders() -> dict:
    raw = msgspec.Raw
    part = {"metadata": Any, "players": raw, "teams": raw, "rounds": raw, "kills": raw}
    match = TypedDict("_Match", part, total=False)
    return {
        "many": msgspec.json.Decoder(TypedDict("_Many", {"data": list[match] | None}, total=False)),
        "one": msgspec.json.Decoder(TypedDict("_One", {"data": match | None}, total=False)),
        "metadata": msgspec.json.Decoder(),
        "players": msgspec.json.Decoder(),
        "teams": msgspec.json.Decoder(),
        "rounds": msgspec.json.Decoder(list[_Round] | None),
        "kills": msgspec.json.Decoder(list[_Kill] | None),
    }


DECODERS = _decoders() if msgspec else {}


def parts(body: bytes, many: bool = True) -> list[dict] | None:
    """答え（``{"data": 試合の一覧}``、``many`` でなければ 1 試合）を試合ごとに: ``metadata`` は辞書、残りは読む前の文字の
    まま（``whole`` へ）。試合の答えとして読めなければ None。"""
    if not DECODERS:
        return None
    try:
        found = DECODERS["many" if many else "one"].decode(body).get("data")
    except msgspec.MsgspecError, UnicodeDecodeError:
        return None
    found = found if many else [found] if found else None
    return found if found and all(isinstance(part.get("metadata"), dict) for part in found) else None


def _read(name: str, raw):
    try:
        return DECODERS[name].decode(raw)
    except msgspec.ValidationError as error:  # 項目の名前や型が違う: その部分は全部を読む
        if name not in _said:
            _said.add(name)
            print(
                f"VAL Tracker: HenrikDev の試合の {name} が知っている形と違います（全部読むので遅い）: {error}",
                flush=True,
            )
        return DECODERS["metadata"].decode(raw)


#: 形が違うと知らせた部分（1 度だけ）。
_said: set[str] = set()


def whole(part: dict, names: tuple = ("players", "teams", "rounds", "kills")) -> dict:
    """``parts`` の 1 つを、使う項目を読んだ試合に（``names`` だけ）。JSON として壊れていれば ValueError。"""
    try:
        return {"metadata": part["metadata"]} | {name: _read(name, part[name]) for name in names if name in part}
    except msgspec.MsgspecError, UnicodeDecodeError:
        raise ValueError("not JSON") from None
