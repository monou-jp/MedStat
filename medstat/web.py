# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""Web アプリ（Bottle + Jinja2）"""
import datetime
import io
import json
import os
import secrets
import tempfile
import hmac
from functools import wraps
from urllib.parse import quote

import bottle
from bottle import Bottle, request, response, redirect, static_file, abort, HTTPResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from . import __version__
from .models import (
    db, Ward, Department, WardDept, BedHistory, MonthInfo, DayInfo, InpatientRecord, OutpatientRecord,
    MonthlyNewborn, DailyInpatient, DailyNewborn, DailyOutpatient, Target, CustomMetric, CustomValue, User,
    AuditLog, WARD_TYPES, OP_FIELDS, OP_KEYS, IP_KEYS, DIP_KEYS, TARGET_METRICS, MONTH_STATUS,
    settings_dict, set_setting, audit, DEFAULT_SETTINGS,
)
from . import daily, monthclose
from .calc import Store, monthly_report, annual_report, METRICS, key_label
from .analysis import findings, validate_month, chart_series, analyze_series, forecast_count, forecast_occupancy
from .auth import (ROLES, ROLE_LEVEL, hash_password, check_password, make_session, session_user, login_locked,
                   password_problem)
from . import csvio, pdfreport
from .util import (
    this_month, add_months, valid_ym, ym_label, fy_of, fy_months, fy_months_until, short_ym, parse_ym,
    fmt_int, fmt_pct, fmt_num, fmt_signed, days_in, weekdays_in, valid_date, date_range, add_days, short_date,
    date_label, holiday_name, today_str, month_dates,
)

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE_URL = os.environ.get("MEDSTAT_SOURCE_URL", "https://github.com/monou-jp/MedStat")
CONFIG = {
    "mode": "local", "db_path": None, "demo_mode": False,
    # Cookie の Secure 属性（HTTPS で運用する場合に 1）
    "secure_cookie": os.environ.get("MEDSTAT_SECURE_COOKIE", "0").lower() in ("1", "true", "yes", "on"),
    # 受け付ける Host ヘッダー（カンマ区切り。空なら local モードは 127.0.0.1/localhost のみ、server モードは制限なし）
    "allowed_hosts": [h.strip().lower() for h in os.environ.get("MEDSTAT_ALLOWED_HOSTS", "").split(",") if h.strip()],
}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
bottle.BaseRequest.MEMFILE_MAX = 4 * 1024 * 1024   # フォーム（日報14日分など）の上限

app = Bottle()
env = Environment(loader=FileSystemLoader(os.path.join(HERE, "templates")),
                  autoescape=select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True)
env.filters.update(fint=fmt_int, fpct=fmt_pct, fnum=fmt_num, fsigned=fmt_signed, ymlabel=ym_label, shortym=short_ym,
                   datelabel=date_label, shortdate=short_date, prevday=lambda d: add_days(d, -1),
                   nextday=lambda d: add_days(d, 1),
                   tojson_safe=lambda v: Markup(json.dumps(v, ensure_ascii=False).replace("<", "\\u003c")))


def fmt_metric(v, nd=1, unit=""):
    if v is None:
        return "-"
    return f"{v:,.{nd}f}{unit}"


env.filters["fmetric"] = fmt_metric
env.globals.update(METRICS=METRICS, ROLES=ROLES, WARD_TYPES=WARD_TYPES, OP_FIELDS=OP_FIELDS,
                   TARGET_METRICS=TARGET_METRICS, version=__version__, add_months=add_months, dict=dict,
                   MONTH_STATUS=MONTH_STATUS, KINDS=csvio.KINDS, source_url=SOURCE_URL)


# ---------------------------------------------------------------- 共通
def auth_on():
    return CONFIG["mode"] == "server" and settings_dict().get("auth_enabled", "1") == "1"


def current_user():
    if not auth_on():
        return {"username": "local", "display_name": "ローカル利用", "role": "admin"}
    u = session_user(request.get_cookie("ms_sess"))
    if not u:
        return None
    return {"username": u.username, "display_name": u.display_name or u.username, "role": u.role}


def set_cookie(name, value, **kw):
    kw.setdefault("path", "/")
    kw.setdefault("httponly", True)
    kw.setdefault("samesite", "lax")
    if CONFIG.get("secure_cookie"):
        kw["secure"] = True
    response.set_cookie(name, value, **kw)


def csrf_token():
    tok = request.environ.get("ms.csrf") or request.get_cookie("ms_csrf")
    if not tok:
        tok = secrets.token_hex(16)
        request.environ["ms.csrf"] = tok
        set_cookie("ms_csrf", tok)
    return tok


def safe_next(nxt):
    """ログイン後の遷移先。自サイト内の相対パスのみ許可（オープンリダイレクト対策）"""
    nxt = (nxt or "").strip()
    if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt or any(ord(c) < 32 for c in nxt):
        return "/"
    return nxt


def qint(name, default, lo=None, hi=None):
    """クエリ文字列の整数（不正値は既定値、範囲外は丸める）"""
    try:
        v = int(request.query.get(name) or default)
    except (TypeError, ValueError):
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def render(name, **ctx):
    user = request.environ.get("ms.user")
    ctx.setdefault("S", settings_dict())
    tpl = env.get_template(name)
    return tpl.render(user=user, csrf=csrf_token(), mode=CONFIG["mode"], auth=auth_on(),
                      demo_mode=CONFIG.get("demo_mode", False),
                      flash=pop_flash(), path=request.path, **ctx)


def flash(msg, level="success"):
    set_cookie("ms_flash", json.dumps({"m": msg, "l": level}, ensure_ascii=False).encode().hex(), max_age=30)


def pop_flash():
    v = request.get_cookie("ms_flash")
    if not v:
        return None
    response.delete_cookie("ms_flash", path="/")
    try:
        return json.loads(bytes.fromhex(v).decode())
    except Exception:
        return None


def form():
    return request.forms.decode("utf-8")


def need(role):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            u = request.environ.get("ms.user")
            if not u:
                return redirect("/login?next=" + quote(request.fullpath, safe="/?=&-_.~%"))
            if ROLE_LEVEL.get(u["role"], -1) < ROLE_LEVEL[role]:
                abort(403, "この操作の権限がありません")
            return fn(*a, **kw)
        return wrapper
    return deco


def uname():
    u = request.environ.get("ms.user")
    return u["username"] if u else None


def _host_allowed():
    host = (request.get_header("Host") or "").strip().lower()
    if host.startswith("["):
        host = host[:host.find("]") + 1]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    allowed = CONFIG.get("allowed_hosts") or (LOOPBACK_HOSTS if CONFIG["mode"] == "local" else None)
    return allowed is None or host in allowed


