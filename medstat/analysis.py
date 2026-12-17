# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""傾向分析・異常検知・着地予測・入力チェック

方針（病院の月次データは件数が少なく季節性が強いので、シンプルで説明できる手法に絞る）
  1. 季節調整   … 過去の完結年度から「月別季節指数（各月 ÷ その年度の平均）」を求めて割る
  2. 管理図     … 季節調整後の直近 N か月の平均±σ と比べた z 値で「いつもと違う月」を検出
  3. 連続ルール … 6か月連続の上昇/下降、8か月連続で平均の片側（Nelson ルール準拠）
  4. トレンド   … 直近12か月の回帰直線の傾きと t 検定の p 値
  5. 着地予測   … 前年度の月別実績 × 今年度の対前年比 で残り月を埋めて年度末を推計
"""
import math
import statistics

from .calc import METRICS, ANALYSIS_DEFAULT, key_label
from .util import add_months, fy_of, fy_months, fy_months_until, parse_ym, days_in, safe_div, this_month


# ---------------------------------------------------------------- 統計の小物
def _betacf(a, b, x):
    MAXIT, EPS, FPMIN = 200, 3e-14, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < FPMIN:
        d = FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = FPMIN if abs(d) < FPMIN else d
        c = 1.0 + aa / c
        c = FPMIN if abs(c) < FPMIN else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = FPMIN if abs(d) < FPMIN else d
        c = 1.0 + aa / c
        c = FPMIN if abs(c) < FPMIN else c
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < EPS:
            break
    return h


def betai(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)
    bt = math.exp(lbeta)
    if x < (a + 1) / (a + b + 2):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1 - x) / b


def t_pvalue(t, df):
    """両側 p 値"""
    if df <= 0:
        return None
    return betai(df / 2.0, 0.5, df / (df + t * t))


def linreg(ys):
    """等間隔の系列に回帰直線。(傾き, 切片, 決定係数, p値)"""
    pts = [(i, y) for i, y in enumerate(ys) if y is not None]
    n = len(pts)
    if n < 4:
        return None
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in pts)
    syy = sum((p[1] - my) ** 2 for p in pts)
    if sxx == 0:
        return None
    slope = sxy / sxx
    icpt = my - slope * mx
    if syy == 0:
        return slope, icpt, 1.0, 0.0
    r2 = (sxy * sxy) / (sxx * syy)
    sse = max(syy - slope * sxy, 0.0)
    df = n - 2
    se = math.sqrt(sse / df / sxx) if df > 0 and sse > 0 else 0.0
    if se == 0:
        return slope, icpt, r2, 0.0
    p = t_pvalue(slope / se, df)
    return slope, icpt, r2, p


# ---------------------------------------------------------------- 季節性
def seasonal_factors(store, name, key, before_ym, max_years=5):
    """before_ym を含む年度より前の完結年度から月別季節指数を作る（2年度以上必要）"""
    fy_now = fy_of(before_ym, store.sm)
    per_month = {}
    years = 0
    for fy in range(fy_now - 1, fy_now - 1 - max_years, -1):
        months = fy_months(fy, store.sm)
        vals = [store.metric(name, key, [m]) for m in months]
        if any(v is None for v in vals):
            continue
        mean = sum(vals) / 12.0
        if mean <= 0:
            continue
        years += 1
        for m, v in zip(months, vals):
            per_month.setdefault(parse_ym(m)[1], []).append(v / mean)
    if years < 2:
        return None
    f = {mo: sum(v) / len(v) for mo, v in per_month.items()}
    # 平均1に正規化
    avg = sum(f.values()) / len(f)
    return {mo: (x / avg if avg else 1.0) for mo, x in f.items()}


def _adj(v, m, factors):
    if v is None:
        return None
    if not factors:
        return v
    f = factors.get(parse_ym(m)[1]) or 1.0
    return v / f if f > 0 else v


# ---------------------------------------------------------------- 系列分析
def analyze_series(store, name, key, ym, hist_n=None):
    hist_n = hist_n or int(store.s.get("history_months") or 24)
    cur = store.metric(name, key, [ym])
    if cur is None:
        return None
    factors = seasonal_factors(store, name, key, ym)
    window = [add_months(ym, -i) for i in range(hist_n, 0, -1)]
    hist = [(m, store.metric(name, key, [m])) for m in window]
    hist = [(m, v) for m, v in hist if v is not None]
    adj_hist = [_adj(v, m, factors) for m, v in hist]
    adj_cur = _adj(cur, ym, factors)
    res = {"name": name, "key": key, "value": cur, "adjusted": adj_cur, "seasonal": bool(factors),
           "n_hist": len(hist), "z": None, "mean": None, "sd": None}
    if len(adj_hist) >= 6:
        mean = statistics.mean(adj_hist)
        sd = statistics.stdev(adj_hist)
        res["mean"], res["sd"] = mean, sd
        if sd > 0:
            res["z"] = (adj_cur - mean) / sd
        # 平常値（季節を戻した値）
        f = (factors or {}).get(parse_ym(ym)[1], 1.0) if factors else 1.0
        res["expected"] = mean * f
    py = store.metric(name, key, [add_months(ym, -12)])
    res["prev_year"] = py
    res["yoy"] = (cur - py) if py is not None else None
    res["yoy_pct"] = safe_div((cur - py) * 100.0, py) if py else None

    # 直近12か月のトレンド（季節調整後）
    last12 = [add_months(ym, -i) for i in range(11, -1, -1)]
    ys = [_adj(store.metric(name, key, [m]), m, factors) for m in last12]
    lr = linreg(ys)
    if lr:
        slope, icpt, r2, p = lr
        base = statistics.mean([y for y in ys if y is not None])
        res.update({"slope": slope, "r2": r2, "p": p, "slope_rel": safe_div(slope * 100.0, abs(base)) if base else None})

    # 連続ルール
    seq = [(m, _adj(store.metric(name, key, [m]), m, factors)) for m in last12]
    seq = [v for _, v in seq if v is not None]
    up = down = 0
    for a, b in zip(seq[::-1][1:], seq[::-1]):  # 新しい方から遡る
        if b > a and down == 0:
            up += 1
        elif b < a and up == 0:
            down += 1
        else:
            break
    res["run_up"], res["run_down"] = up, down
    side = 0
    if res["mean"] is not None:
        sign = 1 if adj_cur > res["mean"] else -1 if adj_cur < res["mean"] else 0
        if sign:
            for v in seq[::-1]:
                if (v - res["mean"]) * sign > 0:
                    side += 1
                else:
                    break
            side *= sign
    res["run_side"] = side
    return res


def chart_series(store, name, key, ym, months=36):
    """分析画面用：実績・季節調整値・管理限界"""
    yms = [add_months(ym, -i) for i in range(months - 1, -1, -1)]
    raw = [store.metric(name, key, [m]) for m in yms]
    factors = seasonal_factors(store, name, key, ym)
    adj = [_adj(v, m, factors) for m, v in zip(yms, raw)]
    a = analyze_series(store, name, key, ym)
    # 年度重ね合わせ（今年度・前年度・前々年度・基準年度）
    fy = fy_of(ym, store.sm)
    overlay = []
    fys = [fy, fy - 1, fy - 2]
    if store.baseline_fy and store.baseline_fy not in fys:
        fys.append(store.baseline_fy)
    for f in fys:
        ms = fy_months(f, store.sm)
        vals = [store.metric(name, key, [m]) if m <= ym else None for m in ms]
        if any(v is not None for v in vals):
            overlay.append({"fy": f, "vals": vals})
    month_labels = [f"{parse_ym(m)[1]}月" for m in fy_months(fy, store.sm)]
    return {"yms": yms, "raw": raw, "adj": adj, "seasonal": bool(factors), "analysis": a,
            "overlay": overlay, "month_labels": month_labels}


# ---------------------------------------------------------------- 着地予測
COUNT_METRICS = {"admissions", "discharges", "deaths", "op_total", "op_first", "op_after", "ambulance", "consult"}


def month_fraction(store, ym, name):
    """月途中（日報入力中）の月の経過割合。件数系の日割り換算に使う"""
    if not store.partial(ym) and store.op_source.get(ym) != "daily":
        return 1.0
    if name.startswith("op") or name in ("ambulance", "consult"):
        tot = store.clinic_days_in(ym)
        return min(1.0, store.op_days(ym) / tot) if tot else 1.0
    return min(1.0, store.cover.get(ym, days_in(ym)) / days_in(ym))


def forecast_count(store, name, key, ym):
    """件数系（外来患者数・新入院など）の年度末着地予測"""
    fy = fy_of(ym, store.sm)
    cum = fy_months_until(ym, store.sm)
    rest = [m for m in fy_months(fy, store.sm) if m > ym]
    actual = store.metric(name, key, cum)
    if actual is None:
        return None
    frac = month_fraction(store, ym, name)
    if frac < 1.0 and frac > 0:
        cur = store.metric(name, key, [ym]) or 0
        actual += cur * (1 / frac - 1)
    ratios = []
    for m in cum:
        a, p = store.metric(name, key, [m]), store.metric(name, key, [add_months(m, -12)])
        if a is not None and p:
            ratios.append(a / p)
    prev_cum = store.metric(name, key, [add_months(m, -12) for m in cum])
    if not rest:
        return {"point": actual, "low": actual, "high": actual, "actual": actual, "method": "確定"}
    prev_rest = [store.metric(name, key, [add_months(m, -12)]) for m in rest]
    if prev_cum and all(v is not None for v in prev_rest):
        r = actual / prev_cum
        sd = statistics.stdev(ratios) if len(ratios) >= 3 else 0.05
        base = sum(prev_rest)
        return {"point": actual + base * r, "low": actual + base * max(r - sd, 0), "high": actual + base * (r + sd),
                "actual": actual, "ratio": r, "method": "前年同月×対前年比"}
    avg = actual / len(cum)
    return {"point": actual + avg * len(rest), "low": None, "high": None, "actual": actual, "method": "月平均×残月数"}


def forecast_occupancy(store, key, ym):
    fy = fy_of(ym, store.sm)
    cum = fy_months_until(ym, store.sm)
    rest = [m for m in fy_months(fy, store.sm) if m > ym]
    s = store.ip_sum(key, cum)
    if not s:
        return None
    num_fn = (lambda x: x["patient_days"] + x["discharges"]) if store.basis == "handled" else (lambda x: x["patient_days"])
    num = num_fn(s)
    bd = store.bed_days(key, cum)
    if not rest:
        return {"point": safe_div(num * 100.0, bd), "method": "確定"}
    sp = store.ip_sum(key, [add_months(m, -12) for m in cum])
    prev_rest = [store.ip_sum(key, [add_months(m, -12)]) for m in rest]
    rest_bd = sum(store.key_beds(key, m) * days_in(m) for m in rest)
    if sp and all(prev_rest) and num_fn(sp):
        r = num / num_fn(sp)
        est = sum(num_fn(x) for x in prev_rest) * r
        method = "前年同月×対前年比"
    else:
        # 今年度の稼働率が続くと仮定
        est = rest_bd * (num / bd if bd else 0)
        method = "今年度累計の稼働率で延長"
    return {"point": safe_div((num + est) * 100.0, bd + rest_bd), "method": method}


# ---------------------------------------------------------------- 所見生成
LEVEL_ORDER = {"alert": 0, "warn": 1, "good": 2, "info": 3}


def _fmt(v, nd, unit):
    if v is None:
        return "-"
    return f"{v:,.{nd}f}{unit}"


def findings(store, ym, include_depts=True):
    zw = float(store.s.get("z_warn") or 2.0)
    za = float(store.s.get("z_alert") or 3.0)
    out = []
    keys = [("H", ANALYSIS_DEFAULT["H"])]
    keys += [(("w", w.id), ANALYSIS_DEFAULT["w"]) for w in store.wards if w.active]
    if include_depts:
        keys += [(("d", d.id), ANALYSIS_DEFAULT["d"]) for d in store.depts if d.active]

    for key, names in keys:
        who = key_label(store, key)
        for n in names:
            label, unit, nd, direction, scopes = METRICS[n]
            if (("H" if key == "H" else key[0]) not in scopes):
                continue
            if n in COUNT_METRICS and month_fraction(store, ym, n) < 1.0:
                continue   # 月途中の件数は比較できない
            r = analyze_series(store, n, key, ym)
            if not r:
                continue
            # 小さすぎる母数の診療科は件数系のノイズが大きいので除外
            if key != "H" and n in ("admissions", "op_total") and (r["value"] or 0) < 10:
                continue
            if key != "H" and n in ("occupancy", "alos") and store.key_beds(key, ym) < 3:
                continue
            z = r.get("z")
            adj = "（季節調整後）" if r["seasonal"] else ""
            if z is not None and abs(z) >= zw:
                hi = z > 0
                favorable = (direction == "up" and hi) or (direction == "down" and not hi)
                if direction == "none":
                    level = "alert" if abs(z) >= za else "warn"
                else:
                    level = "good" if favorable else ("alert" if abs(z) >= za else "warn")
                out.append({
                    "level": level, "who": who, "metric": label, "kind": "変動",
                    "msg": f"{_fmt(r['value'], nd, unit)} は平常範囲より{'高い' if hi else '低い'}"
                           f"{adj}。目安 {_fmt(r.get('expected'), nd, unit)}、z={z:+.1f}",
                })
            if r.get("run_up", 0) >= 6 or r.get("run_down", 0) >= 6:
                upward = r["run_up"] >= 6
                k = r["run_up"] if upward else r["run_down"]
                favorable = (direction == "up" and upward) or (direction == "down" and not upward)
                out.append({"level": "good" if favorable and direction != "none" else "warn", "who": who,
                            "metric": label, "kind": "連続",
                            "msg": f"{k}か月連続で{'上昇' if upward else '下降'}{adj}"})
            elif abs(r.get("run_side", 0)) >= 8:
                above = r["run_side"] > 0
                favorable = (direction == "up" and above) or (direction == "down" and not above)
                out.append({"level": "good" if favorable and direction != "none" else "warn", "who": who,
                            "metric": label, "kind": "水準変化",
                            "msg": f"{abs(r['run_side'])}か月連続で過去平均を{'上回る' if above else '下回る'}（水準が変わった可能性）"})
            p, sr = r.get("p"), r.get("slope_rel")
            if p is not None and p < 0.05 and sr is not None and abs(sr) >= 0.5:
                upward = r["slope"] > 0
                favorable = (direction == "up" and upward) or (direction == "down" and not upward)
                lvl = "info" if direction == "none" else ("good" if favorable else "warn")
                out.append({"level": lvl, "who": who, "metric": label, "kind": "トレンド",
                            "msg": f"直近12か月は{'上昇' if upward else '下降'}傾向"
                                   f"（月あたり {r['slope']:+.{max(nd,1)}f}{unit}、p={p:.3f}）"})
            if key == "H" and r.get("yoy_pct") is not None and abs(r["yoy_pct"]) >= 10 and unit != "%":
                out.append({"level": "info", "who": who, "metric": label, "kind": "前年比",
                            "msg": f"前年同月比 {r['yoy_pct']:+.1f}%（{_fmt(r['prev_year'], nd, unit)} → {_fmt(r['value'], nd, unit)}）"})
            if key == "H" and unit == "%" and r.get("yoy") is not None and abs(r["yoy"]) >= 5:
                out.append({"level": "info", "who": who, "metric": label, "kind": "前年比",
                            "msg": f"前年同月差 {r['yoy']:+.1f}ポイント"})

    out += target_findings(store, ym)
    out.sort(key=lambda x: (LEVEL_ORDER.get(x["level"], 9), 0 if x["who"] == "病院全体" else 1))
    return out


def target_findings(store, ym):
    fy = fy_of(ym, store.sm)
    cum = fy_months_until(ym, store.sm)
    out = []
    keys = ["H"] + [("w", w.id) for w in store.wards if w.active] + [("d", d.id) for d in store.depts if d.active]
    for key in keys:
        who = key_label(store, key)
        t = store.target(fy, "occupancy", key)
        if t is not None and store.ip_sum(key, cum):
            cur = store.metric("occupancy", key, cum)
            fc = forecast_occupancy(store, key, ym)
            if cur is not None:
                diff = cur - t
                fp = fc["point"] if fc else None
                msg = f"年度累計 {cur:.1f}%（目標 {t:.1f}%、{diff:+.1f}pt）"
                if fp is not None and fc.get("method") != "確定":
                    msg += f"／年度末見込み {fp:.1f}%"
                lvl = "good" if diff >= 0 and (fp is None or fp >= t) else ("alert" if diff < -5 else "warn")
                out.append({"level": lvl, "who": who, "metric": "稼働率目標", "kind": "目標", "msg": msg})
        amax = store.target(fy, "alos_max", key)
        if amax is not None:
            a = store.metric("alos", key, [ym])
            if a is not None and a > amax:
                out.append({"level": "alert", "who": who, "metric": "平均在院日数", "kind": "目標",
                            "msg": f"当月 {a:.1f}日 が上限 {amax:.1f}日 を超過"})
            elif a is not None and a > amax * 0.9:
                out.append({"level": "warn", "who": who, "metric": "平均在院日数", "kind": "目標",
                            "msg": f"当月 {a:.1f}日（上限 {amax:.1f}日 の9割超）"})
        if key == "H" or key[0] == "d":
            tc = store.op_target_sum(cum, key)
            fr = month_fraction(store, ym, "op_total")
            if tc and fr < 1.0:
                tc -= (store.op_target_month(ym, key) or 0) * (1 - fr)
            if tc:
                act = store.metric("op_total", key, cum)
                if act is not None:
                    ach = act * 100.0 / tc
                    fc = forecast_count(store, "op_total", key, ym)
                    annual = store.op_target_sum(fy_months(fy, store.sm), key)
                    msg = f"外来 年度累計 {act:,.0f}人／目標 {tc:,.0f}人（達成率 {ach:.1f}%）"
                    if fc and annual and fc.get("method") != "確定":
                        msg += f"／年度末見込み {fc['point']:,.0f}人（年間目標比 {fc['point'] * 100 / annual:.1f}%）"
                    lvl = "good" if ach >= 100 else ("alert" if ach < 90 else "warn")
                    out.append({"level": lvl, "who": who, "metric": "外来目標", "kind": "目標", "msg": msg})
        ta = store.target(fy, "admissions", key)
        if ta:
            fc = forecast_count(store, "admissions", key, ym)
            if fc:
                ratio = fc["point"] * 100 / ta
                out.append({"level": "good" if ratio >= 100 else ("alert" if ratio < 90 else "warn"), "who": who,
                            "metric": "新入院目標", "kind": "目標",
                            "msg": f"新入院 年度末見込み {fc['point']:,.0f}人（年間目標 {ta:,.0f}人の {ratio:.1f}%）"})
    return out


# ---------------------------------------------------------------- 入力チェック
def validate_month(store, ym):
    """入力値の整合性チェック。(level, message) のリスト"""
    msgs = []
    cells = store.ip.get(ym, {})
    if not cells:
        msgs.append(("warn", "入院データが未入力です"))
    else:
        h = store.ipm[ym]["H"]
        if h["tin_ward"] != h["tout_ward"]:
            msgs.append(("warn", f"転棟(入) {h['tin_ward']} と 転棟(出) {h['tout_ward']} の病院合計が一致しません"))
        if h["tin_dept"] != h["tout_dept"]:
            msgs.append(("warn", f"転科(入) {h['tin_dept']} と 転科(出) {h['tout_dept']} の病院合計が一致しません"))
        for (wid, did), v in cells.items():
            if v["deaths"] > v["discharges"]:
                msgs.append(("error", f"{key_label(store, ('w', wid))}／{key_label(store, ('d', did))}: 死亡 {v['deaths']} が退院 {v['discharges']} を超えています"))
        for w in store.wards:
            s = store.ipm[ym].get(("w", w.id))
            if not s:
                if w.active and store.beds("ward", w.id, ym) > 0:
                    msgs.append(("info", f"{w.name}: データがありません"))
                continue
            cap = store.beds("ward", w.id, ym) * days_in(ym)
            if cap and s["patient_days"] > cap:
                msgs.append(("error", f"{w.name}: 在院患者延数 {s['patient_days']:,} が 病床数×日数 {cap:,} を超えています"))
            occ = store.metric("occupancy", ("w", w.id), [ym])
            if occ is not None and occ > 100:
                msgs.append(("warn", f"{w.name}: 稼働率 {occ:.1f}% が100%を超えています（取扱患者数ベースでは起こり得ます）"))
        prev = add_months(ym, -1)
        if prev in store.ipm:
            for w in store.wards:
                a, b = store.ipm[ym].get(("w", w.id)), store.ipm[prev].get(("w", w.id))
                if a and b and b["patient_days"] >= 100:
                    ch = (a["patient_days"] - b["patient_days"]) / b["patient_days"]
                    if abs(ch) >= 0.3:
                        msgs.append(("warn", f"{w.name}: 在院患者延数が前月比 {ch * 100:+.0f}%（入力誤りがないか確認）"))
    ocells = store.op.get(ym, {})
    if not ocells:
        msgs.append(("warn", "外来データが未入力です"))
    else:
        for did, v in ocells.items():
            if v["referral"] > v["first_in"] + v["first_out"] and v["referral"]:
                msgs.append(("warn", f"{key_label(store, ('d', did))}: 紹介患者数が初診患者数を超えています"))
        prev = add_months(ym, -1)
        if prev in store.opm:
            for did in ocells:
                a = store.metric("op_total", ("d", did), [ym])
                b = store.metric("op_total", ("d", did), [prev])
                if a is not None and b and b >= 100 and abs(a - b) / b >= 0.4:
                    msgs.append(("warn", f"{key_label(store, ('d', did))}: 外来患者数が前月比 {(a - b) * 100 / b:+.0f}%"))
        for d in store.depts:
            if d.active and d.has_outpatient and d.id not in ocells:
                msgs.append(("info", f"{d.name}: 外来データがありません"))
    if store.partial(ym):
        msgs.append(("info", f"日報は {store.cover.get(ym)}日分／{days_in(ym)}日 入力済み（月途中の速報値）"))
    if store.source.get(ym) == "daily" and store.mode == "monthly" and store.status(ym) == "open" \
            and ym < this_month():
        msgs.append(("info", "月が終わっています。レセ等の修正があれば「月次締め」から月報を修正して確定公開してください"))
    return msgs
