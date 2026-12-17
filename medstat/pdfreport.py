# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""PDF 出力（ReportLab）— 日報・月報・年報

・縦（A4縦）／横（A4横）を選べる。表は用紙幅に合わせて列幅を自動調整し、縦では幅の広い表を2段に分ける。
・日本語フォントは Windows の BIZ UDPゴシック／メイリオ等を自動で探して埋め込む（無ければ内蔵CIDフォント）。
・グラフは ReportLab の描画で自前描画（外部ライブラリ不要）。
"""
import datetime
import glob
import io
import math
import os
import re

from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import Drawing, String, Line, Rect, PolyLine, Circle
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT, TA_CENTER
from reportlab.lib.pagesizes import A4, landscape, portrait
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate, PageTemplate, Frame, Table, TableStyle, Paragraph, Spacer, PageBreak, KeepTogether,
    Flowable, CondPageBreak,
)

from .calc import monthly_report, annual_report
from .analysis import findings, chart_series
from .util import ym_label, add_months, parse_ym, fmt_int, fmt_pct, fmt_num, short_ym

HERE = os.path.dirname(os.path.abspath(__file__))


# ===========================================================================
# フォント
# ===========================================================================
def _try_register(name, path, idx):
    if not path or not os.path.exists(path):
        return False
    try:
        if path.lower().endswith(".ttc"):
            pdfmetrics.registerFont(TTFont(name, path, subfontIndex=idx))
        else:
            pdfmetrics.registerFont(TTFont(name, path))
        return True
    except Exception:
        return False


def _register_fonts():
    """(通常, 太字, パス)。medstat/fonts/ に置いた .ttf/.ttc が最優先（名前に Bold/B/bold を含むものは太字に使う）"""
    local = sorted(glob.glob(os.path.join(HERE, "fonts", "*.tt[fc]")))
    reg_c = [(f, 0) for f in local if not any(k in os.path.basename(f) for k in ("Bold", "bold", "B."))]
    bold_c = [(f, 0) for f in local if any(k in os.path.basename(f) for k in ("Bold", "bold", "B."))]
    env_font = os.environ.get("MEDSTAT_FONT")
    if env_font:
        reg_c.insert(0, (env_font, 0))
    win = r"C:\Windows\Fonts"
    reg_c += [(os.path.join(win, "BIZ-UDGothicR.ttc"), 1), (os.path.join(win, "meiryo.ttc"), 0),
              (os.path.join(win, "YuGothM.ttc"), 0), (os.path.join(win, "msgothic.ttc"), 2),
              ("/usr/share/fonts/opentype/ipaexfont-gothic/ipaexg.ttf", 0),
              ("/usr/share/fonts/truetype/fonts-japanese-gothic.ttf", 0),
              ("/usr/share/fonts/truetype/takao-gothic/TakaoPGothic.ttf", 0)]
    bold_c += [(os.path.join(win, "BIZ-UDGothicB.ttc"), 1), (os.path.join(win, "meiryob.ttc"), 0),
               (os.path.join(win, "YuGothB.ttc"), 0)]
    regular = None
    for path, idx in reg_c:
        if _try_register("MedStatJP", path, idx):
            regular = ("MedStatJP", path)
            break
    if not regular:
        pdfmetrics.registerFont(UnicodeCIDFont("HeiseiKakuGo-W5"))
        return "HeiseiKakuGo-W5", "HeiseiKakuGo-W5", None
    for path, idx in bold_c:
        if _try_register("MedStatJP-B", path, idx):
            return "MedStatJP", "MedStatJP-B", regular[1]
    return "MedStatJP", "MedStatJP", regular[1]


FONT, FONT_B, FONT_PATH = _register_fonts()

# ===========================================================================
# デザイン定数
# ===========================================================================
HX = colors.HexColor
NAVY = HX("#1b3a5c")
ACCENT = HX("#1f5aa6")
INK = HX("#1d2733")
MUTED = HX("#5b6673")
C_HEAD = HX("#e8eef5")
C_HEAD_TXT = NAVY
C_GRID = HX("#c9d1db")
C_OUTER = HX("#8794a5")
C_ZEBRA = HX("#f7f9fb")
C_TOTAL = HX("#e9eef4")
C_CUM = HX("#e8f3f8")
C_PREV = HX("#f0ecf6")
C_BASE = HX("#e9eff9")
C_TGT = HX("#fdf2e4")
C_GOOD = HX("#1f7a4a")
C_BAD = HX("#b3261e")
C_WARN = HX("#b86e00")
SERIES = [HX(c) for c in ("#1f5aa6", "#d0731b", "#2b9a8c", "#8a63b8", "#7a7f87", "#c0392b", "#5d8f2f")]
STATUS_COLORS = {"確定": C_GOOD, "公開": C_GOOD, "修正": ACCENT, "速報": C_WARN, "未": C_WARN}

ST_CELL = ParagraphStyle("c", fontName=FONT, fontSize=7.2, leading=9, textColor=INK, wordWrap="CJK")
ST_CELL_R = ParagraphStyle("cr", parent=ST_CELL, alignment=TA_RIGHT, fontSize=6.8)
ST_HEADC = ParagraphStyle("hc", fontName=FONT_B, fontSize=6.6, leading=7.9, alignment=TA_CENTER, textColor=C_HEAD_TXT,
                          wordWrap="CJK")
ST_NOTE = ParagraphStyle("n", fontName=FONT, fontSize=6.6, leading=8.8, textColor=MUTED, wordWrap="CJK")
ST_SEC = ParagraphStyle("s", fontName=FONT_B, fontSize=9.6, leading=12, textColor=NAVY)
ST_DAYTITLE = ParagraphStyle("dt", fontName=FONT_B, fontSize=12.5, leading=15, textColor=INK)


_ALLOWED_TAG = re.compile(r"</?(?:b|i|u|font|br|super|sub)(?:\s+[a-z]+=(?:'[^'<>]*'|\"[^\"<>]*\"))*\s*/?>", re.I)
_ENTITY = re.compile(r"&(?:nbsp|amp|lt|gt|quot|#\d+|#x[0-9a-fA-F]+);")


def rl_safe(text):
    """ReportLab の Paragraph 用に、許可したタグ・実体参照以外の < > & をエスケープする。
    病棟名・備考などに「&」「<」が入っていても PDF 作成が失敗しないようにする。"""
    text = str(text)
    out, pos = [], 0
    for m in _ALLOWED_TAG.finditer(text):
        out.append(_esc_plain(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_esc_plain(text[pos:]))
    return "".join(out)


def _esc_plain(s):
    parts, pos = [], 0
    for m in _ENTITY.finditer(s):
        parts.append(s[pos:m.start()].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        parts.append(m.group(0))
        pos = m.end()
    parts.append(s[pos:].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return "".join(parts)


def P(text, st=ST_CELL):
    return Paragraph(rl_safe(text).replace("\n", "<br/>"), st)


def H(text):
    return Paragraph(rl_safe(text).replace("\n", "<br/>"), ST_HEADC)


def fi(v):
    return "" if v is None else fmt_int(v)


def fp(v, nd=1):
    return "" if v is None else fmt_pct(v, nd)


def fn(v, nd=1):
    return "" if v is None else fmt_num(v, nd)


def diff_html(diff, good_if_positive=True, nd=1, unit="pt"):
    if diff is None:
        return ""
    good = (diff >= 0) == good_if_positive
    mark = "▲" if diff > 0 else ("▼" if diff < 0 else "±")
    col = "#1f7a4a" if good else "#b3261e"
    return f'<font color="{col}">{mark} {diff:+.{nd}f}{unit}</font>'


def arrow(diff, good_if_positive=True, nd=1, unit="pt"):
    if diff is None:
        return ""
    return Paragraph(diff_html(diff, good_if_positive, nd, unit), ST_CELL_R)


# ===========================================================================
# 部品：見出し・KPIカード・表
# ===========================================================================
class SectionTitle(Flowable):
    """左に色帯、下に細線の見出し"""

    def __init__(self, text, W, caption=None, space_before=4):
        super().__init__()
        self.text, self.W, self.caption, self.sb = text, W, caption, space_before

    def wrap(self, aw, ah):
        return self.W, 15 + self.sb

    def draw(self):
        c = self.canv
        y = 4
        c.setFillColor(ACCENT)
        c.rect(0, y - 1, 2.6, 10, stroke=0, fill=1)
        c.setFillColor(NAVY)
        c.setFont(FONT_B, 9.6)
        c.drawString(6, y + 1.2, self.text)
        if self.caption:
            c.setFont(FONT, 6.6)
            c.setFillColor(MUTED)
            c.drawRightString(self.W, y + 1.2, self.caption)
        c.setStrokeColor(C_GRID)
        c.setLineWidth(0.5)
        c.line(0, y - 3, self.W, y - 3)


def sec(text, W, caption=None):
    return SectionTitle(text, W, caption)


def kpi_strip(items, W, per_row=None):
    """items: (ラベル, 値, 単位, 補足HTML, 強調色)"""
    n = len(items)
    per_row = per_row or n
    gap = 2.2 * mm
    cw = (W - gap * (per_row - 1)) / per_row
    st_l = ParagraphStyle("kl", fontName=FONT, fontSize=6.6, leading=8, textColor=MUTED)
    st_v = ParagraphStyle("kv", fontName=FONT_B, fontSize=14 if cw > 32 * mm else 12, leading=17, textColor=INK)
    st_s = ParagraphStyle("ks", fontName=FONT, fontSize=6.4, leading=8, textColor=MUTED, wordWrap="CJK")
    cells = []
    for label, value, unit, sub, accent in items:
        inner = Table([[Paragraph(rl_safe(label), st_l)],
                       [Paragraph(rl_safe(f'{value}<font size="7" color="#5b6673"> {unit}</font>'), st_v)],
                       [Paragraph(rl_safe(sub or "&nbsp;"), st_s)]], colWidths=[cw - 4])
        inner.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                                   ("TOPPADDING", (0, 0), (-1, -1), 0.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.6),
                                   ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                                   ("BOX", (0, 0), (-1, -1), 0.5, C_GRID),
                                   ("LINEBEFORE", (0, 0), (0, -1), 2.4, accent or ACCENT)]))
        cells.append(inner)
    rows = [cells[i:i + per_row] for i in range(0, n, per_row)]
    for r in rows:
        while len(r) < per_row:
            r.append("")
    widths = []
    for i in range(per_row):
        widths.append(cw)
        if i < per_row - 1:
            widths.append(gap)
    data = [[x for j, c in enumerate(r) for x in ([c, ""] if j < per_row - 1 else [c])] for r in rows]
    t = Table(data, colWidths=widths)
    t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                           ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2 * mm),
                           ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return t


def fit_widths(widths_mm, W, fill=True, max_scale=1.35):
    tot = sum(widths_mm) * mm
    scale = W / tot if fill else min(1.0, W / tot)
    scale = min(scale, max_scale)
    return [w * mm * scale for w in widths_mm], scale


def grid_table(data, widths_mm, W, head_rows=1, font=7.4, zebra=True, total_rows=1, bands=(), fill=True,
               extra=(), left_cols=1, repeat=True, max_scale=1.35, pad=None):
    """標準の表。bands=[(列開始, 列終了, 色)]、extra=追加の TableStyle 命令"""
    cw, scale = fit_widths(widths_mm, W, fill, max_scale)
    fs = font * min(1.0, max(0.78, scale))
    n = len(data)
    st = [
        ("FONTNAME", (0, 0), (-1, -1), FONT),
        ("FONTSIZE", (0, 0), (-1, -1), fs),
        ("TEXTCOLOR", (0, 0), (-1, -1), INK),
        ("LINEBELOW", (0, 0), (-1, -1), 0.35, C_GRID),
        ("LINEBEFORE", (1, 0), (-1, -1), 0.35, C_GRID),
        ("BOX", (0, 0), (-1, -1), 0.7, C_OUTER),
        ("BACKGROUND", (0, 0), (-1, head_rows - 1), C_HEAD),
        ("LINEBELOW", (0, head_rows - 1), (-1, head_rows - 1), 0.8, C_OUTER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (left_cols, head_rows), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (-1, head_rows - 1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), pad if pad is not None else (1.5 if fs < 7 else 1.8)),
        ("BOTTOMPADDING", (0, 0), (-1, -1), pad if pad is not None else (1.5 if fs < 7 else 1.8)),
        ("LEFTPADDING", (0, 0), (-1, -1), 2.6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2.8),
    ]
    if zebra:
        for i in range(head_rows, n - total_rows):
            if (i - head_rows) % 2 == 1:
                st.append(("BACKGROUND", (0, i), (-1, i), C_ZEBRA))
    for c0, c1, col in bands:
        st.append(("BACKGROUND", (c0, head_rows), (c1, n - 1 - total_rows), col))
    if total_rows:
        st += [("BACKGROUND", (0, n - total_rows), (-1, -1), C_TOTAL),
               ("FONTNAME", (0, n - total_rows), (-1, -1), FONT_B),
               ("LINEABOVE", (0, n - total_rows), (-1, n - total_rows), 0.9, NAVY)]
    st += list(extra)
    t = Table(data, colWidths=cw, repeatRows=head_rows if repeat else 0)
    t.setStyle(TableStyle(st))
    t.hAlign = "LEFT"
    return t


def note(text):
    return Paragraph(rl_safe(text), ST_NOTE)


# ===========================================================================
# グラフ（自前描画）
# ===========================================================================
def _nice_ticks(lo, hi, n=5):
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = min((s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw), default=10 * mag)
    start = math.floor(lo / step) * step
    end = math.ceil(hi / step) * step
    ticks = []
    v = start
    while v <= end + step * 0.001:
        ticks.append(round(v, 10))
        v += step
    return ticks


def chart(width, height, title, labels, series, unit="", y_zero=False, refs=(), label_every=None,
          highlight=None, legend=True, bg_mask=None):
    """series: dict(type='line'|'bar', name, values, color, width, dash, markers)
    refs: [(値, ラベル, 色, dash)]  bg_mask: 各x位置を薄く塗るか（休診日など）"""
    d = Drawing(width, height)
    bi = li = 0
    for sr in series:
        if sr.get("color"):
            sr["_col"] = sr["color"]
        elif sr["type"] == "bar":
            sr["_col"] = SERIES[bi % len(SERIES)]
            bi += 1
        else:
            sr["_col"] = SERIES[li % len(SERIES)]
            li += 1
    d.add(Rect(0, 0, width, height, fillColor=colors.white, strokeColor=C_GRID, strokeWidth=0.5))
    d.add(String(7, height - 12, title, fontName=FONT_B, fontSize=8.2, fillColor=NAVY))
    vals = [v for s in series for v in s["values"] if v is not None] + [r[0] for r in refs if r[0] is not None]
    if not vals:
        d.add(String(width / 2, height / 2, "データがありません", fontName=FONT, fontSize=8, textAnchor="middle",
                     fillColor=MUTED))
        return d
    lo, hi = min(vals), max(vals)
    if y_zero or any(s["type"] == "bar" for s in series):
        lo = min(0, lo)
    pad = (hi - lo) * 0.08 or max(abs(hi) * 0.1, 1)
    if not (y_zero or any(s["type"] == "bar" for s in series)):
        lo -= pad
    hi += pad
    ticks = _nice_ticks(lo, hi, 4 if height < 140 else 5)
    y0, y1 = ticks[0], ticks[-1]
    fmt_nd = 0 if (y1 - y0) >= 8 else 1
    ylab_w = max(len(f"{t:,.{fmt_nd}f}{unit}") for t in ticks) * 3.4 + 6
    px, py = 6 + ylab_w, 22
    pw, ph = width - px - 8, height - py - (30 if legend else 20)
    n = len(labels)
    slot = pw / max(n, 1)

    def X(i):
        return px + slot * (i + 0.5)

    def Y(v):
        return py + ph * (v - y0) / (y1 - y0) if y1 != y0 else py

    if bg_mask:
        for i, m in enumerate(bg_mask):
            if m:
                d.add(Rect(px + slot * i, py, slot, ph, fillColor=HX("#f1f3f6"), strokeColor=None))
    for t in ticks:
        yy = Y(t)
        d.add(Line(px, yy, px + pw, yy, strokeColor=HX("#e6eaf0"), strokeWidth=0.5))
        d.add(String(px - 3, yy - 2.2, f"{t:,.{fmt_nd}f}{unit}", fontName=FONT, fontSize=6, fillColor=MUTED,
                     textAnchor="end"))
    d.add(Line(px, py, px + pw, py, strokeColor=HX("#9aa5b1"), strokeWidth=0.7))
    every = label_every or max(1, math.ceil(n / (pw / 22)))
    for i, lab in enumerate(labels):
        if i % every == 0 or i == n - 1 and n <= 40 and (n - 1) % every > every / 2:
            d.add(String(X(i), py - 9, str(lab), fontName=FONT, fontSize=6, fillColor=MUTED, textAnchor="middle"))
    if highlight is not None and 0 <= highlight < n:
        d.add(Rect(px + slot * highlight, py, slot, ph, fillColor=HX("#fff4d6"), strokeColor=None))
    bars = [s for s in series if s["type"] == "bar"]
    nb = len(bars)
    if nb:
        bw = slot * 0.72 / nb
        for bi, s in enumerate(bars):
            col = s["_col"]
            cols = s.get("colors")
            for i, v in enumerate(s["values"]):
                if v is None:
                    continue
                x = px + slot * i + slot * 0.14 + bw * bi
                yb, yt = Y(max(y0, 0)), Y(v)
                d.add(Rect(x, min(yb, yt), bw, abs(yt - yb), fillColor=(cols[i] if cols else col), strokeColor=None))
    placed = []
    for r in refs:
        if r[0] is None:
            continue
        yy = Y(r[0])
        col = r[2] if len(r) > 2 else C_BAD
        d.add(Line(px, yy, px + pw, yy, strokeColor=col, strokeWidth=0.8,
                   strokeDashArray=(r[3] if len(r) > 3 else [3, 2])))
        right_busy = any(abs(yy - p) < 8 for side, p in placed if side == "r")
        if not right_busy:
            d.add(String(px + pw - 2, yy + 2, r[1], fontName=FONT, fontSize=5.8, fillColor=col, textAnchor="end"))
            placed.append(("r", yy))
        else:
            d.add(String(px + 3, yy + 2, r[1], fontName=FONT, fontSize=5.8, fillColor=col, textAnchor="start"))
            placed.append(("l", yy))
    for s in [s for s in series if s["type"] == "tick"]:
        col = s.get("color") or C_BAD
        for i, v in enumerate(s["values"]):
            if v is not None:
                d.add(Line(px + slot * (i + 0.08), Y(v), px + slot * (i + 0.92), Y(v), strokeColor=col, strokeWidth=1.4))
    for li, s in enumerate([s for s in series if s["type"] == "line"]):
        col = s["_col"]
        seg = []
        segs = []
        for i, v in enumerate(s["values"]):
            if v is None:
                if len(seg) > 1:
                    segs.append(seg)
                seg = []
                continue
            seg += [X(i), Y(v)]
        if len(seg) > 1:
            segs.append(seg)
        for sg in segs:
            if len(sg) >= 4:
                d.add(PolyLine(sg, strokeColor=col, strokeWidth=s.get("width", 1.4),
                               strokeDashArray=s.get("dash")))
        if s.get("markers", True):
            for i, v in enumerate(s["values"]):
                if v is not None:
                    d.add(Circle(X(i), Y(v), 1.3 if s.get("width", 1.4) >= 1.6 else 0.9, fillColor=col,
                                 strokeColor=colors.white, strokeWidth=0.3))
    if legend:
        x = 7
        y = height - 24
        for i, s in enumerate(series):
            col = s["_col"]
            if s["type"] == "bar":
                d.add(Rect(x, y, 7, 5, fillColor=col, strokeColor=None))
            elif s["type"] == "tick":
                d.add(Line(x, y + 2.5, x + 9, y + 2.5, strokeColor=col, strokeWidth=1.4))
            else:
                d.add(Line(x, y + 2.5, x + 9, y + 2.5, strokeColor=col, strokeWidth=1.6, strokeDashArray=s.get("dash")))
            d.add(String(x + 11, y, s["name"], fontName=FONT, fontSize=6.2, fillColor=INK))
            x += 15 + len(s["name"]) * 6.0
    return d


class ChartRow(Flowable):
    """横に並べたグラフ。残りの高さが min_h 以上ならそのページに収め、足りなければ次ページへ"""

    def __init__(self, builders, W, min_h, max_h, gap=3 * mm):
        super().__init__()
        self.builders, self.W, self.min_h, self.max_h, self.gap = builders, W, min_h, max_h, gap
        self.h = max_h

    def wrap(self, aw, ah):
        if ah >= self.max_h:
            self.h = self.max_h
        elif ah >= self.min_h:
            self.h = ah - 2
        else:
            self.h = self.max_h
        return self.W, self.h

    def draw(self):
        n = len(self.builders)
        cw = (self.W - self.gap * (n - 1)) / n
        for i, b in enumerate(self.builders):
            renderPDF.draw(b(cw, self.h), self.canv, i * (cw + self.gap), 0)


# ===========================================================================
# 文書（ヘッダー・フッター・ページ番号）
# ===========================================================================
class _NumberedCanvas(rl_canvas.Canvas):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._saved = []

    def showPage(self):
        self._saved.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        n = len(self._saved)
        for state in self._saved:
            self.__dict__.update(state)
            w, _ = self._pagesize
            self.setFont(FONT, 6.6)
            self.setFillColor(MUTED)
            self.drawRightString(w - 10 * mm, 6.5 * mm, f"{self._pageNumber} / {n}")
            super().showPage()
        super().save()


class Marker(Flowable):
    """描画時にページ見出し（右上の日付など）を差し替える"""

    def __init__(self, doc, **kw):
        super().__init__()
        self.mdoc, self.kw = doc, kw

    def wrap(self, aw, ah):
        return 0, 0

    def draw(self):
        self.mdoc.page_info.update(self.kw)


def orient_size(orient):
    return portrait(A4) if orient == "portrait" else landscape(A4)


class Doc:
    def __init__(self, store, title, period, status="", orient="landscape", kind="月報"):
        self.store = store
        self.title = title
        self.kind = kind
        self.page_info = {"period": period, "status": status}
        self.pagesize = orient_size(orient)
        self.portrait = orient == "portrait"
        self.buf = io.BytesIO()
        self.margin = 10 * mm
        self.W = self.pagesize[0] - 2 * self.margin
        self.doc = BaseDocTemplate(self.buf, pagesize=self.pagesize, leftMargin=self.margin, rightMargin=self.margin,
                                   topMargin=19 * mm, bottomMargin=12 * mm, title=title,
                                   author=store.s.get("hospital_name") or "", creator="MedStat")
        frame = Frame(self.margin, 12 * mm, self.W, self.pagesize[1] - 31 * mm, id="f", leftPadding=0,
                      rightPadding=0, topPadding=0, bottomPadding=0)
        self.doc.addPageTemplates([PageTemplate(id="p", frames=[frame], onPageEnd=self._deco)])
        self.now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    def _deco(self, canv, doc):
        canv.saveState()
        w, h = self.pagesize
        m = self.margin
        hosp = self.store.s.get("hospital_name") or ""
        # 左：病院名と帳票名
        canv.setFillColor(MUTED)
        canv.setFont(FONT, 7.5)
        canv.drawString(m, h - 9 * mm, hosp)
        canv.setFillColor(NAVY)
        canv.setFont(FONT_B, 14)
        canv.drawString(m, h - 15 * mm, self.title)
        # 右：期間とステータス
        period = self.page_info.get("period") or ""
        status = self.page_info.get("status") or ""
        x = w - m
        if status:
            col = next((c for k, c in STATUS_COLORS.items() if k in status), ACCENT)
            tw = pdfmetrics.stringWidth(status, FONT_B, 7.5) + 8
            canv.setFillColor(col)
            canv.roundRect(x - tw, h - 15.6 * mm, tw, 5 * mm, 2.2, stroke=0, fill=1)
            canv.setFillColor(colors.white)
            canv.setFont(FONT_B, 7.5)
            canv.drawCentredString(x - tw / 2, h - 14.1 * mm, status)
            x -= tw + 3 * mm
        canv.setFillColor(INK)
        canv.setFont(FONT_B, 10.5)
        canv.drawRightString(x, h - 14.6 * mm, period)
        canv.setStrokeColor(NAVY)
        canv.setLineWidth(1.2)
        canv.line(m, h - 17.2 * mm, w - m, h - 17.2 * mm)
        canv.setStrokeColor(ACCENT)
        canv.setLineWidth(0.4)
        canv.line(m, h - 17.9 * mm, w - m, h - 17.9 * mm)
        # フッター
        canv.setStrokeColor(C_GRID)
        canv.setLineWidth(0.4)
        canv.line(m, 9.5 * mm, w - m, 9.5 * mm)
        canv.setFont(FONT, 6.6)
        canv.setFillColor(MUTED)
        foot = self.store.s.get("report_footer") or ""
        canv.drawString(m, 6.5 * mm, f"出力日時 {self.now}" + (f"　{foot}" if foot else ""))
        canv.drawCentredString(w / 2, 6.5 * mm, f"{self.kind}　MedStat")
        canv.restoreState()

    def build(self, story):
        self.doc.build(story, canvasmaker=_NumberedCanvas)
        return self.buf.getvalue()


def _status_short(label):
    if not label:
        return ""
    if "確定" in label:
        return "確定"
    if "修正" in label:
        return "修正中"
    if "速報" in label:
        return "速報"
    return label


# ===========================================================================
# 月報
# ===========================================================================
def _basis_note(rep):
    return (f"稼働率 ＝ {rep['basis_label']} ÷（病床数 × 日数）。累計平均は年度初月〜当月の延べ病床数で算出。"
            f"集計ルール：{'／'.join(rep['rules'][1:4])}。")


def monthly_kpis(rep, W, portrait):
    t = rep["ip_total"]
    k = {x["name"]: x for x in rep["kpis"]}
    s = rep["op_summary"]
    o = rep["op_total"]
    items = []
    if rep["has_ip"]:
        items.append(("病床稼働率（当月）", fp(t["occ"]).rstrip("%"), "%",
                      "前年同月 " + fp(k["occupancy"]["prev_year"]) + " " + diff_html(k["occupancy"]["yoy"])
                      if "occupancy" in k else "", ACCENT))
        tgt = t.get("target_occ")
        items.append(("稼働率（年度累計）", fp(t["cum_occ"]).rstrip("%"), "%",
                      (f"目標 {fp(tgt)} " + diff_html(t["target_diff"])) if tgt is not None else
                      ("前年同期 " + fp(t["prev_occ"])), C_GOOD if (t.get("target_diff") or 0) >= 0 else C_BAD))
        dc = k.get("daily_census", {})
        items.append(("1日平均在院患者数", fn(dc.get("value")), "人",
                      "前年同月 " + fn(dc.get("prev_year")) + " " + diff_html(dc.get("yoy"), True, 1, ""), ACCENT))
        items.append(("新入院／退院", fi(t["admissions"]), f"／{fi(t['discharges'])} 人",
                      "平均在院日数 " + fn(t["alos"]) + "日", ACCENT))
    if rep["has_op"]:
        od = k.get("op_daily", {})
        items.append(("1日平均外来患者数", fn(s["daily"]), "人",
                      "前年同月 " + fn(od.get("prev_year")) + " " + diff_html(od.get("yoy"), True, 1, ""), HX("#d0731b")))
        items.append(("外来患者数（当月）", fi(o["total"]), "人",
                      (f"目標達成率 {fp(o['ach_m'])}" if o.get("ach_m") is not None else f"初診率 {fp(s['first_rate'])}"),
                      HX("#d0731b")))
    return kpi_strip(items, W, per_row=3 if portrait else 6)


def page_inpatient(rep, W, portrait):
    wards = rep["wards"]
    has_base = rep["base"] is not None
    nw = len(wards)
    fy, bfy = rep["fy"], rep["baseline_fy"]
    rows = rep["dept_rows"] + [dict(rep["ip_total"], name="合計")]
    story = [monthly_kpis(rep, W, portrait)]
    story.append(sec("診療科別 入院患者数", W, f"当月 {rep['days']}日" + ("（日報入力済み分）" if rep["partial"] else "")))
    wh = [H(w["name"] + ("\n" + w["type"] if w["type"] not in ("一般",) else "")) for w in wards]
    cur_head = [H("診療科")] + wh + [H("在院\n患者数"), H("取扱\n患者数"), H("病床数"), H("稼働率\n(月次)"), H("平均\n在院日数")]
    cum_head = [H(f"{fy}年度\n累積取扱"), H("前年度同期\n累積取扱"), H(f"{fy}年度\n稼働率累積"), H("前年度同期\n稼働率")]
    if has_base:
        cum_head += [H(f"{bfy}年度\n同期累積取扱"), H(f"{bfy}年度\n同期稼働率")]

    def cur_cells(r):
        return [P(r["name"])] + [fi(v) for v in r["by_ward"]] + [fi(r["census"]), fi(r["handled"]), fi(r["beds"]),
                                                                 fp(r["occ"]), fn(r["alos"])]

    def cum_cells(r):
        out = [fi(r["cum_handled"]), fi(r["prev_handled"]), fp(r["cum_occ"]), fp(r["prev_occ"])]
        if has_base:
            out += [fi(r["base_handled"]), fp(r["base_occ"])]
        return out
    c0 = 1 + nw
    if not portrait:
        data = [cur_head + cum_head] + [cur_cells(r) + cum_cells(r) for r in rows]
        widths = [24] + [15] * nw + [14, 14, 11, 13, 13] + [17, 17, 16, 16] + ([17, 16] if has_base else [])
        bands = [(c0 + 3, c0 + 3, C_CUM), (c0 + 5, c0 + 5, C_CUM), (c0 + 6, c0 + 6, C_PREV), (c0 + 7, c0 + 7, C_CUM),
                 (c0 + 8, c0 + 8, C_PREV)] + ([(c0 + 9, c0 + 10, C_BASE)] if has_base else [])
        story.append(grid_table(data, widths, W, bands=bands))
    else:
        data = [cur_head] + [cur_cells(r) for r in rows]
        story.append(grid_table(data, [26] + [16] * nw + [15, 15, 12, 14, 14], W, bands=[(c0 + 3, c0 + 3, C_CUM)]))
        story.append(Spacer(1, 2 * mm))
        data = [[H("診療科")] + cum_head] + [[P(r["name"])] + cum_cells(r) for r in rows]
        bands = [(1, 1, C_CUM), (2, 2, C_PREV), (3, 3, C_CUM), (4, 4, C_PREV)] + ([(5, 6, C_BASE)] if has_base else [])
        story.append(grid_table(data, [26, 22, 22, 20, 20] + ([22, 20] if has_base else []), W, bands=bands))

    # 病棟別
    story.append(sec("病棟別 稼働状況", W))
    cols = wards + [dict(rep["ip_total"], name="合計", type="")]
    head = [H("項目")] + [H(c["name"]) for c in cols]
    items = [
        ("在院患者数", lambda c: fi(c["census"]), None),
        ("取扱患者数", lambda c: fi(c["handled"]), None),
        ("配分病床", lambda c: fi(c["beds"]), None),
        ("稼働率（月次）", lambda c: fp(c["occ"]), C_CUM),
        (f"取扱患者数（{fy}年度累積）", lambda c: fi(c["cum_handled"]), C_CUM),
        ("取扱患者数（前年度同期間累積）", lambda c: fi(c["prev_handled"]), C_PREV),
        (f"稼働率（{fy}年度累積平均）", lambda c: fp(c["cum_occ"]), C_CUM),
        ("稼働率（前年度同期間累積平均）", lambda c: fp(c["prev_occ"]), C_PREV),
        (f"{fy}年度 事業計画目標値（以上）", lambda c: fp(c["target_occ"]), C_TGT),
        ("目標値と年度累積平均の差", lambda c: arrow(c["target_diff"]), C_TGT),
    ]
    if has_base:
        items += [(f"{bfy}年度同期間 累積取扱患者数", lambda c: fi(c["base_handled"]), C_BASE),
                  (f"{bfy}年度同期間 稼働率累積平均", lambda c: fp(c["base_occ"]), C_BASE)]
    items += [("平均在院日数（月次）", lambda c: fn(c["alos"]), None),
              ("平均在院日数（年度累積）", lambda c: fn(c["alos_cum"]), None)]
    if any((c.get("newborn") or 0) for c in cols):
        items.append(("新生児 延数", lambda c: fi(c.get("newborn")), None))
    data = [head]
    extra = []
    for i, (label, f, bg) in enumerate(items, start=1):
        data.append([P(label)] + [f(c) for c in cols])
        if bg is not None:
            extra.append(("BACKGROUND", (0, i), (-2, i), bg))
    extra += [("BACKGROUND", (-1, 1), (-1, -1), C_TOTAL), ("FONTNAME", (-1, 1), (-1, -1), FONT_B),
              ("LINEBEFORE", (-1, 0), (-1, -1), 0.9, NAVY)]
    lw = 56 if not portrait else 50
    story.append(grid_table(data, [lw] + [24] * len(cols), W, zebra=False, total_rows=0, extra=extra,
                            fill=portrait or len(cols) > 6, max_scale=1.2))
    story.append(Spacer(1, 1.5 * mm))
    story.append(note(_basis_note(rep) + f" 年度累計 {rep['cum_days']}日。"))
    return story


def page_outpatient(rep, W, portrait):
    has_base = rep["base"] is not None
    fy, bfy = rep["fy"], rep["baseline_fy"]
    rows = rep["op_rows"] + [dict(rep["op_total"], name="計")]
    story = [sec("診療科別 外来患者数", W, f"外来診療日数 {rep['op_summary']['op_days']}日")]
    h1 = [H("診療科"), H("時間内"), "", "", H("時間外"), "", "", H("救急車\n〔再掲〕"), H("入院中\n他科受診"),
          H("外来\n合計"), H("1日\n平均"), H("初診率")]
    h2 = ["", H("初診"), H("再診"), H("計"), H("初診"), H("再診"), H("計"), "", "", "", "", ""]
    cum_h = [H(f"{fy}年度\n累積"), H("前年度\n同期累積"), H("前年度比")] + \
        ([H(f"{bfy}年度\n同期累積"), H("基準\n年度比")] if has_base else [])

    def cur_cells(r):
        return [P(r["name"]), fi(r["first_in"]), fi(r["revisit_in"]), fi(r["in_total"]), fi(r["first_out"]),
                fi(r["revisit_out"]), fi(r["out_total"]), fi(r["ambulance"]), fi(r["inpatient_consult"]),
                fi(r["total"]), fn(r["daily"]), fp(r["first_rate"])]

    def cum_cells(r):
        return [fi(r["cum"]), fi(r["prev"]), fp(r["ratio"])] + ([fi(r["base"]), fp(r["base_ratio"])] if has_base else [])

    spans = [("SPAN", (1, 0), (3, 0)), ("SPAN", (4, 0), (6, 0)), ("SPAN", (0, 0), (0, 1))]
    if not portrait:
        data = [h1 + cum_h, h2 + [""] * len(cum_h)] + [cur_cells(r) + cum_cells(r) for r in rows]
        for c in list(range(7, 12)) + list(range(12, 12 + len(cum_h))):
            spans.append(("SPAN", (c, 0), (c, 1)))
        widths = [26] + [12] * 6 + [14, 14, 15, 12, 12] + [16, 16, 14] + ([16, 13] if has_base else [])
        bands = [(9, 9, HX("#f3f6f9")), (12, 12, C_CUM), (13, 13, C_PREV)] + ([(15, 16, C_BASE)] if has_base else [])
        story.append(grid_table(data, widths, W, head_rows=2, bands=bands, extra=spans))
    else:
        data = [h1, h2] + [cur_cells(r) for r in rows]
        for c in range(7, 12):
            spans.append(("SPAN", (c, 0), (c, 1)))
        story.append(grid_table(data, [26] + [12] * 6 + [14, 14, 15, 12, 12], W, head_rows=2,
                                bands=[(9, 9, HX("#f3f6f9"))], extra=spans))
        story.append(Spacer(1, 2 * mm))
        data = [[H("診療科")] + cum_h] + [[P(r["name"])] + cum_cells(r) for r in rows]
        bands = [(1, 1, C_CUM), (2, 2, C_PREV)] + ([(4, 5, C_BASE)] if has_base else [])
        story.append(grid_table(data, [26, 22, 22, 18] + ([22, 18] if has_base else []), W, bands=bands,
                                fill=False))

    s = rep["op_summary"]
    o = rep["op_total"]
    story.append(sec("外来サマリー", W))
    data = [[H("項目"), H("当月"), H(f"{fy}年度累計"), H("前年度同期間"), H(f"{bfy}年度同期間" if has_base else "基準年度"),
             H("備考")]]
    data.append([P("外来診療日数"), f"{s['op_days']}日", f"{s['op_days_cum']}日", "", "", ""])
    data.append([P("1日平均外来患者数"), fn(s["daily"]), fn(s["daily_cum"]), fn(s["daily_prev"]), fn(s["daily_base"]),
                 P(f"目標 {fn(s['target_daily'])}人/日" if s.get("target_daily") else "")])
    data.append([P("外来患者数（目標）"), fi(o["target_m"]), fi(o["target_cum"]), "", "",
                 P(f"年間目標 {fi(s['target_annual'])}人" if s.get("target_annual") else "")])
    data.append([P("目標達成率"), fp(o["ach_m"]), fp(o["ach_cum"]), "", "", ""])
    data.append([P("初診率"), fp(s["first_rate"]), fp(s["first_rate_cum"]), fp(s["first_rate_prev"]),
                 fp(s["first_rate_base"]), ""])
    if s.get("first_vs_prev") is not None:
        data.append([P("初診／再診 前年同期比"), "", f"{fp(s['first_vs_prev'])}／{fp(s['revisit_vs_prev'])}", "", "", ""])
    story.append(grid_table(data, [44, 22, 26, 24, 24, 48], W, total_rows=0, zebra=False,
                            bands=[(2, 2, C_CUM), (3, 3, C_PREV)],
                            extra=[("BACKGROUND", (0, 3), (-1, 4), C_TGT)], fill=False))
    story.append(Spacer(1, 1.5 * mm))
    story.append(note(f"外来患者数合計 ＝ {rep['op_total_label']}（救急車来院は再掲）。初診率 ＝ 初診 ÷ 外来患者数合計。"))
    return story


MOVE_ROWS = [("入院", "admissions", "i"), ("転科（入）", "tin_dept", "i"), ("転棟（入）", "tin_ward", "i"),
             ("退院", "discharges", "i"), ("　うち死亡", "deaths", "i"), ("転科（出）", "tout_dept", "i"),
             ("転棟（出）", "tout_ward", "i"), ("　同日入退院", "sameday", "i"),
             ("在院患者数", "patient_days", "i"), ("取扱患者数", "handled", "i"),
             ("1日平均在院患者数", "daily_census", "n"), ("平均在院日数（月次）", "alos", "n"),
             ("平均在院日数（年度累積）", "alos_cum", "n"), ("死亡退院率", "death_rate", "p")]
NB_ROWS = [("新生児 延数", "nb_days", "i"), ("新生児 入院（出生）", "nb_adm", "i"), ("新生児 退院", "nb_dis", "i")]


def _move_table(title, cols, total, W, newborn=False, portrait=False):
    cols = list(cols) + [("計", total)]
    data = [[H(title)] + [H(n) for n, _ in cols]]
    rows = MOVE_ROWS + (NB_ROWS if newborn else [])
    for label, key, kind in rows:
        line = [P(label)]
        for _, c in cols:
            v = None if c is None else c.get(key)
            line.append(fi(v) if kind == "i" else (fn(v) if kind == "n" else fp(v)))
        data.append(line)
    n = len(cols)
    extra = [("BACKGROUND", (0, 9), (-2, 10), C_TOTAL), ("BACKGROUND", (0, 11), (-2, 14), C_CUM),
             ("BACKGROUND", (-1, 1), (-1, -1), C_TOTAL), ("FONTNAME", (-1, 1), (-1, -1), FONT_B),
             ("LINEBEFORE", (-1, 0), (-1, -1), 0.9, NAVY), ("LINEABOVE", (0, 9), (-1, 9), 0.7, C_OUTER),
             ("TEXTCOLOR", (0, 5), (-1, 5), MUTED), ("TEXTCOLOR", (0, 8), (-1, 8), MUTED)]
    return grid_table(data, [36] + [22] * n, W, zebra=False, total_rows=0, extra=extra, font=7.0,
                      fill=portrait or n > 7, max_scale=1.15, pad=None if portrait else 1.0)


def page_movement(rep, W, portrait):
    return [sec("病棟別 患者動態", W, f"稼働日数 {rep['days']}日"),
            _move_table("病棟", rep["move_wards"], rep["move_total"], W, rep["has_newborn"], portrait),
            sec("診療科別 患者動態", W),
            _move_table("診療科", rep["move_depts"], rep["move_total"], W, False, portrait),
            Spacer(1, 1.5 * mm),
            note("平均在院日数 ＝ 在院患者延数 ÷ {（入＋出）÷ 2}。病院全体は新入院・退院、病棟は転棟、診療科は転科を入出に含む。"
                 "死亡退院率 ＝ 死亡 ÷ 退院。")]


LEVEL_JP = {"alert": ("要対応", "#b3261e", "#fbe4e2"), "warn": ("注意", "#b86e00", "#fff1d9"),
            "good": ("好調", "#1f7a4a", "#e0f2e8"), "info": ("参考", "#4a5866", "#eef1f5")}


def page_kpi(rep, fnd, W, portrait, max_findings=40):
    story = []
    if rep.get("note"):
        t = Table([[P(f"<b>備考</b>　{rep['note']}")]], colWidths=[W])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), HX("#fff8e6")), ("BOX", (0, 0), (-1, -1), 0.5, HX("#e8c77a")),
                               ("LEFTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 4),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        story += [t, Spacer(1, 2 * mm)]
    lw = W if portrait else W * 0.56
    rw = W if portrait else W - lw - 4 * mm
    left = [sec("主要指標", lw)]
    data = [[H("指標"), H("当月"), H("前月"), H("前年同月"), H("前年同月差"), H("年度累計"), H("前年同期"), H("累計差")]]
    for k in rep["kpis"]:
        nd, unit = k["nd"], k["unit"]
        u = "" if unit in ("人", "件", "回", "倍", "日") else unit

        def f(v):
            return "" if v is None else f"{v:,.{nd}f}{u}"
        good_up = k["direction"] != "down"
        pt = "pt" if unit == "%" else ""
        data.append([P(f"{k['label']}<font color='#5b6673'>（{unit}）</font>"), f(k["value"]), f(k["prev_month"]),
                     f(k["prev_year"]),
                     arrow(k["yoy"], good_up, nd, pt) if k["direction"] != "none" else
                     ("" if k["yoy"] is None else f"{k['yoy']:+,.{nd}f}"),
                     f(k["cum"]), f(k["prev_cum"]),
                     arrow(k["cum_diff"], good_up, nd, pt) if k["direction"] != "none" else
                     ("" if k["cum_diff"] is None else f"{k['cum_diff']:+,.{nd}f}")])
    left.append(grid_table(data, [46, 16, 16, 16, 21, 18, 18, 21], lw, total_rows=0, font=7.0,
                           bands=[(5, 5, C_CUM), (6, 6, C_PREV)], extra=[("FONTNAME", (1, 1), (1, -1), FONT_B)]))
    right = [sec("自動所見", rw, f"{len(fnd)}件")]
    st_badge = {lv: ParagraphStyle("b" + lv, fontName=FONT_B, fontSize=6.8, leading=8.5, alignment=TA_CENTER,
                                   textColor=HX(c)) for lv, (_, c, _) in LEVEL_JP.items()}
    fdata = [[H("区分"), H("対象"), H("所見（自動判定）")]]
    extra = []
    for i, x in enumerate(fnd[:max_findings], start=1):
        lj, col, bg = LEVEL_JP.get(x["level"], ("", "#000", "#fff"))
        fdata.append([Paragraph(rl_safe(lj), st_badge.get(x["level"], ST_CELL)), P(f"{x['who']}・{x['metric']}"),
                      P(f"<font color='#5b6673'>［{x['kind']}］</font>{x['msg']}")])
        extra.append(("BACKGROUND", (0, i), (0, i), HX(bg)))
    if len(fdata) == 1:
        fdata.append(["", "", P("特記事項なし")])
    extra += [("ALIGN", (0, 1), (-1, -1), "LEFT"), ("VALIGN", (0, 1), (-1, -1), "TOP")]
    right.append(grid_table(fdata, [14, 40, 120], rw, total_rows=0, zebra=False, extra=extra, font=7.0))
    if portrait:
        story += left + right
    else:
        outer = Table([[left, "", right]], colWidths=[lw, 4 * mm, rw])
        outer.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        story.append(outer)
    story.append(Spacer(1, 1.5 * mm))
    msg = ("所見は季節調整後の値を過去24か月の平均±σと比較（z値）、6か月連続の上昇・下降、8か月連続の片寄り、"
           "直近12か月の回帰傾向（p<0.05）、目標との比較と年度末着地予測（前年同月×対前年比）から自動生成しています。"
           "判断の参考情報であり、原因の確認は現場でお願いします。")
    if len(fnd) > max_findings:
        msg = f"所見は上位 {max_findings} 件を表示（全 {len(fnd)} 件はWeb画面で確認できます）。" + msg
    story.append(note(msg))
    return story


def _trend_builders(store, ym, fy):
    occ = chart_series(store, "occupancy", "H", ym)
    opd = chart_series(store, "op_daily", "H", ym)

    def overlay(ch):
        out = []
        for i, o in enumerate(ch["overlay"]):
            nm = f"{o['fy']}年度" + ("（基準）" if o["fy"] == store.baseline_fy and o["fy"] < fy - 2 else "")
            out.append({"type": "line", "name": nm, "values": o["vals"], "width": 2.0 if i == 0 else 1.0,
                        "dash": None if i == 0 else [2.5, 1.8], "markers": i == 0})
        return out
    months = [add_months(ym, -i) for i in range(23, -1, -1)]
    labels = [short_ym(m) for m in months]
    tgt = store.target(fy, "occupancy")
    wser = [{"type": "line", "name": w.name, "values": store.series("occupancy", ("w", w.id), months), "width": 1.3}
            for w in store.wards if w.active][:6]
    alos = store.series("alos", "H", months)
    adm = store.series("daily_admissions", "H", months)
    return [
        lambda w, h: chart(w, h, "病床稼働率（病院全体）年度比較", occ["month_labels"], overlay(occ), "%",
                           refs=[(tgt, f"目標 {tgt:g}%", C_BAD)] if tgt else (), label_every=1),
        lambda w, h: chart(w, h, "1日平均外来患者数 年度比較", opd["month_labels"], overlay(opd), "", label_every=1),
        lambda w, h: chart(w, h, "病棟別 稼働率（直近24か月）", labels, wser, "%", label_every=3),
        lambda w, h: chart(w, h, "平均在院日数・1日平均新入院（直近24か月）", labels,
                           [{"type": "bar", "name": "1日平均新入院（人）", "values": adm, "color": HX("#c9d9ee")},
                            {"type": "line", "name": "平均在院日数（日）", "values": alos, "width": 1.8}], "",
                           label_every=3),
    ]


def page_trend(store, rep, W, portrait, avail_h):
    b = _trend_builders(store, rep["ym"], rep["fy"])
    h = (avail_h - 26 * mm) / (2 if not portrait else 2)
    return [sec("推移グラフ", W), ChartRow(b[:2], W, h * 0.6, h), Spacer(1, 3 * mm), ChartRow(b[2:], W, h * 0.6, h)]


def page_custom(rep, W, portrait):
    if not rep["custom_rows"]:
        return []
    data = [[H("指標"), H("対象"), H("当月"), H("前年同月"), H("年度累計"), H("前年同期累計"), H("前年同期比")]]
    for r in rep["custom_rows"]:
        m = r["metric"]
        nd = m.decimals

        def f(v):
            return "" if v is None else f"{v:,.{nd}f}"
        ratio = (r["cum"] / r["prev_cum"] * 100) if (r["cum"] is not None and r["prev_cum"]) else None
        data.append([P(f"{m.name}（{m.unit}）" if m.unit else m.name), P(r["ref"]), f(r["value"]), f(r["prev_year"]),
                     f(r["cum"]), f(r["prev_cum"]), fp(ratio)])
    return [sec("その他の指標", W),
            grid_table(data, [56, 36, 22, 22, 24, 24, 20], W, total_rows=0, bands=[(4, 4, C_CUM), (5, 5, C_PREV)],
                       left_cols=2, fill=portrait),
            Spacer(1, 1.5 * mm), note("年度累計は指標ごとの集計方法（合計／平均／最終月）で算出。")]


ALL_PAGES = ["inpatient", "outpatient", "movement", "kpi", "trend", "custom"]


def _orient(store, kind, orient):
    if orient in ("portrait", "landscape"):
        return orient
    return store.s.get(f"pdf_orient_{kind}") or ("landscape" if kind == "annual" else "portrait")


def monthly_pdf(store, ym, pages=None, orient=None):
    rep = monthly_report(store, ym)
    orient = _orient(store, "monthly", orient)
    pages = pages or [p for p in (store.s.get("pdf_pages") or ",".join(ALL_PAGES)).split(",") if p]
    doc = Doc(store, rep["title"] or "患者数報告", f"診療月 {ym_label(ym)}", _status_short(rep["status_label"]),
              orient, "月報")
    W, pt = doc.W, doc.portrait
    avail_h = doc.pagesize[1] - 31 * mm
    story = []

    def add(part):
        if not part:
            return
        if story:
            story.append(PageBreak())
        story.extend(part)
    if "inpatient" in pages and rep["has_ip"]:
        add(page_inpatient(rep, W, pt))
    if "outpatient" in pages and rep["has_op"]:
        add(page_outpatient(rep, W, pt))
    if "movement" in pages and rep["has_ip"]:
        add(page_movement(rep, W, pt))
    if "kpi" in pages:
        add(page_kpi(rep, findings(store, ym), W, pt))
    if "trend" in pages:
        add(page_trend(store, rep, W, pt, avail_h))
    if "custom" in pages:
        add(page_custom(rep, W, pt))
    if not story:
        story = [Paragraph("この月のデータがありません。", ST_SEC)]
    return doc.build(story)


# ===========================================================================
# 年報
# ===========================================================================
def annual_pdf(store, fy, orient=None):
    rep = annual_report(store, fy)
    orient = _orient(store, "annual", orient)
    doc = Doc(store, f"{fy}年度 患者数 年報", f"{ym_label(rep['months'][0])}〜{ym_label(rep['months'][-1])}",
              "確定" if rep["status"] == "published" else "速報", orient, "年報")
    W, pt = doc.W, doc.portrait
    mlabels = [f"{parse_ym(m)[1]}月" for m in rep["months"]]
    lw = 44 if not pt else 34
    mw = 15 if not pt else 11
    story = [sec("月別推移（病院全体）", W)]
    data = [[H("指標")] + [H(x) for x in mlabels] + [H("年度計\n／平均"), H("前年同期")]]
    for r in rep["rows"]:
        nd = r["nd"]

        def f(v):
            return "" if v is None else f"{v:,.{nd}f}"
        data.append([P(f"{r['label']}<font color='#5b6673'>（{r['unit']}）</font>")] + [f(v) for v in r["vals"]]
                    + [f(r["total"]), f(r["prev_total"])])
    story.append(grid_table(data, [lw] + [mw] * 12 + [17, 17], W, total_rows=0, font=7.0,
                            bands=[(13, 13, C_CUM), (14, 14, C_PREV)], extra=[("FONTNAME", (13, 1), (13, -1), FONT_B)]))
    story.append(sec("病棟別 稼働率／平均在院日数", W))
    data = [[H("病棟")] + [H(x) for x in mlabels] + [H("年度"), H("目標")]]
    extra = []
    for w in rep["ward_rows"]:
        i = len(data)
        data.append([P(w["name"] + " 稼働率")] + [fp(v) for v in w["occ"]] + [fp(w["occ_total"]), fp(w["target"])])
        data.append([P("　平均在院日数")] + [fn(v) for v in w["alos"]] + [fn(w["alos_total"]), ""])
        extra += [("BACKGROUND", (0, i), (-1, i), C_CUM), ("TEXTCOLOR", (0, i + 1), (-1, i + 1), MUTED)]
        for j, v in enumerate(w["occ"]):
            if v is not None and w["target"] is not None and v < w["target"]:
                extra.append(("TEXTCOLOR", (j + 1, i), (j + 1, i), C_BAD))
    story.append(grid_table(data, [lw] + [mw] * 12 + [17, 17], W, total_rows=0, zebra=False, font=7.0, extra=extra))
    story.append(note("赤字は目標未達の月。"))
    story.append(PageBreak())
    story.append(sec("診療科別 新入院・外来患者数", W))
    data = [[H("診療科")] + [H(x) for x in mlabels] + [H("年度計"), H("前年同期")]]
    extra = []
    for d in rep["dept_rows"]:
        i = len(data)
        data.append([P(d["name"] + " 新入院")] + [fi(v) for v in d["adm"]] + [fi(d["adm_total"]), fi(d["adm_prev"])])
        data.append([P("　外来")] + [fi(v) for v in d["op"]] + [fi(d["op_total"]), fi(d["op_prev"])])
        extra += [("BACKGROUND", (0, i), (-1, i), C_CUM)]
    story.append(grid_table(data, [lw] + [mw] * 12 + [17, 17], W, total_rows=0, zebra=False, font=6.8, extra=extra))
    last = rep["avail"][-1] if rep["avail"] else rep["months"][-1]
    story.append(PageBreak())
    story.extend(page_trend(store, {"ym": last, "fy": fy}, W, pt, doc.pagesize[1] - 31 * mm))
    return doc.build(story)


# ===========================================================================
# 日報
# ===========================================================================
def day_kpis(rep, W, portrait):
    t = rep["total"]
    o = rep["op_total"]
    beds = t.get("beds") or 0
    items = [
        ("在院患者数（24時）", fi(t.get("census")), "人",
         f"前日 {fi(t.get('prev'))}" + (f"／新生児 {fi(t.get('nb_census'))}" if t.get("nb_census") else ""), ACCENT),
        ("空床数", fi(t.get("vacant")), f"／{fi(beds)}床", "当日稼働率 " + fp(t.get("occ_day")), ACCENT),
        ("入院／退院", fi(t.get("admissions")), f"／{fi(t.get('discharges'))} 人", f"うち死亡 {fi(t.get('deaths'))}", ACCENT),
        ("当月 稼働率", fp(t.get("mtd_occ")).rstrip("%"), "%",
         f"1日平均 {fn(t.get('mtd_avg'))}人／前年 {fn(t.get('prev_year_avg'))}", ACCENT),
        ("年度累計 稼働率", fp(t.get("fy_occ")).rstrip("%"), "%",
         (f"目標 {fp(t.get('target'))} " + diff_html((t.get("fy_occ") or 0) - t["target"]))
         if t.get("target") is not None and t.get("fy_occ") is not None else "",
         C_GOOD if (t.get("target") is None or (t.get("fy_occ") or 0) >= t["target"]) else C_BAD),
        ("外来患者数", fi(o.get("total")), "人",
         f"当月1日平均 {fn(o.get('mtd_daily'))}／{rep['clinic_mtd']}診療日", HX("#d0731b")),
    ]
    return kpi_strip(items, W, per_row=3 if portrait else 6)


def _day_ward_tables(rep, W, portrait):
    t = rep["total"]
    rows = rep["wards"] + [dict(t, name="合計")]

    def cen(r):
        return fi(r.get("census")) + (f"<font size='5.5' color='#5b6673'>＋新{r['nb_census']}</font>" if r.get("nb_census") else "")
    today = [H("病棟"), H("病床"), H("前日\n在院"), H("入院"), H("転科\n入"), H("転棟\n入"), H("退院"), H("死亡"), H("転科\n出"),
             H("転棟\n出"), H("在院"), H("空床"), H("当日\n稼働率")]
    mtd = [H("当月\n延数"), H("当月\n1日平均"), H("当月\n稼働率"), H("当月\n入院"), H("当月\n退院"), H("平均\n在院日数"),
           H("年度\n稼働率"), H("目標")]

    def tcells(r):
        return [P(r["name"]), fi(r.get("beds")), fi(r.get("prev")), fi(r.get("admissions")), fi(r.get("tin_dept")),
                fi(r.get("tin_ward")), fi(r.get("discharges")), fi(r.get("deaths")), fi(r.get("tout_dept")),
                fi(r.get("tout_ward")), Paragraph(cen(r), ParagraphStyle("cb", parent=ST_CELL_R, fontName=FONT_B)),
                fi(r.get("vacant")), fp(r.get("occ_day"))]

    def mcells(r):
        return [fi(r.get("mtd_days")), fn(r.get("mtd_avg")), fp(r.get("mtd_occ")), fi(r.get("mtd_adm")),
                fi(r.get("mtd_dis")), fn(r.get("mtd_alos")), fp(r.get("fy_occ")), fp(r.get("target"))]
    out = []
    if not portrait:
        data = [today + mtd] + [tcells(r) + mcells(r) for r in rows]
        out.append(grid_table(data, [22, 10] + [11] * 8 + [14, 10, 13] + [13, 13, 13, 11, 11, 13, 13, 11], W,
                              bands=[(10, 10, HX("#f3f6f9")), (13, 18, C_CUM), (19, 20, C_TGT)]))
    else:
        data = [today] + [tcells(r) for r in rows]
        out.append(grid_table(data, [22, 11] + [11] * 8 + [16, 11, 14], W, bands=[(10, 10, HX("#f3f6f9"))]))
        out.append(Spacer(1, 1.6 * mm))
        data = [[H("病棟")] + mtd] + [[P(r["name"])] + mcells(r) for r in rows]
        out.append(grid_table(data, [22] + [16] * 8, W, bands=[(1, 6, C_CUM), (7, 8, C_TGT)]))
    return out


def _day_dept_op(rep, W, portrait):
    t = rep["total"]
    hd = [H("診療科"), H("前日\n在院"), H("入院"), H("退院"), H("死亡"), H("転入\n科・棟"), H("転出\n科・棟"), H("在院"),
          H("当月\n延数"), H("当月\n1日平均"), H("当月\n入院"), H("当月\n退院")]
    data = [hd]
    for r in rep["depts"] + [dict(t, name="合計")]:
        tin = (r.get("tin_dept") or 0) + (r.get("tin_ward") or 0)
        tout = (r.get("tout_dept") or 0) + (r.get("tout_ward") or 0)
        data.append([P(r["name"]), fi(r.get("prev")), fi(r.get("admissions")), fi(r.get("discharges")),
                     fi(r.get("deaths")), fi(tin), fi(tout), fi(r.get("census")), fi(r.get("mtd_days")),
                     fn(r.get("mtd_avg")), fi(r.get("mtd_adm")), fi(r.get("mtd_dis"))])
    dw = [22] + [10] * 7 + [12, 13, 11, 11]
    hd = [H("診療科"), H("時間内\n初診"), H("時間内\n再診"), H("時間外\n初診"), H("時間外\n再診"), H("救急車"),
          H("入院中\n他科"), H("外来計"), H("当月\n累計"), H("当月\n1日平均")]
    odata = [hd]
    rows = [r for r in rep["op_rows"] if r["total"] or r["mtd"] or r["ambulance"] or r["inpatient_consult"]]
    for r in rows + [rep["op_total"]]:
        odata.append([P(r["name"]), fi(r["first_in"]), fi(r["revisit_in"]), fi(r["first_out"]), fi(r["revisit_out"]),
                      fi(r["ambulance"]), fi(r["inpatient_consult"]), fi(r["total"]), fi(r["mtd"]), fn(r["mtd_daily"])])
    ow = [22] + [11] * 6 + [12, 13, 13]
    op_cap = "外来休診日" if not rep["clinic"] else f"外来計 ＝ {rep['rules'].op_total_label()}"
    if portrait:
        return [sec("診療科別", W), grid_table(data, dw, W, font=7.0, bands=[(7, 7, HX("#f3f6f9")), (8, 11, C_CUM)]),
                sec("外来", W, op_cap), grid_table(odata, ow, W, font=7.0, bands=[(7, 7, HX("#f3f6f9")), (8, 9, C_CUM)])]
    gap = 4 * mm
    lw = W * sum(dw) / (sum(dw) + sum(ow)) - gap / 2
    rw = W - lw - gap
    left = [sec("診療科別", lw), grid_table(data, dw, lw, font=7.0, bands=[(7, 7, HX("#f3f6f9")), (8, 11, C_CUM)])]
    right = [sec("外来", rw, op_cap), grid_table(odata, ow, rw, font=7.0, bands=[(7, 7, HX("#f3f6f9")), (8, 9, C_CUM)])]
    outer = Table([[left, "", right]], colWidths=[lw, gap, rw])
    outer.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    return [outer]


def day_chart_builders(rep):
    s = rep["series"]
    idx = s["index"]
    labels = s["labels"]
    refs = [(s["beds"], f"病床数 {s['beds']}", HX("#7a7f87"), [1, 0])]
    if s.get("target_census"):
        refs.append((s["target_census"], f"目標稼働率相当 {s['target_census']:.0f}", C_BAD))
    if s.get("prev_year_avg"):
        refs.append((s["prev_year_avg"], f"前年同月平均 {s['prev_year_avg']:.1f}", HX("#2b9a8c")))
    b1 = lambda w, h: chart(w, h, "当月の在院患者数（日別・24時）", labels,
                            [{"type": "line", "name": "在院患者数", "values": s["census"], "width": 2.0}], "",
                            refs=refs, highlight=idx, label_every=2)
    b4 = lambda w, h: chart(w, h, "当月の入院・退院（日別）", labels,
                            [{"type": "bar", "name": "入院", "values": s["admissions"], "color": HX("#5b8fd1")},
                             {"type": "bar", "name": "退院", "values": s["discharges"], "color": HX("#e8a46a")}], "",
                            highlight=idx, label_every=2)
    wards = rep["wards"]
    names = [w["name"] for w in wards]
    tgts = [w.get("target") for w in wards]
    b2 = lambda w, h: _ward_occ_chart(w, h, names, [x.get("occ_day") for x in wards], [x.get("mtd_occ") for x in wards],
                                      tgts)
    ops = [{"type": "bar", "name": "外来患者数", "values": s["op"],
            "colors": [HX("#e8a46a") if c else HX("#d9dde3") for c in s["clinic"]], "color": HX("#e8a46a")}]
    orefs = []
    if s.get("op_target_daily"):
        orefs.append((s["op_target_daily"], f"目標 {s['op_target_daily']:.0f}/日", C_BAD))
    if s.get("op_avg"):
        orefs.append((s["op_avg"], f"当月平均 {s['op_avg']:.0f}", HX("#1f5aa6")))
    b3 = lambda w, h: chart(w, h, "当月の外来患者数（日別・灰色は休診日）", labels, ops, "", refs=orefs, highlight=idx,
                            label_every=2)
    return b1, b4, b2, b3


def _ward_occ_chart(w, h, names, today, mtd, targets):
    d = chart(w, h, "病棟別 稼働率（当日・当月）", names,
              [{"type": "bar", "name": "当日", "values": today, "color": HX("#1f5aa6")},
               {"type": "bar", "name": "当月", "values": mtd, "color": HX("#9dbbe0")},
               {"type": "tick", "name": "目標", "values": targets, "color": C_BAD}],
              "%", label_every=1)
    return d


def _day_story(doc, rep, W, portrait, charts):
    story = [Marker(doc, period=rep["label"] + (f"　{rep['holiday']}" if rep["holiday"] else ""),
                    status=_status_short(rep["month_status"]) if rep["entered"] else "未入力")]
    flags = []
    if not rep["clinic"]:
        flags.append("外来休診日")
    if rep.get("note"):
        flags.append(f"メモ：{rep['note']}")
    if flags:
        t = Table([[P("　".join(flags))]], colWidths=[W])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), HX("#fff8e6")), ("BOX", (0, 0), (-1, -1), 0.5, HX("#e8c77a")),
                               ("LEFTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]))
        story += [t, Spacer(1, 2 * mm)]
    story.append(day_kpis(rep, W, portrait))
    story.append(sec("病棟別", W, f"当月累計 {rep['ip_days_mtd']}日分"))
    story += _day_ward_tables(rep, W, portrait)
    story += _day_dept_op(rep, W, portrait)
    notes = [f"退院は死亡を含む総数。稼働率の分子：{rep['rules'].basis_label()}。",
             f"前日在院の繰越元：{rep['prev_src'] or 'なし'}。{rep['ym'][:4]}年{int(rep['ym'][5:])}月の状態：{rep['month_status']}。"]
    if rep["checks"]:
        notes.append("入力チェック：" + "／".join(m for _, m in rep["checks"][:5]))
    story += [Spacer(1, 1.2 * mm), note("　".join(notes))]
    if charts:
        b1, b4, b2, b3 = day_chart_builders(rep)
        story.append(CondPageBreak(70 * mm))
        story.append(sec("グラフ", W))
        h = 72 * mm if portrait else 76 * mm
        story += [ChartRow([b1, b4], W, 48 * mm, h), Spacer(1, 2.5 * mm), ChartRow([b2, b3], W, 48 * mm, h)]
    return story


def daily_pdf(store, dates, orient=None, charts=None):
    from .daily import day_report
    orient = _orient(store, "daily", orient)
    if charts is None:
        charts = (store.s.get("daily_pdf_charts") or "1") == "1"
    doc = Doc(store, "日報（入院・外来患者数）", dates[0], "", orient, "日報")
    story = []
    for i, d in enumerate(dates):
        if i:
            story.append(PageBreak())
        story.extend(_day_story(doc, day_report(store, d), doc.W, doc.portrait, charts))
    return doc.build(story)
