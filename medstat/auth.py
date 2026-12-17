# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""認証（院内LAN向けの簡易ログイン。ローカルモードでは無効化）"""
import base64
import datetime
import hashlib
import hmac
import json
import secrets
import time

from .models import User, AuditLog, get_setting

ROLES = {"admin": "管理者", "editor": "入力担当", "viewer": "閲覧のみ"}
ROLE_LEVEL = {"viewer": 0, "editor": 1, "admin": 2}
SESSION_HOURS = 12
MIN_PASSWORD = 8
# ログイン試行の制限: 同じユーザー名で LOCK_WINDOW 分以内に LOCK_FAILS 回失敗したら一時的にログイン不可
LOCK_FAILS = 10
LOCK_WINDOW_MIN = 15


def hash_password(pw, iterations=600000):
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def check_password(pw, stored):
    try:
        algo, it, salt, h = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it))
        return hmac.compare_digest(dk.hex(), h)
    except Exception:
        return False


def password_problem(pw, username=None):
    """パスワードが弱ければ理由を返す（問題なければ None）"""
    if len(pw or "") < MIN_PASSWORD:
        return f"パスワードは{MIN_PASSWORD}文字以上にしてください"
    if username and pw.lower() == username.lower():
        return "ユーザー名と同じパスワードは使えません"
    return None


def _secret():
    return get_setting("secret").encode()


def sign(data: dict) -> str:
    raw = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()
    sig = hmac.new(_secret(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def unsign(token: str):
    try:
        raw, sig = token.rsplit(".", 1)
        if not hmac.compare_digest(hmac.new(_secret(), raw.encode(), hashlib.sha256).hexdigest(), sig):
            return None
        data = json.loads(base64.urlsafe_b64decode(raw.encode()))
        if data.get("exp", 0) < time.time():
            return None
        return data
    except Exception:
        return None


def _pw_stamp(user):
    """パスワードハッシュから作る短い指紋。パスワードを変えると既存セッションが無効になる"""
    return hmac.new(_secret(), user.pw_hash.encode(), hashlib.sha256).hexdigest()[:16]


def make_session(user):
    return sign({"u": user.username, "p": _pw_stamp(user), "exp": int(time.time()) + SESSION_HOURS * 3600})


def session_user(token):
    """有効なセッションなら User を返す"""
    data = unsign(token) if token else None
    if not data:
        return None
    u = User.get_or_none((User.username == data.get("u")) & (User.active == True))  # noqa: E712
    if not u or not hmac.compare_digest(data.get("p", ""), _pw_stamp(u)):
        return None
    return u


def login_locked(username):
    """直近の失敗回数が上限に達していれば True"""
    since = datetime.datetime.now() - datetime.timedelta(minutes=LOCK_WINDOW_MIN)
    last_ok = (AuditLog.select(AuditLog.ts).where((AuditLog.username == username) & (AuditLog.action == "login")
                                                  & (AuditLog.ts >= since))
               .order_by(AuditLog.ts.desc()).first())
    if last_ok:
        since = last_ok.ts
    n = (AuditLog.select().where((AuditLog.username == username) & (AuditLog.action == "login_failed")
                                 & (AuditLog.ts >= since)).count())
    return n >= LOCK_FAILS


def ensure_admin(password=None):
    """ユーザーが1人もいなければ admin を作る。作ったら初期パスワードを返す"""
    if User.select().count() > 0:
        return None
    pw = password or secrets.token_urlsafe(12)
    User.create(username="admin", display_name="管理者", pw_hash=hash_password(pw), role="admin")
    return pw
