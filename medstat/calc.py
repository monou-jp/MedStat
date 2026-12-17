# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""集計ロジック。月報・年報・指標系列はすべてここで計算する。"""
from collections import defaultdict

from .models import (
    db, Ward, Department, WardDept, BedHistory, MonthInfo, FYInfo, DayInfo, InpatientRecord, OutpatientRecord,
    MonthlyNewborn, Target, CustomMetric, CustomValue, IP_KEYS, OP_KEYS, MONTH_STATUS, settings_dict,
)
from .rules import Rules
from .util import (
    add_months, days_in, fy_of, fy_months, fy_months_until, safe_div, parse_ym, to_date, holiday_name, month_dates,
)

# 集計用（ルール適用後）のキー
EFF_KEYS = ["patient_days", "admissions", "tin_dept", "tin_ward", "discharges", "deaths", "tout_dept", "tout_ward",
            "sameday", "bed_extra", "bed_extra_dis", "bed_extra_adm", "nb_days", "nb_adm", "nb_dis"]

# ---------------------------------------------------------------------------
# 指標定義  name: (表示名, 単位, 小数桁, 良い方向, 対象スコープ)
#   スコープ: H=病院全体 w=病棟 d=診療科
# ---------------------------------------------------------------------------
METRICS = {
    "occupancy":        ("病床稼働率", "%", 1, "up", "Hwd"),
    "bed_util":         ("病床利用率（在院ベース）", "%", 1, "up", "Hwd"),
    "daily_census":     ("1日平均在院患者数", "人", 1, "up", "Hwd"),
    "admissions":       ("新入院患者数", "人", 0, "up", "Hwd"),
    "daily_admissions": ("1日平均新入院患者数", "人", 2, "up", "Hwd"),
    "discharges":       ("退院患者数", "人", 0, "none", "Hwd"),
    "alos":             ("平均在院日数", "日", 1, "none", "Hwd"),
    "turnover":         ("病床回転数（月）", "回", 2, "up", "Hwd"),
    "deaths":           ("死亡退院数", "人", 0, "down", "Hwd"),
    "death_rate":       ("死亡退院率", "%", 1, "down", "Hwd"),
    "op_total":         ("外来患者数", "人", 0, "up", "Hd"),
    "op_daily":         ("1日平均外来患者数", "人", 1, "up", "Hd"),
    "op_first":         ("初診患者数", "人", 0, "up", "Hd"),
    "first_rate":       ("初診率", "%", 1, "up", "Hd"),
    "op_after":         ("時間外患者数", "人", 0, "none", "Hd"),
    "after_rate":       ("時間外患者率", "%", 1, "none", "Hd"),
    "ambulance":        ("救急車来院数", "件", 0, "up", "Hd"),
    "consult":          ("入院中他科受診", "人", 0, "none", "Hd"),
    "referral_rate":    ("紹介率（紹介/初診）", "%", 1, "up", "Hd"),
    "reverse_rate":     ("逆紹介率（逆紹介/初診）", "%", 1, "up", "Hd"),
    "io_ratio":         ("外来入院比率", "倍", 2, "none", "H"),
}

# 傾向分析で既定チェックする指標
ANALYSIS_DEFAULT = {
    "H": ["occupancy", "daily_census", "admissions", "alos", "op_daily", "op_total", "first_rate",
          "ambulance", "death_rate", "referral_rate"],
    "w": ["occupancy", "alos", "admissions"],
    "d": ["occupancy", "admissions", "op_total", "alos"],
}


def key_label(store, key):
    if key == "H":
        return "病院全体"
    kind, rid = key
    if kind == "w":
        w = store.ward_by_id.get(rid)
        return w.name if w else f"病棟#{rid}"
    d = store.dept_by_id.get(rid)
    return d.name if d else f"診療科#{rid}"


