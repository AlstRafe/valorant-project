"""Home Page のサーバー（``~/Documents/Claude/Home Page``、homepage/server.py）の 1 サイトとしての VAL Tracker。

アドレスはあちらのサーバーが持ち、"/" にサイトを並べる。sites.toml でこのサイトを次のように指定する:

[[site]]
mount = "/val"
python = "../VALORANT-Project"
entry = "valtracker.hosting:site"

起動時に ``site`` を 1 回呼ぶ。``?lang=``、公開名（https、HSTS）を扱い、
訪問者のリクエストに印を付ける（``homepage.visitor``）ので、持ち主専用ページは見分けられる（security.py）。"""

from __future__ import annotations

from valtracker import NAME, create_app, home, paths

#: クローラーに触らせないマウント下のパス。
DISALLOW = (
    "/media/",
    "/pic/",
    "/search",
    "/settings",
    "/collection",
    "/leaderboard/part",
    "/status/notice",
    "/home/next",
    "/crosshair?",
    "/sensitivity?",
    "/economy?",
    "/queues?",
    # HenrikDev を呼ぶもの: JavaScript を動かすクローラーが選手の一覧から次々に開くと、訪問者全員の呼び出しの
    # 予算（Budget）を使い切り、人が開くページが「混雑しています」になる。
    # プレイヤーのページは殻だけでも 1 日 2.3 万回・計 1 時間の処理だった（どのページも noindex なのでクローラーには
    # 何も残らない。2026-12-16）: ページごと。共有したリンクのカード（Discord・X・LINE…）はこれまでどおり出る
    "/p/",
    "/m/",
    "/compare?",
)


#: 起動から、名前の一覧（find.py）を作り始めるまでの秒: 起動直後の忙しい間は待つ。
FIND_AFTER = 45.0


def site(mount: str = "/val", host: dict | None = None) -> dict:
    """WSGI の ``app`` と、Home Page のトップに出すもの。``host``（ホストの答える場所）は使わない。"""
    app = create_app(mount=mount)
    app.config["VAL_FIND"].warm(FIND_AFTER)
    return {
        "app": app,
        "preview": home.preview(app),
        "find": app.config["VAL_FIND"].search,
        "name": NAME,
        "subtitle": "VALORANT の戦績トラッカー",
        "disallow": DISALLOW,
        "version": paths.deployed_version,
    }
