# SPDX-License-Identifier: AGPL-3.0-or-later
"""集計・取込・デモまわりのテスト"""


def test_csv_import_missing_columns(app_env):
    from medstat.csvio import import_csv
    res = import_csv("dip", "日付,在院数\n2026-10-01,3\n".encode("utf-8"))
    assert res["ok"] == 0 and "必須の列" in res["errors"][0]


def test_csv_import_negative_rejected(app_env):
    from medstat.csvio import import_csv
    from medstat.models import Ward, Department
    w, d = Ward.select().first(), Department.select().where(Department.has_inpatient).first()
    data = f"日付,病棟,診療科,在院数,入院\n2026-11-01,{w.name},{d.name},-3,1\n".encode("cp932")
    res = import_csv("dip", data)
    assert res["ok"] == 0 and "負の値" in res["errors"][0]


def test_csv_roundtrip_daily(app_env):
    from medstat.csvio import export, import_csv
    data = export("dop", "2026-10-01", "2026-10-03")
    res = import_csv("dop", data)
    assert res["ok"] > 0 and not res["errors"]


def test_csv_import_respects_lock(app_env):
    from medstat.csvio import export, import_csv
    from medstat.calc import Store
    store = Store()
    res = import_csv("ip", export("ip", "2026-09", "2026-09"), is_locked=lambda ym: store.status(ym) == "published")
    assert res["ok"] == 0 and res["skipped"] > 0


def test_monthly_totals_consistent(app_env):
    """月報の病院合計 = 病棟の合計"""
    from medstat.calc import Store
    st = Store()
    ym = "2026-08"
    h = st.ip_sum("H", [ym])
    wards = [st.ip_sum(("w", w.id), [ym]) for w in st.wards]
    assert h["admissions"] == sum(x["admissions"] for x in wards)


def test_close_and_publish_flow(local_client):
    from medstat.calc import Store
    r = local_client.post("/month/2026-10/action", {"act": "close", "force": "1"})
    assert r.status in (302, 303)
    assert Store().status("2026-10") == "draft"
    local_client.post("/month/2026-10/action", {"act": "close", "force": "1"})    # 二重締めは不可
    assert Store().status("2026-10") == "draft"
    local_client.post("/month/2026-10/action", {"act": "publish", "force": "1"})
    assert Store().status("2026-10") == "published"
    local_client.post("/month/2026-10/action", {"act": "unpublish"})
    assert Store().status("2026-10") == "draft"


def test_cli_demo_keeps_users(app_env):
    from medstat.models import User
    from medstat.demo import load_demo
    User.create(username="realadmin", pw_hash="x", role="admin")
    load_demo(today="2026-10-17")
    assert User.get_or_none(User.username == "realadmin") is not None
    assert User.get_or_none(User.username == "editor") is None


def test_public_demo_resets_users_and_settings(app_env):
    from medstat.models import User, set_setting, get_setting
    from medstat.demo import load_demo
    set_setting("auth_enabled", "0")
    load_demo(today="2026-10-17", demo_users=True, reset_settings=True)
    assert get_setting("auth_enabled") == "1"
    assert {u.username for u in User.select()} == {"admin", "editor", "viewer"}


def test_rl_safe():
    from medstat.pdfreport import rl_safe
    assert rl_safe("A&B<C>") == "A&amp;B&lt;C&gt;"
    assert rl_safe("<b>備考</b> x&nbsp;y") == "<b>備考</b> x&nbsp;y"
    assert rl_safe("<font color='#5b6673'>(%)</font>") == "<font color='#5b6673'>(%)</font>"