@app.hook("before_request")
def _before():
    request.environ["ms.user"] = None
    # DNS リバインディング対策: ローカルモードでは 127.0.0.1 / localhost 以外の Host を拒否
    if not _host_allowed():
        raise HTTPResponse("Host ヘッダーが許可されていません（MEDSTAT_ALLOWED_HOSTS を確認してください）。", status=400)
    if request.path.startswith("/static/"):
        return
    db.connect(reuse_if_open=True)
    if CONFIG.get("demo_mode"):
        from . import config
        config.check_and_init_demo()
    request.environ["ms.user"] = current_user()
    if request.method == "POST":
        if (request.content_length or 0) > MAX_UPLOAD_BYTES:
            raise HTTPResponse("送信データが大きすぎます。", status=413)
        sent = request.forms.get("_csrf") or request.headers.get("X-CSRF")
        cookie = request.get_cookie("ms_csrf")
        if not sent or not cookie or not hmac.compare_digest(sent, cookie):
            raise HTTPResponse("CSRFトークンが不正です。画面を再読み込みしてやり直してください。", status=400)
    if request.path not in ("/login",) and request.environ["ms.user"] is None:
        raise HTTPResponse(status=302,
                           headers={"Location": "/login?next=" + quote(request.fullpath, safe="/?=&-_.~%")})


CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
       "frame-src 'self'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'")


@app.hook("after_request")
def _security_headers():
    response.set_header("X-Content-Type-Options", "nosniff")
    response.set_header("X-Frame-Options", "SAMEORIGIN")
    response.set_header("Referrer-Policy", "same-origin")
    response.set_header("Content-Security-Policy", CSP)
    if not request.path.startswith("/static/"):
        response.set_header("Cache-Control", "no-store")


@app.error(403)
def _e403(err):
    return render("message.html", title="権限がありません", message=err.body)


@app.error(404)
def _e404(err):
    return render("message.html", title="見つかりません", message="ページが見つかりません。")


@app.error(400)
def _e400(err):
    return render("message.html", title="リクエストが不正です", message=err.body if isinstance(err.body, str) else "")


@app.error(500)
def _e500(err):
    try:
        return render("message.html", title="エラーが発生しました",
                      message="処理中にエラーが発生しました。入力内容を確認してやり直してください。"
                              "解決しない場合は管理者に連絡してください。")
    except Exception:
        return "Internal Server Error"


@app.route("/static/<path:path>")
def static(path):
    return static_file(path, root=os.path.join(HERE, "static"))


def pick_ym(store, ym=None):
    if ym and valid_ym(ym):
        return ym
    return store.latest_month() or add_months(this_month(), -1)


# ---------------------------------------------------------------- ログイン
@app.route("/login", method=["GET", "POST"])
def login():
    if not auth_on():
        return redirect("/")
    err = None
    nxt = safe_next(request.query.get("next", "/"))
    if request.method == "POST":
        f = form()
        name = (f.get("username") or "").strip()[:150]
        nxt = safe_next(f.get("next"))
        if login_locked(name):
            err = "ログインの失敗が続いたため一時的にロックしています。しばらくしてからやり直してください。"
            audit(name, "login_locked")
        else:
            u = User.get_or_none((User.username == name) & (User.active == True))  # noqa: E712
            # ユーザーが存在しない場合もハッシュ計算をして応答時間をそろえる
            ok = check_password(f.get("password", ""), u.pw_hash if u else _dummy_hash())
            if u and ok:
                set_cookie("ms_sess", make_session(u))
                audit(u.username, "login")
                return redirect(nxt)
            err = "ユーザー名またはパスワードが違います"
            audit(name, "login_failed")
    return render("login.html", err=err, next=nxt, no_users=not User.select().exists())


_DUMMY = []


def _dummy_hash():
    if not _DUMMY:
        _DUMMY.append(hash_password(secrets.token_hex(8)))
    return _DUMMY[0]


@app.route("/logout", method=["GET", "POST"])
def logout():
    response.delete_cookie("ms_sess", path="/")
    return redirect("/login")


# ---------------------------------------------------------------- ダッシュボード
@app.route("/")
def dashboard():
    store = Store()
    ym = pick_ym(store, request.query.get("ym"))
    if not store.data_months():
        return render("empty.html", has_setup=bool(store.wards))
    rep = monthly_report(store, ym)
    fnd = findings(store, ym)
    entered = sorted(d for d, di in store.dayinfo.items() if di.entered)
    last_day = daily.day_report(store, entered[-1]) if entered else None
    missing = daily.missing_days(store)
    # 当月の日別在院数（直近の日報月）
    day_chart = None
    if entered:
        dym = entered[-1][:7]
        dates = month_dates(dym)
        ipd, nbd, opd = daily.load_days(dates)
        day_chart = {"labels": [int(d[8:]) for d in dates], "ym": dym,
                     "census": [sum(r["census"] for r in ipd[d].values()) if d in ipd else None for d in dates],
                     "op": [store.rules.op_total({k: sum(r[k] for r in opd[d].values()) for k in OP_KEYS})
                            if d in opd else None for d in dates],
                     "beds": store.hospital_beds(dym)}
    ch_occ = chart_series(store, "occupancy", "H", ym)
    ch_op = chart_series(store, "op_daily", "H", ym)
    trend = [add_months(ym, -i) for i in range(23, -1, -1)]
    ward_trend = [{"name": w.name, "vals": store.series("occupancy", ("w", w.id), trend)} for w in store.wards if w.active]
    return render("dashboard.html", ym=ym, rep=rep, findings=fnd, ch_occ=ch_occ, ch_op=ch_op, last_day=last_day,
                  missing=missing, day_chart=day_chart,
                  months=store.data_months(), trend=trend, ward_trend=ward_trend,
                  checks=validate_month(store, ym))


# ---------------------------------------------------------------- 月報
@app.route("/report")
def report_latest():
    store = Store()
    return redirect(f"/report/{pick_ym(store)}")


@app.route("/report/<ym>")
def report(ym):
    if not valid_ym(ym):
        abort(404)
    store = Store()
    rep = monthly_report(store, ym)
    return render("report.html", ym=ym, rep=rep, findings=findings(store, ym), months=store.data_months())


@app.route("/report/<ym>/pdf")
def report_pdf(ym):
    if not valid_ym(ym):
        abort(404)
    store = Store()
    pages = request.query.getall("p") or None
    data = pdfreport.monthly_pdf(store, ym, pages=pages, orient=request.query.get("orient"))
    audit(uname(), "pdf_monthly", ym)
    return _pdf_response(data, f"monthly_{ym}.pdf", f"{store.s.get('hospital_name')}_月報_{ym}.pdf")


@app.route("/annual")
def annual_latest():
    store = Store()
    ym = pick_ym(store)
    return redirect(f"/annual/{fy_of(ym, store.sm)}")


@app.route("/annual/<fy:int>")
def annual(fy):
    store = Store()
    rep = annual_report(store, fy)
    fys = sorted({fy_of(m, store.sm) for m in store.data_months()})
    return render("annual.html", rep=rep, fy=fy, fys=fys)


@app.route("/annual/<fy:int>/pdf")
def annual_pdf(fy):
    store = Store()
    data = pdfreport.annual_pdf(store, fy, orient=request.query.get("orient"))
    audit(uname(), "pdf_annual", fy)
    return _pdf_response(data, f"annual_{fy}.pdf", f"{store.s.get('hospital_name')}_年報_{fy}年度.pdf")


