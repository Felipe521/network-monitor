// Velocidade da internet: teste real sob demanda, resultado detalhado e histórico.

import { store } from "../store.js";
import { api } from "../api.js";
import { h, icon, fill, text } from "../dom.js";
import * as fmt from "../fmt.js";
import { card, na, pageHead, segmented, table, toast, toastError, runAction, confirmDialog, badge } from "../ui.js";
import { TimeChart, COLORS } from "../charts.js";

const PHASES = [["latency", "Latência"], ["download", "Download"], ["upload", "Upload"]];
const ENGINE = { cloudflare: "Cloudflare", apple: "Apple networkQuality" };
const TRIGGER = { manual: "Manual", auto: "Automático" };
const STATUS = { ok: ["good", "Concluído"], partial: ["warning", "Parcial"], failed: ["critical", "Falhou"], cancelled: ["info", "Cancelado"] };

function fact(label, valueNode) { return [h("dt", null, label), h("dd", null, valueNode)]; }

export function mount(root) {
  const off = [];
  let range = "7d";
  const CURVE_STEP_MS = 200;
  let curve = { download: [], upload: [] };   // pontos [segundos, Mbps] do teste em andamento
  let curvePhase = null;

  // --------------------------------------------------------------- palco
  const phaseEl = h("div", { class: "speed-phase" }, "Pronto para medir");
  const figure = h("span", null, fmt.DASH);
  const figureUnit = h("small");
  const figureBox = h("div", { class: "speed-figure" }, figure, figureUnit);
  const steps = PHASES.map(([, label]) => h("li", null, label));
  const bar = h("i");
  const progress = h("div", { class: "progress" }, bar);
  const startBtn = h("button", { class: "btn btn-primary btn-lg", type: "button" }, icon("speed"), "Iniciar teste");
  const cancelBtn = h("button", { class: "btn btn-lg", type: "button", hidden: true }, "Cancelar");
  const stageNote = h("p", { class: "card-note" });
  const curveBox = h("div");
  const curveNote = h("p", { class: "card-note" });
  const INTERFACE_NOTE = "Curva medida pelos contadores de bytes da interface deste Mac enquanto o networkQuality rodava.";
  const stage = h("section", { class: "card" }, h("div", { class: "speed-stage" },
    h("div", { class: "speed-now" }, phaseEl,
      figureBox,
      h("ol", { class: "speed-steps" }, steps), progress,
      h("div", { class: "page-actions", style: { marginTop: "6px" } }, startBtn, cancelBtn), stageNote),
    h("div", null, curveBox, curveNote)));
  const curveChart = new TimeChart(curveBox, {
    height: 230, label: "Vazão durante o teste", elapsed: true, minSpan: 10, table: false, legend: true, spanGaps: true,
    series: [{ key: "download", name: "Download", color: COLORS.download }, { key: "upload", name: "Upload", color: COLORS.upload }],
    format: (v) => fmt.mbps(v), tickFormat: fmt.tick,
    emptyText: "A curva de vazão aparece aqui durante o teste.",
  });

  // ----------------------------------------------------------- resultado
  const resultBox = h("div");
  const resultCard = card("Último resultado", null, resultBox);

  // ------------------------------------------------------------ histórico
  const histBox = h("div");
  const histChart = new TimeChart(histBox, {
    height: 230, label: "Download e upload ao longo do tempo", minSpan: 10, legend: true,
    series: [{ key: "download", name: "Download", color: COLORS.download, type: "points" },
      { key: "upload", name: "Upload", color: COLORS.upload, type: "points" }],
    format: (v) => fmt.mbps(v), tickFormat: fmt.tick,
    emptyText: "Nenhum teste concluído neste período.",
  });
  const tableBox = h("div");
  const planBox = h("dl", { class: "facts" });

  fill(root,
    pageHead("Velocidade da internet",
      "Mede download, upload, ping e jitter com transferências reais contra um servidor de teste. Nada aqui é estimado: se a medição falhar, o motivo aparece.",
      null),
    stage, resultCard,
    h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h2", null, "Histórico dos testes"),
        segmented([["24h", "24 h"], ["7d", "7 dias"], ["30d", "30 dias"]], range, (key) => { range = key; loadHistory(); })),
      h("p", { class: "card-note", style: { margin: "0 0 8px" } }, "Vazão em Mbps."),
      histBox, tableBox),
    card("Agendamento, plano e consumo de dados", h("a", { href: "#/configuracoes" }, "Alterar em Configurações"), planBox));

  // ------------------------------------------------------------- estado
  function renderCurve() {
    const merged = new Map();
    for (const key of ["download", "upload"]) {
      for (const [sec, mbps] of curve[key]) {
        // Download e upload são amostrados em instantes ligeiramente diferentes; a grade de 200 ms
        // (o passo de amostragem do motor) alinha as duas séries sem alterar os valores medidos.
        const t = Math.round(sec * 1000 / CURVE_STEP_MS) * CURVE_STEP_MS;
        if (!merged.has(t)) merged.set(t, { download: null, upload: null });
        merged.get(t)[key] = mbps;
      }
    }
    const t = [...merged.keys()].sort((a, b) => a - b);
    const maxT = t.length ? t[t.length - 1] : 0;
    curveChart.setData({
      t, from: 0, to: Math.max(maxT, ((store.state.speedtest && store.state.speedtest.duration_s) || 6) * 1000),
      values: { download: t.map((x) => merged.get(x).download), upload: t.map((x) => merged.get(x).upload) },
    });
  }

  function setSteps(activeIndex, done) {
    steps.forEach((li, i) => {
      li.classList.toggle("is-active", i === activeIndex);
      li.classList.toggle("is-done", done || (activeIndex >= 0 && i < activeIndex));
    });
  }

  function renderStage() {
    const sp = store.state.speedtest || {};
    const p = sp.progress || {};
    startBtn.hidden = !!sp.running;
    cancelBtn.hidden = !sp.running;
    if (sp.running) {
      figureBox.hidden = false;
      const engine = p.engine || sp.engine;
      const apple = engine === "apple";
      const idx = PHASES.findIndex(([k]) => k === p.phase);
      setSteps(idx, false);
      progress.classList.toggle("is-indeterminate", p.progress == null);
      bar.style.width = p.progress == null ? "" : Math.round(Math.min(1, p.progress) * 100) + "%";
      if (p.phase === "download" || p.phase === "upload") {
        text(phaseEl, (p.phase === "download" ? "Medindo o download" : "Medindo o upload") + (apple ? " com a Apple…" : "…"));
        text(figure, fmt.mbpsValue(p.mbps)); text(figureUnit, "Mbps");
      } else if (p.phase === "latency") {
        text(phaseEl, "Medindo a latência até o servidor de teste…");
        figureBox.hidden = p.ping_ms == null; text(figure, fmt.msValue(p.ping_ms)); text(figureUnit, "ms");
      } else {
        text(phaseEl, apple ? "Conectando aos servidores da Apple…" : "Preparando o teste…");
        figureBox.hidden = true;
      }
      const notes = [];
      if (p.note) notes.push("Motor alternativo em uso. " + p.note + (/[.!?]$/.test(p.note) ? "" : "."));
      notes.push(apple
        ? "O valor ao vivo é a vazão medida na interface deste Mac; o resultado final é o informado pela Apple, em cerca de 20 a 30 s."
        : "Durante o teste, o monitoramento de latência continua, mas essas medições ficam fora das médias.");
      text(stageNote, notes.join(" "));
      text(curveNote, apple ? INTERFACE_NOTE : "");
      return;
    }
    setSteps(-1, false);
    progress.classList.remove("is-indeterminate");
    bar.style.width = "0";
    const last = sp.last_ok;
    text(phaseEl, last ? "Último download, medido " + fmt.ago(last.ts) : "Pronto para medir. Nenhum teste concluído ainda.");
    text(figure, last ? fmt.mbpsValue(last.download_mbps) : "");
    text(figureUnit, last ? "Mbps" : "");
    figureBox.hidden = !last;
    const lastBytes = last ? (last.bytes_down || 0) + (last.bytes_up || 0) : 0;
    const notes = [];
    if (sp.engine === "cloudflare" && sp.cloudflare_wait_min) {
      notes.push("A Cloudflare está limitando os testes deste endereço por mais ~" + sp.cloudflare_wait_min
        + " min (cota de uso por hora). " + ((sp.engines || []).includes("apple")
          ? "Até lá o teste usa o networkQuality da Apple, que entrega o resultado em cerca de 20 a 30 s."
          : "Até lá não dá para medir: neste computador não há motor alternativo."));
    }
    notes.push("O teste enche o link por alguns segundos, então usa mais dados quanto mais rápida for a conexão"
      + (lastBytes ? " (o último transferiu " + fmt.bytes(lastBytes) + ")" : " (pode chegar a 1 GB em links de 500 Mbps)")
      + ". Evite rodar em redes com franquia de dados.");
    text(stageNote, notes.join(" "));
  }

  function renderResult() {
    const sp = store.state.speedtest || {};
    const last = sp.last;
    if (!last) {
      fill(resultBox, h("p", { class: "empty" }, h("strong", null, "Nenhum teste feito ainda."),
        sp.auto_enabled && sp.next_auto_ts ? "O primeiro teste automático está previsto para " + fmt.upcoming(sp.next_auto_ts) + ". Ou inicie um agora." : "Inicie um teste para ver o resultado aqui."));
      return;
    }
    const d = last.detail || {};
    const parts = [];
    if (last.status !== "ok") {
      parts.push(h("div", { class: "verdict", style: { marginBottom: "14px" } }, statusFor(last.status === "partial" ? "warning" : "critical"),
        h("div", null, h("strong", null, last.status === "partial" ? "A medição ficou incompleta." : "O teste de " + fmt.when(last.ts) + " não pôde ser concluído."),
          h("p", { class: "muted" }, last.error || "O motivo não foi informado pelo motor de teste."))));
    }
    if (last.status === "ok" || last.status === "partial") {
      const fig = (label, value, unit, sub, iconName) => h("div", { class: "result" },
        h("div", { class: "metric-label" }, iconName ? icon(iconName) : null, label),
        h("div", { class: "metric-value" }, value, value !== fmt.DASH ? h("small", null, unit) : null),
        h("div", { class: "metric-sub" }, sub || ""));
      parts.push(h("div", { class: "results" },
        fig("Download", fmt.mbpsValue(last.download_mbps), "Mbps", last.bytes_down ? fmt.bytes(last.bytes_down) + " transferidos" : "", "down"),
        fig("Upload", fmt.mbpsValue(last.upload_mbps), "Mbps", last.bytes_up ? fmt.bytes(last.bytes_up) + " transferidos" : "", "up"),
        fig("Ping", fmt.msValue(last.ping_ms), "ms", "até o servidor de teste"),
        fig("Jitter", fmt.msValue(last.jitter_ms), "ms", last.jitter_ms == null ? "este motor não mede jitter" : "variação entre medições")));
      const facts = [];
      facts.push(fact("Quando", fmt.dateTime(last.ts, true) + " (" + (TRIGGER[last.trigger] || last.trigger) + ")"));
      facts.push(fact("Servidor", [last.server || na("Não informado"),
        last.engine === "apple" ? h("span", { class: "sub" }, "Escolhido pela Apple a cada teste, às vezes fora do Brasil. O ping informado é até esse servidor.") : null]));
      facts.push(fact("Método", [(ENGINE[last.engine] || last.engine) + (d.method ? ", " + d.method : ""),
        d.fallback_from ? h("span", { class: "sub" }, "Usado como alternativa: " + d.fallback_from.error) : null]));
      if (last.loaded_ping_down_ms != null || last.loaded_ping_up_ms != null) {
        facts.push(fact("Latência sob carga", [
          "durante o download " + fmt.ms(last.loaded_ping_down_ms) + ", durante o upload " + fmt.ms(last.loaded_ping_up_ms),
          h("span", { class: "sub" }, "Em repouso: " + fmt.ms(last.ping_ms) + ". Um salto grande indica fila no roteador ou no modem (bufferbloat).")]));
      }
      const w = d.wifi;
      facts.push(fact("Conexão usada", [(last.iface_kind === "wifi" ? "Wi‑Fi" : last.iface_kind === "ethernet" ? "Cabo (Ethernet)" : "Rede") + (last.iface ? " (" + last.iface + ")" : ""),
        w ? h("span", { class: "sub" }, [w.band, w.channel ? "canal " + w.channel : null, w.rssi != null ? "sinal " + w.rssi + " dBm" : null,
          w.tx_rate ? "taxa de " + fmt.num(w.tx_rate, 0) + " Mbps" : null].filter(Boolean).join(", ")) : null,
        last.iface_kind === "wifi" ? h("span", { class: "sub" }, "No Wi‑Fi, o resultado mede a internet e também o próprio Wi‑Fi. Para avaliar só o plano, teste por cabo.") : null]));
      if (d.warnings && d.warnings.length) facts.push(fact("Observações", d.warnings.map((x) => h("div", null, x))));
      parts.push(h("dl", { class: "facts", style: { marginTop: "16px" } }, facts));
    }
    fill(resultBox, parts);

    // curva do último teste, quando o motor a fornece
    if (!sp.running) {
      const series = (d.series) || {};
      curve = { download: series.download || [], upload: series.upload || [] };
      curveChart.opts.emptyText = last.engine === "apple" ? "Este teste não tem curva de vazão registrada." : "A curva de vazão aparece aqui durante o teste.";
      curveChart.emptyEl.textContent = curveChart.opts.emptyText;
      text(curveNote, d.series_source === "interface" && (curve.download.length || curve.upload.length) ? INTERFACE_NOTE : "");
      renderCurve();
    }
  }

  function statusFor(kind) {
    const svg = icon(kind === "warning" ? "warning" : "critical", "icon status-icon");
    svg.setAttribute("data-status", kind);
    return svg;
  }

  function renderPlan() {
    const sp = store.state.speedtest || {};
    const rows = [];
    rows.push(fact("Teste automático", sp.auto_enabled
      ? ["A cada " + fmt.duration((sp.auto_interval_min || 0) * 60), h("span", { class: "sub" }, sp.next_auto_ts ? "Próximo: " + fmt.upcoming(sp.next_auto_ts) : "")]
      : "Desligado"));
    rows.push(fact("Motor preferido", ENGINE[sp.engine] || sp.engine || fmt.DASH));
    const plan = planInfo;
    rows.push(fact("Plano contratado", plan && (plan.plan_download_mbps || plan.plan_upload_mbps)
      ? ["Download " + (plan.plan_download_mbps ? fmt.mbps(plan.plan_download_mbps) : "não informado") + ", upload " + (plan.plan_upload_mbps ? fmt.mbps(plan.plan_upload_mbps) : "não informado"),
        h("span", { class: "sub" }, "Um alerta é gerado quando um teste fica abaixo de " + plan.min_expected_pct + "% do contratado.")]
      : [na("Não informado"), h("span", { class: "sub" }, "Informe a velocidade contratada em Configurações para comparar os resultados com o plano.")]));
    if (usage) {
      const period = { "24h": "nas últimas 24 horas", "7d": "nos últimos 7 dias", "30d": "nos últimos 30 dias" }[usage.range] || "";
      rows.push(fact("Dados usados pelos testes", usage.bytes
        ? [fmt.bytes(usage.bytes), h("span", { class: "sub" }, fmt.plural(usage.count, "teste", "testes") + " " + period + ", somando download e upload")]
        : na("Nenhum teste " + period)));
    }
    fill(planBox, rows);
  }

  let planInfo = null;
  let usage = null;
  async function loadHistory() {
    histChart.setLoading(true);
    let data;
    try { data = await api.get("/api/speedtests?range=" + range); } catch (err) { toastError(err, "Não foi possível carregar o histórico"); histChart.setLoading(false); return; }
    planInfo = data.plan;
    usage = { range, count: data.items.length, bytes: data.items.reduce((n, t) => n + (t.bytes_down || 0) + (t.bytes_up || 0), 0) };
    const span = { "24h": 86400000, "7d": 7 * 86400000, "30d": 30 * 86400000 }[range];
    const now = Date.now();
    const ok = data.items.filter((t) => t.status === "ok" || t.status === "partial").slice().reverse();
    const thresholds = [];
    if (planInfo && planInfo.plan_download_mbps) thresholds.push({ value: planInfo.plan_download_mbps, label: "download contratado, " + fmt.mbps(planInfo.plan_download_mbps) });
    if (planInfo && planInfo.plan_upload_mbps && planInfo.plan_upload_mbps !== planInfo.plan_download_mbps) thresholds.push({ value: planInfo.plan_upload_mbps, label: "upload contratado, " + fmt.mbps(planInfo.plan_upload_mbps) });
    histChart.opts.thresholds = thresholds;
    histChart.setData({ t: ok.map((t) => t.ts), from: now - span, to: now,
      values: { download: ok.map((t) => t.download_mbps), upload: ok.map((t) => t.upload_mbps) } });

    fill(tableBox, table([
      { title: "Quando", cell: (t) => [fmt.dateTime(t.ts), h("span", { class: "sub" }, TRIGGER[t.trigger] || t.trigger)] },
      { title: "Download", right: true, cell: (t) => fmt.mbps(t.download_mbps) },
      { title: "Upload", right: true, cell: (t) => fmt.mbps(t.upload_mbps) },
      { title: "Ping", right: true, cell: (t) => fmt.ms(t.ping_ms) },
      { title: "Jitter", right: true, cell: (t) => fmt.ms(t.jitter_ms) },
      { title: "Servidor", cell: (t) => [t.server || fmt.DASH, t.status !== "ok" && t.error ? h("span", { class: "sub" }, t.error) : null] },
      { title: "Situação", cell: (t) => badge((STATUS[t.status] || STATUS.failed)[0], (STATUS[t.status] || STATUS.failed)[1]) },
      { title: "", right: true, cell: (t) => h("div", { class: "row-actions" },
        h("button", { class: "btn btn-quiet", type: "button", title: "Apagar este teste do histórico", "aria-label": "Apagar o teste de " + fmt.dateTime(t.ts),
          onclick: () => removeTest(t) }, icon("trash"))) },
    ], data.items, "Nenhum teste registrado neste período."));
    renderPlan();
  }

  async function removeTest(t) {
    const yes = await confirmDialog({ title: "Apagar este teste?", message: "O teste de " + fmt.dateTime(t.ts) + " sai do histórico e dos relatórios. Não dá para desfazer.", confirmLabel: "Apagar", danger: true });
    if (!yes) return;
    try { await api.del("/api/speedtests/" + t.id); await store.refresh(); await loadHistory(); } catch (err) { toastError(err); }
  }

  startBtn.addEventListener("click", () => runAction(startBtn, async () => {
    curve = { download: [], upload: [] }; curvePhase = null; renderCurve();
    await api.post("/api/speedtest/start");
  }, "O teste não pôde ser iniciado"));
  cancelBtn.addEventListener("click", () => runAction(cancelBtn, () => api.post("/api/speedtest/cancel")));

  off.push(store.on("speedtest", (data) => {
    if (data.running) {
      const p = data.progress || {};
      if ((p.phase === "download" || p.phase === "upload") && p.t != null && p.mbps != null) {
        if (curvePhase === null && p.phase === "download") curve = { download: [], upload: [] };
        curvePhase = p.phase;
        curve[p.phase].push([p.t, p.mbps]);
        renderCurve();
      } else if (p.phase === "preparing" || p.phase === "fallback") {
        curve = { download: [], upload: [] }; curvePhase = null; renderCurve();
      }
      renderStage();
    } else {
      curvePhase = null;
      if (data.status === "ok") toast({ title: "Teste concluído", message: "Download " + fmt.mbps(data.result.download_mbps) + ", upload " + fmt.mbps(data.result.upload_mbps) + ".", severity: "good" });
      else if (data.status === "cancelled") toast({ title: "Teste cancelado", message: "Nada foi gravado no histórico." });
      else toast({ title: "O teste não foi concluído", message: data.error || "Motivo não informado.", severity: "critical", timeout: 10000 });
    }
  }));
  off.push(store.on("state", () => { renderStage(); renderResult(); renderPlan(); }));
  let lastId = null;
  off.push(store.on("state", () => {
    const last = store.state.speedtest && store.state.speedtest.last;
    const id = last ? last.id : null;
    if (id !== lastId) { lastId = id; loadHistory(); }
  }));

  renderCurve(); renderStage(); renderResult();
  lastId = (store.state.speedtest && store.state.speedtest.last && store.state.speedtest.last.id) || null;
  loadHistory();

  return {
    destroy() {
      off.forEach((fn) => fn());
      curveChart.destroy(); histChart.destroy();
    },
  };
}