class Store:
    """全データを読み込んで集計する。

    月ごとに「採用する層」を決める:
      修正運用モード monthly（月報で修正）: 月報層があり、かつ 修正中/確定 か 日報が無い月 → 月報層、それ以外 → 日報合計
      修正運用モード daily  （日報が正）  : 日報がある月 → 日報合計、無い月（過去移行分）→ 月報層
    カウントルール（新生児・死亡・同日入退院）は採用した値に集計時に適用する。
    """

    def __init__(self):
        self.s = settings_dict()
        self.sm = int(self.s.get("fy_start_month") or 4)
        bf = (self.s.get("baseline_fy") or "").strip()
        self.baseline_fy = int(bf) if bf.isdigit() else None
        self.op_weekdays = tuple(int(x) for x in (self.s.get("outpatient_weekdays") or "0,1,2,3,4").split(",")
                                 if x.strip().isdigit())
        self.holiday_clinic = (self.s.get("holiday_clinic") or "0") == "1"
        self.closed_days = {x.strip() for x in (self.s.get("closed_days") or "").replace("、", ",").split(",") if x.strip()}
        self.wards = list(Ward.select().order_by(Ward.sort, Ward.id))
        self.depts = list(Department.select().order_by(Department.sort, Department.id))
        self.ward_by_id = {w.id: w for w in self.wards}
        self.dept_by_id = {d.id: d for d in self.depts}
        self.rules = Rules(self.s, self.depts)
        self.basis = self.rules.basis
        self.mode = self.rules.mode
        self.ward_depts = defaultdict(set)
        for wd in WardDept.select():
            self.ward_depts[wd.ward_id].add(wd.dept_id)
        self.bedhist = defaultdict(list)
        for b in BedHistory.select().order_by(BedHistory.effective_from):
            self.bedhist[(b.kind, b.ref_id)].append((b.effective_from, b.beds))
        self.minfo = {m.ym: m for m in MonthInfo.select()}
        self.fyinfo = {f.fy: f for f in FYInfo.select()}
        self.dayinfo = {d.date: d for d in DayInfo.select()}

        # ---- 月報層 ----
        mip, mnb, mop = defaultdict(dict), defaultdict(dict), defaultdict(dict)
        for r in InpatientRecord.select().dicts():
            mip[r["ym"]][(r["ward"], r["dept"])] = {k: (r[k] if k == "end_census" else (r[k] or 0)) for k in IP_KEYS}
        for r in MonthlyNewborn.select().dicts():
            mnb[r["ym"]][r["ward"]] = {"days": r["days"] or 0, "admissions": r["admissions"] or 0,
                                       "discharges": r["discharges"] or 0, "end_census": r["end_census"]}
        for r in OutpatientRecord.select().dicts():
            mop[r["ym"]][r["dept"]] = {k: r[k] or 0 for k in OP_KEYS}
        self.mip, self.mnb, self.mop = mip, mnb, mop

        # ---- 日報層（月単位に集計） ----
        dip, dnb, dop = defaultdict(dict), defaultdict(dict), defaultdict(dict)
        sql = ("SELECT substr(date,1,7), ward_id, dept_id, SUM(census), SUM(admissions), SUM(tin_dept), SUM(tin_ward),"
               " SUM(discharges), SUM(deaths), SUM(tout_dept), SUM(tout_ward), SUM(sameday) FROM dailyinpatient GROUP BY 1,2,3")
        for row in db.execute_sql(sql).fetchall():
            ym, w, d = row[:3]
            vals = dict(zip(["patient_days", "admissions", "tin_dept", "tin_ward", "discharges", "deaths",
                             "tout_dept", "tout_ward", "sameday"], [v or 0 for v in row[3:]]))
            vals["end_census"] = None
            dip[ym][(w, d)] = vals
        self.dip_dates = defaultdict(set)
        for (dt,) in db.execute_sql("SELECT DISTINCT date FROM dailyinpatient").fetchall():
            self.dip_dates[dt[:7]].add(dt)
        last = db.execute_sql("SELECT d.date, d.ward_id, d.dept_id, d.census FROM dailyinpatient d JOIN "
                              "(SELECT MAX(date) md FROM dailyinpatient GROUP BY substr(date,1,7)) m ON d.date = m.md").fetchall()
        for dt, w, d, c in last:
            if (w, d) in dip[dt[:7]]:
                dip[dt[:7]][(w, d)]["end_census"] = c
        for row in db.execute_sql("SELECT substr(date,1,7), ward_id, SUM(census), SUM(admissions), SUM(discharges)"
                                  " FROM dailynewborn GROUP BY 1,2").fetchall():
            dnb[row[0]][row[1]] = {"days": row[2] or 0, "admissions": row[3] or 0, "discharges": row[4] or 0,
                                   "end_census": None}
        for dt, w, c in db.execute_sql("SELECT d.date, d.ward_id, d.census FROM dailynewborn d JOIN (SELECT MAX(date) md"
                                       " FROM dailynewborn GROUP BY substr(date,1,7)) m ON d.date = m.md").fetchall():
            if w in dnb[dt[:7]]:
                dnb[dt[:7]][w]["end_census"] = c
        cols = ", ".join(f"SUM({k})" for k in OP_KEYS)
        for row in db.execute_sql(f"SELECT substr(date,1,7), dept_id, {cols} FROM dailyoutpatient GROUP BY 1,2").fetchall():
            dop[row[0]][row[1]] = dict(zip(OP_KEYS, [v or 0 for v in row[2:]]))
        self.dop_dates = defaultdict(set)
        for (dt,) in db.execute_sql("SELECT DISTINCT date FROM dailyoutpatient").fetchall():
            self.dop_dates[dt[:7]].add(dt)
        self.dip, self.dnb, self.dop = dip, dnb, dop

        # ---- 採用する層を決めて、ルールを適用 ----
        self.source, self.op_source = {}, {}
        self.raw_ip, self.raw_nb, self.raw_op = {}, {}, {}
        self.cover = {}
        for ym in sorted(set(mip) | set(dip) | set(mnb) | set(dnb)):
            use_m = self._use_monthly(ym, bool(mip.get(ym) or mnb.get(ym)), bool(dip.get(ym) or dnb.get(ym)))
            self.source[ym] = "monthly" if use_m else "daily"
            self.raw_ip[ym] = mip.get(ym, {}) if use_m else dip.get(ym, {})
            self.raw_nb[ym] = mnb.get(ym, {}) if use_m else dnb.get(ym, {})
            self.cover[ym] = days_in(ym) if use_m else max(len(self.dip_dates.get(ym, ())), 1)
        for ym in sorted(set(mop) | set(dop)):
            use_m = self._use_monthly(ym, bool(mop.get(ym)), bool(dop.get(ym)))
            self.op_source[ym] = "monthly" if use_m else "daily"
            self.raw_op[ym] = mop.get(ym, {}) if use_m else dop.get(ym, {})

        self.ip, self.ipm, self.nbm = {}, {}, {}
        for ym, cells in self.raw_ip.items():
            eff = {k: self._eff(v) for k, v in cells.items()}
            nbm = defaultdict(lambda: {"days": 0, "admissions": 0, "discharges": 0})
            for wid, nb in self.raw_nb.get(ym, {}).items():
                for k in ("days", "admissions", "discharges"):
                    nbm[("w", wid)][k] += nb[k]
                    nbm["H"][k] += nb[k]
                self._apply_newborn(eff, wid, nb)
            self.ip[ym] = eff
            self.nbm[ym] = dict(nbm)
            agg = defaultdict(lambda: dict.fromkeys(EFF_KEYS, 0))
            for (wid, did), v in eff.items():
                for k in EFF_KEYS:
                    x = v.get(k) or 0
                    agg["H"][k] += x
                    agg[("w", wid)][k] += x
                    agg[("d", did)][k] += x
            self.ipm[ym] = dict(agg)
        self.op, self.opm = {}, {}
        for ym, cells in self.raw_op.items():
            self.op[ym] = cells
            agg = defaultdict(lambda: dict.fromkeys(OP_KEYS, 0))
            for did, v in cells.items():
                for k in OP_KEYS:
                    agg["H"][k] += v[k]
                    agg[("d", did)][k] += v[k]
            self.opm[ym] = dict(agg)

        self.targets = {}
        for t in Target.select():
            self.targets[(t.fy, t.metric, t.scope, t.ref_id, t.month)] = t.value
        self.custom_metrics = list(CustomMetric.select().order_by(CustomMetric.sort, CustomMetric.id))
        self.custom = defaultdict(dict)
        for cv in CustomValue.select():
            self.custom[cv.ym][(cv.metric_id, cv.ref_id)] = cv.value

    # ---------------- 層の選択・ルール適用 ----------------
    def _use_monthly(self, ym, has_m, has_d):
        if not has_m:
            return False
        if not has_d:
            return True
        if self.mode == "monthly":
            return self.status(ym) in ("draft", "published")
        return False

    def _eff(self, raw):
        r = self.rules
        e = dict.fromkeys(EFF_KEYS, 0)
        for k in ("patient_days", "admissions", "tin_dept", "tin_ward", "deaths", "tout_dept", "tout_ward", "sameday"):
            e[k] = raw.get(k) or 0
        e["discharges"] = r.total_discharges({"discharges": raw.get("discharges") or 0, "deaths": raw.get("deaths") or 0})
        if r.sameday_count:
            e["patient_days"] += e["sameday"]
        return e

    def _apply_newborn(self, eff, wid, nb):
        r = self.rules
        did = r.nb_dept
        if did is None:
            did = next((k[1] for k in eff if k[0] == wid), None)
        if did is None:
            return
        cell = eff.setdefault((wid, did), dict.fromkeys(EFF_KEYS, 0))
        cell["nb_days"] += nb["days"]
        cell["nb_adm"] += nb["admissions"]
        cell["nb_dis"] += nb["discharges"]
        if r.nb_inpatient:
            cell["patient_days"] += nb["days"]
            cell["admissions"] += nb["admissions"]
            cell["discharges"] += nb["discharges"]
            if not r.nb_bed:
                cell["bed_extra"] -= nb["days"]
                cell["bed_extra_dis"] -= nb["discharges"]
                cell["bed_extra_adm"] -= nb["admissions"]
        elif r.nb_bed:
            cell["bed_extra"] += nb["days"]
            cell["bed_extra_dis"] += nb["discharges"]
            cell["bed_extra_adm"] += nb["admissions"]

    # ---------------- 基本 ----------------
    def status(self, ym):
        mi = self.minfo.get(ym)
        return mi.status if mi else "open"

    def status_label(self, ym):
        st = self.status(ym)
        if st == "open":
            return "速報（日報集計）" if self.source.get(ym) == "daily" or self.op_source.get(ym) == "daily" else "未確定"
        return MONTH_STATUS[st]

    def locked(self, ym):
        return self.status(ym) == "published"

    def fy_status(self, fy):
        f = self.fyinfo.get(fy)
        return f.status if f else "open"

    def daily_locked(self, date):
        """日報を編集できない日か"""
        ym = date[:7]
        st = self.status(ym)
        if st == "published" or self.fy_status(fy_of(ym, self.sm)) == "published":
            return True
        return self.mode == "monthly" and st == "draft"

    def clinic_day(self, date):
        di = self.dayinfo.get(date)
        if di is not None and di.clinic_day is not None:
            return bool(di.clinic_day)
        d = to_date(date)
        if d.weekday() not in self.op_weekdays:
            return False
        if date[5:] in self.closed_days:
            return False
        if holiday_name(date) and not self.holiday_clinic:
            return False
        return True

    def clinic_days_in(self, ym, dates=None):
        return sum(1 for d in (dates if dates is not None else month_dates(ym)) if self.clinic_day(d))

    def data_months(self):
        return sorted(set(self.ip) | set(self.op))

    def latest_month(self):
        ms = self.data_months()
        return ms[-1] if ms else None

    def has_ip(self, ym):
        return bool(self.ip.get(ym))

    def has_op(self, ym):
        return bool(self.op.get(ym))

    def partial(self, ym):
        return self.source.get(ym) == "daily" and self.cover.get(ym, 0) < days_in(ym)

    def beds(self, kind, rid, ym):
        val = None
        for eff, beds in self.bedhist.get((kind, rid), []):
            if eff <= ym:
                val = beds
        if val is not None:
            return val
        obj = self.ward_by_id.get(rid) if kind == "ward" else self.dept_by_id.get(rid)
        return obj.beds if obj else 0

    def hospital_beds(self, ym):
        return sum(self.beds("ward", w.id, ym) for w in self.wards
                   if w.active or any(k[0] == w.id for k in self.ip.get(ym, {})))

    def key_beds(self, key, ym):
        if key == "H":
            return self.hospital_beds(ym)
        kind, rid = key
        return self.beds("ward" if kind == "w" else "dept", rid, ym)

    def op_days(self, ym):
        if self.op_source.get(ym) == "daily":
            dates = self.dop_dates.get(ym, set()) | {d for d, di in self.dayinfo.items() if d[:7] == ym and di.entered}
            return self.clinic_days_in(ym, sorted(dates))
        mi = self.minfo.get(ym)
        if mi and mi.outpatient_days:
            return mi.outpatient_days
        return self.clinic_days_in(ym)

    def end_census(self, ym):
        """月末在院数（採用層）。{(w,d): n}, {w: 新生児n}"""
        cells = self.raw_ip.get(ym, {})
        nb = self.raw_nb.get(ym, {})
        return ({k: v.get("end_census") for k, v in cells.items() if v.get("end_census") is not None},
                {w: v.get("end_census") for w, v in nb.items() if v.get("end_census") is not None})

    # ---------------- 合計 ----------------
    def ip_sum(self, key, yms):
        out = dict.fromkeys(EFF_KEYS, 0)
        found = False
        for ym in yms:
            m = self.ipm.get(ym)
            if m and key in m:
                found = True
                for k in EFF_KEYS:
                    out[k] += m[key][k]
        return out if found else None

    def op_sum(self, key, yms):
        out = dict.fromkeys(OP_KEYS, 0)
        found = False
        for ym in yms:
            m = self.opm.get(ym)
            if m and key in m:
                found = True
                for k in OP_KEYS:
                    out[k] += m[key][k]
        return out if found else None

    def bed_days(self, key, yms, only_with_data=True):
        tot = 0
        for ym in yms:
            if only_with_data and ym not in self.ipm:
                continue
            tot += self.key_beds(key, ym) * self.cover.get(ym, days_in(ym))
        return tot

    def cal_days(self, yms, only_with_data=True, src="ip"):
        return sum(self.cover.get(y, days_in(y)) for y in yms if (not only_with_data or y in self.ipm))

    def op_days_sum(self, yms):
        return sum(self.op_days(y) for y in yms if y in self.opm)

    @staticmethod
    def flow(key, s):
        if key == "H":
            return s["admissions"], s["discharges"]
        if key[0] == "w":
            return s["admissions"] + s["tin_ward"], s["discharges"] + s["tout_ward"]
        return s["admissions"] + s["tin_dept"], s["discharges"] + s["tout_dept"]

    def occ_num(self, s):
        return self.rules.occ_numerator(s["patient_days"] + s["bed_extra"], s["discharges"] + s["bed_extra_dis"],
                                        s["admissions"] + s["bed_extra_adm"])

    # ---------------- 指標 ----------------
    def metric(self, name, key, yms):
        if isinstance(yms, str):
            yms = [yms]
        scope = "H" if key == "H" else key[0]
        if name not in METRICS or scope not in METRICS[name][4]:
            return None
        if name in ("occupancy", "bed_util", "daily_census", "admissions", "daily_admissions",
                    "discharges", "alos", "turnover", "deaths", "death_rate"):
            s = self.ip_sum(key, yms)
            if s is None:
                return None
            days = self.cal_days(yms)
            census = s["patient_days"]
            if name == "occupancy":
                return safe_div(self.occ_num(s) * 100.0, self.bed_days(key, yms))
            if name == "bed_util":
                return safe_div(census * 100.0, self.bed_days(key, yms))
            if name == "daily_census":
                return safe_div(census, days)
            if name == "admissions":
                return s["admissions"]
            if name == "daily_admissions":
                return safe_div(s["admissions"], days)
            if name == "discharges":
                return s["discharges"]
            if name == "deaths":
                return s["deaths"]
            if name == "death_rate":
                return safe_div(s["deaths"] * 100.0, s["discharges"])
            fin, fout = self.flow(key, s)
            if name == "alos":
                return safe_div(census, (fin + fout) / 2.0)
            if name == "turnover":
                avg_beds = safe_div(self.bed_days(key, yms), days)
                return safe_div((fin + fout) / 2.0, avg_beds)
        if name == "io_ratio":
            return safe_div(self.metric("op_daily", "H", yms), self.metric("daily_census", "H", yms))
        s = self.op_sum(key, yms)
        if s is None:
            return None
        r = self.rules
        total = r.op_total(s)
        first = r.op_first(s)
        if name == "op_total":
            return total
        if name == "op_daily":
            return safe_div(total, self.op_days_sum(yms))
        if name == "op_first":
            return first
        if name == "first_rate":
            return safe_div(first * 100.0, total)
        if name == "op_after":
            return s["first_out"] + s["revisit_out"]
        if name == "after_rate":
            return safe_div((s["first_out"] + s["revisit_out"]) * 100.0,
                            s["first_in"] + s["revisit_in"] + s["first_out"] + s["revisit_out"])
        if name == "ambulance":
            return s["ambulance"]
        if name == "consult":
            return s["inpatient_consult"]
        if name == "referral_rate":
            return safe_div(s["referral"] * 100.0, first) if s["referral"] else None
        if name == "reverse_rate":
            return safe_div(s["reverse_referral"] * 100.0, first) if s["reverse_referral"] else None
        return None

    def series(self, name, key, yms):
        return [self.metric(name, key, [y]) for y in yms]

    # ---------------- 目標 ----------------
    def target(self, fy, metric, key="H", month=0):
        scope = "hospital" if key == "H" else ("ward" if key[0] == "w" else "dept")
        rid = 0 if key == "H" else key[1]
        return self.targets.get((fy, metric, scope, rid, month))

    def op_target_month(self, ym, key="H"):
        """外来患者数の月目標。月別上書き > 1日平均目標×診療日数 > 年間目標を診療日数で按分"""
        fy = fy_of(ym, self.sm)
        _, m = parse_ym(ym)
        v = self.target(fy, "op_patients", key, m)
        if v is not None:
            return v
        daily = self.target(fy, "op_daily", key)
        if daily is not None:
            return daily * self.clinic_days_in(ym)
        annual = self.target(fy, "op_patients", key)
        if annual is not None:
            months = fy_months(fy, self.sm)
            tot_days = sum(self.clinic_days_in(x) for x in months)
            return annual * self.clinic_days_in(ym) / tot_days if tot_days else annual / 12
        return None

    def op_target_sum(self, yms, key="H"):
        vals = [self.op_target_month(y, key) for y in yms]
        if any(v is None for v in vals):
            return None
        return sum(vals)

    # ---------------- 表示対象 ----------------
    def shown_wards(self, yms):
        return [w for w in self.wards if w.active or any(("w", w.id) in self.ipm.get(y, {}) for y in yms)]

    def shown_ip_depts(self, yms):
        return [d for d in self.depts
                if (d.active and d.has_inpatient) or any(("d", d.id) in self.ipm.get(y, {}) for y in yms)]

    def shown_op_depts(self, yms):
        return [d for d in self.depts
                if (d.active and d.has_outpatient) or any(("d", d.id) in self.opm.get(y, {}) for y in yms)]

    def custom_value(self, metric, ref, yms):
        vals = [self.custom.get(y, {}).get((metric.id, ref)) for y in yms]
        vals = [v for v in vals if v is not None]
        if not vals:
            return None
        if metric.agg == "avg":
            return sum(vals) / len(vals)
        if metric.agg == "last":
            return vals[-1]
        return sum(vals)


