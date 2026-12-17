# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""CSV 入出力（Excel で開けるよう UTF-8 BOM で出力、取込は UTF-8 / Shift_JIS 両対応）

種類
  dip 日報・入院（日付,病棟,診療科,在院数,…）   dnb 日報・新生児   dop 日報・外来
  ip  月報・入院（年月,病棟,診療科,在院患者延数,…） nb 月報・新生児     op  月報・外来
  mi  月情報（外来診療日数・備考）               cv  独自指標
"""
import csv
import io
import re

from .models import (
    db, Ward, Department, WardDept, MonthInfo, DayInfo, InpatientRecord, OutpatientRecord, MonthlyNewborn,
    DailyInpatient, DailyNewborn, DailyOutpatient, CustomMetric, CustomValue, OP_FIELDS,
)
from .util import ym_str, valid_ym, valid_date

# (key, 列名, 別名…)
MOVE_COLS = [("admissions", "入院", "新入院"), ("tin_dept", "転科(入)", "転入(入)"), ("tin_ward", "転棟(入)"),
             ("discharges", "退院"), ("deaths", "死亡", "うち死亡"), ("tout_dept", "転科(出)", "転入(出)"),
             ("tout_ward", "転棟(出)"), ("sameday", "同日入退院")]
DIP_COLS = [("census", "在院数", "在院患者数")] + MOVE_COLS
IP_COLS = [("patient_days", "在院患者延数", "在院患者数")] + MOVE_COLS + [("end_census", "月末在院数")]
NB_DAY_COLS = [("census", "新生児在院数", "在院数"), ("admissions", "新生児入院", "出生"), ("discharges", "新生児退院", "退院")]
NB_MON_COLS = [("days", "新生児延数", "延数"), ("admissions", "新生児入院", "出生"), ("discharges", "新生児退院", "退院"),
               ("end_census", "月末在院数")]
OP_COLS = [(k, lbl) for k, lbl in OP_FIELDS]

KINDS = {
    "dip": ("日報・入院（病棟×診療科）", ["日付", "病棟", "診療科"], DIP_COLS),
    "dnb": ("日報・新生児（病棟）", ["日付", "病棟"], NB_DAY_COLS),
    "dop": ("日報・外来（診療科）", ["日付", "診療科"], OP_COLS),
    "ip": ("月報・入院（病棟×診療科）", ["年月", "病棟", "診療科"], IP_COLS),
    "nb": ("月報・新生児（病棟）", ["年月", "病棟"], NB_MON_COLS),
    "op": ("月報・外来（診療科）", ["年月", "診療科"], OP_COLS),
    "mi": ("月情報（外来診療日数・備考）", ["年月"], [("outpatient_days", "外来診療日数"), ("note", "備考")]),
    "cv": ("独自指標", ["年月", "指標", "対象"], [("value", "値")]),
}


def decode_bytes(b):
    for enc in ("utf-8-sig", "cp932"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="replace")


def _z2h(s):
    return (s or "").strip().translate(str.maketrans("０１２３４５６７８９／－", "0123456789/-"))


def norm_ym(s):
    s = _z2h(s)
    m = re.match(r"^(\d{4})[-/年.](\d{1,2})", s) or re.match(r"^(\d{4})(\d{2})$", s)
    if not m:
        return None
    ym = ym_str(int(m.group(1)), int(m.group(2)))
    return ym if valid_ym(ym) else None


def norm_date(s):
    s = _z2h(s)
    m = re.match(r"^(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", s) or re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    if not m:
        return None
    d = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return d if valid_date(d) else None


def _int(v, none_ok=False):
    v = _z2h(v).replace(",", "")
    if v in ("", "-"):
        return None if none_ok else 0
    try:
        n = int(float(v))
    except (ValueError, OverflowError):
        raise ValueError(f"数値ではありません（{v}）")
    if n < 0:
        raise ValueError(f"負の値は入力できません（{v}）")
    return n


def _cell(v):
    """Excel で開いたときに数式として解釈されないようにする（CSV インジェクション対策）"""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def to_csv(rows, head):
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([_cell(c) for c in head])
    for r in rows:
        w.writerow([_cell(c) for c in r])
    return buf.getvalue().encode("utf-8")


def head_of(kind):
    _, keys, cols = KINDS[kind]
    return keys + [c[1] for c in cols]


# ---------------------------------------------------------------- export
def export(kind, a, b):
    """a〜b（kind が日報系なら日付、月報系なら年月）"""
    rows = []
    if kind == "dip":
        q = (DailyInpatient.select(DailyInpatient, Ward, Department).join(Ward).switch(DailyInpatient).join(Department)
             .where((DailyInpatient.date >= a) & (DailyInpatient.date <= b)).order_by(DailyInpatient.date, Ward.sort, Department.sort))
        rows = [[r.date, r.ward.name, r.dept.name] + [getattr(r, c[0]) for c in DIP_COLS] for r in q]
    elif kind == "dnb":
        q = (DailyNewborn.select(DailyNewborn, Ward).join(Ward).where((DailyNewborn.date >= a) & (DailyNewborn.date <= b))
             .order_by(DailyNewborn.date, Ward.sort))
        rows = [[r.date, r.ward.name] + [getattr(r, c[0]) for c in NB_DAY_COLS] for r in q]
    elif kind == "dop":
        q = (DailyOutpatient.select(DailyOutpatient, Department).join(Department)
             .where((DailyOutpatient.date >= a) & (DailyOutpatient.date <= b)).order_by(DailyOutpatient.date, Department.sort))
        rows = [[r.date, r.dept.name] + [getattr(r, c[0]) for c in OP_COLS] for r in q]
    elif kind == "ip":
        q = (InpatientRecord.select(InpatientRecord, Ward, Department).join(Ward).switch(InpatientRecord).join(Department)
             .where((InpatientRecord.ym >= a) & (InpatientRecord.ym <= b)).order_by(InpatientRecord.ym, Ward.sort, Department.sort))
        rows = [[r.ym, r.ward.name, r.dept.name] + ["" if getattr(r, c[0]) is None else getattr(r, c[0]) for c in IP_COLS] for r in q]
    elif kind == "nb":
        q = (MonthlyNewborn.select(MonthlyNewborn, Ward).join(Ward).where((MonthlyNewborn.ym >= a) & (MonthlyNewborn.ym <= b))
             .order_by(MonthlyNewborn.ym, Ward.sort))
        rows = [[r.ym, r.ward.name] + ["" if getattr(r, c[0]) is None else getattr(r, c[0]) for c in NB_MON_COLS] for r in q]
    elif kind == "op":
        q = (OutpatientRecord.select(OutpatientRecord, Department).join(Department)
             .where((OutpatientRecord.ym >= a) & (OutpatientRecord.ym <= b)).order_by(OutpatientRecord.ym, Department.sort))
        rows = [[r.ym, r.dept.name] + [getattr(r, c[0]) for c in OP_COLS] for r in q]
    elif kind == "mi":
        q = MonthInfo.select().where((MonthInfo.ym >= a) & (MonthInfo.ym <= b)).order_by(MonthInfo.ym)
        rows = [[m.ym, m.outpatient_days or "", m.note or ""] for m in q]
    elif kind == "cv":
        wards = {w.id: w.name for w in Ward.select()}
        depts = {d.id: d.name for d in Department.select()}
        q = (CustomValue.select(CustomValue, CustomMetric).join(CustomMetric)
             .where((CustomValue.ym >= a) & (CustomValue.ym <= b)).order_by(CustomValue.ym, CustomMetric.sort))
        for v in q:
            ref = "病院全体" if v.metric.scope == "hospital" else (
                depts.get(v.ref_id, "") if v.metric.scope == "dept" else wards.get(v.ref_id, ""))
            rows.append([v.ym, v.metric.name, ref, "" if v.value is None else v.value])
    return to_csv(rows, head_of(kind))


def template(kind, when):
    """取込用テンプレート（現在の病棟・診療科）"""
    wards = list(Ward.select().where(Ward.active).order_by(Ward.sort))
    depts = list(Department.select().where(Department.active).order_by(Department.sort))
    mapping = {}
    for wd in WardDept.select():
        mapping.setdefault(wd.ward_id, set()).add(wd.dept_id)
    rows = []
    _, keys, cols = KINDS[kind]
    if kind in ("dip", "ip"):
        for w in wards:
            for d in depts:
                if not d.has_inpatient or (mapping.get(w.id) and d.id not in mapping[w.id]):
                    continue
                rows.append([when, w.name, d.name] + [0] * len(cols))
    elif kind in ("dnb", "nb"):
        rows = [[when, w.name] + [0] * len(cols) for w in wards if w.has_newborn]
    elif kind in ("dop", "op"):
        rows = [[when, d.name] + [0] * len(cols) for d in depts if d.has_outpatient]
    return to_csv(rows, head_of(kind))


# ---------------------------------------------------------------- import
def _reader(text):
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return [], []
    return [c.strip() for c in rows[0]], rows[1:]


def _col(head, *names):
    for n in names:
        if n in head:
            return head.index(n)
    return None


def _vals(head, r, cols, none_keys=()):
    out = {}
    for c in cols:
        idx = _col(head, *c[1:], c[0])
        if idx is None:
            out[c[0]] = None if c[0] in none_keys else 0
        else:
            out[c[0]] = _int(r[idx], none_ok=c[0] in none_keys)
    return out


def import_csv(kind, data, auto_create=False, is_locked=None):
    """戻り値: dict(ok, skipped, errors, periods, created, dates)
    is_locked(period) が True の行はスキップ"""
    text = decode_bytes(data)
    head, rows = _reader(text)
    res = {"ok": 0, "skipped": 0, "errors": [], "periods": set(), "created": [], "dates": set()}
    if not head:
        res["errors"].append("空のファイルです")
        return res
    if kind not in KINDS:
        res["errors"].append("種類が不正です")
        return res
    alias = {"日付": "date", "年月": "ym"}
    need_cols = [k for k in KINDS[kind][1] if k not in head and alias.get(k) not in head]
    if kind == "cv" and "値" not in head:
        need_cols.append("値")
    if need_cols:
        res["errors"].append(f"必須の列がありません: {', '.join(need_cols)}（1行目は見出し行にしてください）")
        res["periods"] = []
        return res
    wards = {w.name: w for w in Ward.select()}
    depts = {d.name: d for d in Department.select()}

    def get_ward(name):
        w = wards.get(name)
        if w is None and auto_create and name:
            w = Ward.create(name=name, beds=0, sort=len(wards) + 1)
            wards[name] = w
            res["created"].append(f"病棟「{name}」")
        return w

    def get_dept(name, ip=True):
        d = depts.get(name)
        if d is None and auto_create and name:
            d = Department.create(name=name, has_inpatient=ip, has_outpatient=True, sort=len(depts) + 1)
            depts[name] = d
            res["created"].append(f"診療科「{name}」")
        return d

    daily = kind.startswith("d")
    with db.atomic():
        for ln, r in enumerate(rows, start=2):
            r = r + [""] * (len(head) - len(r))
            try:
                if daily:
                    period = norm_date(r[_col(head, "日付", "date")] if _col(head, "日付", "date") is not None else "")
                    if not period:
                        raise ValueError("日付が読めません")
                else:
                    period = norm_ym(r[_col(head, "年月", "ym")] if _col(head, "年月", "ym") is not None else "")
                    if not period:
                        raise ValueError("年月が読めません")
                if is_locked and is_locked(period):
                    res["skipped"] += 1
                    res["errors"].append(f"{ln}行目: {period} は確定済み（または修正中）のためスキップ")
                    continue
                if kind in ("dip", "ip"):
                    w = get_ward(r[_col(head, "病棟")].strip())
                    d = get_dept(r[_col(head, "診療科")].strip(), True)
                    if not w or not d:
                        raise ValueError(f"未登録の病棟/診療科（{r[_col(head, '病棟')]} / {r[_col(head, '診療科')]}）")
                    if kind == "dip":
                        vals = _vals(head, r, DIP_COLS)
                        (DailyInpatient.insert(date=period, ward=w, dept=d, **vals)
                         .on_conflict(conflict_target=[DailyInpatient.date, DailyInpatient.ward, DailyInpatient.dept],
                                      update=vals).execute())
                    else:
                        vals = _vals(head, r, IP_COLS, none_keys=("end_census",))
                        (InpatientRecord.insert(ym=period, ward=w, dept=d, **vals)
                         .on_conflict(conflict_target=[InpatientRecord.ym, InpatientRecord.ward, InpatientRecord.dept],
                                      update=vals).execute())
                    WardDept.get_or_create(ward=w, dept=d)
                elif kind in ("dnb", "nb"):
                    w = get_ward(r[_col(head, "病棟")].strip())
                    if not w:
                        raise ValueError(f"未登録の病棟（{r[_col(head, '病棟')]}）")
                    if kind == "dnb":
                        vals = _vals(head, r, NB_DAY_COLS)
                        (DailyNewborn.insert(date=period, ward=w, **vals)
                         .on_conflict(conflict_target=[DailyNewborn.date, DailyNewborn.ward], update=vals).execute())
                    else:
                        vals = _vals(head, r, NB_MON_COLS, none_keys=("end_census",))
                        (MonthlyNewborn.insert(ym=period, ward=w, **vals)
                         .on_conflict(conflict_target=[MonthlyNewborn.ym, MonthlyNewborn.ward], update=vals).execute())
                    if not w.has_newborn:
                        w.has_newborn = True
                        w.save()
                elif kind in ("dop", "op"):
                    d = get_dept(r[_col(head, "診療科")].strip(), False)
                    if not d:
                        raise ValueError(f"未登録の診療科（{r[_col(head, '診療科')]}）")
                    vals = _vals(head, r, OP_COLS)
                    if kind == "dop":
                        (DailyOutpatient.insert(date=period, dept=d, **vals)
                         .on_conflict(conflict_target=[DailyOutpatient.date, DailyOutpatient.dept], update=vals).execute())
                    else:
                        (OutpatientRecord.insert(ym=period, dept=d, **vals)
                         .on_conflict(conflict_target=[OutpatientRecord.ym, OutpatientRecord.dept], update=vals).execute())
                elif kind == "mi":
                    c = _col(head, "外来診療日数")
                    n = _col(head, "備考")
                    mi, _ = MonthInfo.get_or_create(ym=period)
                    mi.outpatient_days = _int(r[c], none_ok=True) if c is not None else mi.outpatient_days
                    if n is not None:
                        mi.note = r[n] or None
                    mi.save()
                elif kind == "cv":
                    name = r[_col(head, "指標")].strip()
                    cm = CustomMetric.get_or_none(CustomMetric.name == name)
                    if not cm:
                        raise ValueError(f"未登録の独自指標「{name}」")
                    tgt = r[_col(head, "対象")].strip()
                    ref = 0
                    if cm.scope == "dept":
                        ref = depts[tgt].id if tgt in depts else None
                    elif cm.scope == "ward":
                        ref = wards[tgt].id if tgt in wards else None
                    if ref is None:
                        raise ValueError(f"対象「{tgt}」が見つかりません")
                    raw = r[_col(head, "値")].strip().replace(",", "")
                    val = float(raw) if raw else None
                    (CustomValue.insert(ym=period, metric=cm, ref_id=ref, value=val)
                     .on_conflict(conflict_target=[CustomValue.ym, CustomValue.metric, CustomValue.ref_id],
                                  update={CustomValue.value: val}).execute())
                res["ok"] += 1
                res["periods"].add(period)
            except Exception as e:  # noqa
                res["errors"].append(f"{ln}行目: {e}")
        if daily:
            for d in res["periods"]:
                di, _ = DayInfo.get_or_create(date=d)
                di.entered = True
                di.save()
    res["periods"] = sorted(res["periods"])
    return res
