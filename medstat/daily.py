# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""日報（日次）まわり：前日在院の繰越、在院数の自動計算、日報データ作成、未入力日、入力チェック"""
from collections import defaultdict

from .calc import EFF_KEYS
from .models import db, DayInfo, DailyInpatient, DailyNewborn, DailyOutpatient, DIP_KEYS, OP_KEYS
from .util import (
    add_days, add_months, date_range, days_in, fy_of, fy_months, holiday_name, date_label, safe_div, today_str,
    month_dates,
)


# ---------------------------------------------------------------- 読み込み
def load_days(dates):
    """{date: {(w,d): rec}}, {date: {w: rec}}, {date: {d: rec}}"""
    ip, nb, op = defaultdict(dict), defaultdict(dict), defaultdict(dict)
    if not dates:
        return ip, nb, op
    lo, hi = min(dates), max(dates)
    for r in DailyInpatient.select().where((DailyInpatient.date >= lo) & (DailyInpatient.date <= hi)).dicts():
        ip[r["date"]][(r["ward"], r["dept"])] = {k: r[k] or 0 for k in DIP_KEYS}
    for r in DailyNewborn.select().where((DailyNewborn.date >= lo) & (DailyNewborn.date <= hi)).dicts():
        nb[r["date"]][r["ward"]] = {"census": r["census"] or 0, "admissions": r["admissions"] or 0,
                                    "discharges": r["discharges"] or 0}
    for r in DailyOutpatient.select().where((DailyOutpatient.date >= lo) & (DailyOutpatient.date <= hi)).dicts():
        op[r["date"]][r["dept"]] = {k: r[k] or 0 for k in OP_KEYS}
    return ip, nb, op


def prev_state(store, date):
    """date の前日の在院数（繰越元）。
    戻り値: ({(w,d): n}, {w: 新生児n}, 説明)
    修正運用モード monthly で月初の場合は、前月の「月報（修正後）の月末在院数」を繰越元にする。"""
    prev = add_days(date, -1)
    pym = prev[:7]
    if date[8:] == "01" and store.source.get(pym) == "monthly":
        ip, nb = store.end_census(pym)
        if ip or nb:
            return ip, nb, f"前月（{int(pym[5:])}月）月報の月末在院数"
    ip, nb, _ = load_days([prev])
    if ip.get(prev) or nb.get(prev):
        return ({k: v["census"] for k, v in ip[prev].items()}, {k: v["census"] for k, v in nb[prev].items()},
                "前日の日報")
    if store.source.get(pym) == "monthly":
        ip, nb = store.end_census(pym)
        if ip or nb:
            return ip, nb, f"前月（{int(pym[5:])}月）月報の月末在院数"
    return {}, {}, None


def recalc_census_forward(store, start, stop=None):
    """自動計算モード：start 以降の在院数を 前日在院＋入−出 で再計算（データのある連続した日・未ロック日のみ）"""
    rules = store.rules
    if rules.census_input != "auto":
        return 0
    stop = stop or add_days(today_str(), 1)
    cur = start
    n = 0
    prev_ip, prev_nb, src = prev_state(store, cur)
    if src is None:
        # 繰越元が無い日（運用開始日）は入力された在院数を起点にする
        ip, nb, _ = load_days([cur])
        prev_ip = {k: v["census"] for k, v in ip.get(cur, {}).items()}
        prev_nb = {k: v["census"] for k, v in nb.get(cur, {}).items()}
        cur = add_days(cur, 1)
    while cur <= stop:
        if store.daily_locked(cur):
            break
        if cur[8:] == "01" and cur != start:
            # 月をまたぐ場合は採用層のルールに従う（月報層が採用されている月は再計算しない）
            p_ip, p_nb, src = prev_state(store, cur)
            if src and src.startswith("前月"):
                prev_ip, prev_nb = p_ip, p_nb
        ip, nb, _ = load_days([cur])
        if not ip.get(cur) and not nb.get(cur):
            break
        rows = ip.get(cur, {})
        with db.atomic():
            for key in set(rows) | {k for k, v in prev_ip.items() if v}:
                r = rows.get(key) or dict.fromkeys(DIP_KEYS, 0)
                c = max(0, rules.calc_census(prev_ip.get(key, 0), r))
                if key not in rows:
                    DailyInpatient.create(date=cur, ward=key[0], dept=key[1], census=c)
                elif r["census"] != c:
                    DailyInpatient.update(census=c).where((DailyInpatient.date == cur) & (DailyInpatient.ward == key[0])
                                                          & (DailyInpatient.dept == key[1])).execute()
                rows[key] = dict(r, census=c)
            nrows = nb.get(cur, {})
            for w in set(nrows) | {k for k, v in prev_nb.items() if v}:
                r = nrows.get(w) or {"census": 0, "admissions": 0, "discharges": 0}
                c = max(0, (prev_nb.get(w, 0) or 0) + r["admissions"] - r["discharges"])
                if w not in nrows:
                    DailyNewborn.create(date=cur, ward=w, census=c)
                elif r["census"] != c:
                    DailyNewborn.update(census=c).where((DailyNewborn.date == cur) & (DailyNewborn.ward == w)).execute()
                nrows[w] = dict(r, census=c)
        prev_ip = {k: v["census"] for k, v in rows.items()}
        prev_nb = {k: v["census"] for k, v in nrows.items()}
        cur = add_days(cur, 1)
        n += 1
    return n


