// Monitoramento em tempo real: latência por destino, DNS, serviços externos,
// tráfego da interface e rádio Wi‑Fi, atualizados a cada ciclo de medição.

import { store } from "../store.js";
import { api } from "../api.js";
import { h, icon, fill, text, setIcon } from "../dom.js";
import * as fmt from "../fmt.js";
import { card, na, pageHead, segmented, table, toast, runAction, badge, flaggedRegions } from "../ui.js";
import { TimeChart, targetColor, COLORS } from "../charts.js";
import { device } from "../system.js";

const WINDOWS = [["60", "1 min"], ["300", "5 min"], ["900", "15 min"]];

function fact(label, valueNode) { return [h("dt", null, label), h("dd", null, valueNode)]; }

export function mount(root) {
  const off = [];
  let windowS = 300;

  const pauseBtn = h("button", { class: "btn", type: "button" }, icon("pause"), h("span", null, "Pausar"));
  const latencyBox = h("div");
  const targetsBox = h("div");
  const dnsBox = h("div");
  const httpBox = h("div");
  const trafficBox = h("div");
  const trafficNow = h("span", { class: "hint" });
  const wifiBox = h("dl", { class: "facts" });
  const cycleHint = h("span", { class: "hint" });

  fill(root,
    pageHead("Monitoramento em tempo real",
      "Cada ciclo envia um ping ao roteador e a cada servidor de teste. As verificações de DNS e de serviços rodam em intervalos mais longos e são leves: não medem banda.",
      [segmented(WINDOWS, String(windowS), (key) => { windowS = Number(key); updateLatency(); updateTraffic(); }, "Janela do gráfico"), pauseBtn]),
    h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h2", null, "Latência por destino"), cycleHint),
      latencyBox),
    card("Destinos monitorados", "Estatísticas da janela de cálculo", targetsBox),
    h("div", { class: "grid grid-2" },
      card("Resolução de nomes (DNS)", null, dnsBox),
      card("Serviços externos (HTTPS)", null, httpBox)),
    h("div", { class: "grid grid-main" },
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h2", null, "Tráfego na interface"), trafficNow),
        trafficBox,
        h("p", { class: "card-note" }, "Soma de tudo o que este " + device() + " envia e recebe pela interface ativa, de todos os aplicativos. Não é um teste de velocidade.")),
      card("Rádio Wi‑Fi", null, wifiBox)));

  const targetSeries = () => Object.entries(store.state.targets || {}).map(([key, meta]) => (
    { key, name: meta.name, color: targetColor(key, store.state.targets) }));

  const latency = new TimeChart(latencyBox, {
    height: 280, label: "Latência por destino", withSeconds: true, minSpan: 20, directLabels: true,
    series: targetSeries(), format: (v) => fmt.ms(v), tickFormat: (v, step) => fmt.tick(v, step) + " ms",
    emptyText: "Aguardando as primeiras medições de latência.",
  });
  const traffic = new TimeChart(trafficBox, {
    height: 200, label: "Tráfego na interface", withSeconds: true, minSpan: 1, legend: true,
    series: [{ key: "rx", name: "Recebendo", color: COLORS.download }, { key: "tx", name: "Enviando", color: COLORS.upload }],
    format: (v) => fmt.rate(v * 1e6), tickFormat: (v, step) => fmt.tick(v, step) + " Mbps",
    emptyText: "Aguardando as primeiras leituras de tráfego.",
  });

  let seriesKey = "";
  function updateLatency() {
    const s = store.state, now = Date.now(), from = now - windowS * 1000;
    const keys = Object.keys(s.targets || {});
    if (keys.join("|") !== seriesKey) { seriesKey = keys.join("|"); latency.setSeries(targetSeries()); }
    const cycles = store.live.filter((c) => c.ts >= from - 4000);
    const values = {};
    for (const key of keys) values[key] = cycles.map((c) => c.rtt[key]);
    const regions = flaggedRegions(cycles);
    const c = s.connection || {}, last = s.outages && s.outages.last;
    if (c.outage_start) regions.push({ kind: "outage", from: c.outage_start, to: now });
    else if (last && last.end_ts && last.end_ts > from) regions.push({ kind: "outage", from: last.start_ts, to: last.end_ts });
    const th = s.thresholds || {};
    latency.opts.thresholds = th.latency_warn_ms ? [{ value: th.latency_warn_ms, label: "limite de latência, " + th.latency_warn_ms + " ms" }] : [];
    latency.setData({ t: cycles.map((x) => x.ts), from, to: now, gapMs: 8000, regions, values });
    text(cycleHint, s.app && s.app.monitoring ? (c.ts ? "Última medição às " + fmt.clock(c.ts, true) : "") : "Monitoramento pausado");
  }

  function updateTargets() {
    const s = store.state, c = s.connection || {}, th = s.thresholds || {};
    const rows = Object.entries(s.targets || {}).map(([key, meta]) => Object.assign({ key, meta }, (c.targets || {})[key] || {}));
    const paused = c.state === "paused";
    fill(targetsBox, table([
      { title: "Destino", cell: (r) => [h("span", { class: "swatch", style: { background: "var(" + targetColor(r.key, s.targets) + ")" } }), r.meta.name,
        h("span", { class: "sub" }, r.meta.host || "")] },
      { title: "Agora", right: true, cell: (r) => paused ? fmt.DASH : r.rtt != null ? fmt.ms(r.rtt) : (r.sent ? "sem resposta" : fmt.DASH) },
      { title: "Média", right: true, cell: (r) => fmt.ms(r.avg) },
      { title: "Mínima", right: true, cell: (r) => fmt.ms(r.min) },
      { title: "Máxima", right: true, cell: (r) => fmt.ms(r.max) },
      { title: "Jitter", right: true, cell: (r) => fmt.ms(r.jitter) },
      { title: "Perda", right: true, cell: (r) => r.unresponsive ? fmt.DASH : fmt.pct(r.loss) },
      { title: "Respostas", right: true, cell: (r) => r.sent ? r.recv + " de " + r.sent : fmt.DASH },
      { title: "Situação", cell: (r) => {
        if (paused || !r.sent) return badge("na", paused ? "Pausado" : "Aguardando");
        if (r.unresponsive) return badge("info", "Não responde a ping");
        if (r.rtt == null) return badge("critical", "Sem resposta");
        if (r.loss >= (th.loss_warn_pct || 2)) return badge("warning", "Com perda");
        if (r.avg != null && r.avg >= (th.latency_warn_ms || 100) && r.key !== "gw") return badge("warning", "Latência alta");
        return badge("good", "Respondendo");
      } },
    ], rows, "Nenhum destino configurado. Adicione servidores de teste em Configurações."));
  }

  function updateDns() {
    const dns = store.state.dns || {};
    const results = dns.results || [];
    fill(dnsBox, table([
      { title: "Resolvedor", cell: (r) => [r.name, h("span", { class: "sub" }, r.resolver)] },
      { title: "Nome consultado", cell: (r) => r.hostname || fmt.DASH },
      { title: "Tempo", right: true, cell: (r) => fmt.ms(r.ms) },
      { title: "Situação", cell: (r) => r.ok ? badge("good", "Respondeu") : badge("critical", r.error || "Falhou") },
    ], results, "Ainda sem medições de DNS."),
    dns.ts ? h("p", { class: "card-note" }, "Medido às " + fmt.clock(dns.ts, true) + ". As consultas vão direto ao resolvedor, sem usar o cache do sistema. Os resolvedores de referência servem só de comparação.") : null);
  }

  function updateHttp() {
    const http = store.state.http || {};
    fill(httpBox, table([
      { title: "Serviço", cell: (r) => [r.name, h("span", { class: "sub" }, fmt.host(r.target))] },
      { title: "Resposta", right: true, cell: (r) => r.status ? "HTTP " + r.status : fmt.DASH },
      { title: "Tempo", right: true, cell: (r) => fmt.ms(r.ms) },
      { title: "Situação", cell: (r) => r.ok ? badge("good", "No ar") : badge("critical", r.error || "Sem resposta") },
    ], http.results || [], "Ainda sem verificações de serviços."),
    http.ts ? h("p", { class: "card-note" }, "Verificado às " + fmt.clock(http.ts, true) + ". O tempo inclui DNS, conexão segura e resposta.") : null);
  }

  function updateTraffic() {
    const now = Date.now(), from = now - windowS * 1000;
    const samples = store.traffic.filter((x) => x.ts >= from - 4000);
    traffic.setData({ t: samples.map((x) => x.ts), from, to: now, gapMs: 10000,
      values: { rx: samples.map((x) => x.rx_bps == null ? null : x.rx_bps / 1e6), tx: samples.map((x) => x.tx_bps == null ? null : x.tx_bps / 1e6) } });
    const cur = store.state.traffic || {};
    text(trafficNow, cur.ts ? "Agora: recebendo " + fmt.rate(cur.rx_bps) + ", enviando " + fmt.rate(cur.tx_bps) : "");
  }

  function updateWifi() {
    const s = store.state, net = s.netinfo || {}, w = s.wifi || {};
    if (net.kind !== "wifi") {
      fill(wifiBox, fact("Interface", net.interface ? [fmt.ifaceLabel(net), h("span", { class: "sub" }, "Este " + device() + " não está usando Wi‑Fi agora.")] : na("Nenhuma interface ativa")));
      return;
    }
    fill(wifiBox,
      fact("Rede", [w.ssid || na("Nome indisponível"), !w.ssid && w.ssid_note ? h("span", { class: "sub" }, w.ssid_note) : null]),
      fact("Sinal (RSSI)", w.rssi != null ? w.rssi + " dBm" + (w.signal_label ? " (" + w.signal_label + ")" : "") : na("Indisponível")),
      fact("Ruído", w.noise != null ? [w.noise + " dBm", w.snr != null ? h("span", { class: "sub" }, "Relação sinal‑ruído de " + w.snr + " dB") : null] : na("Indisponível")),
      fact("Taxa de transmissão", w.tx_rate ? fmt.num(w.tx_rate, 0) + " Mbps" : na("Indisponível")),
      fact("Canal", w.channel ? [w.channel + (w.band ? " (" + w.band + ")" : ""), w.width_mhz ? h("span", { class: "sub" }, "Largura de " + w.width_mhz + " MHz") : null] : na("Indisponível")),
      fact("Padrão", w.phy || na("Indisponível")),
      fact("Segurança", w.security || na("Indisponível")));
  }

  function updatePause() {
    const on = !!(store.state.app && store.state.app.monitoring);
    setIcon(pauseBtn.querySelector("svg"), on ? "pause" : "play");
    text(pauseBtn.querySelector("span"), on ? "Pausar" : "Retomar");
  }
  pauseBtn.addEventListener("click", () => {
    const active = !(store.state.app && store.state.app.monitoring);
    runAction(pauseBtn, async () => {
      await api.post("/api/monitor", { active });
      toast({ title: active ? "Monitoramento retomado" : "Monitoramento pausado", timeout: 3500 });
    });
  });

  const all = () => { updateLatency(); updateTargets(); updateDns(); updateHttp(); updateTraffic(); updateWifi(); updatePause(); };
  all();
  off.push(store.on("tick", () => { updateLatency(); updateTargets(); }));
  off.push(store.on("live", updateLatency));
  off.push(store.on("traffic", updateTraffic));
  off.push(store.on("dns", updateDns));
  off.push(store.on("http", updateHttp));
  off.push(store.on("netinfo", updateWifi));
  off.push(store.on("state", all));
  off.push(store.on("monitor", all));

  return { destroy() { off.forEach((fn) => fn()); latency.destroy(); traffic.destroy(); } };
}
