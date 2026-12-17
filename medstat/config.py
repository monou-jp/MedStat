# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""環境変数による設定（CGI / WSGI 配置用）

  MEDSTAT_MODE            server（既定・ログイン必須） / local（ログイン不要。CGI では使わないこと）
  MEDSTAT_DB              データベースファイルのパス（既定: <プロジェクト>/data/medstat.db）
  MEDSTAT_ADMIN_PASSWORD  ユーザーが1人もいないときに作る初期管理者 admin のパスワード
  MEDSTAT_DEMO            1 にすると公開デモモード（毎日最初のアクセスで全データを初期化。本番では絶対に使わない）
  MEDSTAT_SECURE_COOKIE   1 にすると Cookie に Secure 属性を付ける（HTTPS 運用時）
  MEDSTAT_SOURCE_URL      画面フッターに表示するソースコードの URL（AGPL 第13条。改変版を公開する場合は変更）
"""
import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _flag(name, default="0"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


MODE = os.environ.get("MEDSTAT_MODE", "server")
DEMO_MODE = _flag("MEDSTAT_DEMO", "0")
DB_PATH = os.environ.get("MEDSTAT_DB") or os.path.join(PROJECT_ROOT, "data", "medstat.db")
ADMIN_PASSWORD = os.environ.get("MEDSTAT_ADMIN_PASSWORD") or None


def init_app():
    """DB と Web アプリの設定を初期化（index.cgi などの WSGI/CGI 配置から呼ぶ）"""
    from .models import init_db
    from . import web
    from .auth import ensure_admin

    if MODE not in ("server", "local"):
        raise SystemExit("MEDSTAT_MODE は server か local を指定してください")
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    init_db(DB_PATH)
    web.CONFIG.update(mode=MODE, db_path=DB_PATH, demo_mode=DEMO_MODE)
    if DEMO_MODE:
        check_and_init_demo()
    elif MODE == "server" and ADMIN_PASSWORD:
        ensure_admin(ADMIN_PASSWORD)
    return web.app


def check_and_init_demo(today=None, force=False):
    """公開デモモード時、その日最初のアクセスであればデモデータ（デモ用ユーザーを含む）を再投入する"""
    if not DEMO_MODE and not force:
        return False

    from .models import get_setting, set_setting, InpatientRecord
    from .util import today_str
    from .demo import load_demo

    cur_today = today or today_str()
    last_init = get_setting("demo_last_init_date")
    if force or last_init != cur_today or not InpatientRecord.select().exists():
        load_demo(today=cur_today, demo_users=True, reset_settings=True)
        set_setting("demo_last_init_date", cur_today)
        return True
    return False