# ---------------------------------------------------------------------------
# 月報
# ---------------------------------------------------------------------------
def periods(store, ym):
    fy = fy_of(ym, store.sm)
    cum = fy_months_until(ym, store.sm)
    prev = [add_months(x, -12) for x in cum]
    base = None
    if store.baseline_fy and store.baseline_fy < fy - 1:
        shift = (fy - store.baseline_fy) * 12
        base = [add_months(x, -shift) for x in cum]
    return fy, cum, prev, base


def _handled(s):
    return None if s is None else s["patient_days"] + s["discharges"]


def _occ_or_none(store, key, yms):
    if not yms:
        return None
    return store.metric("occupancy", key, yms)


def monthly_report(store, ym):
    fy, cum, prev, base = periods(store, ym)
    cur = [ym]
    wards = store.shown_wards(cum)
    ip_depts = store.shown_ip_depts(cum)
    op_depts = store.shown_op_depts(cum)

    def ip_block(key):
        s = store.ip_sum(key, cur)
        sc, sp = store.ip_sum(key, cum), store.ip_sum(key, prev)
        sb = store.ip_sum(key, base) if base else None
        occ_t = store.target(fy, "occupancy", key)
        cum_occ = _occ_or_none(store, key, cum)
        return {
            "census": s["patient_days"] if s else None,
            "handled": _handled(s),
            "discharges": s["discharges"] if s else None,
            "admissions": s["admissions"] if s else None,
            "newborn": s["nb_days"] if s else None,
            "nb_adm": s["nb_adm"] if s else None,
            "nb_dis": s["nb_dis"] if s else None,
            "beds": store.key_beds(key, ym),
            "occ": store.metric("occupancy", key, cur),
            "cum_handled": _handled(sc),
            "prev_handled": _handled(sp),
            "base_handled": _handled(sb),
            "cum_occ": cum_occ,
            "prev_occ": _occ_or_none(store, key, prev) if sp else None,
            "base_occ": _occ_or_none(store, key, base) if sb else None,
            "target_occ": occ_t,
            "target_diff": (cum_occ - occ_t) if (cum_occ is not None and occ_t is not None) else None,
            "alos": store.metric("alos", key, cur),
            "alos_cum": store.metric("alos", key, cum),
            "alos_max": store.target(fy, "alos_max", key),
        }

    dept_rows = []
    for d in ip_depts:
        row = ip_block(("d", d.id))
        row["name"] = d.name
        row["id"] = d.id
        row["by_ward"] = [store.ip.get(ym, {}).get((w.id, d.id), {}).get("patient_days") for w in wards]
        dept_rows.append(row)
    total = ip_block("H")
    total["by_ward"] = []
    for w in wards:
        s = store.ip_sum(("w", w.id), cur)
        total["by_ward"].append(s["patient_days"] if s else None)

    ward_cols = []
    for w in wards:
        b = ip_block(("w", w.id))
        b["name"] = w.name
        b["type"] = w.ward_type
        b["id"] = w.id
        ward_cols.append(b)

    # ---- 外来 ----
    op_rows = []

    def op_block(key):
        s = store.op_sum(key, cur)
        if s:
            tin = s["first_in"] + s["revisit_in"]
            tout = s["first_out"] + s["revisit_out"]
            tot = store.rules.op_total(s)
        else:
            tin = tout = tot = None
        c = store.metric("op_total", key, cum)
        p = store.metric("op_total", key, prev)
        b = store.metric("op_total", key, base) if base else None
        tgt_m = store.op_target_month(ym, key)
        tgt_c = store.op_target_sum(cum, key)
        return {
            **({k: s[k] for k in OP_KEYS} if s else {k: None for k in OP_KEYS}),
            "in_total": tin, "out_total": tout, "total": tot,
            "cum": c, "prev": p, "base": b,
            "ratio": safe_div(c * 100.0, p) if (c is not None and p) else None,
            "base_ratio": safe_div(c * 100.0, b) if (c is not None and b) else None,
            "target_m": tgt_m, "target_cum": tgt_c,
            "ach_m": safe_div(tot * 100.0, tgt_m) if (tot is not None and tgt_m) else None,
            "ach_cum": safe_div(c * 100.0, tgt_c) if (c is not None and tgt_c) else None,
            "first_rate": store.metric("first_rate", key, cur),
            "daily": store.metric("op_daily", key, cur),
        }

    for d in op_depts:
        r = op_block(("d", d.id))
        r["name"] = d.name
        r["id"] = d.id
        op_rows.append(r)
    op_total = op_block("H")
    op_summary = {
        "op_days": store.op_days(ym),
        "op_days_cum": store.op_days_sum(cum),
        "daily": store.metric("op_daily", "H", cur),
        "daily_cum": store.metric("op_daily", "H", cum),
        "daily_prev": store.metric("op_daily", "H", prev),
        "daily_base": store.metric("op_daily", "H", base) if base else None,
        "first_cum": store.metric("op_first", "H", cum),
        "revisit_cum": (store.metric("op_total", "H", cum) or 0) - (store.metric("op_first", "H", cum) or 0)
        if store.metric("op_total", "H", cum) is not None else None,
        "first_rate": store.metric("first_rate", "H", cur),
        "first_rate_cum": store.metric("first_rate", "H", cum),
        "first_rate_prev": store.metric("first_rate", "H", prev),
        "first_rate_base": store.metric("first_rate", "H", base) if base else None,
        "target_daily": store.target(fy, "op_daily"),
        "target_annual": store.target(fy, "op_patients"),
    }
    # 初診・再診の目標比（総計の達成率と同じ考え方で 初診/再診 別も出す）
    s_c = store.op_sum("H", cum)
    s_p = store.op_sum("H", prev)
    if s_c and s_p:
        fc, fp = store.rules.op_first(s_c), store.rules.op_first(s_p)
        rc = store.rules.op_total(s_c) - fc
        rp = store.rules.op_total(s_p) - fp
        op_summary["first_vs_prev"] = safe_div(fc * 100.0, fp)
        op_summary["revisit_vs_prev"] = safe_div(rc * 100.0, rp)

    # ---- 患者動態 ----
    def move_block(key):
        s = store.ip_sum(key, cur)
        if not s:
            return None
        out = dict(s)
        out["handled"] = s["patient_days"] + s["discharges"]
        out["daily_census"] = store.metric("daily_census", key, cur)
        out["alos"] = store.metric("alos", key, cur)
        out["alos_cum"] = store.metric("alos", key, cum)
        out["death_rate"] = store.metric("death_rate", key, cur)
        return out

    move_wards = [(w.name, move_block(("w", w.id))) for w in wards]
    move_depts = [(d.name, move_block(("d", d.id))) for d in ip_depts]
    move_total = move_block("H")
    cross = []
    for d in ip_depts:
        cells = []
        for w in wards:
            c = store.ip.get(ym, {}).get((w.id, d.id))
            cells.append(c)
        cross.append((d.name, cells))

    # ---- 主要指標 ----
    kpi_names = ["occupancy", "bed_util", "daily_census", "admissions", "daily_admissions", "discharges",
                 "alos", "turnover", "death_rate", "op_total", "op_daily", "first_rate", "op_after",
                 "after_rate", "ambulance", "consult", "referral_rate", "reverse_rate", "io_ratio"]
    kpis = []
    for n in kpi_names:
        label, unit, nd, direction, _ = METRICS[n]
        v = store.metric(n, "H", cur)
        if v is None and n in ("referral_rate", "reverse_rate"):
            continue
        pm = store.metric(n, "H", [add_months(ym, -1)])
        py = store.metric(n, "H", [add_months(ym, -12)])
        vc = store.metric(n, "H", cum)
        vp = store.metric(n, "H", prev)
        kpis.append({
            "name": n, "label": label, "unit": unit, "nd": nd, "direction": direction,
            "value": v, "prev_month": pm, "prev_year": py, "cum": vc, "prev_cum": vp,
            "yoy": (v - py) if (v is not None and py is not None) else None,
            "cum_diff": (vc - vp) if (vc is not None and vp is not None) else None,
        })

    # ---- 独自指標 ----
    custom_rows = []
    for cm in store.custom_metrics:
        if not cm.active:
            continue
        refs = [(0, "病院全体")] if cm.scope == "hospital" else (
            [(d.id, d.name) for d in store.depts if d.active] if cm.scope == "dept"
            else [(w.id, w.name) for w in store.wards if w.active])
        for rid, rname in refs:
            v = store.custom_value(cm, rid, cur)
            vc = store.custom_value(cm, rid, cum)
            vp = store.custom_value(cm, rid, prev)
            py = store.custom_value(cm, rid, [add_months(ym, -12)])
            if v is None and vc is None:
                continue
            custom_rows.append({"metric": cm, "ref": rname, "value": v, "cum": vc, "prev_cum": vp,
                                "prev_year": py})

    return {
        "ym": ym, "fy": fy, "cum": cum, "prev": prev, "base": base,
        "baseline_fy": store.baseline_fy if base else None,
        "days": store.cover.get(ym, days_in(ym)), "month_days": days_in(ym), "partial": store.partial(ym),
        "cum_days": store.cal_days(cum), "n_months": len(cum),
        "hospital": store.s.get("hospital_name"), "title": store.s.get("report_title"),
        "basis": store.basis, "basis_label": store.rules.basis_label(), "rules": store.rules.describe(),
        "locked": store.locked(ym), "status": store.status(ym), "status_label": store.status_label(ym),
        "source": store.source.get(ym), "op_total_label": store.rules.op_total_label(),
        "death_in_dis": store.rules.death_in_dis,
        "has_newborn": any((c.get("newborn") or 0) for c in ward_cols),
        "has_ip": store.has_ip(ym), "has_op": store.has_op(ym),
        "wards": ward_cols, "dept_rows": dept_rows, "ip_total": total,
        "op_rows": op_rows, "op_total": op_total, "op_summary": op_summary,
        "move_wards": move_wards, "move_depts": move_depts, "move_total": move_total,
        "cross": cross, "cross_wards": [w.name for w in wards],
        "kpis": kpis, "custom_rows": custom_rows,
        "note": (store.minfo.get(ym).note if store.minfo.get(ym) else None),
        "footer": store.s.get("report_footer"),
    }


