// Dashboard: estado da conexão, o caminho Este computador → Roteador → Internet,
// o traçado de latência ao vivo e os indicadores principais.

import { store } from "../store.js";
import { api } from "../api.js";
import { h, icon, fill, text, setIcon } from "../dom.js";
import * as fmt from "../fmt.js";
import { CONNECTION, card, na, statusIcon, eventItem, flaggedRegions } from "../ui.js";
import { TimeChart, Sparkline, COLORS } from "../charts.js";
import { device } from "../system.js";

const TRACE_MS = 5 * 60 * 1000;
const QUALITY_STATUS = { excelente: "good", boa: "good", regular: "warning", ruim: "serious", critica: "critical" };
const QUALITY_LEVEL = { critica: 1, ruim: 2, regular: 3, boa: 4, excelente: 5 };

function metric(label, iconName) {
  const value = h("span", null, fmt.DASH);
  const unit = h("small");
  const sub = h("div", { class: "metric-sub" });
  const root = h("section", { class: "card metric" },
    h("div", { class: "metric-label" }, iconName ? icon(iconName) : null, label),
    h("div", { class: "metric-value" }, value, unit), sub);
  return {
    root, sub,
    set(v, u, subText, status) {
      text(value, v); text(unit, v === fmt.DASH ? "" : u); text(sub, subText || "");
      if (status) root.setAttribute("data-status", status); else root.removeAttribute("data-status");
    },
  };
}

function fact(label, valueNode) { return [h("dt", null, label), h("dd", null, valueNode)]; }

