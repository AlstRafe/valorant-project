"""クロスヘアの共有ギャラリー（/crosshair/gallery）: 訪問者がコードを載せ、ほかの人が「使う」を押す。

載せるのはゲームのクロスヘアコードだけ（crosshair.parse で読めるもの。名前や文は受け取らない）。
``who``（crowd.known、crowd.someone）はアカウントの番号かこのブラウザーの cookie の値で、ここには鍵付きハッシュだけを
置く。自分が載せた物は自分で消せる。
埋められないよう、1 人 1 日 SHARE_DAY 件、サイト全体で 10 分に SITE_TEN_MINUTES 件まで。
KEEP 件を超えたら、使われた数の少ない古いものから消す。"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path

from flask import Flask, abort, current_app, redirect, render_template, request, url_for

from valtracker import crosshair as crosshairs
from valtracker import crowd, security
from valtracker.crowd import mark

SHARE_DAY = 10
SITE_TEN_MINUTES = 60
KEEP = 1000
#: 1 ページに出す数。
PAGE = 24


def clean(code: str) -> str:
    """載せられる形のコード（空白を除く）。読めなければ ""。"""
    code = re.sub(r"\s+", "", str(code or ""))[:600]
    return code if crosshairs.parse(code) else ""


class Gallery:
    def __init__(self, folder: Path, secret: bytes, clock=time.time):
        self.path = Path(folder) / "crosshairs.sqlite"
        self.secret, self.clock = secret, clock
        self._db: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, check_same_thread=False)
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS codes (code TEXT PRIMARY KEY, voter TEXT NOT NULL, at INTEGER NOT NULL,"
                " uses INTEGER NOT NULL DEFAULT 0)"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS uses (code TEXT NOT NULL, voter TEXT NOT NULL, PRIMARY KEY (code, voter))"
            )
            self._db.execute("CREATE INDEX IF NOT EXISTS codes_voter ON codes (voter, at)")
            self._db.execute("CREATE INDEX IF NOT EXISTS uses_voter ON uses (voter)")
        return self._db

    def share(self, code: str, who: str) -> str:
        """``"added"``、``"there"``（もう載っている）、``"busy"``（今は多すぎる）、``"bad"``
        （PC アプリでは ``"away"``: 公開サイトにつながらない）。"""
        code = clean(code)
        if not code or not who:
            return "bad"
        now, voter = int(self.clock()), mark(self.secret, who)
        try:
            with self._lock:
                db = self._connect()
                if db.execute("SELECT 1 FROM codes WHERE code = ?", (code,)).fetchone():
                    return "there"
                (site,) = db.execute("SELECT COUNT(*) FROM codes WHERE at > ?", (now - 600,)).fetchone()
                (mine,) = db.execute(
                    "SELECT COUNT(*) FROM codes WHERE voter = ? AND at > ?", (voter, now - 86400)
                ).fetchone()
                if site >= SITE_TEN_MINUTES or mine >= SHARE_DAY:
                    return "busy"
                with db:
                    db.execute("INSERT INTO codes (code, voter, at) VALUES (?, ?, ?)", (code, voter, now))
                    db.execute(
                        "DELETE FROM codes WHERE code IN (SELECT code FROM codes ORDER BY uses DESC, at DESC"
                        " LIMIT -1 OFFSET ?)",
                        (KEEP,),
                    )
                    db.execute("DELETE FROM uses WHERE code NOT IN (SELECT code FROM codes)")
        except sqlite3.Error:
            return "busy"
        return "added"

    def use(self, code: str, who: str) -> bool:
        """この人の「使う」（同じものはもう一度押しても 1 回）。"""
        code = clean(code)
        if not code or not who:
            return False
        voter = mark(self.secret, who)
        try:
            with self._lock:
                db = self._connect()
                with db:
                    if not db.execute("SELECT 1 FROM codes WHERE code = ?", (code,)).fetchone():
                        return False
                    added = db.execute("INSERT OR IGNORE INTO uses (code, voter) VALUES (?, ?)", (code, voter)).rowcount
                    if added:
                        db.execute("UPDATE codes SET uses = uses + 1 WHERE code = ?", (code,))
        except sqlite3.Error:
            return False
        return True

    def drop(self, code: str, who: str, anyone: bool = False) -> bool:
        """この人が載せたコードを消す（``anyone``: だれが載せた物でも。サイトの持ち主）。"""
        try:
            with self._lock:
                db = self._connect()
                with db:
                    gone = db.execute(
                        "DELETE FROM codes WHERE code = ? AND (voter = ? OR ?)",
                        (code, mark(self.secret, who) if who else "", anyone),
                    ).rowcount
                    if gone:
                        db.execute("DELETE FROM uses WHERE code = ?", (code,))
        except sqlite3.Error:
            return False
        return bool(gone)

    def listed(self, order: str = "top", page: int = 1, who: str = "") -> tuple[list[dict], int, int]:
        """``([{"code", "uses", "mine"（この人が使っている）, "own"（この人が載せた）}], 並べた全部の数, この人が載せた数)``。
        ``order``: "top"（使われた順）、"new"、"mine"（この人が載せた物だけ、新しい順）。"""
        sort = "uses DESC, at DESC" if order not in ("new", "mine") else "at DESC"
        voter = mark(self.secret, who) if who else ""
        only = "WHERE voter = :voter" if order == "mine" else ""
        asked = {"voter": voter, "most": PAGE, "skip": (max(1, page) - 1) * PAGE}
        try:
            with self._lock:
                db = self._connect()
                (count,) = db.execute(f"SELECT COUNT(*) FROM codes {only}", asked).fetchone()
                (own,) = db.execute("SELECT COUNT(*) FROM codes WHERE voter = :voter", asked).fetchone()
                rows = db.execute(
                    "SELECT code, uses, voter = :voter,"
                    " EXISTS (SELECT 1 FROM uses WHERE uses.code = codes.code AND uses.voter = :voter)"
                    f" FROM codes {only} ORDER BY {sort} LIMIT :most OFFSET :skip",
                    asked,
                ).fetchall()
        except sqlite3.Error:
            return [], 0, 0
        items = [
            {"code": code, "uses": int(uses), "mine": bool(mine), "own": bool(shared)}
            for code, uses, shared, mine in rows
        ]
        return items, int(count), int(own)

    def move(self, old: str, new: str) -> None:
        """``old`` が載せた物と「使う」を ``new`` の物にする（両方が使っていたコードの数は 1 人分に）。"""
        voters = {"old": mark(self.secret, old), "new": mark(self.secret, new)}
        try:
            with self._lock:
                db = self._connect()
                with db:
                    db.execute("UPDATE codes SET voter = :new WHERE voter = :old", voters)
                    db.execute(
                        "UPDATE codes SET uses = uses - 1 WHERE code IN (SELECT code FROM uses WHERE voter = :old"
                        " INTERSECT SELECT code FROM uses WHERE voter = :new)",
                        voters,
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO uses (code, voter) SELECT code, :new FROM uses WHERE voter = :old",
                        voters,
                    )
                    db.execute("DELETE FROM uses WHERE voter = :old", voters)
        except sqlite3.Error:
            return

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


def _order(value: str | None) -> str:
    return value if value in ("new", "mine") else "top"


def register(app: Flask) -> None:
    @app.get("/crosshair/gallery")
    def crosshair_gallery():
        order = _order(request.args.get("order"))
        try:
            page = max(1, min(100, int(request.args.get("page", "1"))))
        except ValueError:
            page = 1
        who = crowd.known()
        listed, count, own = current_app.config["VAL_GALLERY"].listed(order, page, who)
        # 持ち主はどれでも消せる（PC アプリの持ち主は公開サイトでは普通の人）
        keeper = security.is_owner() and current_app.config["VAL_LOCAL"] is None
        for item in listed:
            item["shapes"] = crosshairs.shapes(crosshairs.parse(item["code"])["primary"])
            item["can_drop"] = item["own"] or keeper
        return render_template(
            "crosshair_gallery.html",
            listed=listed,
            count=count,
            own=own,
            away=crowd.away(),
            signed=crowd.signed(who),
            order=order,
            page=page,
            pages=max(1, -(-count // PAGE)),
            said=request.args.get("said", ""),
        )

    @app.post("/crosshair/share")
    def crosshair_share():
        said = current_app.config["VAL_GALLERY"].share(request.form.get("code", ""), crowd.someone())
        if said == "bad":
            abort(400)
        return redirect(url_for("crosshair_gallery", order="new", said=said), 303)

    @app.post("/crosshair/gallery/use")
    def crosshair_use():
        order = _order(request.form.get("order"))
        if not current_app.config["VAL_GALLERY"].use(request.form.get("code", ""), crowd.someone()):
            if crowd.away():
                return redirect(url_for("crosshair_gallery", order=order, said="away"), 303)
            abort(404)
        return redirect(url_for("crosshair_gallery", order=order) + "#gallery", 303)

    @app.post("/crosshair/gallery/drop")
    def crosshair_drop():
        order = _order(request.form.get("order"))
        code = request.form.get("code", "")[:600]
        if not current_app.config["VAL_GALLERY"].drop(code, crowd.known(), security.is_owner()):
            if crowd.away():
                return redirect(url_for("crosshair_gallery", order=order, said="away"), 303)
            abort(404)
        return redirect(url_for("crosshair_gallery", order=order, said="dropped"), 303)