@app.route("/annual/<fy:int>/csv")
def annual_csv(fy):
    store = Store()
    rep = annual_report(store, fy)
    head = ["指標"] + [ym_label(m) for m in rep["months"]] + ["年度計/平均", "前年同期"]
    rows = []
    for r in rep["rows"]:
        rows.append([f"{r['label']}({r['unit']})"] + ["" if v is None else round(v, 2) for v in r["vals"]]
                    + ["" if r["total"] is None else round(r["total"], 2), "" if r["prev_total"] is None else round(r["prev_total"], 2)])
    for w in rep["ward_rows"]:
        rows.append([f"{w['name']} 稼働率(%)"] + ["" if v is None else round(v, 1) for v in w["occ"]]
                    + ["" if w["occ_total"] is None else round(w["occ_total"], 1), ""])
    for d in rep["dept_rows"]:
        rows.append([f"{d['name']} 新入院"] + ["" if v is None else v for v in d["adm"]] + [d["adm_total"] or "", d["adm_prev"] or ""])
        rows.append([f"{d['name']} 外来"] + ["" if v is None else v for v in d["op"]] + [d["op_total"] or "", d["op_prev"] or ""])
    return _file_response(csvio.to_csv(rows, head), f"annual_{fy}.csv", "text/csv")


def _pdf_response(data, ascii_name, jp_name):
    return _file_response(data, ascii_name, "application/pdf", jp_name,
                          inline=request.query.get("dl") != "1")


def _file_response(data, ascii_name, ctype, jp_name=None, inline=False):
    response.content_type = ctype
    disp = "inline" if inline else "attachment"
    response.set_header("Content-Disposition",
                        f"{disp}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(jp_name or ascii_name)}")
    return data


# ---------------------------------------------------------------- 入力グリッド共通
def grid_rows(store, existing_keys=(), prev_keys=()):
    """入力グリッドに出す (病棟, [診療科]) — 受入診療科設定＋既存データ＋前日在院のある組合せ"""
    existing = set(existing_keys) | set(prev_keys)
    rows = []
    for w in store.wards:
        if not w.active and not any(k[0] == w.id for k in existing):
            continue
        allowed = store.ward_depts.get(w.id)
        ds = [d for d in store.depts if (w.id, d.id) in existing
              or (d.active and d.has_inpatient and (not allowed or d.id in allowed))]
        rows.append((w, ds))
    return rows


def op_dept_list(store, existing=()):
    return [d for d in store.depts if (d.active and d.has_outpatient) or d.id in existing]


def iv(f, name):
    v = (f.get(name) or "").strip().replace(",", "")
    if v == "":
        return None
    try:
        return max(0, int(float(v)))
    except ValueError:
        return None


# ---------------------------------------------------------------- 日報入力
MAX_INPUT_DAYS = 14


@app.route("/daily")
def daily_latest():
    store = Store()
    a, b = daily.suggest_range(store)
    return redirect(f"/daily/{a}/{b}")


@app.route("/daily/<a>/<b>")
def daily_input(a, b):
    if not (valid_date(a) and valid_date(b)) or a > b:
        abort(404)
    dates = date_range(a, b)[:MAX_INPUT_DAYS]
    store = Store()
    rules = store.rules
    ip, nb, op = daily.load_days(dates)
    prev_ip, prev_nb, prev_src = daily.prev_state(store, dates[0])
    keys = set(prev_ip)
    for d in dates:
        keys |= set(ip.get(d, {}))
    rows = grid_rows(store, keys)
    op_existing = set()
    for d in dates:
        op_existing |= set(op.get(d, {}))
    nb_wards = [w for w in store.wards if (w.active and w.has_newborn) or any(w.id in nb.get(d, {}) for d in dates)
                or prev_nb.get(w.id)]
    days = []
    for d in dates:
        di = store.dayinfo.get(d)
        days.append({"date": d, "label": short_date(d), "holiday": holiday_name(d), "clinic": store.clinic_day(d),
                     "clinic_auto": _auto_clinic(store, d), "entered": bool(di and di.entered),
                     "note": di.note if di else "", "locked": store.daily_locked(d),
                     "checks": daily.validate_day(store, d, ip.get(d, {}), nb.get(d, {}),
                                                  *(daily.prev_state(store, d))) if ip.get(d) else []})
    missing = daily.missing_days(store)
    return render("daily_input.html", a=a, b=b, dates=dates, days=days, rows=rows, store=store, rules=rules,
                  ip=ip, nb=nb, op=op, prev_ip={f"{k[0]}-{k[1]}": v for k, v in prev_ip.items()},
                  prev_nb={str(k): v for k, v in prev_nb.items()}, prev_src=prev_src, nb_wards=nb_wards,
                  op_depts=op_dept_list(store, op_existing), dip_fields=rules.dip_fields(), missing=missing[:31],
                  max_days=MAX_INPUT_DAYS, today=today_str())


def _auto_clinic(store, d):
    di = store.dayinfo.get(d)
    saved = di.clinic_day if di else None
    if di is not None:
        di.clinic_day = None
    v = store.clinic_day(d)
    if di is not None:
        di.clinic_day = saved
    return v


@app.post("/daily/<a>/<b>")
@need("editor")
def daily_save(a, b):
    if not (valid_date(a) and valid_date(b)) or a > b:
        abort(404)
    dates = date_range(a, b)[:MAX_INPUT_DAYS]
    store = Store()
    rules = store.rules
    f = form()
    ip, nb, op = daily.load_days(dates)
    prev_ip, prev_nb, _ = daily.prev_state(store, dates[0])
    keys = set(prev_ip)
    for d in dates:
        keys |= set(ip.get(d, {}))
    rows = grid_rows(store, keys)
    saved, skipped = [], []
    with db.atomic():
        for d in dates:
            if store.daily_locked(d):
                skipped.append(d)
                continue
            if f.get(f"day|{d}|present") != "1":
                continue
            for w, ds in rows:
                for dp in ds:
                    vals = {k: iv(f, f"ip|{d}|{w.id}|{dp.id}|{k}") for k in DIP_KEYS}
                    if all(v is None for v in vals.values()):
                        DailyInpatient.delete().where((DailyInpatient.date == d) & (DailyInpatient.ward == w.id)
                                                      & (DailyInpatient.dept == dp.id)).execute()
                        continue
                    vals = {k: (v or 0) for k, v in vals.items()}
                    (DailyInpatient.insert(date=d, ward=w.id, dept=dp.id, **vals)
                     .on_conflict(conflict_target=[DailyInpatient.date, DailyInpatient.ward, DailyInpatient.dept],
                                  update=vals).execute())
            for w in store.wards:
                if not any(f"nb|{d}|{w.id}|{k}" in f for k in ("census", "admissions", "discharges")):
                    continue
                vals = {k: iv(f, f"nb|{d}|{w.id}|{k}") for k in ("census", "admissions", "discharges")}
                if all(v is None for v in vals.values()):
                    DailyNewborn.delete().where((DailyNewborn.date == d) & (DailyNewborn.ward == w.id)).execute()
                    continue
                vals = {k: (v or 0) for k, v in vals.items()}
                (DailyNewborn.insert(date=d, ward=w.id, **vals)
                 .on_conflict(conflict_target=[DailyNewborn.date, DailyNewborn.ward], update=vals).execute())
            for dp in store.depts:
                if not any(f"op|{d}|{dp.id}|{k}" in f for k in OP_KEYS):
                    continue
                vals = {k: iv(f, f"op|{d}|{dp.id}|{k}") for k in OP_KEYS}
                if all(v is None for v in vals.values()):
                    DailyOutpatient.delete().where((DailyOutpatient.date == d) & (DailyOutpatient.dept == dp.id)).execute()
                    continue
                vals = {k: (v or 0) for k, v in vals.items()}
                (DailyOutpatient.insert(date=d, dept=dp.id, **vals)
                 .on_conflict(conflict_target=[DailyOutpatient.date, DailyOutpatient.dept], update=vals).execute())
            di, _ = DayInfo.get_or_create(date=d)
            clinic = bool(f.get(f"day|{d}|clinic"))
            di.clinic_day = None if clinic == _auto_clinic(store, d) else clinic
            di.note = (f.get(f"day|{d}|note") or "").strip() or None
            di.entered = True
            di.updated_by = uname()
            di.updated_at = datetime.datetime.now()
            di.save()
            saved.append(d)
        if not (store.s.get("daily_start") or "").strip() and saved:
            set_setting("daily_start", min(saved))
    if saved and rules.census_input == "auto":
        daily.recalc_census_forward(Store(), saved[0])
    audit(uname(), "daily_save", {"dates": saved, "skipped": skipped})
    msg = f"{len(saved)}日分の日報を保存しました。"
    if skipped:
        msg += f"（{len(skipped)}日は月次締め・確定済みのため保存していません）"
    flash(msg, "success" if not skipped else "warning")
    if f.get("next") == "view" and saved:
        return redirect(f"/day/{saved[-1]}")
    return redirect(f"/daily/{a}/{b}")