# ---------------------------------------------------------------- 未入力日
def daily_start(store):
    s = (store.s.get("daily_start") or "").strip()
    if s:
        return s
    entered = sorted(d for d, di in store.dayinfo.items() if di.entered)
    return entered[0] if entered else None


def missing_days(store, until=None, limit=60):
    start = daily_start(store)
    until = until or today_str()
    if not start or start > until:
        return []
    out = []
    for d in date_range(start, until):
        di = store.dayinfo.get(d)
        if (di is None or not di.entered) and not store.daily_locked(d):
            out.append(d)
            if len(out) >= limit:
                break
    return out


def suggest_range(store, max_days=14):
    miss = missing_days(store)
    today = today_str()
    if miss:
        a = miss[0]
        b = a
        for d in miss[1:max_days]:
            if d == add_days(b, 1):
                b = d
            else:
                break
        return a, b
    return today, today


# ---------------------------------------------------------------- 日報データ
def _eff_sum(store, cells, nbs):
    """生データ（日単位または期間合計）にルールを適用して病棟/診療科/全体に集計"""
    eff = {}
    for k, r in cells.items():
        raw = dict(r)
        raw["patient_days"] = raw.pop("census", raw.get("patient_days", 0))
        eff[k] = store._eff(raw)
    for w, nb in nbs.items():
        store._apply_newborn(eff, w, {"days": nb.get("census", nb.get("days", 0)), "admissions": nb["admissions"],
                                      "discharges": nb["discharges"]})
    agg = defaultdict(lambda: dict.fromkeys(EFF_KEYS, 0))
    for (w, d), v in eff.items():
        for k in EFF_KEYS:
            agg["H"][k] += v[k]
            agg[("w", w)][k] += v[k]
            agg[("d", d)][k] += v[k]
    return agg


def _period_raw(dates):
    """期間の生データ合計（在院数は延べ）"""
    ip, nb, op = load_days(dates)
    cells, nbs, ops = defaultdict(lambda: dict.fromkeys(DIP_KEYS, 0)), \
        defaultdict(lambda: {"census": 0, "admissions": 0, "discharges": 0}), defaultdict(lambda: dict.fromkeys(OP_KEYS, 0))
    ip_dates, op_dates = set(), set()
    for d in dates:
        for k, r in ip.get(d, {}).items():
            ip_dates.add(d)
            for f in DIP_KEYS:
                cells[k][f] += r[f]
        for w, r in nb.get(d, {}).items():
            for f in ("census", "admissions", "discharges"):
                nbs[w][f] += r[f]
        for dp, r in op.get(d, {}).items():
            op_dates.add(d)
            for f in OP_KEYS:
                ops[dp][f] += r[f]
    return cells, nbs, ops, ip_dates, op_dates