# ---------------------------------------------------------------------------
# 年報（年度の月別推移表）
# ---------------------------------------------------------------------------
ANNUAL_ROWS = ["occupancy", "bed_util", "daily_census", "admissions", "discharges", "alos", "death_rate",
               "op_total", "op_daily", "first_rate", "op_after", "ambulance", "referral_rate", "reverse_rate"]


def annual_report(store, fy):
    months = fy_months(fy, store.sm)
    prev_months = [add_months(m, -12) for m in months]
    avail = [m for m in months if m in store.ipm or m in store.opm]
    rows = []
    for n in ANNUAL_ROWS:
        label, unit, nd, _, _ = METRICS[n]
        vals = [store.metric(n, "H", [m]) for m in months]
        if all(v is None for v in vals):
            continue
        tot = store.metric(n, "H", avail) if avail else None
        ptot = store.metric(n, "H", [add_months(m, -12) for m in avail]) if avail else None
        rows.append({"name": n, "label": label, "unit": unit, "nd": nd, "vals": vals, "total": tot,
                     "prev_total": ptot})
    ward_rows = []
    for w in store.shown_wards(months):
        key = ("w", w.id)
        ward_rows.append({"name": w.name,
                          "occ": [store.metric("occupancy", key, [m]) for m in months],
                          "occ_total": store.metric("occupancy", key, avail) if avail else None,
                          "alos": [store.metric("alos", key, [m]) for m in months],
                          "alos_total": store.metric("alos", key, avail) if avail else None,
                          "target": store.target(fy, "occupancy", key)})
    dept_rows = []
    for d in store.depts:
        key = ("d", d.id)
        ip = [store.metric("admissions", key, [m]) for m in months]
        op = [store.metric("op_total", key, [m]) for m in months]
        if all(v is None for v in ip) and all(v is None for v in op):
            continue
        dept_rows.append({"name": d.name, "adm": ip, "op": op,
                          "adm_total": store.metric("admissions", key, avail) if avail else None,
                          "op_total": store.metric("op_total", key, avail) if avail else None,
                          "adm_prev": store.metric("admissions", key, [add_months(m, -12) for m in avail]) if avail else None,
                          "op_prev": store.metric("op_total", key, [add_months(m, -12) for m in avail]) if avail else None})
    return {"fy": fy, "months": months, "avail": avail, "rows": rows, "ward_rows": ward_rows,
            "dept_rows": dept_rows, "hospital": store.s.get("hospital_name"), "prev_months": prev_months,
            "status": store.fy_status(fy), "month_status": [(m, store.status(m), store.status_label(m)) for m in months
                                                             if m in store.ipm or m in store.opm]}
