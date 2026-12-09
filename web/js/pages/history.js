// Histórico e relatórios: séries gravadas no banco local, resumo do período,
// quedas, alertas e exportação em CSV.

import { store } from "../store.js";
import { api } from "../api.js";
import { h, icon, fill, text } from "../dom.js";
import * as fmt from "../fmt.js";
import { RANGES, card, na, pageHead, segmented, table, toastError, eventItem, confirmDialog, badge } from "../ui.js";
import { TimeChart, COLORS, targetColor, slotColor } from "../charts.js";
import { device } from "../system.js";

const SCOPE = {
  wan: "Depois do roteador", lan: "Rede local (roteador sem resposta)",
  link: () => "Este " + device() + " ficou sem rede", unknown: "Indeterminado",
};
const scopeText = (scope) => { const v = SCOPE[scope] || SCOPE.unknown; return typeof v === "function" ? v() : v; };
const EXPORTS = [["latency", "Latência, perda e jitter"], ["speedtests", "Testes de velocidade"], ["outages", "Quedas"],
  ["events", "Alertas e eventos"], ["dns", "DNS"], ["services", "Serviços externos"]];
const RANGE_TEXT = { "15m": "últimos 15 minutos", "1h": "última hora", "24h": "últimas 24 horas", "7d": "últimos 7 dias", "30d": "últimos 30 dias" };

function tile(label) {
  const value = h("span", null, fmt.DASH), unit = h("small"), sub = h("div", { class: "metric-sub" });
  const root = h("section", { class: "card metric" }, h("div", { class: "metric-label" }, label),
    h("div", { class: "metric-value" }, value, unit), sub);
  return { root, set(v, u, s) { text(value, v); text(unit, v === fmt.DASH ? "" : (u || "")); text(sub, s || ""); } };
}

function meanAt(list, i) {
  let sum = 0, n = 0;
  for (const arr of list) { const v = arr[i]; if (v !== null && v !== undefined) { sum += v; n++; } }
  return n ? sum / n : null;
}

