# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""病院ごとのカウントルール（設定 → 計算の振る舞い）

保存する値は入力どおり（生データ）。ルールは集計時に適用するので、
ルールを変えても過去データを入れ直す必要はない。
"""


class Rules:
    def __init__(self, s, depts=None):
        self.mode = s.get("correction_mode") or "monthly"            # monthly | daily
        self.census_input = s.get("census_input") or "auto"           # auto | manual
        self.basis = s.get("occupancy_basis") or "handled"            # handled | census | admit
        self.death_in_dis = (s.get("rule_death_in_discharge") or "1") == "1"
        self.sameday_count = (s.get("rule_sameday") or "0") == "1"
        self.nb_inpatient = (s.get("rule_newborn_inpatient") or "0") == "1"
        self.nb_bed = (s.get("rule_newborn_bed") or "1") == "1"
        self.op_after = (s.get("op_include_after_hours") or "1") == "1"
        self.op_consult = (s.get("op_include_consult") or "0") == "1"
        nd = (s.get("newborn_dept") or "").strip()
        self.nb_dept = int(nd) if nd.isdigit() else None
        if self.nb_dept is None and depts:
            for kw in ("産", "小児", "新生児"):
                hit = [d for d in depts if kw in d.name]
                if hit:
                    self.nb_dept = hit[0].id
                    break

    # ---------- 入院 ----------
    def total_discharges(self, r):
        """退院数（死亡を含む総数）"""
        return r["discharges"] + (0 if self.death_in_dis else r["deaths"])

    def outflow(self, r):
        """在院数を減らす出（転科出・転棟出・退院・死亡）"""
        return self.total_discharges(r) + r["tout_dept"] + r["tout_ward"]

    def inflow(self, r):
        return r["admissions"] + r["tin_dept"] + r["tin_ward"]

    def calc_census(self, prev, r):
        return (prev or 0) + self.inflow(r) - self.outflow(r)

    def occ_numerator(self, census_days, discharges, admissions):
        if self.basis == "census":
            return census_days
        if self.basis == "admit":
            return census_days + admissions
        return census_days + discharges

    def basis_label(self):
        return {"handled": "取扱患者数（在院患者延数＋退院）", "census": "在院患者延数",
                "admit": "在院患者延数＋新入院"}[self.basis]

    # ---------- 外来 ----------
    def op_total(self, r):
        t = r["first_in"] + r["revisit_in"]
        if self.op_after:
            t += r["first_out"] + r["revisit_out"]
        if self.op_consult:
            t += r["inpatient_consult"]
        return t

    def op_first(self, r):
        return r["first_in"] + (r["first_out"] if self.op_after else 0)

    def op_total_label(self):
        parts = ["時間内"]
        if self.op_after:
            parts.append("時間外")
        if self.op_consult:
            parts.append("入院中他科受診")
        return "＋".join(parts)

    # ---------- ラベル ----------
    def dip_fields(self):
        """日報の入院入力欄 (key, ラベル)"""
        return [("admissions", "入院"), ("tin_dept", "転科(入)"), ("tin_ward", "転棟(入)"),
                ("discharges", "退院" + ("(死亡含)" if self.death_in_dis else "(生存)")),
                ("deaths", "うち死亡" if self.death_in_dis else "死亡退院"),
                ("tout_dept", "転科(出)"), ("tout_ward", "転棟(出)"), ("sameday", "同日入退院")]

    def ip_fields(self):
        """月報層の入院入力欄"""
        return [("patient_days", "在院患者延数")] + self.dip_fields() + [("end_census", "月末在院数")]

    def describe(self):
        out = [
            f"稼働率の分子：{self.basis_label()}",
            "死亡：退院に含む（内数）" if self.death_in_dis else "死亡：退院とは別に計上（外数）",
            "同日入退院：在院延数に1日加算" if self.sameday_count else "同日入退院：在院延数に含めない（24時在院のみ）",
            ("新生児：入院患者に含める" if self.nb_inpatient else "新生児：入院患者に含めない")
            + ("・病床稼働に含める" if (self.nb_bed or self.nb_inpatient) else "・病床稼働に含めない"),
            f"外来患者数：{self.op_total_label()}",
        ]
        return out
