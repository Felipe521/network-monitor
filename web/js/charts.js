// Gráficos em canvas, sem bibliotecas externas (a interface funciona sem internet).
//
// Regras seguidas aqui: um único eixo Y por gráfico; linhas de 2 px; grade em fio
// sólido e discreta; legenda sempre que houver duas ou mais séries; cursor com
// dica listando todas as séries; texto em tinta neutra (nunca na cor da série);
// toda série tem uma visão em tabela; lacunas de medição ficam em branco.

import { h, clear, icon, fill } from "./dom.js";
import * as fmt from "./fmt.js";

const registry = new Set();
let themeCache = null;

function theme() {
  if (!themeCache) {
    const cs = getComputedStyle(document.documentElement);
    const v = (name) => cs.getPropertyValue(name).trim();
    themeCache = {
      surface: v("--surface"), ink: v("--ink"), ink2: v("--ink-2"), ink3: v("--ink-3"),
      grid: v("--chart-grid"), axis: v("--chart-axis"),
      regionTest: v("--region-test"), regionOutage: v("--region-outage"),
      font: getComputedStyle(document.body).fontFamily,
      color: (name) => (name && name.startsWith("--") ? v(name) : name),
    };
  }
  return themeCache;
}

/** Chamar quando o tema muda: os gráficos releem as cores e se redesenham. */
export function refreshTheme() {
  themeCache = null;
  registry.forEach((chart) => chart.draw());
}

const TIME_STEPS = [1, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400,
  172800, 604800].map((s) => s * 1000);

function niceStep(span, target) {
  const raw = span / Math.max(1, target);
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const n = raw / pow;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * pow;
}

function finite(v) { return v !== null && v !== undefined && Number.isFinite(v); }

function nearestIndex(t, x) {
  let lo = 0, hi = t.length - 1;
  if (hi < 0) return -1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (t[mid] <= x) lo = mid; else hi = mid;
  }
  return Math.abs(t[hi] - x) < Math.abs(t[lo] - x) ? hi : lo;
}

export class TimeChart {
  /**
   * @param {HTMLElement} container
   * @param {object} opts  height, label, series[{key,name,color,type}], format(v), tickFormat(v),
   *                       min, max, minSpan, thresholds[{value,label}], legend, directLabels,
   *                       emptyText, table, withSeconds
   */
  constructor(container, opts) {
    this.opts = Object.assign({ height: 220, min: 0, max: null, minSpan: 1, legend: "auto", directLabels: false,
      table: true, emptyText: "Sem medições neste período.", format: (v) => fmt.num(v, 1),
      thresholds: [], withSeconds: false }, opts);
    this.series = this.opts.series.map((s) => Object.assign({ type: "line", visible: true }, s));
    this.data = { t: [], values: {}, bands: {}, regions: [], from: 0, to: 1, bucketMs: null };
    this.hover = -1;
    this.tableOpen = false;

    this.canvas = h("canvas", { tabindex: "0", role: "img", "aria-label": this.opts.label || "Gráfico" });
    this.tip = h("div", { class: "chart-tip", hidden: true });
    this.emptyEl = h("div", { class: "chart-empty", hidden: true }, this.opts.emptyText);
    this.plot = h("div", { class: "chart-plot", style: { height: this.opts.height + "px" } },
      this.canvas, this.emptyEl, this.tip);
    this.legendEl = h("div", { class: "chart-legend" });
    this.tableBtn = h("button", { class: "btn btn-quiet", type: "button", "aria-expanded": "false",
      onclick: () => this.toggleTable() }, icon("table"), "Tabela");
    this.tableEl = h("div", { class: "chart-table", hidden: true });
    this.root = h("div", { class: "chart" },
      h("div", { class: "chart-top" }, this.legendEl,
        this.opts.table ? h("div", { class: "chart-tools" }, this.tableBtn) : null),
      this.plot, this.tableEl);
    container.append(this.root);

    this.canvas.addEventListener("pointermove", (e) => this.onPointer(e));
    this.canvas.addEventListener("pointerleave", () => this.setHover(-1));
    this.canvas.addEventListener("keydown", (e) => this.onKey(e));
    this.canvas.addEventListener("blur", () => this.setHover(-1));
    this.observer = new ResizeObserver(() => this.draw());
    this.observer.observe(this.plot);
    registry.add(this);
    this.buildLegend();
  }

