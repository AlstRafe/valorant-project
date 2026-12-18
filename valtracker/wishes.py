"""ほしいスキンの入荷のお知らせ（持ち主専用）。

- サイトとアプリのトップ: 今日のストア（diary.py に残したもの）にほしいスキンがあれば、ストアへのリンク付きで出す。
  ストアを読み直さない（日記を見るだけなので軽い）。
- PC アプリ: 起動して少ししたあとと、毎日ストアが切り替わったあと（UTC の 0 時 = 日本時間 9:00 の 2 分後）に
  持ち主のストアを読み（/shop と同じ PD の storefront。ゲームには触らない）、ほしいスキンがあれば Windows の通知
  （kind "shop"）。同じ日・同じアカウントでは 1 回だけ（told.json に残す。再起動しても繰り返さない）。
  ほしい物リストが空ならストアも読まない。"""

from __future__ import annotations

import http.client
import threading
import time
from collections.abc import Callable

from valtracker import shop as store
from valtracker.diary import Diary, store_day
from valtracker.riot import RiotError
from valtracker.settings import Settings

#: 起動してから最初に見るまで（秒）。起動直後の Riot Client はまだログイン中のことがある。
FIRST = 90
#: ストアの切り替わりから見るまで（秒）。
AFTER_RESET = 120
#: 読めなかったとき（Riot Client が無い・ログインしていない・Riot が落ちている）にもう一度見るまで（秒）。
AGAIN = 1800
#: 覚えておく「知らせた日」の数。
KEEP = 14
#: 通知の文（Windows の言語で、desktop.said）。
TITLE = "ほしいスキンがストアに出ています"
TEXT = "{skins}。押すとストアを開きます。"


def next_reset(now: float) -> float:
    """デイリーストアの次の切り替わり: UTC の 0 時（日本時間 9:00）。"""
    return (int(now) // 86400 + 1) * 86400


def today(now: float) -> str:
    return store_day(next_reset(now), now)


def in_diary(diary: Diary, account: str, day: str) -> list[str]:
    """``day`` のストア（日記）に出ていた、ほしいスキン（持っていないもの）の uuid。今もほしい物リストにあるものだけ。"""
    wants = set(diary.wants())
    if not wants:
        return []
    entry = dict(diary.days(account)).get(day) or {}
    found = entry.get("wanted")
    return [str(item) for item in found if str(item) in wants] if isinstance(found, list) else []


def names(uuids: list[str], content, lang: str) -> list[str]:
    return [store.item("skins", uuid, content, lang)["name"] for uuid in uuids if uuid]


def wanted(own: dict, wants: set[str]) -> list[dict]:
    """ストア（shop.page の形）の各アイテムに ``wanted`` の印を付け、印の付いたもの（持っていないほしいスキン）を返す。"""
    shown = own["daily"] + (own["night"] or []) + [thing for bundle in own["bundles"] for thing in bundle["items"]]
    for item in shown:
        item["wanted"] = bool(item.get("skin")) and item["skin"] in wants and not item.get("owned")
    return [item for item in shown if item["wanted"]]


def note(diary: Diary, own: dict, account: str, now: float) -> list[str]:
    """持ち主のストア（shop.page の形）を日記に残し、ほしいスキンに印を付ける。そのスキンの名前を返す。"""
    found = wanted(own, set(diary.wants()))
    diary.note(
        store_day(own["daily_until"], now),
        [{"uuid": item["skin"], "price": item.get("price") or 0} for item in own["daily"] if item.get("skin")],
        [
            {"uuid": item["skin"], "price": item.get("price") or 0, "discount": item.get("discount") or 0}
            for item in own["night"] or []
            if item.get("skin")
        ],
        account,
        list(dict.fromkeys(item["skin"] for item in found)),
    )
    return list(dict.fromkeys(item["name"] for item in found))


class Watch:
    """PC アプリのほしいスキンの見張り。``toast(names, page)`` が通知を出す（desktop.notify）。"""

    def __init__(self, app, folder, toast: Callable[[list[str]], None], lang: Callable[[], str], clock=time.time):
        self.app, self.toast, self.lang, self.clock = app, toast, lang, clock
        self.told = Settings(folder, "told.json")

    def look(self) -> float:
        """1 回見る。次に見るまでの秒を返す。"""
        config = self.app.config
        diary, riot, content = config["VAL_DIARY"], config["VAL_RIOT"], config["VAL_CONTENT"]
        now = self.clock()
        wait = next_reset(now) + AFTER_RESET - now
        wants = set(diary.wants())
        if not wants:
            return wait
        try:
            account = riot.me()
            day = today(now)
            key = f"{account}:{day}"
            seen = self.told.load().get("days")
            seen = [item for item in seen if isinstance(item, str)] if isinstance(seen, list) else []
            if key in seen:
                return wait
            found = riot.shop()
            try:
                owned = riot.collection().get("owned")
            except Exception:  # 所持品が読めなくても、ストアは知らせる
                owned = None
            with self.app.app_context():
                own = store.page(found, content, self.lang(), owned)
            listed = note(diary, own, account, now)
        except RiotError, OSError, ValueError, http.client.HTTPException:
            # Riot Client が無い・ログイン前・Riot が落ちている: あとで
            return AGAIN
        if listed:
            self.toast(listed)
        self.told.save(days=[*seen, key][-KEEP:])
        return wait

    def start(self, stop: threading.Event) -> None:
        def run():
            wait = FIRST
            while not stop.wait(max(5.0, wait)):
                try:
                    wait = self.look()
                except Exception:  # 見張りが止まるとその日から知らせなくなる: 30 分後にまた
                    wait = AGAIN

        threading.Thread(target=run, name="wishes", daemon=True).start()