# ---------------------------------------------------------------- 日報（表示・PDF）
@app.route("/day")
def day_latest():
    store = Store()
    entered = sorted(d for d, di in store.dayinfo.items() if di.entered)
    return redirect(f"/day/{entered[-1] if entered else today_str()}")


@app.route("/day/<d>")
def day_view(d):
    if not valid_date(d):
        abort(404)
    store = Store()
    rep = daily.day_report(store, d)
    entered = sorted(x for x, di in store.dayinfo.items() if di.entered)
    return render("day.html", rep=rep, d=d, prev_d=add_days(d, -1), next_d=add_days(d, 1),
                  recent=entered[-40:][::-1], missing=daily.missing_days(store)[:31])


def _charts_param():
    v = request.query.get("charts")
    return None if v is None or v == "" else v == "1"


@app.route("/day/<d>/pdf")
def day_pdf(d):
    if not valid_date(d):
        abort(404)
    store = Store()
    data = pdfreport.daily_pdf(store, [d], orient=request.query.get("orient"), charts=_charts_param())
    audit(uname(), "pdf_daily", d)
    return _pdf_response(data, f"daily_{d}.pdf", f"{store.s.get('hospital_name')}_日報_{d}.pdf")


@app.route("/days/pdf")
def days_pdf():
    a, b = request.query.get("from", ""), request.query.get("to", "")
    if not (valid_date(a) and valid_date(b)) or a > b:
        abort(404)
    store = Store()
    dates = date_range(a, b)[:62]
    data = pdfreport.daily_pdf(store, dates, orient=request.query.get("orient"), charts=_charts_param())
    audit(uname(), "pdf_daily", f"{a}..{b}")
    return _pdf_response(data, f"daily_{a}_{b}.pdf", f"{store.s.get('hospital_name')}_日報_{a}_{b}.pdf")


# ---------------------------------------------------------------- 月次締め
@app.route("/month")
def month_list():
    store = Store()
    ms = sorted(set(store.data_months()) | {m for m in store.minfo})
    cur = this_month()
    if cur not in ms and daily.daily_start(store):
        ms.append(cur)
    rows = []
    for m in sorted(ms, reverse=True)[:36]:
        rows.append({"ym": m, "status": store.status(m), "label": store.status_label(m),
                     "source": store.source.get(m) or store.op_source.get(m),
                     "cover": len(store.dip_dates.get(m, ())) or len(store.dop_dates.get(m, ())),
                     "days": days_in(m), "has_daily": bool(store.dip.get(m) or store.dop.get(m)),
                     "has_monthly": bool(store.mip.get(m) or store.mop.get(m)),
                     "published_at": store.minfo[m].published_at if m in store.minfo else None})
    return render("month_list.html", rows=rows, store=store)


@app.route("/month/<ym>")
def month_page(ym):
    if not valid_ym(ym):
        abort(404)
    store = Store()
    md = month_dates(ym)
    entered = [d for d in md if store.dayinfo.get(d) and store.dayinfo[d].entered]
    has_daily = bool(store.dip.get(ym) or store.dop.get(ym))
    missing = monthclose.missing_in_month(store, ym) if has_daily else []
    cms = [c for c in store.custom_metrics if c.active]
    return render("month.html", ym=ym, store=store, status=store.status(ym), label=store.status_label(ym),
                  has_daily=bool(store.dip.get(ym) or store.dop.get(ym)),
                  has_monthly=bool(store.mip.get(ym) or store.mop.get(ym)),
                  entered=entered, missing=missing, diff=monthclose.month_diff(store, ym),
                  fy_locked=store.fy_status(fy_of(ym, store.sm)) == "published",
                  checks=validate_month(store, ym) if (store.has_ip(ym) or store.has_op(ym)) else [],
                  cms=cms, custom_refs=_custom_refs(store, cms), cv=store.custom.get(ym, {}),
                  cvp=store.custom.get(add_months(ym, -1), {}), mi=store.minfo.get(ym))


def _custom_refs(store, cms):
    out = {}
    for c in cms:
        if c.scope == "hospital":
            out[c.id] = [(0, "病院全体")]
        elif c.scope == "dept":
            out[c.id] = [(d.id, d.name) for d in store.depts if d.active]
        else:
            out[c.id] = [(w.id, w.name) for w in store.wards if w.active]
    return out