export function mount(root) {
  const off = [];
  const charts = [];

  // ------------------------------------------------------------- estado
  const stateIcon = icon("unknown", "icon status-icon");
  const stateLabel = h("h2", null, "Verificando");
  const stateText = h("p", null, "Aguardando as primeiras medições…");
  const meter = h("span", { class: "meter", role: "img" }, [1, 2, 3, 4, 5].map(() => h("i")));
  const qualityLabel = h("strong", null, fmt.DASH);
  const qualityScore = h("span");
  const quality = h("div", { class: "quality" }, "Qualidade", meter, qualityLabel, qualityScore);

  // ------------------------------------------------------------ caminho
  const node = (iconName, title) => {
    const sub = h("span");
    const el = h("div", { class: "path-node" }, icon(iconName), h("strong", null, title), sub);
    return { el, sub };
  };
  const link = () => {
    const value = h("span", { class: "value" }, fmt.DASH);
    const caption = h("span", { class: "caption" });
    const el = h("div", { class: "path-link" }, value, h("div", { class: "path-wire" }), caption);
    return { el, value, caption };
  };
  const nodeMac = node("laptop", "Este " + device()), nodeRouter = node("router", "Roteador"), nodeNet = node("globe", "Internet");
  const linkLan = link(), linkWan = link();
  const path = h("div", { class: "path", role: "group", "aria-label": "Caminho da conexão" },
    nodeMac.el, linkLan.el, nodeRouter.el, linkWan.el, nodeNet.el);

  const chartBox = h("div", { class: "hero-chart" });
  const hero = h("section", { class: "card hero" },
    h("div", { class: "hero-top" },
      h("div", { class: "hero-state" }, h("div", { class: "hero-state-line" }, stateIcon, stateLabel), stateText, quality),
      path),
    chartBox);

  const trace = new TimeChart(chartBox, {
    height: 190, label: "Latência nos últimos 5 minutos", withSeconds: true, minSpan: 20, directLabels: true,
    series: [{ key: "@internet", name: "Internet", color: COLORS.internet }, { key: "gw", name: "Roteador", color: COLORS.gateway }],
    format: (v) => fmt.ms(v), tickFormat: (v, step) => fmt.tick(v, step) + " ms",
    emptyText: "Aguardando as primeiras medições de latência.",
  });
  charts.push(trace);

  // ------------------------------------------------------------ métricas
  const mPing = metric("Ping"), mJitter = metric("Jitter"), mLoss = metric("Perda de pacotes");
  const mVar = metric("Variação da latência"), mDown = metric("Download", "down"), mUp = metric("Upload", "up");
  const spark = new Sparkline(mPing.root, { minSpan: 20 });
  charts.push(spark);
  const metrics = h("div", { class: "metrics" }, mPing.root, mJitter.root, mLoss.root, mVar.root, mDown.root, mUp.root);

  // --------------------------------------------------- conexão e histórico
  const factsNet = h("dl", { class: "facts" });
  const factsUp = h("dl", { class: "facts" });
  const factsChecks = h("dl", { class: "facts" });
  const eventsList = h("ul", { class: "events" });
  const eventsEmpty = h("p", { class: "empty" }, "Nenhum alerta ou evento registrado até agora.");

  fill(root,
    h("header", { class: "page-head" },
      h("div", null, h("h1", null, "Dashboard"), h("p", null, "Como está a sua conexão agora, medido por este " + device() + ".")),
      h("div", { class: "page-actions" },
        h("a", { class: "btn", href: "#/diagnostico" }, icon("diagnostic"), "Ver diagnóstico"),
        h("a", { class: "btn btn-primary", href: "#/velocidade" }, icon("speed"), "Testar velocidade"))),
    hero, metrics,
    h("div", { class: "grid grid-main" },
      card("Conexão", null, factsNet),
      h("div", { class: "stack" },
        card("Disponibilidade", null, factsUp),
        card("Verificações periódicas", null, factsChecks))),
    card("Alertas e eventos recentes", h("a", { href: "#/historico" }, "Ver todos"), eventsList, eventsEmpty));

  // --------------------------------------------------------- atualizações
  function updateState() {
    const s = store.state, c = s.connection || {}, th = s.thresholds || {};
    const key = CONNECTION[c.state] ? c.state : "unknown";
    const info = CONNECTION[key];
    setIcon(stateIcon, info.icon);
    if (info.status) stateIcon.setAttribute("data-status", info.status); else stateIcon.removeAttribute("data-status");
    text(stateLabel, info.label);

    let sentence = "Aguardando as primeiras medições…";
    const now = Date.now();
    if (key === "online") {
      sentence = c.online_since ? "Conectado há " + fmt.duration((now - c.online_since) / 1000) + "." : "Conectado.";
      if (c.via === "tcp") sentence += " O ping (ICMP) não está respondendo; a verificação está sendo feita por conexão TCP.";
    } else if (key === "unstable") {
      sentence = "Conectado, mas com " + ((c.reasons || []).join(" e ") || "oscilações") + ".";
    } else if (key === "offline") {
      sentence = "Sem acesso à internet" + (c.outage_start ? " há " + fmt.duration((now - c.outage_start) / 1000) : "") + ".";
      if (c.gateway_ok === true) sentence += " O roteador responde: a falha aparece depois dele (modem, cabeamento externo, operadora ou a própria internet).";
      else if (c.gateway_ok === false) sentence += " O roteador também não responde: verifique o Wi‑Fi ou o cabo deste " + device() + ".";
    } else if (key === "paused") {
      sentence = "O monitoramento está pausado. Nenhuma medição está sendo feita.";
    }
    if (c.flagged) sentence += " Teste de velocidade em andamento: as medições deste momento ficam fora das médias.";
    text(stateText, sentence);

    const level = QUALITY_LEVEL[c.quality] || 0;
    const qStatus = QUALITY_STATUS[c.quality];
    if (qStatus) meter.setAttribute("data-status", qStatus); else meter.removeAttribute("data-status");
    [...meter.children].forEach((el, i) => el.classList.toggle("on", i < level));
    meter.setAttribute("aria-label", level ? "Nível " + level + " de 5" : "Sem avaliação");
    text(qualityLabel, key === "paused" || !c.quality_label ? fmt.DASH : c.quality_label);
    text(qualityScore, key !== "paused" && c.score != null ? c.score + " de 100" : "");
    quality.title = "Nota de 0 a 100 calculada com a latência, o jitter e a perda de pacotes da última janela de medição.";

    // caminho
    const net = s.netinfo || {}, wifi = s.wifi || {}, targets = c.targets || {}, gw = targets.gw;
    text(nodeMac.sub, net.local_ip || "sem endereço na rede");
    text(nodeRouter.sub, net.gateway || "não encontrado");
    text(nodeNet.sub, (s.public && s.public.ipv4) || "IP público indisponível");

    let lanCaption = net.kind_label || "Sem interface ativa";
    if (net.kind === "wifi" && wifi.band) lanCaption += " " + wifi.band + (wifi.signal_label ? ", sinal " + wifi.signal_label.toLowerCase() : "");
    let lanStatus = "ok";
    if (key === "paused") lanStatus = "unknown";
    else if (!net.interface || !net.local_ip) lanStatus = "critical";
    else if (!gw) { lanStatus = "unknown"; lanCaption += ". Roteador não monitorado"; }
    else if (c.gateway_ok === false) lanStatus = "critical";
    else if (gw.loss != null && gw.loss >= (th.loss_warn_pct || 2)) lanStatus = "warning";
    text(linkLan.value, key === "paused" ? fmt.DASH : gw && gw.rtt != null ? fmt.ms(gw.rtt) : (gw ? "sem resposta" : fmt.DASH));
    text(linkLan.caption, lanCaption);
    linkLan.el.setAttribute("data-status", lanStatus);

    const ext = Object.entries(targets).filter(([k]) => k !== "gw");
    const answering = ext.filter(([, v]) => v.rtt != null).length;
    let wanStatus = "ok";
    if (key === "paused" || key === "unknown") wanStatus = "unknown";
    else if (key === "offline") wanStatus = "critical";
    else if (key === "unstable") wanStatus = "warning";
    text(linkWan.value, key === "paused" ? fmt.DASH : c.rtt != null ? fmt.ms(c.rtt) : "sem resposta");
    text(linkWan.caption, ext.length ? answering + " de " + ext.length + " destinos respondem" + (c.via === "tcp" ? " (via TCP)" : "") : "");
    linkWan.el.setAttribute("data-status", wanStatus);
    nodeNet.el.classList.toggle("is-down", key === "offline");

    // métricas
    const paused = key === "paused";
    const latStatus = c.avg == null ? null : c.avg >= th.latency_crit_ms ? "critical" : c.avg >= th.latency_warn_ms ? "warning" : null;
    mPing.set(paused ? fmt.DASH : fmt.msValue(c.rtt), "ms",
      c.avg != null ? "média de " + fmt.ms(c.avg) + " na janela" : (paused ? "monitoramento pausado" : "sem resposta agora"), latStatus);
    mJitter.set(paused ? fmt.DASH : fmt.msValue(c.jitter), "ms",
      th.jitter_warn_ms ? "alerta a partir de " + th.jitter_warn_ms + " ms" : "",
      c.jitter != null && c.jitter >= th.jitter_warn_ms ? "warning" : null);
    let sent = 0, recv = 0;
    for (const [, v] of ext) if (!v.unresponsive) { sent += v.sent || 0; recv += v.recv || 0; }
    const lossStatus = c.loss == null ? null : c.loss >= th.loss_crit_pct ? "critical" : c.loss >= th.loss_warn_pct ? "warning" : null;
    mLoss.set(paused || c.loss == null ? fmt.DASH : fmt.num(c.loss, c.loss > 0 && c.loss < 10 ? 1 : 0), "%",
      c.loss == null && !paused && c.via === "tcp" ? "não mensurável sem ICMP" : sent ? (sent - recv) + " de " + sent + " pacotes perdidos" : "", lossStatus);
    mVar.set(paused || c.min == null || c.max == null ? fmt.DASH : fmt.msValue(c.max - c.min), "ms",
      c.min != null && c.max != null ? "de " + fmt.msValue(c.min) + " a " + fmt.ms(c.max) : "");
  }

  function updateSpeed() {
    const sp = store.state.speedtest || {};
    const last = sp.last_ok;
    if (sp.running) {
      const p = sp.progress || {};
      const live = p.mbps != null ? fmt.mbpsValue(p.mbps) : null;
      mDown.set(p.phase === "download" && live ? live : (last ? fmt.mbpsValue(last.download_mbps) : fmt.DASH), "Mbps", p.phase === "download" ? "medindo agora…" : "teste em andamento…");
      mUp.set(p.phase === "upload" && live ? live : (last ? fmt.mbpsValue(last.upload_mbps) : fmt.DASH), "Mbps", p.phase === "upload" ? "medindo agora…" : "teste em andamento…");
      return;
    }
    if (!last) {
      const failed = sp.last && sp.last.status !== "ok";
      const sub = failed ? "último teste falhou" : (sp.auto_enabled && sp.next_auto_ts ? "primeiro teste " + fmt.upcoming(sp.next_auto_ts) : "nenhum teste feito ainda");
      mDown.set(fmt.DASH, "", sub); mUp.set(fmt.DASH, "", sub);
      return;
    }
    const sub = "medido " + fmt.ago(last.ts);
    mDown.set(fmt.mbpsValue(last.download_mbps), "Mbps", sub);
    mUp.set(fmt.mbpsValue(last.upload_mbps), "Mbps", sub);
  }

  function updateTrace() {
    const now = Date.now(), from = now - TRACE_MS;
    const cycles = store.live.filter((c) => c.ts >= from - 4000);
    const s = store.state, c = s.connection || {};
    const regions = flaggedRegions(cycles);
    const last = s.outages && s.outages.last;
    if (c.outage_start) regions.push({ kind: "outage", from: c.outage_start, to: now });
    else if (last && last.end_ts && last.end_ts > from) regions.push({ kind: "outage", from: last.start_ts, to: last.end_ts });
    const hasGw = !!(s.targets && s.targets.gw);
    if (trace.series.length !== (hasGw ? 2 : 1)) {
      trace.setSeries(hasGw
        ? [{ key: "@internet", name: "Internet", color: COLORS.internet }, { key: "gw", name: "Roteador", color: COLORS.gateway }]
        : [{ key: "@internet", name: "Internet", color: COLORS.internet }]);
    }
    const th = s.thresholds || {};
    trace.opts.thresholds = th.latency_warn_ms ? [{ value: th.latency_warn_ms, label: "limite de latência, " + th.latency_warn_ms + " ms" }] : [];
    trace.setData({
      t: cycles.map((x) => x.ts), from, to: now, gapMs: 8000, regions,
      values: { "@internet": cycles.map((x) => x.rtt["@internet"]), gw: cycles.map((x) => x.rtt.gw) },
    });
    spark.set(cycles.map((x) => x.rtt["@internet"]));
  }

  function updateFacts() {
    const s = store.state, net = s.netinfo || {}, wifi = s.wifi || {}, pub = s.public || {};
    const rows = [];
    rows.push(fact("IP público", pub.ipv4
      ? [pub.ipv4, pub.hostname ? h("span", { class: "sub" }, "Nome reverso: " + pub.hostname) : null,
        pub.ipv6 ? h("span", { class: "sub" }, "IPv6: " + pub.ipv6) : null]
      : (pub.ipv6 ? pub.ipv6 : na("Indisponível: sem internet ou a consulta falhou"))));
    rows.push(fact("IP local", net.local_ip
      ? [net.local_ip + (net.prefix ? " /" + net.prefix : ""), net.hostname ? h("span", { class: "sub" }, net.hostname) : null]
      : na("Sem endereço: este " + device() + " não está em nenhuma rede")));
    rows.push(fact("Interface", net.interface ? [fmt.ifaceLabel(net), net.port_name && net.port_name !== net.interface && net.port_name !== net.kind_label ? h("span", { class: "sub" }, net.port_name) : null] : na("Nenhuma interface ativa")));
    if (net.kind === "wifi") {
      const radio = [wifi.band, wifi.channel ? "canal " + wifi.channel : null, wifi.width_mhz ? wifi.width_mhz + " MHz" : null, wifi.phy].filter(Boolean).join(", ");
      rows.push(fact("Rede Wi‑Fi", [wifi.ssid || na("Nome indisponível"),
        !wifi.ssid && wifi.ssid_note ? h("span", { class: "sub" }, wifi.ssid_note) : null,
        radio ? h("span", { class: "sub" }, radio) : null]));
      rows.push(fact("Sinal", wifi.rssi != null
        ? [wifi.rssi + " dBm" + (wifi.signal_label ? " (" + wifi.signal_label + ")" : ""),
          wifi.tx_rate ? h("span", { class: "sub" }, "Taxa de transmissão de " + fmt.num(wifi.tx_rate, 0) + " Mbps") : null]
        : na("Leitura indisponível")));
    }
    rows.push(fact("Roteador", net.gateway || na("Não encontrado")));
    rows.push(fact("Servidores DNS", (net.dns && net.dns.length) ? net.dns.map((d) => h("div", null, d)) : na("Nenhum configurado")));
    fill(factsNet, rows);

    const c = s.connection || {}, o = s.outages || {};
    const upRows = [];
    const sinceStart = c.online_since && s.app && Math.abs(c.online_since - s.app.started_at) < 15000;
    upRows.push(fact("Tempo conectado", c.online_since
      ? [fmt.duration((Date.now() - c.online_since) / 1000),
        h("span", { class: "sub" }, sinceStart ? "contado desde que o monitor foi aberto" : "desde " + fmt.when(c.online_since))]
      : (c.state === "offline" ? "Sem conexão agora" : fmt.DASH)));
    upRows.push(fact("Última queda", o.last
      ? [fmt.ago(o.last.start_ts) + (o.last.end_ts ? ", durou " + fmt.duration(o.last.duration_s) : ", ainda em curso"),
        h("span", { class: "sub" }, fmt.dateTime(o.last.start_ts))]
      : "Nenhuma registrada"));
    upRows.push(fact("Quedas", [(o.count_24h || 0) + " em 24 h, " + (o.count_7d || 0) + " em 7 dias",
      h("span", { class: "sub" }, (o.count_total || 0) + " desde o início do histórico")]));
    upRows.push(fact("Medindo desde", s.app ? fmt.when(s.app.started_at) + (s.app.pinger ? " (" + s.app.pinger + ")" : "") : fmt.DASH));
    fill(factsUp, upRows);

    const dns = (s.dns && s.dns.results) || [], http = (s.http && s.http.results) || [];
    const sys = dns.filter((r) => r.kind === "system");
    const sysOk = sys.filter((r) => r.ok), sysMs = sysOk.length ? sysOk.reduce((a, r) => a + r.ms, 0) / sysOk.length : null;
    const checkRows = [];
    checkRows.push(fact("DNS do sistema", !sys.length ? na("Ainda sem medição")
      : sysOk.length === sys.length ? "Responde em " + fmt.ms(sysMs)
        : sysOk.length ? [sysOk.length + " de " + sys.length + " consultas respondidas", h("span", { class: "sub" }, "média de " + fmt.ms(sysMs))]
          : "Sem resposta"));
    const up = http.filter((r) => r.ok);
    checkRows.push(fact("Serviços externos", !http.length ? na("Ainda sem medição")
      : [up.length + " de " + http.length + " respondem",
        h("span", { class: "sub" }, http.map((r) => r.name + (r.ok ? " " + fmt.ms(r.ms) : " fora do ar")).join(", "))]));
    fill(factsChecks, checkRows);
  }

  async function loadEvents() {
    try {
      const data = await api.get("/api/events?limit=6");
      fill(eventsList, data.items.map(eventItem));
      eventsEmpty.hidden = data.items.length > 0;
    } catch (err) { /* a lista é secundária: o aviso global já informa perda de contato */ }
  }

  function pulse() {
    for (const l of [linkLan.el, linkWan.el]) {
      if (l.getAttribute("data-status") !== "ok") continue;
      l.classList.remove("pulse"); void l.offsetWidth; l.classList.add("pulse");
    }
  }

  const all = () => { updateState(); updateSpeed(); updateTrace(); updateFacts(); };
  all(); loadEvents();
  off.push(store.on("tick", () => { updateState(); updateTrace(); pulse(); }));
  off.push(store.on("state", all));
  off.push(store.on("live", updateTrace));
  off.push(store.on("netinfo", () => { updateState(); updateFacts(); }));
  off.push(store.on("dns", updateFacts));
  off.push(store.on("http", updateFacts));
  off.push(store.on("speedtest", updateSpeed));
  off.push(store.on("event", loadEvents));
  off.push(store.on("monitor", all));
  const timer = setInterval(() => { updateFacts(); updateSpeed(); if (!(store.state.app && store.state.app.monitoring)) updateTrace(); }, 10000);

  return {
    destroy() {
      clearInterval(timer);
      off.forEach((fn) => fn());
      charts.forEach((c) => c.destroy());
    },
  };
}
