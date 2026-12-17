# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""年月・年度まわりの小物ユーティリティ"""
import calendar
import datetime as _dt


def ym_str(y, m):
    return f"{y:04d}-{m:02d}"


def parse_ym(ym):
    y, m = ym.split("-")
    return int(y), int(m)


def valid_ym(ym):
    try:
        y, m = parse_ym(ym)
        return 1990 <= y <= 2200 and 1 <= m <= 12 and len(ym) == 7
    except Exception:
        return False


def add_months(ym, n):
    y, m = parse_ym(ym)
    idx = y * 12 + (m - 1) + n
    return ym_str(idx // 12, idx % 12 + 1)


def months_between(a, b):
    """a→b の月差（b - a）"""
    ya, ma = parse_ym(a)
    yb, mb = parse_ym(b)
    return (yb * 12 + mb) - (ya * 12 + ma)


def days_in(ym):
    y, m = parse_ym(ym)
    return calendar.monthrange(y, m)[1]


def weekdays_in(ym, workdays=(0, 1, 2, 3, 4)):
    """指定曜日（0=月）の日数。祝日は考慮しない（月次画面で手修正する前提）"""
    y, m = parse_ym(ym)
    n = days_in(ym)
    return sum(1 for d in range(1, n + 1) if _dt.date(y, m, d).weekday() in workdays)


def fy_of(ym, start_month=4):
    y, m = parse_ym(ym)
    return y if m >= start_month else y - 1


def fy_months(fy, start_month=4):
    return [add_months(ym_str(fy, start_month), i) for i in range(12)]


def fy_months_until(ym, start_month=4):
    """年度開始月〜ym まで"""
    fy = fy_of(ym, start_month)
    out = []
    cur = ym_str(fy, start_month)
    while cur <= ym:
        out.append(cur)
        cur = add_months(cur, 1)
    return out


def ym_label(ym):
    y, m = parse_ym(ym)
    return f"{y}年{m}月"


def short_ym(ym):
    y, m = parse_ym(ym)
    return f"{y % 100:02d}/{m}"


def this_month():
    t = _dt.date.today()
    return ym_str(t.year, t.month)


def safe_div(a, b):
    if a is None or b in (None, 0):
        return None
    return a / b


def pct(a, b):
    v = safe_div(a, b)
    return None if v is None else v * 100.0


def fmt_int(v):
    if v is None:
        return "-"
    return f"{int(round(v)):,}"


def fmt_pct(v, nd=1):
    if v is None:
        return "-"
    return f"{v:.{nd}f}%"


def fmt_num(v, nd=1):
    if v is None:
        return "-"
    return f"{v:,.{nd}f}"


def fmt_signed(v, nd=1, unit=""):
    if v is None:
        return "-"
    return f"{v:+.{nd}f}{unit}"


# ---------------------------------------------------------------- 日付・祝日
WEEK_JP = "月火水木金土日"


def to_date(s):
    return _dt.date.fromisoformat(s) if isinstance(s, str) else s


def dstr(d):
    return d.isoformat()


def valid_date(s):
    try:
        _dt.date.fromisoformat(s)
        return len(s) == 10
    except Exception:
        return False


def add_days(s, n):
    return dstr(to_date(s) + _dt.timedelta(days=n))


def date_range(a, b):
    d, e = to_date(a), to_date(b)
    out = []
    while d <= e:
        out.append(dstr(d))
        d += _dt.timedelta(days=1)
    return out


def ym_of(date_s):
    return date_s[:7]


def month_dates(ym):
    y, m = parse_ym(ym)
    return [ym_str(y, m) + f"-{d:02d}" for d in range(1, days_in(ym) + 1)]


def today_str():
    return dstr(_dt.date.today())


def date_label(s):
    d = to_date(s)
    return f"{d.year}年{d.month}月{d.day}日（{WEEK_JP[d.weekday()]}）"


def short_date(s):
    d = to_date(s)
    return f"{d.month}/{d.day}（{WEEK_JP[d.weekday()]}）"


def _nth_weekday(y, m, n, wd=0):
    d = _dt.date(y, m, 1)
    d += _dt.timedelta(days=(wd - d.weekday()) % 7)
    return d + _dt.timedelta(weeks=n - 1)


_HOL_CACHE = {}


def jp_holidays(y):
    """日本の祝日（2007年以降の祝日法ベース、振替休日・国民の休日を含む）"""
    if y in _HOL_CACHE:
        return _HOL_CACHE[y]
    D = _dt.date
    h = {}

    def add(d, name):
        h[d] = name
    add(D(y, 1, 1), "元日")
    add(_nth_weekday(y, 1, 2), "成人の日")
    add(D(y, 2, 11), "建国記念の日")
    if y >= 2020:
        add(D(y, 2, 23), "天皇誕生日")
    elif y <= 2018:
        add(D(y, 12, 23), "天皇誕生日")
    add(D(y, 3, int(20.8431 + 0.242194 * (y - 1980) - int((y - 1980) / 4))), "春分の日")
    add(D(y, 4, 29), "昭和の日")
    add(D(y, 5, 3), "憲法記念日")
    add(D(y, 5, 4), "みどりの日")
    add(D(y, 5, 5), "こどもの日")
    umi = {2020: D(2020, 7, 23), 2021: D(2021, 7, 22)}.get(y, _nth_weekday(y, 7, 3))
    add(umi, "海の日")
    if y >= 2016:
        add({2020: D(2020, 8, 10), 2021: D(2021, 8, 8)}.get(y, D(y, 8, 11)), "山の日")
    add(_nth_weekday(y, 9, 3), "敬老の日")
    add(D(y, 9, int(23.2488 + 0.242194 * (y - 1980) - int((y - 1980) / 4))), "秋分の日")
    sports = {2020: D(2020, 7, 24), 2021: D(2021, 7, 23)}.get(y, _nth_weekday(y, 10, 2))
    add(sports, "スポーツの日" if y >= 2020 else "体育の日")
    add(D(y, 11, 3), "文化の日")
    add(D(y, 11, 23), "勤労感謝の日")
    if y == 2019:
        add(D(2019, 5, 1), "天皇の即位の日")
        add(D(2019, 10, 22), "即位礼正殿の儀")
        add(D(2019, 4, 30), "国民の休日")
        add(D(2019, 5, 2), "国民の休日")
    # 国民の休日（祝日に挟まれた平日）
    for d in sorted(list(h)):
        n2 = d + _dt.timedelta(days=2)
        mid = d + _dt.timedelta(days=1)
        if n2 in h and mid not in h and mid.weekday() != 6:
            h[mid] = "国民の休日"
    # 振替休日
    for d in sorted(list(h)):
        if d.weekday() == 6:
            s = d + _dt.timedelta(days=1)
            while s in h:
                s += _dt.timedelta(days=1)
            h[s] = "振替休日"
    _HOL_CACHE[y] = {dstr(k): v for k, v in h.items()}
    return _HOL_CACHE[y]


def holiday_name(s):
    return jp_holidays(int(s[:4])).get(s)