  destroy() {
    this.observer.disconnect();
    registry.delete(this);
    this.root.remove();
  }

  /** Troca as séries (ex.: os alvos mudaram nas configurações), preservando o que estava oculto. */
  setSeries(series) {
    const hidden = new Set(this.series.filter((s) => !s.visible).map((s) => s.key));
    this.series = series.map((s) => Object.assign({ type: "line", visible: !hidden.has(s.key) }, s));
    this.buildLegend();
    this.draw();
  }

  setThresholds(list) { this.opts.thresholds = list || []; this.draw(); }

  setLoading(on) { this.root.classList.toggle("is-stale", !!on); }

  setData(data) {
    this.data = Object.assign({ t: [], values: {}, bands: {}, regions: [], bucketMs: null }, data);
    const t = this.data.t;
    if (this.data.from == null) this.data.from = t.length ? t[0] : 0;
    if (this.data.to == null) this.data.to = t.length ? t[t.length - 1] + (this.data.bucketMs || 0) : 1;
    if (this.hover >= t.length) this.hover = -1;
    this.setLoading(false);
    this.buildLegend();
    this.draw();
    if (this.tableOpen) this.buildTable();
  }

  // ---------------------------------------------------------------- legenda
  buildLegend() {
    const showSeries = this.opts.legend === true || (this.opts.legend === "auto" && this.series.length >= 2);
    const th = theme();
    const items = [];
    if (showSeries) {
      for (const s of this.series) {
        const key = h("span", { class: "key" + (s.type === "bar" ? " is-bar" : ""), style: { background: th.color(s.color) } });
        items.push(h("button", { type: "button", "aria-pressed": String(s.visible),
          title: s.visible ? "Ocultar esta série" : "Mostrar esta série",
          onclick: () => { s.visible = !s.visible; this.buildLegend(); this.draw(); if (this.tableOpen) this.buildTable(); } },
          key, s.name));
      }
    }
    const kinds = new Set((this.data.regions || []).map((r) => r.kind));
    if (kinds.has("outage")) {
      items.push(h("button", { type: "button", disabled: true, style: { cursor: "default" } },
        h("span", { class: "key is-region", style: { background: th.regionOutage } }), "Queda de conexão"));
    }
    if (kinds.has("test")) {
      items.push(h("button", { type: "button", disabled: true, style: { cursor: "default" } },
        h("span", { class: "key is-region", style: { background: th.regionTest } }), "Teste de velocidade"));
    }
    fill(this.legendEl, items);
  }

  // ----------------------------------------------------------------- escala
  layout() {
    const th = theme();
    const w = Math.max(120, this.plot.clientWidth), hgt = this.opts.height;
    const ctx = this.canvas.getContext("2d");
    ctx.font = "12px " + th.font;

    let lo = Infinity, hi = -Infinity;
    for (const s of this.series) {
      if (!s.visible) continue;
      const arr = this.data.values[s.key] || [];
      for (let i = 0; i < arr.length; i++) if (finite(arr[i])) { if (arr[i] < lo) lo = arr[i]; if (arr[i] > hi) hi = arr[i]; }
      const band = this.data.bands && this.data.bands[s.key];
      if (band) {
        for (let i = 0; i < band.hi.length; i++) {
          if (finite(band.hi[i]) && band.hi[i] > hi) hi = band.hi[i];
          if (finite(band.lo[i]) && band.lo[i] < lo) lo = band.lo[i];
        }
      }
    }
    const hasData = hi !== -Infinity;
    if (!hasData) { lo = 0; hi = this.opts.minSpan; }
    let y0 = this.opts.min !== null ? this.opts.min : lo;
    let y1 = this.opts.max !== null ? this.opts.max : Math.max(hi + (hi - y0) * 0.08, y0 + this.opts.minSpan);
    const step = niceStep(y1 - y0, 4);
    if (this.opts.min === null) y0 = Math.floor(y0 / step) * step;
    if (this.opts.max === null) y1 = Math.ceil(y1 / step - 1e-9) * step;
    const ticks = [];
    for (let v = y0; v <= y1 + step * 1e-6; v += step) ticks.push(Math.abs(v) < step * 1e-9 ? 0 : v);

    const tickFormat = this.opts.tickFormat || fmt.tick;
    const labels = ticks.map((v) => tickFormat(v, step));
    const left = Math.ceil(Math.max(...labels.map((l) => ctx.measureText(l).width))) + 12;
    let right = 12;
    if (this.opts.directLabels && w >= 520) {
      const names = this.series.filter((s) => s.visible && s.type === "line").map((s) => ctx.measureText(s.name).width);
      if (names.length) right = Math.ceil(Math.max(...names)) + 18;
    }
    const top = 10, bottom = 24;
    const pw = Math.max(10, w - left - right), ph = Math.max(10, hgt - top - bottom);
    const from = this.data.from, to = Math.max(this.data.to, from + 1);
    return {
      w, hgt, left, right, top, bottom, pw, ph, from, to, y0, y1, ticks, labels, hasData,
      X: (t) => left + ((t - from) / (to - from)) * pw,
      Y: (v) => top + ph - ((v - y0) / (y1 - y0)) * ph,
    };
  }