@app.post("/month/<ym>/action")
@need("editor")
def month_action(ym):
    if not valid_ym(ym):
        abort(404)
    store = Store()
    f = form()
    act = f.get("act")
    u = request.environ["ms.user"]
    st = store.status(ym)
    try:
        if act in ("close", "rebuild", "discard", "extras") and st == "published":
            raise ValueError("確定公開済みの月です。変更するには管理者が確定を解除してください。")
        if act in ("rebuild", "discard") and st != "draft":
            raise ValueError("月報修正中の月でのみ実行できます。")
        if act == "close" and st != "open":
            raise ValueError("この月は既に締めています。")
        if act == "close":
            monthclose.close_month(store, ym, uname(), force=bool(f.get("force")))
            flash(f"{ym_label(ym)} を締めました。日報合計から月報を作成したので、レセ等の修正を入れて確定公開してください。")
            return redirect(f"/month/{ym}/edit")
        if act == "rebuild":
            monthclose.build_monthly_from_daily(store, ym)
            audit(uname(), "month_rebuild", ym)
            flash("月報を日報合計で作り直しました（修正は破棄されました）。", "warning")
        elif act == "discard":
            monthclose.discard_corrections(store, ym, uname())
            flash("月報の修正を破棄し、日報入力中に戻しました。", "warning")
        elif act == "publish":
            if u["role"] != "admin":
                abort(403, "確定公開は管理者のみ可能です")
            monthclose.publish_month(store, ym, uname(), force=bool(f.get("force")))
            flash(f"{ym_label(ym)} を確定公開しました。")
        elif act == "unpublish":
            if u["role"] != "admin":
                abort(403, "確定解除は管理者のみ可能です")
            monthclose.unpublish_month(store, ym, uname())
            flash(f"{ym_label(ym)} の確定を解除しました。", "warning")
        elif act == "extras":
            with db.atomic():
                for key in list(f.keys()):
                    if key.startswith("cv-"):
                        parts = key.split("-")
                        if len(parts) != 3 or not (parts[1].isdigit() and parts[2].isdigit()):
                            continue
                        _, mid, ref = parts
                        raw = (f.get(key) or "").strip().replace(",", "")
                        try:
                            val = float(raw) if raw else None
                        except ValueError:
                            raise ValueError(f"独自指標の値「{raw}」が数値ではありません")
                        (CustomValue.insert(ym=ym, metric=int(mid), ref_id=int(ref), value=val)
                         .on_conflict(conflict_target=[CustomValue.ym, CustomValue.metric, CustomValue.ref_id],
                                      update={CustomValue.value: val}).execute())
                mi, _ = MonthInfo.get_or_create(ym=ym)
                mi.note = (f.get("note") or "").strip() or None
                mi.save()
            audit(uname(), "month_extras", ym)
            flash("備考・独自指標を保存しました。")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(f"/month/{ym}")


def month_editable(store, ym):
    """月報層を直接編集できるか：修正中、または日報の無い月（過去データ移行など）で未確定"""
    st = store.status(ym)
    if st == "published":
        return False
    has_daily = bool(store.dip.get(ym) or store.dop.get(ym))
    if has_daily:
        return store.mode == "monthly" and st == "draft"
    return True


@app.route("/month/<ym>/edit")
def month_edit(ym):
    if not valid_ym(ym):
        abort(404)
    store = Store()
    rules = store.rules
    mip, mnb, mop = store.mip.get(ym, {}), store.mnb.get(ym, {}), store.mop.get(ym, {})
    dip, dnb, dop = store.dip.get(ym, {}), store.dnb.get(ym, {}), store.dop.get(ym, {})
    rows = grid_rows(store, set(mip) | set(dip))
    nb_wards = [w for w in store.wards if (w.active and w.has_newborn) or w.id in mnb or w.id in dnb]
    mi = store.minfo.get(ym)
    return render("month_edit.html", ym=ym, store=store, rules=rules, rows=rows, mip=mip, mnb=mnb, mop=mop,
                  dip=dip, dnb=dnb, dop=dop, nb_wards=nb_wards,
                  op_depts=op_dept_list(store, set(mop) | set(dop)), fields=rules.ip_fields(),
                  editable=month_editable(store, ym), status=store.status(ym), label=store.status_label(ym),
                  mi=mi, op_days_default=store.clinic_days_in(ym), days=days_in(ym),
                  has_daily=bool(dip or dop))


@app.post("/month/<ym>/edit")
@need("editor")
def month_edit_save(ym):
    if not valid_ym(ym):
        abort(404)
    store = Store()
    if not month_editable(store, ym):
        flash("この月の月報は編集できません（確定済み、または日報が正のモードです）。", "danger")
        return redirect(f"/month/{ym}")
    f = form()
    rows = grid_rows(store, set(store.mip.get(ym, {})) | set(store.dip.get(ym, {})))
    n = 0
    with db.atomic():
        for w, ds in rows:
            for d in ds:
                vals = {k: iv(f, f"ip|{w.id}|{d.id}|{k}") for k in IP_KEYS}
                if all(v is None for v in vals.values()):
                    InpatientRecord.delete().where((InpatientRecord.ym == ym) & (InpatientRecord.ward == w.id)
                                                   & (InpatientRecord.dept == d.id)).execute()
                    continue
                vals = {k: (v if k == "end_census" else (v or 0)) for k, v in vals.items()}
                (InpatientRecord.insert(ym=ym, ward=w.id, dept=d.id, **vals)
                 .on_conflict(conflict_target=[InpatientRecord.ym, InpatientRecord.ward, InpatientRecord.dept],
                              update=vals).execute())
                n += 1
        for w in store.wards:
            if f"nb|{w.id}|days" not in f:
                continue
            vals = {k: iv(f, f"nb|{w.id}|{k}") for k in ("days", "admissions", "discharges", "end_census")}
            if all(v is None for v in vals.values()):
                MonthlyNewborn.delete().where((MonthlyNewborn.ym == ym) & (MonthlyNewborn.ward == w.id)).execute()
                continue
            vals = {k: (v if k == "end_census" else (v or 0)) for k, v in vals.items()}
            (MonthlyNewborn.insert(ym=ym, ward=w.id, **vals)
             .on_conflict(conflict_target=[MonthlyNewborn.ym, MonthlyNewborn.ward], update=vals).execute())
        for d in store.depts:
            if f"op|{d.id}|first_in" not in f:
                continue
            vals = {k: iv(f, f"op|{d.id}|{k}") for k in OP_KEYS}
            if all(v is None for v in vals.values()):
                OutpatientRecord.delete().where((OutpatientRecord.ym == ym) & (OutpatientRecord.dept == d.id)).execute()
                continue
            vals = {k: (v or 0) for k, v in vals.items()}
            (OutpatientRecord.insert(ym=ym, dept=d.id, **vals)
             .on_conflict(conflict_target=[OutpatientRecord.ym, OutpatientRecord.dept], update=vals).execute())
        mi, _ = MonthInfo.get_or_create(ym=ym)
        mi.outpatient_days = iv(f, "outpatient_days")
        mi.updated_at = datetime.datetime.now()
        mi.save()
    audit(uname(), "month_edit", {"ym": ym, "rows": n})
    flash(f"{ym_label(ym)} の月報を保存しました。")
    return redirect(f"/month/{ym}/edit")


@app.post("/annual/<fy:int>/action")
@need("admin")
def annual_action(fy):
    store = Store()
    act = form().get("act")
    try:
        if act == "publish":
            monthclose.publish_fy(store, fy, uname())
            flash(f"{fy}年度の年報を確定しました。")
        elif act == "unpublish":
            monthclose.unpublish_fy(store, fy, uname())
            flash(f"{fy}年度の年報の確定を解除しました。", "warning")
    except ValueError as e:
        flash(str(e), "danger")
    return redirect(f"/annual/{fy}")


