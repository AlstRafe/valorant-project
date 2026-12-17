"""クロスヘアの共有ギャラリー（/crosshair/gallery）: 訪問者がコードを載せ、ほかの人が「使う」を押す。

載せるのはゲームのクロスヘアコードだけ（crosshair.parse で読めるもの。名前や文は受け取らない）。
ブラウザーはスキンの評価と同じ cookie（``val_voter``）で見分け、ここには鍵付きハッシュだけを置く。
埋められないよう、1 ブラウザー 1 日 SHARE_DAY 件、サイト全体で 10 分に SITE_TEN_MINUTES 件まで。
KEEP 件を超えたら、使われた数の少ない古いものから消す。"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from flask import Flask, abort, current_app, redirect, render_template, request, url_for

from valtracker import crosshair as crosshairs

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
        return self._db

    def _voter(self, cookie: str) -> str:
        return hmac.new(self.secret, cookie.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def share(self, code: str, cookie: str) -> str:
        """``"added"``、``"there"``（もう載っている）、``"busy"``（今は多すぎる）、``"bad"``。"""
        code = clean(code)
        if not code or not cookie:
            return "bad"
        now, voter = int(self.clock()), self._voter(cookie)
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

    def use(self, code: str, cookie: str) -> bool:
        """このブラウザーの「使う」（同じものはもう一度押しても 1 回）。"""
        code = clean(code)
        if not code or not cookie:
            return False
        voter = self._voter(cookie)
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

    def listed(self, order: str = "top", page: int = 1, cookie: str = "") -> tuple[list[dict], int]:
        """``([{"code", "uses", "mine"}], 全部の数)``。``order``: "top"（使われた順）か "new"。"""
        sort = "at DESC" if order == "new" else "uses DESC, at DESC"
        voter = self._voter(cookie) if cookie else ""
        try:
            with self._lock:
                db = self._connect()
                (count,) = db.execute("SELECT COUNT(*) FROM codes").fetchone()
                rows = db.execute(
                    f"SELECT code, uses, EXISTS (SELECT 1 FROM uses WHERE uses.code = codes.code AND voter = ?)"
                    f" FROM codes ORDER BY {sort} LIMIT ? OFFSET ?",
                    (voter, PAGE, (max(1, page) - 1) * PAGE),
                ).fetchall()
        except sqlite3.Error:
            return [], 0
        return [{"code": code, "uses": int(uses), "mine": bool(mine)} for code, uses, mine in rows], int(count)

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


def _voter_cookie() -> str:
    from valtracker.skinlib import _voter_cookie as voter  # skinlib は views を読む: ここで

    return voter()


def _with_cookie(response, cookie: str):
    from valtracker.skinlib import VOTER_COOKIE

    response.set_cookie(
        VOTER_COOKIE,
        cookie,
        max_age=2 * 365 * 86400,
        path=(request.script_root or "") + "/",
        secure=request.is_secure,
        httponly=True,
        samesite="Lax",
    )
    return response


def register(app: Flask) -> None:
    @app.get("/crosshair/gallery")
    def crosshair_gallery():
        order = "new" if request.args.get("order") == "new" else "top"
        try:
            page = max(1, min(100, int(request.args.get("page", "1"))))
        except ValueError:
            page = 1
        listed, count = current_app.config["VAL_GALLERY"].listed(order, page, _voter_cookie())
        for item in listed:
            item["shapes"] = crosshairs.shapes(crosshairs.parse(item["code"])["primary"])
        return render_template(
            "crosshair_gallery.html",
            listed=listed,
            count=count,
            order=order,
            page=page,
            pages=max(1, -(-count // PAGE)),
            said=request.args.get("said", ""),
        )

    @app.post("/crosshair/share")
    def crosshair_share():
        cookie = _voter_cookie() or secrets.token_urlsafe(24)
        said = current_app.config["VAL_GALLERY"].share(request.form.get("code", ""), cookie)
        if said == "bad":
            abort(400)
        return _with_cookie(redirect(url_for("crosshair_gallery", order="new", said=said), 303), cookie)

    @app.post("/crosshair/gallery/use")
    def crosshair_use():
        cookie = _voter_cookie() or secrets.token_urlsafe(24)
        code = request.form.get("code", "")
        if not current_app.config["VAL_GALLERY"].use(code, cookie):
            abort(404)
        order = "new" if request.form.get("order") == "new" else "top"
        return _with_cookie(redirect(url_for("crosshair_gallery", order=order) + "#gallery", 303), cookie)
