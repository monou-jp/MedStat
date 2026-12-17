/* SPDX-License-Identifier: AGPL-3.0-or-later
 * Copyright (C) 2026 門王 (https://monou.jp/) */
/* MedStat 画面共通スクリプト */
(function () {
  "use strict";

  // ---------- 入力グリッド: Excel 貼り付け / Enter・矢印移動 / 小計 ----------
  function gridInputs(table) { return Array.from(table.querySelectorAll("input[data-r]")); }
  function cellAt(table, r, c) { return table.querySelector('input[data-r="' + r + '"][data-c="' + c + '"]'); }
  let dirty = false;

  function recalc(table) {
    const sums = {};
    gridInputs(table).forEach(function (inp) {
      const v = parseFloat((inp.value || "").replace(/,/g, "")) || 0;
      (inp.dataset.sum || "").split(" ").filter(Boolean).forEach(function (k) {
        sums[k] = (sums[k] || 0) + v;
      });
    });
    table.querySelectorAll("[data-total]").forEach(function (el) {
      const v = sums[el.dataset.total] || 0;
      el.textContent = v.toLocaleString("ja-JP");
    });
    // 外来の計（行ごと）
    table.querySelectorAll("tr[data-row-total]").forEach(function (tr) {
      let tin = 0, tout = 0;
      tr.querySelectorAll("input[data-kind]").forEach(function (inp) {
        const v = parseFloat(inp.value || "0") || 0;
        if (inp.dataset.kind === "in") tin += v;
        if (inp.dataset.kind === "out") tout += v;
      });
      const t = tr.querySelector("[data-rowsum]");
      if (t) t.textContent = (tin + tout).toLocaleString("ja-JP");
    });
  }

  window.msRecalcAll = function () { document.querySelectorAll("table.grid").forEach(recalc); };
  document.querySelectorAll("table.grid").forEach(function (table) {
    recalc(table);
    table.addEventListener("input", function (e) {
      if (e.target.matches("input")) {
        e.target.classList.add("changed"); dirty = true;
        if (window.msOnGridInput) window.msOnGridInput(e.target);
        recalc(table);
      }
    });
    table.addEventListener("keydown", function (e) {
      const t = e.target;
      if (!t.matches("input[data-r]")) return;
      const r = +t.dataset.r, c = +t.dataset.c;
      let nxt = null;
      if (e.key === "Enter" || e.key === "ArrowDown") nxt = cellAt(table, r + 1, c);
      else if (e.key === "ArrowUp") nxt = cellAt(table, r - 1, c);
      else if (e.key === "ArrowRight" && t.selectionStart === t.value.length) nxt = cellAt(table, r, c + 1);
      else if (e.key === "ArrowLeft" && t.selectionStart === 0) nxt = cellAt(table, r, c - 1);
      if (nxt) { e.preventDefault(); nxt.focus(); nxt.select(); }
    });
    table.addEventListener("paste", function (e) {
      const t = e.target;
      if (!t.matches("input[data-r]")) return;
      const text = (e.clipboardData || window.clipboardData).getData("text");
      if (!/[\t\n]/.test(text)) return;
      e.preventDefault();
      const rows = text.replace(/\r/g, "").replace(/\n$/, "").split("\n");
      const r0 = +t.dataset.r, c0 = +t.dataset.c;
      let n = 0;
      rows.forEach(function (line, i) {
        line.split("\t").forEach(function (val, j) {
          const cell = cellAt(table, r0 + i, c0 + j);
          if (cell) { cell.value = val.replace(/[,\s]/g, ""); cell.classList.add("changed"); n++; }
        });
      });
      dirty = true;
      if (window.msOnGridInput) window.msOnGridInput(t);
      recalc(table);
      const note = document.getElementById("paste-note");
      if (note) { note.textContent = n + " セルに貼り付けました"; setTimeout(function () { note.textContent = ""; }, 3000); }
    });
  });
  document.querySelectorAll("form[data-grid-form]").forEach(function (f) {
    f.addEventListener("submit", function () { dirty = false; });
  });
  window.addEventListener("beforeunload", function (e) {
    if (dirty) { e.preventDefault(); e.returnValue = ""; }
  });

  // ---------- 確認ダイアログ（data-confirm。名前などを JS 文字列に埋め込まないため） ----------
  document.addEventListener("click", function (e) {
    const el = e.target.closest ? e.target.closest("[data-confirm]") : null;
    if (el && !window.confirm(el.dataset.confirm)) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);

  // ---------- 月セレクタ ----------
  document.querySelectorAll("[data-nav-month]").forEach(function (el) {
    el.addEventListener("change", function () {
      const base = el.dataset.navMonth;
      if (base.indexOf("?") >= 0 || base.indexOf("=") >= 0) location.href = base + el.value;
      else location.href = base.replace("{ym}", el.value);
    });
  });

  // ---------- グラフ ----------
  const PALETTE = ["#1f5aa6", "#d0731b", "#7a7f87", "#2b9a8c", "#9b4fb0", "#c0392b", "#5d8f2f", "#b8860b"];
  window.MS_PALETTE = PALETTE;
  window.msChart = function (id, cfg) {
    const el = document.getElementById(id);
    if (!el || !window.Chart) return null;
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    Chart.defaults.font.size = 11;
    cfg.options = Object.assign({
      responsive: true, maintainAspectRatio: false, spanGaps: true,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { position: "top", labels: { boxWidth: 12 } } },
    }, cfg.options || {});
    return new Chart(el, cfg);
  };
})();