  timeTicks(L) {
    const span = L.to - L.from;
    const maxTicks = Math.max(2, Math.floor(L.pw / 76));
    if (this.opts.elapsed) {      // eixo em segundos decorridos (curva do teste de velocidade)
      const es = niceStep(span, maxTicks), ticks = [];
      for (let t = Math.ceil(L.from / es) * es; t <= L.to + 1; t += es) ticks.push({ t, label: fmt.num(t / 1000, es < 1000 ? 1 : 0) + " s" });
      return ticks;
    }
    const step = TIME_STEPS.find((s) => span / s <= maxTicks) || TIME_STEPS[TIME_STEPS.length - 1];
    const offset = new Date(L.from).getTimezoneOffset() * 60000;
    const out = [];
    for (let t = Math.ceil((L.from - offset) / step) * step + offset; t <= L.to; t += step) {
      let label;
      if (step >= 86400000) label = fmt.day(t);
      else if (step < 60000) label = fmt.clock(t, true);
      else {
        const d = new Date(t);
        label = (d.getHours() === 0 && d.getMinutes() === 0 && span > 86400000 / 2) ? fmt.day(t) : fmt.clock(t);
      }
      out.push({ t, label });
    }
    return out;
  }

  // ---------------------------------------------------------------- desenho
  draw() {
    if (!this.root.isConnected) return;
    const th = theme();
    const L = this.L = this.layout();
    const dpr = window.devicePixelRatio || 1;
    const canvas = this.canvas, ctx = canvas.getContext("2d");
    if (canvas.width !== Math.round(L.w * dpr) || canvas.height !== Math.round(L.hgt * dpr)) {
      canvas.width = Math.round(L.w * dpr);
      canvas.height = Math.round(L.hgt * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, L.w, L.hgt);
    ctx.font = "12px " + th.font;
    this.emptyEl.hidden = L.hasData;

    // regiões (queda, teste de velocidade)
    for (const r of this.data.regions || []) {
      const a = Math.max(L.from, r.from), b = Math.min(L.to, r.to);
      if (b <= a) continue;
      ctx.fillStyle = r.kind === "outage" ? th.regionOutage : th.regionTest;
      ctx.fillRect(L.X(a), L.top, Math.max(2, L.X(b) - L.X(a)), L.ph);
    }

    // grade horizontal e rótulos do eixo Y
    ctx.lineWidth = 1;
    ctx.textBaseline = "middle";
    ctx.textAlign = "right";
    L.ticks.forEach((v, i) => {
      const y = Math.round(L.Y(v)) + 0.5;
      ctx.strokeStyle = i === 0 ? th.axis : th.grid;
      ctx.beginPath(); ctx.moveTo(L.left, y); ctx.lineTo(L.left + L.pw, y); ctx.stroke();
      ctx.fillStyle = th.ink3;
      ctx.fillText(L.labels[i], L.left - 8, y);
    });

    // eixo do tempo
    ctx.textBaseline = "top";
    ctx.textAlign = "center";
    for (const tick of this.timeTicks(L)) {
      const x = L.X(tick.t);
      if (x < L.left - 0.5 || x > L.left + L.pw + 0.5) continue;
      ctx.textAlign = x < L.left + 22 ? "left" : x > L.left + L.pw - 22 ? "right" : "center";
      ctx.strokeStyle = th.axis;
      ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, L.top + L.ph); ctx.lineTo(Math.round(x) + 0.5, L.top + L.ph + 4); ctx.stroke();
      ctx.fillStyle = th.ink3;
      ctx.fillText(tick.label, x, L.top + L.ph + 8);
    }

    // limites configurados
    for (const tr of this.opts.thresholds) {
      if (!finite(tr.value) || tr.value <= L.y0 || tr.value >= L.y1) continue;
      const y = Math.round(L.Y(tr.value)) + 0.5;
      ctx.save();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = th.ink3;
      ctx.beginPath(); ctx.moveTo(L.left, y); ctx.lineTo(L.left + L.pw, y); ctx.stroke();
      ctx.restore();
      ctx.textAlign = "left"; ctx.textBaseline = "bottom";
      ctx.fillStyle = th.ink3;
      ctx.fillText(tr.label, L.left + 6, y - 3);
    }

    ctx.save();
    ctx.beginPath(); ctx.rect(L.left, L.top - 4, L.pw, L.ph + 5); ctx.clip();
    const bucketMs = this.data.bucketMs || 0;
    const t = bucketMs ? this.data.t.map((x) => x + bucketMs / 2) : this.data.t;   // linhas no centro do balde
    const gapMs = this.data.gapMs || (bucketMs ? bucketMs * 1.5 : Infinity);
    const ends = [];
    for (const s of this.series) {
      if (!s.visible) continue;
      const arr = this.data.values[s.key] || [];
      const color = th.color(s.color);
      const band = this.data.bands && this.data.bands[s.key];
      if (band) this.drawBand(ctx, L, t, band, color, gapMs);
      if (s.type === "bar") this.drawBars(ctx, L, this.data.t, arr, color);
      else if (s.type === "points") this.drawPoints(ctx, L, t, arr, color, th);
      else {
        const end = this.drawLine(ctx, L, t, arr, color, gapMs);
        if (end) ends.push({ s, x: end.x, y: end.y });
      }
    }
    ctx.restore();

    if (this.opts.directLabels && L.w >= 520 && ends.length && ends.length <= 4) this.drawEndLabels(ctx, L, ends, th);
    if (this.hover >= 0 && this.hover < t.length) this.drawCursor(ctx, L, th);
  }

