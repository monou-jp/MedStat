# SPDX-License-Identifier: AGPL-3.0-or-later
"""認証・権限・入力検証まわりの回帰テスト"""
from conftest import Client, login


def loc(r):
    return r.header("Location") or ""


# ---------------------------------------------------------------- ログイン
def test_requires_login(server_client):
    r = server_client.get("/report/2026-09")
    assert r.status in (302, 303) and "/login?next=" in loc(r)


def test_login_and_open_redirect_blocked(server_client):
    for evil in ("//evil.example.com/", "https://evil.example.com/", "/\\evil.example.com"):
        c = Client(server_client.app, host=server_client.host)
        r = c.post("/login", {"username": "viewer", "password": "viewer-pass-1234", "next": evil})
        assert r.status in (302, 303)
        assert loc(r).endswith("/") and "evil" not in loc(r), loc(r)
    r = server_client.post("/login", {"username": "viewer", "password": "viewer-pass-1234", "next": "/report"})
    assert loc(r).endswith("/report")


def test_login_requires_csrf(server_client):
    r = server_client.post("/login", {"username": "admin", "password": "admin-pass-1234"}, csrf=False)
    assert r.status == 400


def test_wrong_password_and_lockout(server_client):
    from medstat import auth
    for _ in range(auth.LOCK_FAILS):
        r = server_client.post("/login", {"username": "editor", "password": "wrong-password"})
        assert r.status == 200 and "違います" in r.text
    r = server_client.post("/login", {"username": "editor", "password": "editor-pass-1234"})
    assert r.status == 200 and "ロック" in r.text


def test_password_change_invalidates_other_sessions(server_client):
    login(server_client, "editor")
    other = Client(server_client.app, host=server_client.host)
    login(other, "editor")
    assert other.get("/report/2026-09").status == 200
    r = server_client.post("/account", {"current": "editor-pass-1234", "new": "new-pass-5678", "new2": "new-pass-5678"})
    assert "変更しました" in r.text
    assert server_client.get("/report/2026-09").status == 200     # 変更した本人は継続
    assert other.get("/report/2026-09").status in (302, 303)     # 他の端末は無効


def test_weak_password_rejected(server_client):
    login(server_client, "editor")
    r = server_client.post("/account", {"current": "editor-pass-1234", "new": "editor", "new2": "editor"})
    assert "8文字以上" in r.text


# ---------------------------------------------------------------- 権限
def test_viewer_cannot_write(server_client):
    login(server_client, "viewer")
    assert server_client.post("/daily/2026-10-16/2026-10-16", {"day|2026-10-16|present": "1"}).status == 403
    assert server_client.get("/settings").status == 403
    assert server_client.get("/data/backup").status == 403
    assert server_client.post("/month/2026-10/action", {"act": "close"}).status == 403


def test_editor_cannot_publish_or_touch_published_month(server_client):
    from medstat.models import InpatientRecord
    login(server_client, "editor")
    assert server_client.post("/month/2026-10/action", {"act": "publish", "force": "1"}).status == 403
    before = InpatientRecord.select().where(InpatientRecord.ym == "2026-09").count()
    total = sum(r.patient_days for r in InpatientRecord.select().where(InpatientRecord.ym == "2026-09"))
    for act in ("close", "rebuild", "discard"):
        server_client.post("/month/2026-09/action", {"act": act, "force": "1"})
    from medstat.calc import Store
    assert Store().status("2026-09") == "published"
    assert InpatientRecord.select().where(InpatientRecord.ym == "2026-09").count() == before
    assert sum(r.patient_days for r in InpatientRecord.select().where(InpatientRecord.ym == "2026-09")) == total


# ---------------------------------------------------------------- ローカルモード
def test_local_mode_rejects_foreign_host(local_client):
    assert local_client.get("/").status == 200
    evil = Client(local_client.app, host="attacker.example.com")
    assert evil.get("/data/backup").status == 400


def test_security_headers(local_client):
    r = local_client.get("/")
    assert r.header("X-Content-Type-Options") == "nosniff"
    assert "frame-ancestors" in (r.header("Content-Security-Policy") or "")
    assert r.header("Cache-Control") == "no-store"


def test_post_requires_csrf(local_client):
    r = local_client.post("/settings/general", {"hospital_name": "X"}, csrf=False)
    assert r.status == 400


# ---------------------------------------------------------------- 入力検証
def test_invalid_general_settings_rejected(local_client):
    from medstat.models import get_setting
    r = local_client.post("/settings/general", {"fy_start_month": "abc", "hospital_name": "X"})
    assert r.status in (302, 303)
    assert get_setting("fy_start_month") == "4" and get_setting("hospital_name") != "X"
    assert local_client.get("/").status == 200
    local_client.post("/settings/general", {"fy_start_month": "4", "hospital_name": "Y", "z_warn": "2",
                                            "z_alert": "3", "history_months": "24"})
    assert get_setting("hospital_name") == "Y"


def test_bad_query_params_do_not_crash(local_client):
    assert local_client.get("/analysis?months=abc").status == 200
    assert local_client.get("/settings?tab=targets&fy=xyz").status == 200


def test_names_are_not_injected_into_js(local_client):
    from medstat.models import Ward
    w = Ward.select().first()
    w.name = "x');alert(1);('"
    w.save()
    r = local_client.get("/settings?tab=wards")
    assert "confirm('x&#39;" not in r.text and "data-confirm=" in r.text


def test_pdf_with_markup_chars_in_names(local_client):
    from medstat.models import Ward, set_setting
    w = Ward.select().first()
    w.name = "A&B <病棟>"
    w.save()
    set_setting("hospital_name", "テスト<病院> & Co")
    set_setting("report_footer", "院内限り <取扱注意>")
    for path in ("/report/2026-09/pdf", "/day/2026-10-16/pdf", "/annual/2025/pdf"):
        r = local_client.get(path)
        assert r.status == 200 and r.body.startswith(b"%PDF"), path


def test_csv_export_neutralizes_formulas(local_client):
    from medstat.models import Ward
    w = Ward.select().first()
    w.name = "=HYPERLINK(\"http://x\")"
    w.save()
    r = local_client.get("/data/export/dip?from=2026-10-01&to=2026-10-02")
    assert "'=HYPERLINK" in r.text


def test_backup_download_is_sqlite(local_client):
    r = local_client.get("/data/backup")
    assert r.status == 200 and r.body.startswith(b"SQLite format 3")
