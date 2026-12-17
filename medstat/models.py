# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""データモデル（Peewee / SQLite）

データは2層:
  日報層  Daily*      … 毎日入力する値（日報の正本）
  月報層  Inpatient/OutpatientRecord, MonthlyNewborn
          … 月次締めで日報合計から作成し、レセ等で修正して確定公開する値
          （過去データ移行・CSV月次取込もこの層に入る）
どちらの層を月報・年報に採用するかは「修正運用モード」と月のステータスで決まる（calc.Store 参照）。
"""
import datetime
import json
import secrets

from peewee import (
    SqliteDatabase, Model, CharField, IntegerField, FloatField, BooleanField,
    TextField, DateTimeField, ForeignKeyField,
)

db = SqliteDatabase(None, pragmas={"journal_mode": "wal", "foreign_keys": 1, "busy_timeout": 5000})


class Base(Model):
    class Meta:
        database = db


class Setting(Base):
    key = CharField(primary_key=True)
    value = TextField(null=True)


WARD_TYPES = ["一般", "地域包括ケア", "回復期リハ", "療養", "緩和ケア", "精神", "ICU/HCU", "産科・周産期", "その他"]


class Ward(Base):
    name = CharField()
    beds = IntegerField(default=0)            # 基本病床数（変更履歴が無い月はこの値）
    ward_type = CharField(default="一般")
    has_newborn = BooleanField(default=False)  # 新生児の入力欄を出す
    sort = IntegerField(default=0)
    active = BooleanField(default=True)
    note = TextField(null=True)


class Department(Base):
    name = CharField()
    beds = IntegerField(default=0)            # 配分病床数（診療科別稼働率の分母）
    has_inpatient = BooleanField(default=True)
    has_outpatient = BooleanField(default=True)
    sort = IntegerField(default=0)
    active = BooleanField(default=True)


class WardDept(Base):
    """病棟ごとの受入診療科（入力グリッドに出す組み合わせ）"""
    ward = ForeignKeyField(Ward, on_delete="CASCADE")
    dept = ForeignKeyField(Department, on_delete="CASCADE")

    class Meta:
        indexes = ((("ward", "dept"), True),)


class BedHistory(Base):
    """病床数の変更履歴。effective_from の月から beds を適用"""
    kind = CharField()            # 'ward' | 'dept'
    ref_id = IntegerField()
    effective_from = CharField(max_length=7)
    beds = IntegerField()
    note = CharField(null=True)


MONTH_STATUS = {"open": "日報集計（速報）", "draft": "月報修正中", "published": "確定公開"}


class MonthInfo(Base):
    ym = CharField(primary_key=True, max_length=7)
    outpatient_days = IntegerField(null=True)   # 外来診療日数（月報層。日報層は DayInfo から数える）
    status = CharField(default="open")          # open | draft | published
    locked = BooleanField(default=False)        # 旧版互換（未使用）
    note = TextField(null=True)
    published_at = DateTimeField(null=True)
    published_by = CharField(null=True)
    updated_at = DateTimeField(default=datetime.datetime.now)


class FYInfo(Base):
    fy = IntegerField(primary_key=True)
    status = CharField(default="open")          # open | published
    note = TextField(null=True)
    published_at = DateTimeField(null=True)
    published_by = CharField(null=True)


class DayInfo(Base):
    date = CharField(primary_key=True, max_length=10)
    clinic_day = BooleanField(null=True)        # None=曜日・祝日・休診日設定から自動判定
    entered = BooleanField(default=False)       # 日報入力済み
    note = TextField(null=True)
    updated_by = CharField(null=True)
    updated_at = DateTimeField(default=datetime.datetime.now)


# ---------------------------------------------------------------- 日報層
DIP_KEYS = ["census", "admissions", "tin_dept", "tin_ward", "discharges", "deaths", "tout_dept", "tout_ward", "sameday"]


class DailyInpatient(Base):
    date = CharField(max_length=10, index=True)
    ward = ForeignKeyField(Ward, on_delete="CASCADE")
    dept = ForeignKeyField(Department, on_delete="CASCADE")
    census = IntegerField(default=0)        # 24時現在の在院患者数
    admissions = IntegerField(default=0)
    tin_dept = IntegerField(default=0)
    tin_ward = IntegerField(default=0)
    discharges = IntegerField(default=0)
    deaths = IntegerField(default=0)
    tout_dept = IntegerField(default=0)
    tout_ward = IntegerField(default=0)
    sameday = IntegerField(default=0)       # 同日入退院（入院・退院の内数）

    class Meta:
        indexes = ((("date", "ward", "dept"), True),)


class DailyNewborn(Base):
    date = CharField(max_length=10, index=True)
    ward = ForeignKeyField(Ward, on_delete="CASCADE")
    census = IntegerField(default=0)
    admissions = IntegerField(default=0)    # 出生・入院
    discharges = IntegerField(default=0)

    class Meta:
        indexes = ((("date", "ward"), True),)


class DailyOutpatient(Base):
    date = CharField(max_length=10, index=True)
    dept = ForeignKeyField(Department, on_delete="CASCADE")
    first_in = IntegerField(default=0)
    revisit_in = IntegerField(default=0)
    first_out = IntegerField(default=0)
    revisit_out = IntegerField(default=0)
    ambulance = IntegerField(default=0)
    inpatient_consult = IntegerField(default=0)
    referral = IntegerField(default=0)
    reverse_referral = IntegerField(default=0)

    class Meta:
        indexes = ((("date", "dept"), True),)


# ---------------------------------------------------------------- 月報層
IP_KEYS = ["patient_days", "admissions", "tin_dept", "tin_ward", "discharges", "deaths", "tout_dept", "tout_ward",
           "sameday", "end_census"]


class InpatientRecord(Base):
    ym = CharField(max_length=7, index=True)
    ward = ForeignKeyField(Ward, on_delete="CASCADE")
    dept = ForeignKeyField(Department, on_delete="CASCADE")
    patient_days = IntegerField(default=0)
    admissions = IntegerField(default=0)
    tin_dept = IntegerField(default=0)
    tin_ward = IntegerField(default=0)
    discharges = IntegerField(default=0)
    deaths = IntegerField(default=0)
    tout_dept = IntegerField(default=0)
    tout_ward = IntegerField(default=0)
    sameday = IntegerField(default=0)
    end_census = IntegerField(null=True)    # 月末在院数（翌月日報の繰越元）
    newborn = IntegerField(default=0)       # 旧版互換（未使用）

    class Meta:
        indexes = ((("ym", "ward", "dept"), True),)


class MonthlyNewborn(Base):
    ym = CharField(max_length=7, index=True)
    ward = ForeignKeyField(Ward, on_delete="CASCADE")
    days = IntegerField(default=0)
    admissions = IntegerField(default=0)
    discharges = IntegerField(default=0)
    end_census = IntegerField(null=True)

    class Meta:
        indexes = ((("ym", "ward"), True),)


OP_FIELDS = [
    ("first_in", "時間内初診"),
    ("revisit_in", "時間内再診"),
    ("first_out", "時間外初診"),
    ("revisit_out", "時間外再診"),
    ("ambulance", "救急車来院"),
    ("inpatient_consult", "入院中他科受診"),
    ("referral", "紹介患者"),
    ("reverse_referral", "逆紹介患者"),
]
OP_KEYS = [f for f, _ in OP_FIELDS]


class OutpatientRecord(Base):
    ym = CharField(max_length=7, index=True)
    dept = ForeignKeyField(Department, on_delete="CASCADE")
    first_in = IntegerField(default=0)
    revisit_in = IntegerField(default=0)
    first_out = IntegerField(default=0)
    revisit_out = IntegerField(default=0)
    ambulance = IntegerField(default=0)
    inpatient_consult = IntegerField(default=0)
    referral = IntegerField(default=0)
    reverse_referral = IntegerField(default=0)

    class Meta:
        indexes = ((("ym", "dept"), True),)


TARGET_METRICS = {
    "occupancy": ("病床稼働率 目標（以上）", "%"),
    "alos_max": ("平均在院日数 上限", "日"),
    "op_patients": ("外来患者数 年間目標", "人"),
    "op_daily": ("1日平均外来患者数 目標", "人"),
    "admissions": ("新入院患者数 年間目標", "人"),
}


class Target(Base):
    fy = IntegerField()
    metric = CharField()
    scope = CharField(default="hospital")   # hospital | ward | dept
    ref_id = IntegerField(default=0)
    month = IntegerField(default=0)          # 0 = 年間, 1-12 = 月別上書き
    value = FloatField()

    class Meta:
        indexes = ((("fy", "metric", "scope", "ref_id", "month"), True),)


class CustomMetric(Base):
    name = CharField()
    unit = CharField(default="")
    scope = CharField(default="hospital")    # hospital | dept | ward
    agg = CharField(default="sum")           # sum | avg | last
    decimals = IntegerField(default=0)
    direction = CharField(default="none")
    sort = IntegerField(default=0)
    active = BooleanField(default=True)


class CustomValue(Base):
    ym = CharField(max_length=7, index=True)
    metric = ForeignKeyField(CustomMetric, on_delete="CASCADE")
    ref_id = IntegerField(default=0)
    value = FloatField(null=True)

    class Meta:
        indexes = ((("ym", "metric", "ref_id"), True),)


class User(Base):
    username = CharField(unique=True)
    display_name = CharField(null=True)
    pw_hash = CharField()
    role = CharField(default="viewer")       # admin | editor | viewer
    active = BooleanField(default=True)


class AuditLog(Base):
    ts = DateTimeField(default=datetime.datetime.now, index=True)
    username = CharField(null=True)
    action = CharField()
    detail = TextField(null=True)


ALL_TABLES = [Setting, Ward, Department, WardDept, BedHistory, MonthInfo, FYInfo, DayInfo, DailyInpatient,
              DailyNewborn, DailyOutpatient, InpatientRecord, MonthlyNewborn, OutpatientRecord, Target,
              CustomMetric, CustomValue, User, AuditLog]

DEFAULT_SETTINGS = {
    "hospital_name": "○○病院",
    "report_title": "患者数報告",
    "fy_start_month": "4",
    "baseline_fy": "",
    # ---- 運用
    "correction_mode": "monthly",      # monthly=月報で修正して確定・翌月以降の基準にする / daily=日報を常に正とする
    "daily_start": "",                 # 日報運用の開始日（未入力日チェックの起点）
    "census_input": "auto",            # auto=前日在院＋入−出で自動計算 / manual=在院数を直接入力
    # ---- カウントルール
    "occupancy_basis": "handled",      # handled=在院延数＋退院 / census=在院延数 / admit=在院延数＋新入院
    "rule_death_in_discharge": "1",    # 1=退院数は死亡を含む（死亡は内数） / 0=退院数は生存退院のみ（死亡は外数）
    "rule_sameday": "0",               # 1=同日入退院を在院延数に1日として加える
    "rule_newborn_inpatient": "0",     # 1=新生児を入院患者（在院延数・入退院）に含める
    "rule_newborn_bed": "1",           # 1=新生児を病床稼働（稼働率の分子・空床計算）に含める
    "newborn_dept": "",                # 新生児を計上する診療科ID（空なら産科/小児科を自動選択）
    "op_include_after_hours": "1",     # 1=時間外を外来患者数に含める
    "op_include_consult": "0",         # 1=入院中他科受診を外来患者数に含める
    "outpatient_weekdays": "0,1,2,3,4",
    "holiday_clinic": "0",             # 1=祝日も外来診療日
    "closed_days": "12-29,12-30,12-31,01-02,01-03",  # 毎年の休診日（MM-DD）
    # ---- 表示・判定
    "auth_enabled": "1",
    "z_warn": "2.0",
    "z_alert": "3.0",
    "history_months": "24",
    "report_footer": "",
    "pdf_pages": "inpatient,outpatient,movement,kpi,trend,custom",
    "pdf_orient_daily": "portrait",    # 日報PDFの向き portrait=縦 / landscape=横
    "pdf_orient_monthly": "portrait",
    "pdf_orient_annual": "landscape",
    "daily_pdf_charts": "1",           # 日報PDFにグラフを付ける
}


def _migrate():
    """旧版DBに不足カラムを追加"""
    cols = {
        "ward": [("has_newborn", "INTEGER NOT NULL DEFAULT 0")],
        "monthinfo": [("status", "VARCHAR(255) NOT NULL DEFAULT 'open'"), ("published_at", "DATETIME"),
                      ("published_by", "VARCHAR(255)")],
        "inpatientrecord": [("sameday", "INTEGER NOT NULL DEFAULT 0"), ("end_census", "INTEGER")],
    }
    for table, adds in cols.items():
        have = {r[1] for r in db.execute_sql(f"PRAGMA table_info({table})").fetchall()}
        for name, ddl in adds:
            if name not in have:
                db.execute_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    # 旧 locked → status
    db.execute_sql("UPDATE monthinfo SET status='published' WHERE locked=1 AND status='open'")


def init_db(path):
    db.init(path)
    db.connect(reuse_if_open=True)
    db.create_tables(ALL_TABLES)
    _migrate()
    for k, v in DEFAULT_SETTINGS.items():
        Setting.get_or_create(key=k, defaults={"value": v})
    Setting.get_or_create(key="secret", defaults={"value": secrets.token_hex(32)})
    return db


def get_setting(key, default=None):
    s = Setting.get_or_none(Setting.key == key)
    if s is None or s.value is None:
        return DEFAULT_SETTINGS.get(key, default) if default is None else default
    return s.value


def set_setting(key, value):
    Setting.insert(key=key, value=str(value)).on_conflict_replace().execute()


def settings_dict():
    d = dict(DEFAULT_SETTINGS)
    for s in Setting.select():
        d[s.key] = s.value
    return d


def audit(username, action, detail=None):
    if isinstance(detail, (dict, list)):
        detail = json.dumps(detail, ensure_ascii=False)
    AuditLog.create(username=username, action=action, detail=detail)


def month_status(ym):
    mi = MonthInfo.get_or_none(MonthInfo.ym == ym)
    return mi.status if mi else "open"


def fy_status(fy):
    f = FYInfo.get_or_none(FYInfo.fy == fy)
    return f.status if f else "open"