  /** Posição X do índice sob o cursor (centro do balde quando os dados são agregados). */
  cursorX(L, index) {
    return L.X(this.data.t[index] + (this.data.bucketMs ? this.data.bucketMs / 2 : 0));
  }

  drawLine(ctx, L, t, arr, color, gapMs) {
    ctx.strokeStyle = color; ctx.fillStyle = color;
    ctx.lineWidth = 2; ctx.lineJoin = "round"; ctx.lineCap = "round";
    let open = false, runLen = 0, last = null, prevT = null;
    const flushDot = () => { if (runLen === 1 && last) { ctx.beginPath(); ctx.arc(last.x, last.y, 1.6, 0, Math.PI * 2); ctx.fill(); } };
    ctx.beginPath();
    for (let i = 0; i < t.length; i++) {
      const v = arr[i];
      if (!finite(v) && this.opts.spanGaps) continue;   // série sem amostra neste instante: a linha segue até a próxima
      if (!finite(v) || t[i] < L.from - gapMs || t[i] > L.to + gapMs) { if (open) { ctx.stroke(); flushDot(); ctx.beginPath(); open = false; } runLen = 0; continue; }
      const x = L.X(t[i]), y = L.Y(v);
      if (open && prevT !== null && t[i] - prevT > gapMs) { ctx.stroke(); flushDot(); ctx.beginPath(); open = false; runLen = 0; }
      if (!open) { ctx.moveTo(x, y); open = true; } else ctx.lineTo(x, y);
      runLen++; last = { x, y }; prevT = t[i];
    }
    if (open) { ctx.stroke(); flushDot(); }
    return last;
  }