# ---------------------------------------------------------------- 分析
@app.route("/analysis")
def analysis_page():
    store = Store()
    ym = pick_ym(store, request.query.get("ym"))
    metric = request.query.get("metric") or "occupancy"
    if metric not in METRICS:
        metric = "occupancy"
    key_s = request.query.get("key") or "H"
    key = "H"
    if key_s != "H" and "-" in key_s:
        k, rid = key_s.split("-", 1)
        if k in ("w", "d") and rid.isdigit():
            key = (k, int(rid))
    scope = "H" if key == "H" else key[0]
    if scope not in METRICS[metric][4]:
        metric = "occupancy" if scope in "Hwd" and scope != "x" else metric
        if scope not in METRICS[metric][4]:
            metric = "op_total"
    months = qint("months", 36, 6, 240)
    ch = chart_series(store, metric, key, ym, months=months)
    scan = []
    for n, meta in METRICS.items():
        if scope not in meta[4]:
            continue
        a = analyze_series(store, n, key, ym)
        if a:
            scan.append((n, meta, a))
    fc = None
    if metric in ("op_total", "admissions", "discharges", "ambulance", "op_first"):
        fc = forecast_count(store, metric, key, ym)
    elif metric == "occupancy":
        fc = forecast_occupancy(store, key, ym)
    keys = [("H", "病院全体")] + [(f"w-{w.id}", "病棟: " + w.name) for w in store.wards] + \
           [(f"d-{d.id}", "診療科: " + d.name) for d in store.depts]
    return render("analysis.html", ym=ym, metric=metric, key_s=key_s, key_label=key_label(store, key), ch=ch,
                  scan=scan, fc=fc, keys=keys, months=store.data_months(), n_months=months, scope=scope,
                  zw=float(store.s.get("z_warn") or 2), za=float(store.s.get("z_alert") or 3),
                  target=store.target(fy_of(ym, store.sm), "occupancy", key) if metric == "occupancy" else None)


# ---------------------------------------------------------------- CSV / バックアップ
@app.route("/data")
def data_page():
    store = Store()
    ms = store.data_months()
    entered = sorted(d for d, di in store.dayinfo.items() if di.entered)
    return render("data.html", months=ms, first=ms[0] if ms else this_month(), last=ms[-1] if ms else this_month(),
                  dfirst=entered[0] if entered else today_str(), dlast=entered[-1] if entered else today_str(),
                  today=today_str(), cur_ym=this_month())


@app.post("/data/import")
@need("editor")
def data_import():
    f = form()
    kind = f.get("kind")
    up = request.files.get("file")
    if kind not in csvio.KINDS or not up:
        flash("ファイルと種類を指定してください", "danger")
        return redirect("/data")
    store = Store()
    u = request.environ["ms.user"]
    allow = bool(f.get("allow_locked")) and u["role"] == "admin"
    if kind.startswith("d"):
        locked = None if allow else store.daily_locked
    else:
        locked = None if allow else (lambda ym: store.status(ym) == "published")
    raw = up.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        flash("ファイルが大きすぎます（20MB まで）", "danger")
        return redirect("/data")
    res = csvio.import_csv(kind, raw, auto_create=bool(f.get("auto_create")) and u["role"] == "admin",
                           is_locked=locked)
    if kind == "dip" and res["periods"] and f.get("recalc"):
        daily.recalc_census_forward(Store(), res["periods"][0])
    audit(u["username"], "csv_import", {"kind": kind, "ok": res["ok"], "errors": len(res["errors"]),
                                        "periods": res["periods"][:5]})
    return render("import_result.html", res=res, kind=kind, kind_label=csvio.KINDS[kind][0])


@app.route("/data/export/<kind>")
def data_export(kind):
    if kind not in csvio.KINDS:
        abort(404)
    a = request.query.get("from") or "1900-01-01"
    b = request.query.get("to") or "2999-12-31"
    if not kind.startswith("d"):
        a, b = a[:7], b[:7]
    return _file_response(csvio.export(kind, a, b), f"{kind}_{a}_{b}.csv", "text/csv")


@app.route("/data/template/<kind>")
def data_template(kind):
    if kind not in csvio.KINDS:
        abort(404)
    when = request.query.get("when") or (today_str() if kind.startswith("d") else this_month())
    return _file_response(csvio.template(kind, when), f"template_{kind}_{when}.csv", "text/csv")


@app.route("/data/backup")
@need("admin")
def data_backup():
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
    tmp.close()
    os.unlink(tmp.name)   # VACUUM INTO は既存ファイルには書けない
    try:
        db.execute_sql("VACUUM INTO ?", (tmp.name,))
        with open(tmp.name, "rb") as fh:
            data = fh.read()
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)
    audit(uname(), "backup")
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    return _file_response(data, f"medstat_backup_{stamp}.db", "application/octet-stream")


@app.route("/data/settings.json")
@need("admin")
def settings_export():
    out = {
        "settings": {k: v for k, v in settings_dict().items() if k != "secret"},
        "wards": [dict(id=w.id, name=w.name, beds=w.beds, ward_type=w.ward_type, sort=w.sort, active=w.active) for w in Ward.select()],
        "depts": [dict(id=d.id, name=d.name, beds=d.beds, has_inpatient=d.has_inpatient, has_outpatient=d.has_outpatient,
                       sort=d.sort, active=d.active) for d in Department.select()],
        "ward_depts": [[x.ward_id, x.dept_id] for x in WardDept.select()],
        "bed_history": [dict(kind=b.kind, ref_id=b.ref_id, effective_from=b.effective_from, beds=b.beds, note=b.note) for b in BedHistory.select()],
        "targets": [dict(fy=t.fy, metric=t.metric, scope=t.scope, ref_id=t.ref_id, month=t.month, value=t.value) for t in Target.select()],
        "custom_metrics": [dict(id=c.id, name=c.name, unit=c.unit, scope=c.scope, agg=c.agg, decimals=c.decimals,
                                direction=c.direction, sort=c.sort, active=c.active) for c in CustomMetric.select()],
    }
    return _file_response(json.dumps(out, ensure_ascii=False, indent=1).encode(), "medstat_settings.json", "application/json")


# ---------------------------------------------------------------- 設定
@app.route("/settings")
@need("admin")
def settings_page():
    store = Store()
    tab = request.query.get("tab") or "general"
    fy = qint("fy", fy_of(pick_ym(store), store.sm), 1990, 2200)
    tg = {(t.metric, t.scope, t.ref_id, t.month): t.value for t in Target.select().where(Target.fy == fy)}
    users = list(User.select().order_by(User.username))
    hist = list(BedHistory.select().order_by(BedHistory.kind, BedHistory.ref_id, BedHistory.effective_from))
    cur = this_month()
    target_rows = [("hospital", 0, "病院全体")] + [("ward", w.id, "病棟: " + w.name) for w in store.wards if w.active] \
        + [("dept", d.id, "診療科: " + d.name) for d in store.depts if d.active]
    return render("settings.html", tab=tab, store=store, fy=fy, tg=tg, users=users, hist=hist, target_rows=target_rows,
                  months=fy_months(fy, store.sm), cur_ym=cur,
                  op_days=[(m, store.op_days(m)) for m in fy_months(fy, store.sm)])


def _num_ok(v, kind=int, lo=None, hi=None, blank=False):
    v = (v or "").strip()
    if v == "":
        return blank
    try:
        x = kind(v)
    except ValueError:
        return False
    return (lo is None or x >= lo) and (hi is None or x <= hi)


