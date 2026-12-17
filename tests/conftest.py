# SPDX-License-Identifier: AGPL-3.0-or-later
"""テスト共通: 一時DB・デモデータ・簡易 WSGI クライアント"""
import io
import os
import sys
import urllib.parse
from http.cookies import SimpleCookie
from wsgiref.util import setup_testing_defaults

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class Client:
    """Cookie を保持する最小限の WSGI テストクライアント"""

    def __init__(self, app, host="127.0.0.1:8765"):
        self.app = app
        self.host = host
        self.cookies = {}

    def request(self, method, path, data=None, headers=None, body=None, content_type=None):
        path, _, query = path.partition("?")
        env = {}
        setup_testing_defaults(env)
        env.update(REQUEST_METHOD=method, PATH_INFO=path, QUERY_STRING=query, HTTP_HOST=self.host,
                   SERVER_NAME=self.host.split(":")[0])
        if self.cookies:
            env["HTTP_COOKIE"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if data is not None:
            body = urllib.parse.urlencode(data, doseq=True).encode()
            content_type = "application/x-www-form-urlencoded"
        body = body or b""
        env["wsgi.input"] = io.BytesIO(body)
        env["CONTENT_LENGTH"] = str(len(body))
        if content_type:
            env["CONTENT_TYPE"] = content_type
        for k, v in (headers or {}).items():
            env["HTTP_" + k.upper().replace("-", "_")] = v
        out = {}

        def start_response(status, hdrs, exc_info=None):
            out["status"] = int(status.split()[0])
            out["headers"] = hdrs

        chunks = self.app(env, start_response)
        out["body"] = b"".join(chunks)
        if hasattr(chunks, "close"):
            chunks.close()
        for k, v in out["headers"]:
            if k.lower() == "set-cookie":
                c = SimpleCookie()
                c.load(v)
                for name, m in c.items():
                    if m["max-age"] == "0" or (m["expires"] and "1970" in m["expires"]) or m.value == "":
                        self.cookies.pop(name, None)
                    else:
                        self.cookies[name] = m.value
        return Resp(out["status"], out["headers"], out["body"])

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, data=None, csrf=True, **kw):
        data = dict(data or {})
        if csrf:
            if "ms_csrf" not in self.cookies:
                self.get("/help")
            if "ms_csrf" not in self.cookies:
                self.get("/login")
            data.setdefault("_csrf", self.cookies.get("ms_csrf", ""))
        return self.request("POST", path, data=data, **kw)


class Resp:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None

    @property
    def text(self):
        return self.body.decode("utf-8", errors="replace")


@pytest.fixture(scope="session")
def demo_db(tmp_path_factory):
    """デモデータ入りDB（セッションで1回だけ作り、各テストはコピーを使う）"""
    from medstat.models import init_db, db
    from medstat.demo import load_demo
    path = str(tmp_path_factory.mktemp("db") / "demo.db")
    init_db(path)
    load_demo(today="2026-10-17")
    db.close()
    return path


@pytest.fixture()
def app_env(demo_db, tmp_path):
    import shutil
    from medstat.models import init_db, db
    from medstat import web
    path = str(tmp_path / "t.db")
    shutil.copy(demo_db, path)
    if not db.is_closed():
        db.close()
    init_db(path)
    old = dict(web.CONFIG)
    web.CONFIG.update(mode="local", db_path=path, demo_mode=False)
    yield web
    web.CONFIG.clear()
    web.CONFIG.update(old)
    db.close()


@pytest.fixture()
def local_client(app_env):
    app_env.CONFIG["mode"] = "local"
    return Client(app_env.app)


@pytest.fixture()
def server_client(app_env):
    """サーバーモード。ユーザー admin/editor/viewer（パスワードは <name>-pass-1234）"""
    from medstat.models import User
    from medstat.auth import hash_password
    app_env.CONFIG["mode"] = "server"
    User.delete().execute()
    for name in ("admin", "editor", "viewer"):
        User.create(username=name, pw_hash=hash_password(f"{name}-pass-1234", iterations=1000), role=name)
    return Client(app_env.app, host="medstat.example.lan:8080")


def login(client, name):
    r = client.post("/login", {"username": name, "password": f"{name}-pass-1234", "next": "/"})
    assert r.status == 303 or r.status == 302, r.text[:300]
    return r