  drawBand(ctx, L, t, band, color, gapMs) {
    ctx.save();
    ctx.globalAlpha = 0.16; ctx.fillStyle = color;
    let start = -1;
    const fill = (a, b) => {
      if (b - a < 1) return;
      ctx.beginPath();
      for (let i = a; i <= b; i++) { const x = L.X(t[i]), y = L.Y(band.hi[i]); if (i === a) ctx.moveTo(x, y); else ctx.lineTo(x, y); }
      for (let i = b; i >= a; i--) ctx.lineTo(L.X(t[i]), L.Y(band.lo[i]));
      ctx.closePath(); ctx.fill();
    };
    for (let i = 0; i < t.length; i++) {
      const ok = finite(band.hi[i]) && finite(band.lo[i]) && !(start >= 0 && t[i] - t[i - 1] > gapMs);
      if (ok && start < 0) start = i;
      if (!ok && start >= 0) { fill(start, i - 1); start = finite(band.hi[i]) && finite(band.lo[i]) ? i : -1; }
    }
    if (start >= 0) fill(start, t.length - 1);
    ctx.restore();
  }

  drawBars(ctx, L, t, arr, color) {
    const bucket = this.data.bucketMs || (t.length > 1 ? t[1] - t[0] : (L.to - L.from) / 20);
    ctx.fillStyle = color;
    const base = L.Y(Math.max(L.y0, 0));
    for (let i = 0; i < t.length; i++) {
      const v = arr[i];
      if (!finite(v) || v === 0) continue;
      const x0 = L.X(t[i]), x1 = L.X(t[i] + bucket);
      const gap = x1 - x0 > 4 ? 1 : 0;
      const bw = Math.max(1, x1 - x0 - gap * 2), y = L.Y(v);
      const r = Math.min(4, bw / 2, Math.abs(base - y));
      ctx.beginPath();
      ctx.moveTo(x0 + gap, base); ctx.lineTo(x0 + gap, y + r);
      ctx.arcTo(x0 + gap, y, x0 + gap + r, y, r);
      ctx.lineTo(x0 + gap + bw - r, y);
      ctx.arcTo(x0 + gap + bw, y, x0 + gap + bw, y + r, r);
      ctx.lineTo(x0 + gap + bw, base);
      ctx.closePath(); ctx.fill();
    }
  }

  drawPoints(ctx, L, t, arr, color, th) {
    // linha fina de ligação + marcadores com anel na cor da superfície
    ctx.strokeStyle = color; ctx.lineWidth = 1.25; ctx.globalAlpha = 0.55;
    ctx.beginPath(); let open = false;
    for (let i = 0; i < t.length; i++) {
      if (!finite(arr[i])) continue;
      const x = L.X(t[i]), y = L.Y(arr[i]);
      if (!open) { ctx.moveTo(x, y); open = true; } else ctx.lineTo(x, y);
    }
    ctx.stroke(); ctx.globalAlpha = 1;
    for (let i = 0; i < t.length; i++) {
      if (!finite(arr[i])) continue;
      const x = L.X(t[i]), y = L.Y(arr[i]);
      ctx.beginPath(); ctx.arc(x, y, 6, 0, Math.PI * 2); ctx.fillStyle = th.surface; ctx.fill();
      ctx.beginPath(); ctx.arc(x, y, 4, 0, Math.PI * 2); ctx.fillStyle = color; ctx.fill();
    }
  }