export function mount(root) {
  let range = "24h", seq = 0;
  const charts = {};
  const grid = h("div", { class: "grid grid-2" });

  function addChart(key, title, hint, opts) {
    const box = h("div");
    grid.append(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", null, title), hint ? h("span", { class: "hint" }, hint) : null), box));
    charts[key] = new TimeChart(box, Object.assign({ height: 200 }, opts));
  }

  const tAvail = tile("Disponibilidade"), tOut = tile("Quedas"), tLat = tile("Latência média");
  const tJit = tile("Jitter médio"), tLoss = tile("Perda de pacotes"), tCov = tile("Cobertura");
  const targetsBox = h("div"), outagesBox = h("div"), eventsBox = h("ul", { class: "events" });
  const eventsEmpty = h("p", { class: "empty", hidden: true }, "Nenhum alerta ou evento registrado.");
  const exportBox = h("div", { class: "page-actions" });
  const periodNote = h("p", { class: "muted" });
  const clearBtn = h("button", { class: "btn btn-quiet no-print", type: "button" }, icon("trash"), "Limpar a lista");

  fill(root,
    pageHead("Histórico e relatórios", "Tudo o que foi medido fica gravado neste " + device() + " e continua disponível depois de fechar o monitor.",
      [segmented(RANGES, range, (key) => { range = key; load(true); }),
        h("button", { class: "btn", type: "button", onclick: () => window.print() }, icon("printer"), "Imprimir relatório")]),
    periodNote,
    h("div", { class: "metrics" }, tAvail.root, tOut.root, tLat.root, tJit.root, tLoss.root, tCov.root),
    grid,
    card("Resumo por destino", null, targetsBox),
    card("Quedas no período", null, outagesBox),
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", null, "Alertas e eventos"), clearBtn), eventsBox, eventsEmpty),
    h("section", { class: "card no-print" }, h("div", { class: "card-head" }, h("h2", null, "Exportar em CSV"),
      h("span", { class: "hint" }, "Arquivos separados por ponto e vírgula, prontos para o Numbers ou o Excel")), exportBox));

  const msOpts = { format: (v) => fmt.ms(v), tickFormat: (v, step) => fmt.tick(v, step) + " ms", minSpan: 20 };
  addChart("latency", "Latência", "média por intervalo; a faixa mostra mínima e máxima", Object.assign({ label: "Latência no período",
    series: [{ key: "internet", name: "Internet", color: COLORS.internet }, { key: "gw", name: "Roteador", color: COLORS.gateway }] }, msOpts));
  addChart("loss", "Perda de pacotes", "média entre os destinos externos", { label: "Perda de pacotes no período", minSpan: 2,
    series: [{ key: "loss", name: "Perda", color: COLORS.internet, type: "bar" }], format: (v) => fmt.pct(v, 2), tickFormat: (v, step) => fmt.tick(v, step) + "%" });
  addChart("jitter", "Jitter", "variação entre medições consecutivas", Object.assign({ label: "Jitter no período",
    series: [{ key: "internet", name: "Internet", color: COLORS.internet }, { key: "gw", name: "Roteador", color: COLORS.gateway }] }, msOpts, { minSpan: 10 }));
  addChart("availability", "Disponibilidade", "ciclos com resposta de ao menos um destino", { label: "Disponibilidade no período", max: 100,
    series: [{ key: "up", name: "Disponibilidade", color: COLORS.internet, type: "bar" }], format: (v) => fmt.pct(v, 2), tickFormat: (v, step) => fmt.tick(v, step) + "%" });
  addChart("outages", "Quedas por intervalo", "quantidade", { label: "Quantidade de quedas", minSpan: 2,
    series: [{ key: "count", name: "Quedas", color: COLORS.internet, type: "bar" }], format: (v) => fmt.plural(v, "queda", "quedas"), tickFormat: (v) => (v % 1 ? "" : fmt.num(v, 0)),
    emptyText: "Nenhuma queda registrada neste período." });
  addChart("downtime", "Tempo fora do ar por intervalo", "duração somada", { label: "Tempo fora do ar", minSpan: 10,
    series: [{ key: "duration", name: "Fora do ar", color: COLORS.internet, type: "bar" }], format: (v) => fmt.duration(v), tickFormat: (v) => fmt.duration(v),
    emptyText: "Nenhuma queda registrada neste período." });
  addChart("speed", "Download e upload", "testes de velocidade, em Mbps", { label: "Testes de velocidade no período", minSpan: 10, legend: true,
    series: [{ key: "download", name: "Download", color: COLORS.download, type: "points" }, { key: "upload", name: "Upload", color: COLORS.upload, type: "points" }],
    format: (v) => fmt.mbps(v), tickFormat: fmt.tick, emptyText: "Nenhum teste de velocidade neste período." });
  addChart("dns", "Tempo de resposta do DNS", "por resolvedor", Object.assign({ label: "Tempo de DNS no período", series: [], legend: true }, msOpts));
  addChart("services", "Tempo de resposta dos serviços", "inclui DNS, conexão segura e resposta", Object.assign({ label: "Tempo dos serviços externos", series: [], legend: true }, msOpts, { minSpan: 100 }));
  addChart("traffic", "Tráfego deste " + device(), "média por intervalo", { label: "Tráfego na interface", minSpan: 1, legend: true,
    series: [{ key: "rx", name: "Recebido", color: COLORS.download }, { key: "tx", name: "Enviado", color: COLORS.upload }],
    format: (v) => fmt.rate(v * 1e6), tickFormat: (v, step) => fmt.tick(v, step) + " Mbps", emptyText: "Sem leituras de tráfego neste período." });
  addChart("wifi", "Sinal do Wi‑Fi", "RSSI; quanto mais perto de zero, melhor", { label: "Sinal do Wi‑Fi", min: null, minSpan: 10,
    series: [{ key: "rssi", name: "Sinal", color: COLORS.internet }], format: (v) => fmt.num(v, 0) + " dBm", tickFormat: (v, step) => fmt.tick(v, step) + " dBm",
    emptyText: "Sem leituras de Wi‑Fi neste período (o " + device() + " pode ter usado cabo)." });

  function renderHistory(hist) {
    const ping = hist.ping, T = ping.targets || {}, t = ping.t, base = { t, from: ping.from, to: ping.to, bucketMs: ping.bucket_ms };
    const inet = T["@internet"] || {}, gw = T.gw;
    const externals = Object.keys(T).filter((k) => k !== "@internet" && k !== "gw" && (T[k].recv || []).some((v) => v));
    const regions = (hist.outages || []).map((o) => ({ kind: "outage", from: o.start_ts, to: o.end_ts || hist.now }));
    for (const st of hist.speedtests || []) regions.push({ kind: "test", from: st.ts, to: st.ts + 30000 });

    const gwSeries = gw ? [{ key: "gw", name: "Roteador", color: COLORS.gateway }] : [];
    charts.latency.setSeries([{ key: "internet", name: "Internet", color: COLORS.internet }].concat(gwSeries));
    charts.latency.setData(Object.assign({}, base, { regions,
      values: { internet: inet.avg || [], gw: gw ? gw.avg : [] },
      bands: inet.min ? { internet: { lo: inet.min, hi: inet.max } } : {} }));

    charts.loss.setData(Object.assign({}, base, { regions, values: { loss: t.map((_, i) => meanAt(externals.map((k) => T[k].loss), i)) } }));
    charts.jitter.setSeries([{ key: "internet", name: "Internet", color: COLORS.internet }].concat(gwSeries));
    charts.jitter.setData(Object.assign({}, base, { values: {
      internet: t.map((_, i) => meanAt(externals.map((k) => T[k].jitter), i)), gw: gw ? gw.jitter : [] } }));
    charts.availability.setData(Object.assign({}, base, { values: {
      up: t.map((_, i) => (inet.sent && inet.sent[i] ? 100 - inet.loss[i] : null)) } }));

    const ob = hist.outage_buckets;
    const anyOutage = ob.count.some((v) => v > 0);
    const obBase = { t: ob.t, from: ob.from, to: ob.to, bucketMs: ob.bucket_ms };
    charts.outages.setData(Object.assign({}, obBase, { values: { count: anyOutage ? ob.count : [] } }));
    charts.downtime.setData(Object.assign({}, obBase, { values: { duration: anyOutage ? ob.duration_s : [] } }));

    const tests = (hist.speedtests || []).filter((x) => x.download_mbps != null || x.upload_mbps != null);
    charts.speed.setData({ t: tests.map((x) => x.ts), from: ping.from, to: ping.to,
      values: { download: tests.map((x) => x.download_mbps), upload: tests.map((x) => x.upload_mbps) } });

    const dns = hist.dns, resolvers = Object.keys(dns.resolvers || {}).sort((a, b) => (dns.resolvers[a].kind === "system" ? 0 : 1) - (dns.resolvers[b].kind === "system" ? 0 : 1) || a.localeCompare(b));
    charts.dns.setSeries(resolvers.map((r, i) => ({ key: r, color: slotColor(i),
      name: dns.resolvers[r].kind === "system" ? "Sistema (" + (r.length > 18 ? r.slice(0, 16) + "…" : r) + ")" : (hist.dns_names[r] || r) })));
    const dnsValues = {}; resolvers.forEach((r) => { dnsValues[r] = dns.resolvers[r].ms; });
    charts.dns.setData({ t: dns.t, from: dns.from, to: dns.to, bucketMs: dns.bucket_ms, values: dnsValues });

    const http = hist.http, urls = Object.keys(http.targets || {}).sort();
    charts.services.setSeries(urls.map((u, i) => ({ key: u, name: hist.http_names[u] || fmt.host(u), color: slotColor(i) })));
    const httpValues = {}; urls.forEach((u) => { httpValues[u] = http.targets[u].ms; });
    charts.services.setData({ t: http.t, from: http.from, to: http.to, bucketMs: http.bucket_ms, values: httpValues });

    const tr = hist.traffic;
    charts.traffic.setData({ t: tr.t, from: tr.from, to: tr.to, bucketMs: tr.bucket_ms, values: { rx: tr.rx_mbps, tx: tr.tx_mbps } });
    const wf = hist.wifi;
    charts.wifi.setData({ t: wf.t, from: wf.from, to: wf.to, bucketMs: wf.bucket_ms, values: { rssi: wf.rssi } });

    fill(outagesBox, table([
      { title: "Início", cell: (o) => fmt.dateTime(o.start_ts, true) },
      { title: "Fim", cell: (o) => o.end_ts ? fmt.dateTime(o.end_ts, true) : badge("critical", "Em curso") },
      { title: "Duração", right: true, cell: (o) => fmt.duration(o.duration_s) },
      { title: "Onde a falha apareceu", cell: (o) => [scopeText(o.scope), o.detail ? h("span", { class: "sub" }, o.detail) : null] },
    ], hist.outages || [], "Nenhuma queda registrada neste período."));
  }

  function renderReport(rep) {
    text(periodNote, "Período: " + RANGE_TEXT[rep.range] + ", de " + fmt.dateTime(rep.from) + " a " + fmt.dateTime(rep.to) + ". "
      + (rep.excluded_speedtest_windows ? "As medições feitas durante " + fmt.plural(rep.excluded_speedtest_windows, "teste de velocidade", "testes de velocidade") + " ficaram fora das médias." : ""));
    const monitored = fmt.duration(rep.monitored_s);
    tAvail.set(rep.availability_pct == null ? fmt.DASH : fmt.num(rep.availability_pct, rep.availability_pct === 100 ? 0 : 2), "%",
      rep.availability_pct == null ? "sem medições no período" : "dos ciclos tiveram resposta");
    tOut.set(String(rep.outages.count), rep.outages.count === 1 ? "queda" : "quedas",
      rep.outages.count ? fmt.duration(rep.outages.downtime_s) + " fora do ar; a mais longa, " + fmt.duration(rep.outages.longest_s) : "nenhuma interrupção registrada");
    tLat.set(fmt.msValue(rep.latency.avg), "ms", rep.latency.p95 != null
      ? "95% " + (rep.latency.p95_basis === "minutos" ? "das médias por minuto" : "das medições") + " abaixo de " + fmt.ms(rep.latency.p95) : "");
    tJit.set(fmt.msValue(rep.jitter_ms), "ms", "média entre os destinos externos");
    tLoss.set(rep.loss_pct == null ? fmt.DASH : fmt.num(rep.loss_pct, rep.loss_pct > 0 && rep.loss_pct < 1 ? 2 : 1), "%", "média entre os destinos externos");
    tCov.set(fmt.num(rep.coverage_pct, rep.coverage_pct < 10 ? 1 : 0), "%", "monitor ativo por " + monitored + " do período");

    fill(targetsBox, table([
      { title: "Destino", cell: (r) => [h("span", { class: "swatch", style: { background: "var(" + targetColor(r.key, store.state.targets) + ")" } }), r.name, h("span", { class: "sub" }, r.host || "")] },
      { title: "Latência média", right: true, cell: (r) => fmt.ms(r.avg) },
      { title: "Mínima", right: true, cell: (r) => fmt.ms(r.min) },
      { title: "Máxima", right: true, cell: (r) => fmt.ms(r.max) },
      { title: "Percentil 95", right: true, cell: (r) => fmt.ms(r.p95) },
      { title: "Jitter", right: true, cell: (r) => fmt.ms(r.jitter) },
      { title: "Perda", right: true, cell: (r) => r.recv ? fmt.pct(r.loss, 2) : na("não responde a ping") },
      { title: "Respostas", right: true, cell: (r) => fmt.num(r.recv) + " de " + fmt.num(r.sent) },
    ], rep.targets || [], "Sem medições de latência neste período."));
  }

  function renderExports() {
    fill(exportBox, EXPORTS.map(([kind, label]) => h("a", { class: "btn", href: "/api/export?kind=" + kind + "&range=" + range, download: "" }, icon("file"), label)));
  }

  async function loadEvents() {
    try {
      const data = await api.get("/api/events?limit=100");
      fill(eventsBox, data.items.map(eventItem));
      eventsEmpty.hidden = data.items.length > 0;
      clearBtn.hidden = data.items.length === 0;
    } catch (err) { /* o aviso global cobre a perda de contato */ }
  }

  async function load(userAction) {
    const mine = ++seq;
    if (userAction) Object.values(charts).forEach((c) => c.setLoading(true));
    renderExports();
    try {
      const [hist, rep] = await Promise.all([api.get("/api/history?range=" + range), api.get("/api/report?range=" + range)]);
      if (mine !== seq) return;
      renderHistory(hist); renderReport(rep);
    } catch (err) {
      if (mine !== seq) return;
      Object.values(charts).forEach((c) => c.setLoading(false));
      if (userAction) toastError(err, "Não foi possível carregar o histórico");
    }
  }

  clearBtn.addEventListener("click", async () => {
    const yes = await confirmDialog({ title: "Limpar alertas e eventos?", message: "A lista é apagada do banco local. As medições e as quedas continuam no histórico.", confirmLabel: "Limpar", danger: true });
    if (!yes) return;
    try { await api.del("/api/events"); await loadEvents(); } catch (err) { toastError(err); }
  });

  const offEvent = store.on("event", loadEvents);
  const timer = setInterval(() => { if (document.visibilityState === "visible") load(false); }, 60000);
  load(true); loadEvents();

  return {
    destroy() {
      seq++; clearInterval(timer); offEvent();
      Object.values(charts).forEach((c) => c.destroy());
    },
  };
}
