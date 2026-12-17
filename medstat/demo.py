# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""デモデータ投入（架空の病院「サンプル総合病院」）

数値はすべて架空。投入日を基準に期間を決めるので、いつ実行しても直近のデータになる。
  ・4年度前の4月〜前々月 … 過去データ移行を想定した月報（確定済み）
  ・前月                … 日報を毎日入力 → 月次締め → レセ修正 → 確定公開（日報合計と月報の差が見られる）
  ・当月1日〜昨日        … 日報入力中（前月の確定月末在院数から繰越）
運用は「月報で修正して確定」、新生児は「病床稼働に含め、入院患者には含めない」設定。
"""
import datetime
import random

from .models import (
    db, Ward, Department, WardDept, BedHistory, MonthInfo, FYInfo, DayInfo, InpatientRecord, OutpatientRecord,
    MonthlyNewborn, DailyInpatient, DailyNewborn, DailyOutpatient, Target, CustomMetric, CustomValue, User, Setting,
    set_setting, DEFAULT_SETTINGS,
)
from .auth import hash_password
from .util import add_months, add_days, days_in, fy_of, fy_months, parse_ym, month_dates, today_str, holiday_name, to_date

HOSPITAL = "サンプル総合病院（デモ）"

# 病棟（名称, 病床, 種別, 新生児あり）
WARDS = [("4階東病棟", 50, "一般", True), ("4階西病棟", 30, "一般", False),
         ("3階病棟", 44, "地域包括ケア", False), ("2階病棟", 44, "回復期リハ", False)]
# 入院のある診療科（名称, 配分病床）
IP_DEPTS = [("総合診療科", 45), ("内科", 26), ("外科", 8), ("小児科", 4), ("整形外科", 38),
            ("リハビリテーション科", 43), ("産婦人科", 4)]
OP_ONLY = ["皮膚科", "眼科", "耳鼻咽喉科", "放射線科", "精神科", "泌尿器科"]

# 病棟×診療科の標準的な1か月（31日）：在院延数, 入院, 退院, 死亡, 転棟出, 転科出
BASE = {
    (0, "総合診療科"): (430, 40, 30, 1, 9, 3), (0, "内科"): (300, 36, 30, 2, 6, 1), (0, "外科"): (80, 12, 11, 0, 1, 0),
    (0, "整形外科"): (290, 26, 14, 0, 11, 0), (0, "産婦人科"): (40, 10, 10, 0, 0, 0), (0, "小児科"): (12, 4, 4, 0, 0, 0),
    (1, "総合診療科"): (420, 22, 20, 1, 2, 1), (1, "内科"): (270, 18, 16, 1, 2, 0),
    (2, "総合診療科"): (330, 8, 14, 0, 1, 0), (2, "内科"): (150, 3, 8, 1, 0, 0), (2, "整形外科"): (220, 2, 12, 0, 1, 0),
    (2, "リハビリテーション科"): (360, 3, 15, 0, 2, 0),
    (3, "総合診療科"): (60, 1, 2, 0, 0, 0), (3, "内科"): (40, 0, 1, 0, 0, 0), (3, "整形外科"): (210, 2, 6, 0, 0, 0),
    (3, "リハビリテーション科"): (940, 6, 24, 0, 2, 0),
}
# 転棟・転科の受け入れやすさ（重み）
TIN_W = {(2, "総合診療科"): 8, (2, "内科"): 6, (2, "整形外科"): 9, (2, "リハビリテーション科"): 8,
         (3, "総合診療科"): 2, (3, "内科"): 1, (3, "整形外科"): 4, (3, "リハビリテーション科"): 12,
         (0, "総合診療科"): 1, (0, "内科"): 1, (1, "総合診療科"): 1, (1, "内科"): 1}
TIN_D = {(0, "内科"): 3, (0, "外科"): 1, (1, "内科"): 1, (0, "総合診療科"): 1}
TW_TOTAL = sum(v[4] for v in BASE.values())
TD_TOTAL = sum(v[5] for v in BASE.values())

# 外来の標準的な1か月（診療日21日）：時間内初診, 時間内再診, 時間外初診, 時間外再診, 救急車, 入院中他科受診
OP = {
    "総合診療科": [140, 1100, 40, 30, 60, 20], "内科": [10, 620, 2, 2, 3, 15], "外科": [35, 110, 10, 3, 1, 8],
    "小児科": [90, 380, 6, 2, 2, 1], "整形外科": [70, 800, 30, 8, 12, 12], "産婦人科": [55, 230, 2, 1, 0, 3],
    "リハビリテーション科": [3, 500, 0, 0, 0, 1000], "皮膚科": [20, 180, 0, 0, 0, 10], "眼科": [15, 160, 0, 0, 0, 6],
    "耳鼻咽喉科": [12, 95, 0, 0, 0, 4], "放射線科": [35, 15, 0, 0, 0, 0], "精神科": [2, 60, 0, 0, 0, 3],
    "泌尿器科": [5, 120, 0, 0, 0, 18],
}
OP_ORDER = ["総合診療科", "内科", "外科", "小児科", "整形外科", "産婦人科", "リハビリテーション科"] + OP_ONLY

SEASON_IP = {4: .97, 5: .96, 6: .97, 7: .99, 8: .98, 9: .99, 10: 1.0, 11: 1.0, 12: 1.02, 1: 1.05, 2: 1.04, 3: 1.01}
SEASON_OP = {4: .99, 5: .94, 6: 1.0, 7: 1.0, 8: .95, 9: .97, 10: 1.0, 11: .99, 12: 1.02, 1: .99, 2: .97, 3: 1.03}
IP_FIELDS_D = ["census", "admissions", "tin_dept", "tin_ward", "discharges", "deaths", "tout_dept", "tout_ward", "sameday"]


def _poisson(lam, rng):
    if lam <= 0:
        return 0
    if lam > 30:
        return max(0, int(round(rng.gauss(lam, lam ** 0.5))))
    L, k, p = pow(2.718281828459045, -lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= L:
            return k
        k += 1


def _binom(n, p, rng):
    return sum(1 for _ in range(n) if rng.random() < p)


def _clinic(d):
    dt = to_date(d)
    return dt.weekday() < 5 and not holiday_name(d) and d[5:] not in ("12-29", "12-30", "12-31", "01-02", "01-03")


def _empty():
    return {f: 0 for f in IP_FIELDS_D}


class Sim:
    """日単位で入院患者の動きを作る（在院数は 前日＋入−出 で常に一貫）"""

    def __init__(self, rng):
        self.rng = rng
        self.census = {k: int(round(v[0] / 31)) for k, v in BASE.items()}
        self.nb_stay = []

    def ward_load(self, w):
        return sum(v for k, v in self.census.items() if k[0] == w) / WARDS[w][1]

    def day(self, d, f):
        rng = self.rng
        recs = {}
        load = {w: self.ward_load(w) for w in range(len(WARDS))}
        for k, (pd, adm, dis, deaths, tow, tod) in BASE.items():
            c = self.census.get(k, 0)
            tc = pd / 31 * f
            a = _poisson(adm / 31 * f, rng)
            tin_exp = TIN_W.get(k, 0) / sum(TIN_W.values()) * TW_TOTAL + TIN_D.get(k, 0) / sum(TIN_D.values()) * TD_TOTAL
            net_in = adm + tin_exp - tow - tod
            p = max(0.0, net_in) / max(pd, 1)
            if tc >= 1:
                p *= max(0.4, min(2.5, (c / tc) ** 2))
            if load[k[0]] > 0.95:          # 満床に近い病棟は退院・転棟を促す
                p *= 2.0
                a = min(a, 1)
            dc = min(c, _binom(c, min(p, 0.9), rng))
            dth = _binom(dc, deaths / dis, rng) if dis else 0
            sd = _poisson(0.1, rng) if k == (0, "内科") else 0
            r = _empty()
            r.update(admissions=a + sd, discharges=dc + sd, deaths=dth, sameday=sd)
            recs[k] = r
            self.census[k] = c + a - dc
        for kind, total, idx, tin in (("ward", TW_TOTAL, 4, TIN_W), ("dept", TD_TOTAL, 5, TIN_D)):
            for _ in range(_poisson(total / 31 * f, rng)):
                srcs = [k for k in BASE if self.census.get(k, 0) > 0 and BASE[k][idx] > 0]
                if not srcs:
                    continue
                src = rng.choices(srcs, weights=[BASE[k][idx] for k in srcs])[0]
                dsts = [k for k in tin if (k[0] != src[0] if kind == "ward" else (k[0] == src[0] and k[1] != src[1]))
                        and self.ward_load(k[0]) < 0.97]
                if not dsts:
                    continue
                dst = rng.choices(dsts, weights=[tin[k] for k in dsts])[0]
                self.census[src] -= 1
                self.census[dst] = self.census.get(dst, 0) + 1
                recs[src]["tout_" + kind] += 1
                recs.setdefault(dst, _empty())["tin_" + kind] += 1
        for k in recs:
            recs[k]["census"] = self.census.get(k, 0)
        births = _poisson(8 / 30, rng)
        dis_nb = sum(1 for x in self.nb_stay if x == d)
        self.nb_stay = [x for x in self.nb_stay if x != d] + [add_days(d, rng.choice([4, 5, 5, 6])) for _ in range(births)]
        return recs, {"census": len(self.nb_stay), "admissions": births, "discharges": dis_nb}


def _op_day(rng, d, f, n_clinic=21):
    ci = _clinic(d)
    day = {}
    m = parse_ym(d[:7])[1]
    for dept, v in OP.items():
        sf = f * (1.25 if dept == "小児科" and m in (12, 1, 2) else 1.0)
        fi = _poisson(v[0] / n_clinic * sf, rng) if ci else 0
        ri = _poisson(v[1] / n_clinic * sf, rng) if ci else 0
        fo = _poisson(v[2] / 31 * sf * (1.7 if not ci else 0.75), rng)
        ro = _poisson(v[3] / 31 * sf * (1.7 if not ci else 0.75), rng)
        am = min(fo + ro + fi, _poisson(v[4] / 31 * sf, rng))
        co = _poisson(v[5] / n_clinic * sf, rng) if ci else 0
        if fi or ri or fo or ro or am or co:
            day[dept] = {"first_in": fi, "revisit_in": ri, "first_out": fo, "revisit_out": ro, "ambulance": am,
                         "inpatient_consult": co, "referral": 0, "reverse_referral": 0}
    return day


DEMO_USERS = [
    ("admin", "管理者（デモ）", "admin1234", "admin"),
    ("editor", "入力担当（デモ）", "editor1234", "editor"),
    ("viewer", "閲覧者（デモ）", "viewer1234", "viewer"),
]


def load_demo(seed=7, today=None, demo_users=False, reset_settings=False):
    """デモデータを投入する（既存の病棟・診療科・実績・目標は消える）。

    demo_users=True のときだけユーザーを消してデモ用ユーザー（パスワード公開）を作る（公開デモ用）。
    reset_settings=True のときは設定をすべて既定値に戻す（公開デモで設定変更が残らないように）。
    """
    rng = random.Random(seed)
    today = today or today_str()
    cur_ym = today[:7]
    ref_ym = add_months(cur_ym, -1)
    fy_ref = fy_of(ref_ym)
    first_fy = fy_ref - 3
    start_ym = f"{first_fy}-04"
    yesterday = add_days(today, -1)

    with db.atomic():
        for M in [CustomValue, CustomMetric, Target, DailyInpatient, DailyNewborn, DailyOutpatient, DayInfo,
                  InpatientRecord, MonthlyNewborn, OutpatientRecord, MonthInfo, FYInfo, BedHistory, WardDept, Ward,
                  Department] + ([User] if demo_users else []):
            M.delete().execute()
        if reset_settings:
            Setting.delete().where(Setting.key.not_in(["secret", "demo_last_init_date"])).execute()
            for k, v in DEFAULT_SETTINGS.items():
                set_setting(k, v)
        for k, v in {"hospital_name": HOSPITAL, "report_title": "患者数報告", "baseline_fy": str(first_fy),
                     "fy_start_month": "4", "occupancy_basis": "handled", "correction_mode": "monthly",
                     "census_input": "auto", "rule_death_in_discharge": "1", "rule_sameday": "0",
                     "rule_newborn_inpatient": "0", "rule_newborn_bed": "1",
                     "daily_start": f"{ref_ym}-01", "outpatient_weekdays": "0,1,2,3,4"}.items():
            set_setting(k, v)

        wards = [Ward.create(name=n, beds=b, ward_type=t, sort=i, has_newborn=nb)
                 for i, (n, b, t, nb) in enumerate(WARDS)]
        depts = {}
        ipd = dict(IP_DEPTS)
        for i, name in enumerate(OP_ORDER):
            depts[name] = Department.create(name=name, beds=ipd.get(name, 0), has_inpatient=name in ipd,
                                            has_outpatient=True, sort=i)
        set_setting("newborn_dept", str(depts["産婦人科"].id))
        for (w, d) in BASE:
            WardDept.get_or_create(ward=wards[w], dept=depts[d])
        reorg = f"{fy_ref - 2}-10"
        BedHistory.create(kind="ward", ref_id=wards[1].id, effective_from=start_ym, beds=34, note="デモ：再編前")
        BedHistory.create(kind="ward", ref_id=wards[1].id, effective_from=reorg, beds=30, note="デモ：病床再編")
        BedHistory.create(kind="dept", ref_id=depts["総合診療科"].id, effective_from=start_ym, beds=49)
        BedHistory.create(kind="dept", ref_id=depts["総合診療科"].id, effective_from=reorg, beds=45)

        def level(ym):
            return (0.95 + 0.017 * (fy_of(ym) - first_fy)) * SEASON_IP[parse_ym(ym)[1]]

        def op_level(ym):
            return (0.94 + 0.02 * (fy_of(ym) - first_fy)) * SEASON_OP[parse_ym(ym)[1]]

        sim = Sim(rng)
        months_hist = []
        ym = start_ym
        while ym <= cur_ym:
            dates = [d for d in month_dates(ym) if d <= yesterday]
            if not dates:
                break
            ip_days, nb_days, op_days = {}, {}, {}
            for d in dates:
                ip_days[d], nb_days[d] = sim.day(d, level(ym))
                op_days[d] = _op_day(rng, d, op_level(ym))
            clinic_n = sum(1 for d in dates if _clinic(d))
            if ym < ref_ym:
                _save_month(ym, ip_days, nb_days, op_days, wards, depts, rng)
                months_hist.append(ym)
                MonthInfo.create(ym=ym, outpatient_days=clinic_n, status="published", published_by="demo",
                                 published_at=datetime.datetime(*parse_ym(add_months(ym, 1)), 12, 10, 0))
            else:
                _save_daily(ip_days, nb_days, op_days, wards, depts)
                for d in dates:
                    note = "4階東病棟：空調工事のため2床を一時閉鎖（デモ）" if (ym == cur_ym and d[8:] == "05") else None
                    DayInfo.create(date=d, entered=True, updated_by="demo", note=note)
                if ym == ref_ym:
                    _save_month(ym, ip_days, nb_days, op_days, wards, depts, rng, correct=True)
                    MonthInfo.create(ym=ym, outpatient_days=clinic_n, status="published", published_by="demo",
                                     published_at=datetime.datetime(*parse_ym(cur_ym), min(12, int(today[8:])), 16, 30),
                                     note="レセプト突合により在院延数・外来数を一部修正（デモ）")
                else:
                    MonthInfo.create(ym=ym, status="open")
            ym = add_months(ym, 1)

        for fy in range(first_fy, fy_ref):
            FYInfo.create(fy=fy, status="published", published_by="demo")

        for fy in range(first_fy, fy_of(cur_ym) + 1):
            Target.create(fy=fy, metric="occupancy", scope="hospital", value=80.0)
            for w, t in zip(wards, [80.0, 75.0, 82.0, 92.0]):
                Target.create(fy=fy, metric="occupancy", scope="ward", ref_id=w.id, value=t)
            Target.create(fy=fy, metric="op_daily", scope="hospital", value=240.0)
            Target.create(fy=fy, metric="admissions", scope="hospital", value=2200.0)
        Target.create(fy=fy_of(cur_ym), metric="alos_max", scope="ward", ref_id=wards[2].id, value=60)

        cm = CustomMetric.create(name="手術件数", unit="件", scope="hospital", agg="sum", direction="up", sort=0)
        cm2 = CustomMetric.create(name="リハビリ実施単位数", unit="単位", scope="hospital", agg="sum", direction="up", sort=1)
        for ym in months_hist + [ref_ym]:
            CustomValue.create(ym=ym, metric=cm, ref_id=0, value=max(0, int(rng.gauss(58 * op_level(ym), 5))))
            CustomValue.create(ym=ym, metric=cm2, ref_id=0,
                               value=max(0, int(rng.gauss(9800 * level(ym) * days_in(ym) / 31, 300))))

        # 公開デモ用ユーザー（パスワードはログイン画面に表示される。公開デモ以外では作らない）
        if demo_users:
            for uname, dname, pw, role in DEMO_USERS:
                User.create(username=uname, display_name=dname, pw_hash=hash_password(pw, iterations=100000),
                            role=role)
    return {"start": start_ym, "ref": ref_ym, "current": cur_ym, "until": yesterday}


def _save_month(ym, ip_days, nb_days, op_days, wards, depts, rng, correct=False):
    """日単位の結果を月報層（月合計）に保存。correct=True ならレセ修正を想定して一部を補正"""
    dates = sorted(ip_days)
    cells = {}
    for d in dates:
        for k, r in ip_days[d].items():
            c = cells.setdefault(k, _empty())
            for f in IP_FIELDS_D:
                c[f] += r[f]
    last = ip_days[dates[-1]]
    for k, c in cells.items():
        rec = {"patient_days": c["census"], "admissions": c["admissions"], "tin_dept": c["tin_dept"],
               "tin_ward": c["tin_ward"], "discharges": c["discharges"], "deaths": c["deaths"],
               "tout_dept": c["tout_dept"], "tout_ward": c["tout_ward"], "sameday": c["sameday"],
               "end_census": last.get(k, {}).get("census", 0)}
        if correct and rng.random() < 0.35 and rec["patient_days"] > 50:
            rec["patient_days"] += rng.choice([-3, -2, -1, 1, 2, 3, 4])
        if correct and rng.random() < 0.15 and rec["admissions"] > 3:
            rec["admissions"] += rng.choice([-1, 1])
        InpatientRecord.create(ym=ym, ward=wards[k[0]], dept=depts[k[1]], **rec)
    nb = {"days": sum(nb_days[d]["census"] for d in dates), "admissions": sum(nb_days[d]["admissions"] for d in dates),
          "discharges": sum(nb_days[d]["discharges"] for d in dates), "end_census": nb_days[dates[-1]]["census"]}
    if nb["days"] or nb["admissions"]:
        MonthlyNewborn.create(ym=ym, ward=wards[0], **nb)
    ops = {}
    for d in dates:
        for dept, v in op_days[d].items():
            o = ops.setdefault(dept, {k: 0 for k in v})
            for kk in v:
                o[kk] += v[kk]
    for dept, v in ops.items():
        if correct and rng.random() < 0.3:
            v["revisit_in"] = max(0, v["revisit_in"] + rng.choice([-4, -2, 2, 3, 5]))
        OutpatientRecord.create(ym=ym, dept=depts[dept], **v)


def _save_daily(ip_days, nb_days, op_days, wards, depts):
    rows = [dict(date=d, ward=wards[w].id, dept=depts[dp].id, **r)
            for d, recs in ip_days.items() for (w, dp), r in recs.items() if any(r.values())]
    for i in range(0, len(rows), 200):
        DailyInpatient.insert_many(rows[i:i + 200]).execute()
    nbs = [dict(date=d, ward=wards[0].id, **v) for d, v in nb_days.items() if any(v.values())]
    for i in range(0, len(nbs), 200):
        DailyNewborn.insert_many(nbs[i:i + 200]).execute()
    ops = [dict(date=d, dept=depts[dp].id, **v) for d, day in op_days.items() for dp, v in day.items()]
    for i in range(0, len(ops), 200):
        DailyOutpatient.insert_many(ops[i:i + 200]).execute()
