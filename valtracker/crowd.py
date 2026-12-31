"""みんなで付けるもの（スキンの評価 ratings.py、クロスヘアのギャラリー gallery.py）を付けた人の見分け方と、
PC アプリからの道。

- サイト一覧のアカウントに入っている人は、アカウントの番号（``environ["homepage.account"]``。Home Page の
  docs/CONVENTIONS.md「アカウント」）。どの端末で付けても同じ人になり、入る前にこのブラウザーで付けた物も移る
- 入っていない人は、このブラウザーの cookie（``val_voter``）のランダムな値
- 置くのはどちらも鍵付きハッシュ（``mark``）だけ。名前・アドレス・番号は持たない
- PC アプリは自分では持たず、公開サイトに聞く（``/crowd``、FarRatings と FarGallery）: アプリの中に残しても、
  ほかの人には見えない"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import io
import json
import re
import secrets
from urllib.parse import urlsplit

from flask import Flask, abort, after_this_request, current_app, g, has_request_context, jsonify, request

from valtracker.util import UUID, as_dict, as_list, to_int

COOKIE = "val_voter"
_VALUE = re.compile(r"[A-Za-z0-9_-]{20,64}")
#: アカウントの人の印。cookie の値には「:」が入らないので、cookie からは名乗れない。
_ACCOUNT = "account:"
#: PC アプリが公開サイトを待つ秒数。その間ページは出ない。
WAIT = 4.0


def mark(secret: bytes, who: str) -> str:
    """保存する形: 鍵付きハッシュ。"""
    return hmac.new(secret, who.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _person(cookie: str) -> str:
    """この人: アカウントに入っていればその番号（``cookie`` で付けてあった物も、その人の物にする）、でなければ cookie。"""
    ask = request.environ.get("homepage.account")
    number = str(ask() or "") if callable(ask) else ""
    if not number:
        return cookie
    who = _ACCOUNT + number
    if cookie:
        current_app.config["VAL_RATINGS"].move(cookie, who)
        current_app.config["VAL_GALLERY"].move(cookie, who)
    return who


def _path() -> str:
    return (request.script_root or "") + "/"


def known() -> str:
    """この人（まだ見分けるものが無ければ ""）。"""
    if "voter" not in g:
        cookie = request.cookies.get(COOKIE, "")
        cookie = cookie if _VALUE.fullmatch(cookie) else ""
        g.voter = _person(cookie)
        if cookie and g.voter != cookie:  # アカウントに移した: このブラウザーの値はもう使わない

            @after_this_request
            def _drop(response):
                response.delete_cookie(COOKIE, path=_path(), secure=request.is_secure, httponly=True, samesite="Lax")
                return response

    return g.voter


def someone() -> str:
    """この人。見分けるものがまだ無ければ、いま作って cookie で渡す。"""
    who = g.voter = known() or secrets.token_urlsafe(24)
    if not signed(who):

        @after_this_request
        def _keep(response):
            response.set_cookie(
                COOKIE,
                who,
                max_age=2 * 365 * 86400,
                path=_path(),
                secure=request.is_secure,
                httponly=True,
                samesite="Lax",
            )
            return response

    return who


def signed(who: str) -> bool:
    """アカウントに入っている人か（PC アプリでは、聞いた公開サイトがそう答えたか）。"""
    return who.startswith(_ACCOUNT) or bool(g.get("crowd_signed"))


def account_url() -> str:
    """サイト一覧のアカウントのページ（一覧の下でも Hangar の中でもなければ ""）。"""
    home = request.environ.get("homepage.home", "")
    if home:
        return f"{home.rstrip('/')}/account"
    return "/account" if "homepage.public" in request.environ else ""


# ---- PC アプリ -> 公開サイト ----


def asker(public: str, send):
    """``ask(do="score", ...)`` -> 公開サイトの ``/crowd`` の答え（つながらなければ None）。

    Hangar の中では Hangar の中継（``environ["homepage.public"]``、Home Page の homepage/desktop.py）に頼む:
    この窓がアカウントに入っていれば、その人として届く。"""

    def ask(**asked):
        body = json.dumps(asked).encode("utf-8")
        relay = request.environ.get("homepage.public") if has_request_context() else None
        if relay is not None:
            status, answer = _relayed(relay, urlsplit(public).path, body)
        else:
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            status, _, answer = send("POST", f"{public}/crowd", headers, body)
        try:
            found = json.loads(answer) if status == 200 else None
        except ValueError:
            found = None
        if found is None and has_request_context():
            g.crowd_away = True
        return found

    return ask


def _relayed(relay, mount: str, body: bytes) -> tuple[int, bytes]:
    """WSGI の中継に POST する。"""
    said: list = []

    def start(status, headers, exc_info=None):
        said.append((int(status.split(" ", 1)[0]), {name.lower(): value for name, value in headers}))
        return lambda data: None

    environ = {
        "REQUEST_METHOD": "POST",
        "SCRIPT_NAME": mount,
        "PATH_INFO": "/crowd",
        "QUERY_STRING": "",
        "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": str(len(body)),
        "HTTP_ACCEPT": "application/json",
        "HTTP_COOKIE": request.environ.get("HTTP_COOKIE", ""),
        "HTTP_USER_AGENT": request.environ.get("HTTP_USER_AGENT", ""),
        "wsgi.input": io.BytesIO(body),
    }
    answer = b"".join(relay(environ, start))
    status, headers = said[0]
    if headers.get("x-account"):
        g.crowd_signed = True
    if headers.get("content-encoding") == "gzip":
        try:
            answer = gzip.decompress(answer)
        except OSError, EOFError:
            return 0, b""
    return status, answer


def away() -> bool:
    """このページの間に、公開サイトから答えが来なかったか。"""
    return bool(g.get("crowd_away"))


class _Far:
    def __init__(self, ask):
        self.ask = ask

    def move(self, old: str, new: str) -> None:
        """アカウントへ移すのは公開サイトの仕事。"""

    def close(self) -> None:
        pass


class FarRatings(_Far):
    """PC アプリの ``VAL_RATINGS``: 呼び方は ratings.Ratings と同じ。"""

    def score(self, skin: str, who: str = "") -> dict:
        found = as_dict(self.ask(do="score", skin=skin, me=who))
        average = found.get("average")
        return {
            "count": to_int(found.get("count")),
            "average": average if isinstance(average, int | float) else None,
            "mine": to_int(found.get("mine")),
        }

    def overview(self, who: str = "", limit: int = 12) -> dict:
        found = as_dict(self.ask(do="overview", me=who))
        rows = lambda name, size: [row for row in as_list(found.get(name)) if len(as_list(row)) == size]  # noqa: E731
        return {
            "top": [(str(skin), average, to_int(count)) for skin, average, count in rows("top", 3)][:limit],
            "mine": [(str(skin), to_int(stars)) for skin, stars in rows("mine", 2)],
        }

    def rate(self, skin: str, who: str, stars: int) -> bool:
        return self.ask(do="rate", skin=skin, stars=stars, me=who) is True


class FarGallery(_Far):
    """PC アプリの ``VAL_GALLERY``: 呼び方は gallery.Gallery と同じ。"""

    def listed(self, order: str = "top", page: int = 1, who: str = "") -> tuple[list[dict], int, int]:
        from valtracker.gallery import clean

        found = as_list(self.ask(do="listed", order=order, page=page, me=who))
        if len(found) != 3:
            return [], 0, 0
        items = [
            {
                "code": clean(item.get("code")),
                "uses": to_int(item.get("uses")),
                "mine": bool(item.get("mine")),
                "own": bool(item.get("own")),
            }
            for item in map(as_dict, as_list(found[0]))
        ]
        return [item for item in items if item["code"]], to_int(found[1]), to_int(found[2])

    def share(self, code: str, who: str) -> str:
        said = self.ask(do="share", code=code, me=who)
        return said if said in ("added", "there", "busy", "bad") else "away"

    def use(self, code: str, who: str) -> bool:
        return self.ask(do="use", code=code, me=who) is True

    def drop(self, code: str, who: str, anyone: bool = False) -> bool:
        return self.ask(do="drop", code=code, me=who) is True


# ---- 公開サイト: PC アプリへの答え ----


def register(app: Flask) -> None:
    if app.config["VAL_LOCAL"] is not None:
        return  # PC アプリは聞く側

    @app.post("/crowd")
    def crowd():
        """JSON だけを受ける: ほかのサイトのページからは送れない形なので、csrf の値は要らない（security.py）。"""
        from valtracker.skinlib import known_skin

        asked = request.get_json(silent=True)
        if not isinstance(asked, dict):
            abort(400)
        me = asked.get("me")
        who = _person(me if isinstance(me, str) and _VALUE.fullmatch(me) else "")
        ratings, gallery = current_app.config["VAL_RATINGS"], current_app.config["VAL_GALLERY"]
        code = str(asked.get("code") or "")[:600]
        skin = str(asked.get("skin") or "")[:40].lower()
        match asked.get("do"):
            case "score":
                found = ratings.score(skin, who)
            case "overview":
                found = ratings.overview(who)
            case "rate":
                stars = asked.get("stars")
                if type(stars) is not int or not 0 <= stars <= 5 or not UUID.fullmatch(skin) or not known_skin(skin):
                    abort(400)
                found = ratings.rate(skin, who, stars)
            case "listed":
                found = gallery.listed(str(asked.get("order") or ""), max(1, min(100, to_int(asked.get("page")))), who)
            case "share":
                found = gallery.share(code, who)
            case "use":
                found = gallery.use(code, who)
            case "drop":
                found = gallery.drop(code, who)
            case _:
                abort(404)
        answer = jsonify(found)
        answer.headers["Cache-Control"] = "no-store"
        if signed(who):
            answer.headers["X-Account"] = "1"
        return answer
