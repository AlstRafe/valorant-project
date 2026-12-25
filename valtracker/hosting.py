"""Home Page のサーバー（``~/Documents/Claude/Home Page``、homepage/server.py）の 1 サイトとしての VAL Tracker。

アドレスはあちらのサーバーが持ち、"/" にサイトを並べる。sites.toml でこのサイトを次のように指定する:

[[site]]
mount = "/val"
python = "../VALORANT-Project"
entry = "valtracker.hosting:site"

起動時に ``site`` を 1 回呼ぶ。``?lang=``、公開名（https、HSTS）を扱い、
訪問者のリクエストに印を付ける（``homepage.visitor``）ので、持ち主専用ページは見分けられる（security.py）。"""

from __future__ import annotations

import pickle
import shutil
from importlib.metadata import version
from pathlib import Path

from jinja2 import FileSystemBytecodeCache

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
    prepare(app)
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


def prepare(app) -> None:
    """全ページのひな形を、最初の訪問者より先に読む。Jinja が Python に直したものは instance/ に残し、次の起動はそれを
    読む: 公開のたびに、直すのを最初に開いた人のページが待っていた（プレイヤーのページで VM の CPU 0.5 秒、待つのは
    1 秒。全部で 860 ミリ秒が 15 ミリ秒に。2026-12-25）。中身の変わったひな形だけを直す。"""
    env, kept = app.jinja_env, Path(app.instance_path) / f"templates-{version('jinja2')}"
    try:
        kept.mkdir(parents=True, exist_ok=True)
        for old in kept.parent.glob("templates-*"):
            if old != kept:
                shutil.rmtree(old, ignore_errors=True)
        env.bytecode_cache = FileSystemBytecodeCache(str(kept))
        for name in env.list_templates():
            env.get_template(name)
    except OSError, EOFError, pickle.PickleError:  # 書けない、壊れている: 残さずに、ページを開いたときに直す
        env.bytecode_cache = None
        shutil.rmtree(kept, ignore_errors=True)