def _general_errors(f):
    err = []
    if "fy_start_month" in f and not _num_ok(f.get("fy_start_month"), int, 1, 12):
        err.append("年度開始月は 1〜12")
    if "baseline_fy" in f and not _num_ok(f.get("baseline_fy"), int, 1990, 2200, blank=True):
        err.append("比較基準年度は西暦4桁（空欄可）")
    for k, lbl in (("z_warn", "注意しきい値"), ("z_alert", "要対応しきい値")):
        if k in f and not _num_ok(f.get(k), float, 0.5, 10):
            err.append(f"{lbl}は 0.5〜10 の数値")
    if "history_months" in f and not _num_ok(f.get("history_months"), int, 6, 120):
        err.append("比較期間は 6〜120 か月")
    for k in ("pdf_orient_daily", "pdf_orient_monthly", "pdf_orient_annual"):
        if k in f and f.get(k) not in ("portrait", "landscape"):
            err.append("PDF の向きが不正です")
    if len((f.get("hospital_name") or "")) > 100:
        err.append("病院名は100文字以内")
    return err


def _rules_errors(f):
    import re
    err = []
    choices = {"correction_mode": ("monthly", "daily"), "census_input": ("auto", "manual"),
               "occupancy_basis": ("handled", "census", "admit"), "rule_death_in_discharge": ("0", "1")}
    for k, ok in choices.items():
        if k in f and f.get(k) not in ok:
            err.append(f"{k} の値が不正です")
    if (f.get("daily_start") or "").strip() and not valid_date(f.get("daily_start").strip()):
        err.append("日報の運用開始日は YYYY-MM-DD")
    if (f.get("newborn_dept") or "").strip() and not f.get("newborn_dept").strip().isdigit():
        err.append("新生児の計上診療科が不正です")
    closed = (f.get("closed_days") or "").strip()
    if closed and not all(re.fullmatch(r"\d{2}-\d{2}", x.strip()) for x in closed.split(",") if x.strip()):
        err.append("毎年の休診日は MM-DD をカンマ区切り（例: 12-29,01-03）")
    if any(not x.isdigit() or not 0 <= int(x) <= 6 for x in f.getall("outpatient_weekdays")):
        err.append("外来診療曜日が不正です")
    return err


@app.post("/settings/general")
@need("admin")
def settings_general():
    f = form()
    section = f.get("section") or "general"
    if section == "rules":
        keys = ["correction_mode", "census_input", "occupancy_basis", "rule_death_in_discharge", "rule_sameday",
                "rule_newborn_inpatient", "rule_newborn_bed", "newborn_dept", "op_include_after_hours",
                "op_include_consult", "holiday_clinic", "closed_days", "daily_start"]
        checks = {"rule_sameday", "rule_newborn_inpatient", "rule_newborn_bed", "op_include_after_hours",
                  "op_include_consult", "holiday_clinic"}
        err = _rules_errors(f)
        if err:
            flash("保存できませんでした: " + " / ".join(err), "danger")
            return redirect("/settings?tab=rules")
        for k in keys:
            if k in checks:
                set_setting(k, "1" if f.get(k) else "0")
            elif k in f:
                set_setting(k, (f.get(k) or "").strip())
        set_setting("outpatient_weekdays", ",".join(f.getall("outpatient_weekdays")) or "0,1,2,3,4")
        audit(uname(), "settings_rules", {k: f.get(k) for k in keys})
        flash("運用・集計ルールを保存しました。集計はすべて新しいルールで再計算されます。")
        return redirect("/settings?tab=rules")
    keys = ["hospital_name", "report_title", "fy_start_month", "baseline_fy", "z_warn", "z_alert",
            "history_months", "report_footer", "auth_enabled", "pdf_orient_daily", "pdf_orient_monthly",
            "pdf_orient_annual", "daily_pdf_charts"]
    err = _general_errors(f)
    if err:
        flash("保存できませんでした: " + " / ".join(err), "danger")
        return redirect("/settings?tab=general")
    for k in keys:
        if k in ("auth_enabled", "daily_pdf_charts"):
            set_setting(k, "1" if f.get(k) else "0")
        elif k in f:
            set_setting(k, f.get(k).strip())
    set_setting("pdf_pages", ",".join(f.getall("pdf_pages")) or DEFAULT_SETTINGS["pdf_pages"])
    audit(uname(), "settings_general")
    flash("基本設定を保存しました。")
    return redirect("/settings?tab=general")


def _i(v, default=0):
    try:
        return int(float(str(v).strip()))
    except Exception:
        return default


@app.post("/settings/ward")
@need("admin")
def settings_ward():
    f = form()
    wid = f.get("id")
    data = dict(name=f.get("name", "").strip(), beds=_i(f.get("beds")), ward_type=f.get("ward_type") or "一般",
                sort=_i(f.get("sort")), active=bool(f.get("active")), note=f.get("note") or None,
                has_newborn=bool(f.get("has_newborn")))
    if not data["name"]:
        flash("病棟名を入力してください", "danger")
        return redirect("/settings?tab=wards")
    if wid:
        Ward.update(**data).where(Ward.id == int(wid)).execute()
        w = Ward.get_by_id(int(wid))
    else:
        data["active"] = True
        w = Ward.create(**data)
    WardDept.delete().where(WardDept.ward == w.id).execute()
    for did in f.getall("depts"):
        WardDept.get_or_create(ward=w.id, dept=int(did))
    audit(uname(), "ward_save", data)
    flash(f"病棟「{w.name}」を保存しました。")
    return redirect("/settings?tab=wards")


@app.post("/settings/ward/<wid:int>/delete")
@need("admin")
def settings_ward_delete(wid):
    w = Ward.get_or_none(Ward.id == wid)
    if not w:
        abort(404)
    if InpatientRecord.select().where(InpatientRecord.ward == wid).exists():
        w.active = False
        w.save()
        flash(f"「{w.name}」は過去データがあるため削除せず無効化しました（過去の集計には残ります）。", "warning")
    else:
        w.delete_instance(recursive=True)
        BedHistory.delete().where((BedHistory.kind == "ward") & (BedHistory.ref_id == wid)).execute()
        flash(f"「{w.name}」を削除しました。")
    audit(uname(), "ward_delete", wid)
    return redirect("/settings?tab=wards")


@app.post("/settings/dept")
@need("admin")
def settings_dept():
    f = form()
    did = f.get("id")
    data = dict(name=f.get("name", "").strip(), beds=_i(f.get("beds")), has_inpatient=bool(f.get("has_inpatient")),
                has_outpatient=bool(f.get("has_outpatient")), sort=_i(f.get("sort")), active=bool(f.get("active")))
    if not data["name"]:
        flash("診療科名を入力してください", "danger")
        return redirect("/settings?tab=depts")
    if did:
        Department.update(**data).where(Department.id == int(did)).execute()
    else:
        data["active"] = True
        Department.create(**data)
    audit(uname(), "dept_save", data)
    flash(f"診療科「{data['name']}」を保存しました。")
    return redirect("/settings?tab=depts")


@app.post("/settings/dept/<did:int>/delete")
@need("admin")
def settings_dept_delete(did):
    d = Department.get_or_none(Department.id == did)
    if not d:
        abort(404)
    has = (InpatientRecord.select().where(InpatientRecord.dept == did).exists()
           or OutpatientRecord.select().where(OutpatientRecord.dept == did).exists())
    if has:
        d.active = False
        d.save()
        flash(f"「{d.name}」は過去データがあるため無効化しました。", "warning")
    else:
        d.delete_instance(recursive=True)
        flash(f"「{d.name}」を削除しました。")
    audit(uname(), "dept_delete", did)
    return redirect("/settings?tab=depts")