def day_report(store, date):
    rules = store.rules
    ym = date[:7]
    fy = fy_of(ym, store.sm)
    ip, nb, op = load_days([date])
    cells, nbs, ops = ip.get(date, {}), nb.get(date, {}), op.get(date, {})
    prev_ip, prev_nb, prev_src = prev_state(store, date)
    today = _eff_sum(store, cells, nbs)
    prev_agg = defaultdict(int)
    for (w, d), c in prev_ip.items():
        prev_agg["H"] += c or 0
        prev_agg[("w", w)] += c or 0
        prev_agg[("d", d)] += c or 0
    mtd_dates = [d for d in month_dates(ym) if d <= date]
    m_cells, m_nbs, m_ops, m_ip_dates, m_op_dates = _period_raw(mtd_dates)
    mtd = _eff_sum(store, m_cells, m_nbs)
    n_ip_days = max(len(m_ip_dates), 1)
    clinic_mtd = sum(1 for d in mtd_dates if store.clinic_day(d) and (d in m_op_dates or
                                                                         (store.dayinfo.get(d) and store.dayinfo[d].entered)))
    prior = [m for m in fy_months(fy, store.sm) if m < ym]

    def block(key, beds):
        t = today.get(key)
        m = mtd.get(key)
        if t is None and m is None:
            return None
        t = t or dict.fromkeys(EFF_KEYS, 0)
        m = m or dict.fromkeys(EFF_KEYS, 0)
        fin, fout = store.flow(key, m)
        census_bed = t["patient_days"] + t["bed_extra"]
        # 年度累計（前月までは採用層、当月は日報）
        s_prior = store.ip_sum(key, prior)
        num = store.occ_num(m) + (store.occ_num(s_prior) if s_prior else 0)
        den = beds * len(m_ip_dates) + (store.bed_days(key, prior) if s_prior else 0)
        return {
            "beds": beds, "prev": prev_agg.get(key, 0) if prev_src else None,
            "admissions": t["admissions"], "tin_dept": t["tin_dept"], "tin_ward": t["tin_ward"],
            "discharges": t["discharges"], "deaths": t["deaths"], "tout_dept": t["tout_dept"], "tout_ward": t["tout_ward"],
            "sameday": t["sameday"], "census": t["patient_days"], "nb_census": t["nb_days"],
            "vacant": (beds - census_bed) if beds else None,
            "occ_day": safe_div(store.occ_num(t) * 100.0, beds),
            "mtd_days": m["patient_days"], "mtd_adm": m["admissions"], "mtd_dis": m["discharges"],
            "mtd_deaths": m["deaths"], "mtd_avg": safe_div(m["patient_days"], n_ip_days),
            "mtd_occ": safe_div(store.occ_num(m) * 100.0, beds * len(m_ip_dates)),
            "mtd_alos": safe_div(m["patient_days"], (fin + fout) / 2.0),
            "fy_occ": safe_div(num * 100.0, den),
            "target": store.target(fy, "occupancy", key),
            "prev_year_avg": store.metric("daily_census", key, [add_months(ym, -12)]),
        }

    wards = []
    for w in store.wards:
        if not w.active and ("w", w.id) not in today:
            continue
        b = block(("w", w.id), store.beds("ward", w.id, ym))
        if b:
            b["name"], b["type"], b["has_newborn"] = w.name, w.ward_type, w.has_newborn
            wards.append(b)
    depts = []
    for d in store.depts:
        if not d.has_inpatient and ("d", d.id) not in today:
            continue
        b = block(("d", d.id), store.beds("dept", d.id, ym))
        if b:
            b["name"] = d.name
            depts.append(b)
    total = block("H", store.hospital_beds(ym)) or {}

    # 外来
    op_rows = []
    tot = dict.fromkeys(OP_KEYS, 0)
    for d in store.depts:
        if not d.has_outpatient and d.id not in ops:
            continue
        r = ops.get(d.id)
        mr = m_ops.get(d.id)
        if r is None and mr is None and not d.active:
            continue
        r = r or dict.fromkeys(OP_KEYS, 0)
        for k in OP_KEYS:
            tot[k] += r[k]
        mt = rules.op_total(mr) if mr else 0
        op_rows.append({"name": d.name, **r, "in_total": r["first_in"] + r["revisit_in"],
                        "out_total": r["first_out"] + r["revisit_out"], "total": rules.op_total(r),
                        "mtd": mt, "mtd_daily": safe_div(mt, clinic_mtd)})
    m_tot = dict.fromkeys(OP_KEYS, 0)
    for r in m_ops.values():
        for k in OP_KEYS:
            m_tot[k] += r[k]
    op_total = {"name": "計", **tot, "in_total": tot["first_in"] + tot["revisit_in"],
                "out_total": tot["first_out"] + tot["revisit_out"], "total": rules.op_total(tot),
                "mtd": rules.op_total(m_tot), "mtd_daily": safe_div(rules.op_total(m_tot), clinic_mtd)}
    di = store.dayinfo.get(date)
    return {
        "date": date, "label": date_label(date), "holiday": holiday_name(date), "clinic": store.clinic_day(date),
        "entered": bool(di and di.entered), "note": di.note if di else None, "ym": ym, "fy": fy,
        "month_status": store.status_label(ym), "prev_src": prev_src,
        "wards": wards, "depts": depts, "total": total,
        "newborn": [w for w in wards if w["has_newborn"] or w["nb_census"]],
        "op_rows": op_rows, "op_total": op_total, "clinic_mtd": clinic_mtd, "ip_days_mtd": len(m_ip_dates),
        "op_prev_year_daily": store.metric("op_daily", "H", [add_months(ym, -12)]),
        "op_target_daily": store.target(fy, "op_daily"),
        "op_target_month": store.op_target_month(ym),
        "mtd_ambulance": m_tot["ambulance"],
        "hospital": store.s.get("hospital_name"), "rules": rules,
        "death_in_dis": rules.death_in_dis,
        "checks": validate_day(store, date, cells, nbs, prev_ip, prev_nb, prev_src),
        "series": month_series(store, date),
    }