  drawEndLabels(ctx, L, ends, th) {
    ends.sort((a, b) => a.y - b.y);
    const minGap = 14;
    for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < minGap) ends[i].y = ends[i - 1].y + minGap;
    const overflow = ends[ends.length - 1].y - (L.top + L.ph);
    if (overflow > 0) for (const e of ends) e.y -= overflow;
    ctx.textAlign = "left"; ctx.textBaseline = "middle";
    for (const e of ends) {
      if (e.x < L.left + L.pw - 40) continue;   // a série não chega à borda direita: a legenda basta
      ctx.fillStyle = th.ink2;
      ctx.fillText(e.s.name, L.left + L.pw + 8, e.y);
    }
  }

  drawCursor(ctx, L, th) {
    const i = this.hover;
    const x = this.cursorX(L, i);
    if (x < L.left - 1 || x > L.left + L.pw + 1) return;
    ctx.strokeStyle = th.ink3; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, L.top); ctx.lineTo(Math.round(x) + 0.5, L.top + L.ph); ctx.stroke();
    for (const s of this.series) {
      if (!s.visible || s.type === "bar") continue;
      const v = (this.data.values[s.key] || [])[i];
      if (!finite(v)) continue;
      const y = L.Y(v);
      ctx.beginPath(); ctx.arc(x, y, 5.5, 0, Math.PI * 2); ctx.fillStyle = th.surface; ctx.fill();
      ctx.beginPath(); ctx.arc(x, y, 3.5, 0, Math.PI * 2); ctx.fillStyle = th.color(s.color); ctx.fill();
    }
  }

  // ------------------------------------------------------------- interação
  onPointer(e) {
    const L = this.L;
    if (!L || !this.data.t.length) return;
    const rect = this.canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const time = L.from + ((x - L.left) / L.pw) * (L.to - L.from);
    this.setHover(nearestIndex(this.data.t, time - (this.data.bucketMs ? this.data.bucketMs / 2 : 0)));
  }

  onKey(e) {
    const n = this.data.t.length;
    if (!n) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const start = this.hover < 0 ? n - 1 : this.hover;
      this.setHover(Math.max(0, Math.min(n - 1, start + (e.key === "ArrowLeft" ? -1 : 1))));
    } else if (e.key === "Escape") this.setHover(-1);
  }

  timeLabel(ts) {
    if (this.opts.elapsed) return fmt.num(ts / 1000, 1) + " s";
    const span = this.data.to - this.data.from;
    const bucket = this.data.bucketMs;
    const seconds = this.opts.withSeconds || (!bucket && span <= 3600000) || (bucket && bucket < 60000);
    const base = span > 86400000 * 0.9 || !isSameDay(ts, Date.now()) ? fmt.day(ts) + " " + fmt.clock(ts, seconds) : fmt.clock(ts, seconds);
    if (bucket && bucket >= 60000) return base + " – " + fmt.clock(ts + bucket);
    return base;
  }

  setHover(index) {
    if (index === this.hover) return;
    this.hover = index;
    this.draw();
    if (index < 0 || !this.L) { this.tip.hidden = true; return; }
    const th = theme(), ts = this.data.t[index];
    const rows = [h("div", { class: "when" }, this.timeLabel(ts))];
    for (const s of this.series) {
      if (!s.visible) continue;
      const v = (this.data.values[s.key] || [])[index];
      const band = this.data.bands && this.data.bands[s.key];
      let value = finite(v) ? this.opts.format(v, s) : "sem medição";
      if (band && finite(band.lo[index]) && finite(band.hi[index])) {
        value += "  (" + this.opts.format(band.lo[index], s) + " a " + this.opts.format(band.hi[index], s) + ")";
      }
      rows.push(h("div", { class: "row" },
        h("span", { class: "key", style: { background: th.color(s.color) } }),
        h("span", { class: "name" }, s.name), h("span", { class: "val" }, value)));
    }
    const bucket = this.data.bucketMs || 0;
    for (const r of this.data.regions || []) {
      if (r.from <= ts + bucket && r.to >= ts) {
        rows.push(h("div", { class: "note" }, r.label || (r.kind === "outage" ? "Queda de conexão" : "Teste de velocidade em andamento")));
        break;
      }
    }
    fill(this.tip, rows);
    this.tip.hidden = false;
    const L = this.L, x = this.cursorX(L, index);
    const tw = this.tip.offsetWidth;
    let left = x + 14;
    if (left + tw > L.w - 4) left = x - tw - 14;
    this.tip.style.left = Math.max(4, left) + "px";
  }

  // ----------------------------------------------------------------- tabela
  toggleTable() {
    this.tableOpen = !this.tableOpen;
    this.tableBtn.setAttribute("aria-expanded", String(this.tableOpen));
    fill(this.tableBtn, icon(this.tableOpen ? "chart" : "table"), this.tableOpen ? "Ocultar tabela" : "Tabela");
    this.tableEl.hidden = !this.tableOpen;
    if (this.tableOpen) this.buildTable();
  }

  buildTable() {
    const visible = this.series.filter((s) => s.visible);
    const t = this.data.t, rows = [];
    const LIMIT = 300;
    for (let i = t.length - 1; i >= 0 && rows.length < LIMIT; i--) {
      if (!visible.some((s) => finite((this.data.values[s.key] || [])[i]))) continue;
      rows.push(h("tr", null, h("td", null, this.timeLabel(t[i])),
        visible.map((s) => {
          const v = (this.data.values[s.key] || [])[i];
          return h("td", { class: "r" }, finite(v) ? this.opts.format(v, s) : fmt.DASH);
        })));
    }
    if (!rows.length) { fill(this.tableEl, h("p", { class: "empty" }, this.opts.emptyText)); return; }
    fill(this.tableEl, h("table", { class: "data" },
      h("thead", null, h("tr", null, h("th", null, "Horário"), visible.map((s) => h("th", { class: "r" }, s.name)))),
      h("tbody", null, rows)),
      rows.length >= LIMIT ? h("p", { class: "card-note", style: { padding: "0 10px 8px" } },
        "Mostrando as " + LIMIT + " linhas mais recentes. Use Exportar CSV em Histórico para a série completa.") : null);
  }
}

