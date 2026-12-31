"""外部 API（HenrikDev、valorant-api.com、持ち主の Riot アカウント）への問い合わせ。アプリには小さな関数として渡すので、
テストはネットに出ずに自分の答えを渡せる。"""

from __future__ import annotations

import http.client
import ssl
import threading
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from urllib.parse import urlsplit

#: (url, headers) -> (HTTP ステータス, 本文)。ステータス 0: 答えが無い（ネット無し、タイムアウト、TLS 拒否）。
#: ``fetch`` 自身は Answer（同じ 2 つ組で、答えのヘッダーを ``headers`` に持つ）を返す。
Fetch = Callable[[str, dict], tuple[int, bytes]]
#: (method, url, headers, body) -> (HTTP ステータス, 答えのヘッダー, 本文)。リダイレクトは追わない（riot.py）。
Send = Callable[[str, str, dict, bytes | None], tuple[int, list[tuple[str, str]], bytes]]

USER_AGENT = "VAL-Tracker/0.1 (+https://github.com/AlstRafe/valorant-project)"
TIMEOUT = 10.0
#: これより大きい答えはこちらが頼んだものではない（HenrikDev の最新 10 試合を全ラウンド・全キル込みで約 5 MB）。
MAX_BYTES = 24 * 1024 * 1024

_TLS = ssl.create_default_context()
#: Riot のサインインは Python の普通の TLS の挨拶を拒む（2023 年）。ゲーム用ツールと同じ暗号の順なら通る。
_RIOT_TLS = ssl.create_default_context()
_RIOT_TLS.minimum_version = ssl.TLSVersion.TLSv1_2
try:
    _RIOT_TLS.set_ciphers(
        "ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:ECDHE-ECDSA-AES128-GCM-SHA256:"
        "ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:"
        "ECDHE-ECDSA-AES128-SHA:ECDHE-RSA-AES128-SHA:ECDHE-ECDSA-AES256-SHA:ECDHE-RSA-AES256-SHA:"
        "AES128-GCM-SHA256:AES256-GCM-SHA384:AES128-SHA:AES256-SHA"
    )
except ssl.SSLError:
    pass  # この OpenSSL にはどれも無い: 既定の順


class Answer(tuple):
    """``(status, body)`` のまま使える答えで、ヘッダー（小文字の名前 -> 値）も持つ。HenrikDev の残り回数
    （X-RateLimit-Remaining など）を読むため。"""

    headers: dict

    def __new__(cls, status: int, body: bytes, headers: dict | None = None):
        answer = super().__new__(cls, (status, body))
        answer.headers = headers or {}
        return answer


def headers_of(answer) -> dict:
    """``fetch`` の答えのヘッダー（テストの偽物が返す素の 2 つ組なら空）。"""
    return getattr(answer, "headers", None) or {}


#: 同じホストへの TLS 接続を使い回す（毎回の TLS の挨拶は 1/8 OCPU の VM では CPU を食い、HenrikDev への問い合わせ
#: ごとに往復が増える）。ホストごとに置いておく空き接続の数と、使わずに置いておく秒数（Cloudflare は約 400 秒で切る）。
POOL_SIZE = 4
POOL_IDLE = 60.0
_pool: dict[str, list[tuple[float, http.client.HTTPSConnection]]] = {}
_pool_lock = threading.Lock()


def _take(host: str) -> http.client.HTTPSConnection | None:
    with _pool_lock:
        idle = _pool.get(host) or []
        while idle:
            at, connection = idle.pop()
            if time.monotonic() - at < POOL_IDLE:
                return connection
            connection.close()
    return None


def _give(host: str, connection: http.client.HTTPSConnection) -> None:
    with _pool_lock:
        idle = _pool.setdefault(host, [])
        if len(idle) < POOL_SIZE:
            idle.append((time.monotonic(), connection))
            return
    connection.close()


def _unpack(body: bytes, encoding: str) -> bytes:
    """gzip で来た本文を戻す（大きすぎる中身は MAX_BYTES で切る: 圧縮爆弾）。"""
    if encoding == "gzip":
        unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
        data = unpacker.decompress(body, MAX_BYTES + 1)
        return data[:MAX_BYTES]
    return body