def month_series(store, date):
    """日報グラフ用：当月1日〜date の日別系列（月末までの枠を持つ）"""
    rules = store.rules
    ym = date[:7]
    fy = fy_of(ym, store.sm)
    dates = month_dates(ym)
    upto = [d for d in dates if d <= date]
    ip, nb, op = load_days(upto)
    census, bed_census, adm, dis, opv, clinic = [], [], [], [], [], []
    for d in dates:
        clinic.append(store.clinic_day(d))
        if d > date or (d not in ip and d not in op):
            census.append(None)
            bed_census.append(None)
            adm.append(None)
            dis.append(None)
            opv.append(None)
            continue
        agg = _eff_sum(store, ip.get(d, {}), nb.get(d, {})).get("H")
        if agg:
            census.append(agg["patient_days"])
            bed_census.append(agg["patient_days"] + agg["bed_extra"])
            adm.append(agg["admissions"])
            dis.append(agg["discharges"])
        else:
            census.append(None)
            bed_census.append(None)
            adm.append(None)
            dis.append(None)
        if d in op:
            tot = dict.fromkeys(OP_KEYS, 0)
            for r in op[d].values():
                for k in OP_KEYS:
                    tot[k] += r[k]
            opv.append(rules.op_total(tot))
        else:
            opv.append(None)
    beds = store.hospital_beds(ym)
    occ_t = store.target(fy, "occupancy")
    op_t = store.target(fy, "op_daily")
    if op_t is None:
        mt = store.op_target_month(ym)
        cd = store.clinic_days_in(ym)
        op_t = (mt / cd) if (mt and cd) else None
    vals = [v for v in opv if v is not None]
    cvals = [opv[i] for i in range(len(dates)) if opv[i] is not None and clinic[i]]
    return {
        "labels": [int(d[8:]) for d in dates], "dates": dates, "census": census, "bed_census": bed_census,
        "admissions": adm, "discharges": dis, "op": opv, "clinic": clinic, "beds": beds,
        "prev_year_avg": store.metric("daily_census", "H", [add_months(ym, -12)]),
        "target_census": (beds * occ_t / 100.0) if occ_t else None, "occ_target": occ_t,
        "op_target_daily": op_t, "op_avg": (sum(cvals) / len(cvals)) if cvals else None,
        "op_prev_year_daily": store.metric("op_daily", "H", [add_months(ym, -12)]),
        "has_op": bool(vals), "index": dates.index(date),
    }


# ---------------------------------------------------------------- 入力チェック
def validate_day(store, date, cells, nbs, prev_ip, prev_nb, prev_src):
    rules = store.rules
    msgs = []
    if not cells:
        return [("warn", "入院データがありません")]
    tw_in = sum(r["tin_ward"] for r in cells.values())
    tw_out = sum(r["tout_ward"] for r in cells.values())
    td_in = sum(r["tin_dept"] for r in cells.values())
    td_out = sum(r["tout_dept"] for r in cells.values())
    if tw_in != tw_out:
        msgs.append(("warn", f"転棟の入 {tw_in} と出 {tw_out} が一致しません"))
    if td_in != td_out:
        msgs.append(("warn", f"転科の入 {td_in} と出 {td_out} が一致しません"))
    names = lambda k: f"{store.ward_by_id[k[0]].name}／{store.dept_by_id[k[1]].name}" \
        if k[0] in store.ward_by_id and k[1] in store.dept_by_id else str(k)
    for k, r in cells.items():
        if rules.death_in_dis and r["deaths"] > r["discharges"]:
            msgs.append(("error", f"{names(k)}: 死亡 {r['deaths']} が退院 {r['discharges']} を超えています"))
        if r["sameday"] > min(r["admissions"], rules.total_discharges(r)):
            msgs.append(("warn", f"{names(k)}: 同日入退院 {r['sameday']} が入院・退院数を超えています"))
        if prev_src:
            calc = rules.calc_census(prev_ip.get(k, 0), r)
            if calc != r["census"]:
                msgs.append(("warn", f"{names(k)}: 在院数 {r['census']} が計算値 {calc}（前日{prev_ip.get(k, 0)}＋入−出）と違います"))
            if calc < 0:
                msgs.append(("error", f"{names(k)}: 出が前日在院より多く、在院数がマイナスになります"))
    for k, c in prev_ip.items():
        if c and k not in cells:
            msgs.append(("warn", f"{names(k)}: 前日在院 {c} がありますが当日の行がありません"))
    ym = date[:7]
    for w in store.wards:
        c = sum(r["census"] for (wid, _), r in cells.items() if wid == w.id)
        extra = nbs.get(w.id, {}).get("census", 0) if (rules.nb_bed or rules.nb_inpatient) else 0
        beds = store.beds("ward", w.id, ym)
        if beds and c + extra > beds:
            msgs.append(("warn", f"{w.name}: 在院 {c + extra} が病床数 {beds} を超えています"))
    return msgs