function isSameDay(a, b) {
  const x = new Date(a), y = new Date(b);
  return x.getFullYear() === y.getFullYear() && x.getMonth() === y.getMonth() && x.getDate() === y.getDate();
}

/** Mini-gráfico sem eixos para os cartões de métrica. */
export class Sparkline {
  constructor(container, opts = {}) {
    this.opts = Object.assign({ min: 0, minSpan: 1 }, opts);
    this.values = [];
    this.canvas = h("canvas", { "aria-hidden": "true" });
    this.root = h("div", { class: "spark" }, this.canvas);
    container.append(this.root);
    this.observer = new ResizeObserver(() => this.draw());
    this.observer.observe(this.root);
    registry.add(this);
  }

  destroy() { this.observer.disconnect(); registry.delete(this); this.root.remove(); }

  set(values) { this.values = values; this.draw(); }

  draw() {
    if (!this.root.isConnected) return;
    const th = theme(), w = this.root.clientWidth, hgt = this.root.clientHeight || 28;
    if (!w) return;
    const dpr = window.devicePixelRatio || 1, ctx = this.canvas.getContext("2d");
    this.canvas.width = Math.round(w * dpr); this.canvas.height = Math.round(hgt * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, hgt);
    const vals = this.values, ok = vals.filter(finite);
    if (ok.length < 2) return;
    const lo = this.opts.min !== null ? this.opts.min : Math.min(...ok);
    const hi = Math.max(Math.max(...ok), lo + this.opts.minSpan);
    const X = (i) => 2 + (i / (vals.length - 1)) * (w - 6);
    const Y = (v) => hgt - 3 - ((v - lo) / (hi - lo)) * (hgt - 6);
    ctx.strokeStyle = th.ink3; ctx.lineWidth = 1.5; ctx.lineJoin = "round";
    ctx.beginPath(); let open = false, last = null;
    vals.forEach((v, i) => {
      if (!finite(v)) { open = false; return; }
      if (!open) { ctx.moveTo(X(i), Y(v)); open = true; } else ctx.lineTo(X(i), Y(v));
      last = { x: X(i), y: Y(v) };
    });
    ctx.stroke();
    if (last && finite(vals[vals.length - 1])) {
      ctx.beginPath(); ctx.arc(last.x, last.y, 2.5, 0, Math.PI * 2); ctx.fillStyle = th.ink; ctx.fill();
    }
  }
}

/** Cores fixas por entidade: a cor acompanha o alvo, nunca a posição dele na lista. */
export const COLORS = { internet: "--c1", gateway: "--c2", download: "--c1", upload: "--c2" };
const EXTERNAL_SLOTS = ["--c3", "--c4", "--c5", "--c7", "--c8", "--c6"];

export function targetColor(key, targets) {
  if (key === "@internet") return COLORS.internet;
  if (key === "gw") return COLORS.gateway;
  const externals = Object.keys(targets || {}).filter((k) => k !== "gw");
  const index = externals.indexOf(key);
  return EXTERNAL_SLOTS[(index < 0 ? 0 : index) % EXTERNAL_SLOTS.length];
}

export function slotColor(index) {
  return ["--c1", "--c2", "--c3", "--c4", "--c5", "--c7", "--c8", "--c6"][index % 8];
}