@app.post("/settings/sort")
@need("admin")
def settings_sort():
    f = form()
    kind = f.get("kind")
    ids = [int(x) for x in (f.get("ids") or "").split(",") if x.isdigit()]
    M = Ward if kind == "ward" else Department
    for i, x in enumerate(ids):
        M.update(sort=i).where(M.id == x).execute()
    return {"ok": True}


@app.post("/settings/beds")
@need("admin")
def settings_beds():
    f = form()
    if f.get("delete"):
        BedHistory.delete().where(BedHistory.id == _i(f.get("delete"))).execute()
        flash("病床数履歴を削除しました。")
    else:
        kind, _, rid = (f.get("target") or "").partition("-")
        if kind not in ("ward", "dept") or not rid.isdigit():
            flash("対象の病棟・診療科を選んでください", "danger")
            return redirect("/settings?tab=beds")
        eff = f.get("effective_from")
        if not valid_ym(eff or ""):
            flash("適用開始月を YYYY-MM 形式で入力してください", "danger")
            return redirect("/settings?tab=beds")
        BedHistory.create(kind=kind, ref_id=int(rid), effective_from=eff, beds=_i(f.get("beds")), note=f.get("note") or None)
        flash("病床数履歴を追加しました。")
    audit(uname(), "beds_history")
    return redirect("/settings?tab=beds")


@app.post("/settings/targets")
@need("admin")
def settings_targets():
    f = form()
    fy = _i(f.get("fy"), None)
    if fy is None or not 1990 <= fy <= 2200:
        abort(400, "年度が不正です")
    bad = []
    with db.atomic():
        Target.delete().where(Target.fy == fy).execute()
        for k in f.keys():
            if not k.startswith("t|"):
                continue
            raw = (f.get(k) or "").strip().replace(",", "")
            if raw == "":
                continue
            parts = k.split("|")
            if (len(parts) != 5 or parts[1] not in TARGET_METRICS or parts[2] not in ("hospital", "ward", "dept")
                    or not parts[3].isdigit() or not parts[4].isdigit() or not 0 <= int(parts[4]) <= 12):
                continue
            _, metric, scope, rid, month = parts
            try:
                value = float(raw)
            except ValueError:
                bad.append(raw)
                continue
            Target.create(fy=fy, metric=metric, scope=scope, ref_id=int(rid), month=int(month), value=value)
    if bad:
        flash(f"数値でない目標値を無視しました: {', '.join(bad[:5])}", "warning")
        return redirect(f"/settings?tab=targets&fy={fy}")
    if f.get("copy_from"):
        src = _i(f.get("copy_from"))
        n = 0
        for t in Target.select().where(Target.fy == src):
            Target.insert(fy=fy, metric=t.metric, scope=t.scope, ref_id=t.ref_id, month=t.month, value=t.value) \
                .on_conflict_ignore().execute()
            n += 1
        flash(f"{src}年度の目標 {n} 件を複写しました（入力済みの値は優先）。")
    else:
        flash(f"{fy}年度の目標を保存しました。")
    audit(uname(), "targets_save", fy)
    return redirect(f"/settings?tab=targets&fy={fy}")


@app.post("/settings/custom")
@need("admin")
def settings_custom():
    f = form()
    if f.get("delete"):
        CustomMetric.delete().where(CustomMetric.id == _i(f.get("delete"))).execute()
        flash("独自指標を削除しました。")
        return redirect("/settings?tab=custom")
    data = dict(name=f.get("name", "").strip(), unit=f.get("unit", "").strip(),
                scope=f.get("scope") if f.get("scope") in ("hospital", "dept", "ward") else "hospital",
                agg=f.get("agg") if f.get("agg") in ("sum", "avg", "last") else "sum",
                decimals=max(0, min(4, _i(f.get("decimals")))),
                direction=f.get("direction") if f.get("direction") in ("up", "down", "none") else "none",
                sort=_i(f.get("sort")), active=bool(f.get("active")) if f.get("id") else True)
    if not data["name"]:
        flash("指標名を入力してください", "danger")
        return redirect("/settings?tab=custom")
    if f.get("id"):
        CustomMetric.update(**data).where(CustomMetric.id == _i(f.get("id"))).execute()
    else:
        CustomMetric.create(**data)
    audit(uname(), "custom_metric", data)
    flash(f"独自指標「{data['name']}」を保存しました。")
    return redirect("/settings?tab=custom")


@app.post("/settings/user")
@need("admin")
def settings_user():
    f = form()
    me = uname()
    if f.get("delete"):
        u = User.get_or_none(User.id == _i(f.get("delete")))
        if not u:
            abort(404)
        if u.username == me:
            flash("自分自身は削除できません", "danger")
        else:
            u.delete_instance()
            audit(me, "user_delete", u.username)
            flash(f"ユーザー {u.username} を削除しました。")
        return redirect("/settings?tab=users")
    uid = f.get("id")
    role = f.get("role") if f.get("role") in ROLES else "viewer"
    pw = f.get("password") or ""
    if uid:
        u = User.get_or_none(User.id == _i(uid))
        if not u:
            abort(404)
        u.display_name = (f.get("display_name") or "").strip() or None
        if u.username != me:
            u.role = role
            u.active = bool(f.get("active"))
        if pw:
            prob = password_problem(pw, u.username)
            if prob:
                flash(prob, "danger")
                return redirect("/settings?tab=users")
            u.pw_hash = hash_password(pw)
        u.save()
    else:
        name = (f.get("username") or "").strip()
        prob = password_problem(pw, name)
        if not name or len(name) > 64 or prob:
            flash(prob or "ユーザー名（64文字以内）を入力してください", "danger")
            return redirect("/settings?tab=users")
        if User.get_or_none(User.username == name):
            flash("同じユーザー名が既にあります", "danger")
            return redirect("/settings?tab=users")
        User.create(username=name, display_name=f.get("display_name") or None, pw_hash=hash_password(pw), role=role)
    audit(me, "user_save", f.get("username") or uid)
    flash("ユーザーを保存しました。")
    return redirect("/settings?tab=users")


@app.route("/account", method=["GET", "POST"])
def account():
    u = request.environ["ms.user"]
    if not auth_on():
        return redirect("/")
    msg = None
    if request.method == "POST":
        f = form()
        user = User.get(User.username == u["username"])
        if not check_password(f.get("current", ""), user.pw_hash):
            msg = ("danger", "現在のパスワードが違います")
        elif f.get("new") != f.get("new2"):
            msg = ("danger", "新しいパスワードと確認が一致しません")
        elif password_problem(f.get("new", ""), user.username):
            msg = ("danger", password_problem(f.get("new", ""), user.username))
        else:
            user.pw_hash = hash_password(f.get("new"))
            user.save()
            set_cookie("ms_sess", make_session(user))   # 他の端末のセッションは無効になる
            audit(user.username, "password_change")
            msg = ("success", "パスワードを変更しました（他の端末のログインは無効になりました）")
    return render("account.html", msg=msg)


@app.route("/audit")
@need("admin")
def audit_page():
    logs = list(AuditLog.select().order_by(AuditLog.ts.desc()).limit(500))
    return render("audit.html", logs=logs)


@app.route("/help")
def help_page():
    return render("help.html")