def _direct(url: str) -> bool:
    """プロキシを通さずに自分で HTTPS をつなげるアドレスか（プロキシのある環境では urllib に任せる）。"""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return False
    proxies = urllib.request.getproxies()
    return not (proxies.get("https") and not urllib.request.proxy_bypass(parts.hostname))


def fetch(url: str, headers: dict | None = None) -> tuple[int, bytes]:
    """GET。答えは gzip で頼み（HenrikDev の試合一覧は約 5 MB の JSON、圧縮で 1/10 ほど）、接続は使い回す。"""
    asked = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip", **(headers or {})}
    if _direct(url):
        found = _pooled(url, asked)
        if found is not None:
            return found
    return _plain(url, asked)


def _pooled(url: str, asked: dict) -> Answer | None:
    """使い回す接続での GET。None: この方法では答えられない（リダイレクト）ので urllib で頼み直す。"""
    parts = urlsplit(url)
    host = parts.netloc
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    for attempt in range(2):
        connection = _take(host) if attempt == 0 else None
        reused = connection is not None
        if connection is None:
            connection = http.client.HTTPSConnection(host, timeout=TIMEOUT, context=_TLS)
        try:
            connection.request("GET", path, headers=asked)
            answer = connection.getresponse()
            got = {name.lower(): value for name, value in answer.getheaders()}
            limit = MAX_BYTES + 1 if answer.status < 400 else 64 * 1024
            body = answer.read(limit)
            whole = answer.isclosed()  # 全部読んだ（切った答えの接続は使い回せない）
            if 300 <= answer.status < 400:
                connection.close()
                return None
            if answer.will_close or not whole:
                connection.close()
            else:
                _give(host, connection)
            return Answer(answer.status, _unpack(body, got.get("content-encoding", ""))[:MAX_BYTES], got)
        except OSError, http.client.HTTPException, ValueError, zlib.error:
            connection.close()
            if reused:  # 置いておいた接続をあちらが切っていた: 新しい接続でもう 1 回
                continue
            return Answer(0, b"")
    return Answer(0, b"")


def _plain(url: str, asked: dict) -> Answer:
    request = urllib.request.Request(url, headers=asked)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=_TLS) as answer:
            got = {name.lower(): value for name, value in answer.headers.items()}
            body = answer.read(MAX_BYTES + 1)[:MAX_BYTES]
            return Answer(answer.status, _unpack(body, got.get("content-encoding", "")), got)
    except urllib.error.HTTPError as error:
        got = {name.lower(): value for name, value in (error.headers.items() if error.headers else [])}
        try:
            body = _unpack(error.read(64 * 1024), got.get("content-encoding", ""))
        except OSError, zlib.error, EOFError:
            body = b""
        return Answer(error.code, body, got)
    except OSError, ValueError, http.client.HTTPException, zlib.error, EOFError:
        # HTTPException: 途中で切れた答え（IncompleteRead）や壊れた答え（BadStatusLine）。OSError ではない
        return Answer(0, b"")


class _Stay(urllib.request.HTTPRedirectHandler):
    """リダイレクトをそのまま答えにする（Riot のサインインはブラウザーを送る先のアドレスにトークンを入れる）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_Stay, urllib.request.HTTPSHandler(context=_RIOT_TLS))


def send(method: str, url: str, headers: dict | None = None, body: bytes | None = None, timeout: float = TIMEOUT):
    """持ち主の Riot アカウント用の ``fetch``: 任意のメソッド、本文、答えのヘッダー（Set-Cookie、Location）。
    リダイレクトは追わずに返す。"""
    request = urllib.request.Request(
        url, data=body, method=method, headers={"User-Agent": USER_AGENT, **(headers or {})}
    )
    try:
        with _OPENER.open(request, timeout=timeout) as answer:
            return answer.status, list(answer.headers.items()), answer.read(MAX_BYTES + 1)[:MAX_BYTES]
    except urllib.error.HTTPError as error:
        try:
            content = error.read(64 * 1024)
        except OSError:
            content = b""
        return error.code, list(error.headers.items()) if error.headers else [], content
    except OSError, ValueError, http.client.HTTPException:
        return 0, [], b""
