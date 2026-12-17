# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""月次締め・確定公開・年報確定

修正運用モード
  monthly（月報で修正）: 日報入力中(open) → 月次締め：日報合計から月報層を作成(draft) → レセ等で修正 → 確定公開(published)
                         確定した月報の値（月末在院数を含む）が、翌月日報の繰越・累計の基準になる。
  daily  （日報が正）  : 日報入力中(open) → 確定(published)。修正は日報を直す。月報＝常に日報合計。
"""
import datetime

from .models import (
    db, MonthInfo, FYInfo, InpatientRecord, OutpatientRecord, MonthlyNewborn, IP_KEYS, OP_KEYS, audit,
)
from .util import fy_months, fy_of

DIFF_FIELDS = [("patient_days", "在院患者延数"), ("admissions", "新入院"), ("discharges", "退院"), ("deaths", "死亡"),
               ("tin_ward", "転棟(入)"), ("tout_ward", "転棟(出)"), ("tin_dept", "転科(入)"), ("tout_dept", "転科(出)"),
               ("sameday", "同日入退院"), ("end_census", "月末在院数")]


def _mi(ym):
    mi, _ = MonthInfo.get_or_create(ym=ym)
    return mi


def build_monthly_from_daily(store, ym):
    """日報合計で月報層を作り直す（修正はリセットされる）"""
    with db.atomic():
        InpatientRecord.delete().where(InpatientRecord.ym == ym).execute()
        OutpatientRecord.delete().where(OutpatientRecord.ym == ym).execute()
        MonthlyNewborn.delete().where(MonthlyNewborn.ym == ym).execute()
        for (w, d), v in store.dip.get(ym, {}).items():
            InpatientRecord.create(ym=ym, ward=w, dept=d, **{k: v.get(k) for k in IP_KEYS})
        for w, v in store.dnb.get(ym, {}).items():
            MonthlyNewborn.create(ym=ym, ward=w, days=v["days"], admissions=v["admissions"],
                                  discharges=v["discharges"], end_census=v.get("end_census"))
        for d, v in store.dop.get(ym, {}).items():
            OutpatientRecord.create(ym=ym, dept=d, **{k: v[k] for k in OP_KEYS})
        mi = _mi(ym)
        dates = store.dop_dates.get(ym, set()) | {x for x, di in store.dayinfo.items() if x[:7] == ym and di.entered}
        mi.outpatient_days = store.clinic_days_in(ym, sorted(dates)) if dates else None
        mi.save()


def missing_in_month(store, ym):
    from .util import month_dates
    return [d for d in month_dates(ym) if not (store.dayinfo.get(d) and store.dayinfo[d].entered)]


def close_month(store, ym, user, force=False):
    if store.mode != "monthly":
        raise ValueError("「日報を常に正」モードでは月次締めは不要です（確定のみ）")
    if not store.dip.get(ym) and not store.dop.get(ym):
        raise ValueError("この月の日報がありません")
    miss = missing_in_month(store, ym)
    if miss and not force:
        raise ValueError(f"日報が未入力の日が {len(miss)}日 あります（{miss[0][5:]} ほか）。すべて入力してから締めてください")
    build_monthly_from_daily(store, ym)
    mi = _mi(ym)
    mi.status = "draft"
    mi.updated_at = datetime.datetime.now()
    mi.save()
    audit(user, "month_close", ym)


def discard_corrections(store, ym, user):
    """修正中の月報を破棄して日報入力に戻す（日報がある月のみ）"""
    if not store.dip.get(ym) and not store.dop.get(ym):
        raise ValueError("日報の無い月は破棄できません（月報が唯一のデータです）")
    with db.atomic():
        InpatientRecord.delete().where(InpatientRecord.ym == ym).execute()
        OutpatientRecord.delete().where(OutpatientRecord.ym == ym).execute()
        MonthlyNewborn.delete().where(MonthlyNewborn.ym == ym).execute()
        mi = _mi(ym)
        mi.status = "open"
        mi.save()
    audit(user, "month_discard", ym)


def publish_month(store, ym, user, force=False):
    mi = _mi(ym)
    if (store.dip.get(ym) or store.dop.get(ym)) and not force:
        miss = missing_in_month(store, ym)
        if miss:
            raise ValueError(f"日報が未入力の日が {len(miss)}日 あります（{miss[0][5:]} ほか）")
    if store.mode == "monthly" and mi.status == "open" and (store.dip.get(ym) or store.dop.get(ym)):
        # 締めずに確定した場合は日報合計をそのまま月報にする
        build_monthly_from_daily(store, ym)
        mi = _mi(ym)
    mi.status = "published"
    mi.published_at = datetime.datetime.now()
    mi.published_by = user
    mi.save()
    audit(user, "month_publish", ym)


def unpublish_month(store, ym, user):
    if store.fy_status(fy_of(ym, store.sm)) == "published":
        raise ValueError("年報が確定済みです。先に年報の確定を解除してください")
    mi = _mi(ym)
    has_m = InpatientRecord.select().where(InpatientRecord.ym == ym).exists() or \
        OutpatientRecord.select().where(OutpatientRecord.ym == ym).exists()
    mi.status = "draft" if (store.mode == "monthly" and has_m) else "open"
    mi.save()
    audit(user, "month_unpublish", ym)


def month_diff(store, ym):
    """日報合計 と 月報（修正値）の差。[(区分, 項目, 日報, 月報, 差)]"""
    d, m = store.dip.get(ym, {}), store.mip.get(ym, {})
    if not d or not m:
        return []
    rows = []
    keys = [("H", "病院全体")] + [(("w", w.id), w.name) for w in store.wards]
    for key, label in keys:
        for f, fl in DIFF_FIELDS:
            def tot(src):
                vals = [v.get(f) for (w, dd), v in src.items() if key == "H" or w == key[1]]
                vals = [x for x in vals if x is not None]
                return sum(vals) if vals else None
            a, b = tot(d), tot(m)
            if a is None and b is None:
                continue
            if a != b:
                rows.append((label, fl, a, b, (b or 0) - (a or 0)))
    dop, mop = store.dop.get(ym, {}), store.mop.get(ym, {})
    if dop and mop:
        for f, fl in [("first_in", "外来 時間内初診"), ("revisit_in", "外来 時間内再診"), ("first_out", "外来 時間外初診"),
                      ("revisit_out", "外来 時間外再診"), ("ambulance", "救急車")]:
            a = sum(v[f] for v in dop.values())
            b = sum(v[f] for v in mop.values())
            if a != b:
                rows.append(("病院全体", fl, a, b, b - a))
    return rows


def publish_fy(store, fy, user):
    months = fy_months(fy, store.sm)
    no_data = [m for m in months if m not in store.ipm and m not in store.opm]
    if no_data:
        raise ValueError("データのない月があります: " + "、".join(f"{int(m[5:])}月" for m in no_data))
    not_pub = [m for m in months if store.status(m) != "published"]
    if not_pub:
        raise ValueError("未確定の月があります: " + "、".join(f"{int(m[5:])}月" for m in not_pub))
    f, _ = FYInfo.get_or_create(fy=fy)
    f.status = "published"
    f.published_at = datetime.datetime.now()
    f.published_by = user
    f.save()
    audit(user, "fy_publish", fy)


def unpublish_fy(store, fy, user):
    f, _ = FYInfo.get_or_create(fy=fy)
    f.status = "open"
    f.save()
    audit(user, "fy_unpublish", fy)
