// Diagnóstico: análise do histórico (o que, quando, onde, causas possíveis e o que fazer)
// e uma verificação imediata sob demanda.

import { api } from "../api.js";
import { h, icon, fill } from "../dom.js";
import * as fmt from "../fmt.js";
import { RANGES, SEVERITY, card, pageHead, segmented, table, toastError, runAction, badge, statusIcon } from "../ui.js";

const VERDICT = {
  ok: { icon: "good", status: "good" },
  attention: { icon: "warning", status: "warning" },
  problem: { icon: "critical", status: "critical" },
  insufficient: { icon: "unknown", status: null },
};

function verdictIcon(status) {
  const info = VERDICT[status] || VERDICT.insufficient;
  const svg = icon(info.icon, "icon status-icon");
  if (info.status) svg.setAttribute("data-status", info.status);
  return svg;
}

function finding(f) {
  const sev = SEVERITY[f.severity] || SEVERITY.info;
  return h("article", { class: "card finding" },
    h("div", { class: "finding-head" }, statusIcon(f.severity),
      h("div", null, h("h3", null, f.title), h("p", null, f.detected)),
      h("div", { class: "finding-meta" }, badge(f.severity, sev.label))),
    h("div", { class: "finding-where" }, h("strong", null, "Onde aparece: " + f.scope.label), h("span", null, f.scope.explanation)),
    h("div", { class: "finding-body" },
      h("div", null, h("h4", null, "O que foi medido"),
        h("p", null, f.indicator),
        f.when && f.when.text ? h("p", { class: "muted", style: { marginTop: "6px" } }, f.when.text) : null,
        f.evidence && f.evidence.length ? h("dl", { class: "facts", style: { marginTop: "10px" } },
          f.evidence.map((e) => [h("dt", null, e.label), h("dd", null, e.value)])) : null),
      h("div", null, h("h4", null, "Causas possíveis"), h("ul", null, (f.causes || []).map((c) => h("li", null, c)))),
      h("div", null, h("h4", null, "O que você pode fazer"), h("ul", null, (f.suggestions || []).map((s) => h("li", null, s))))));
}

export function mount(root) {
  let range = "24h", seq = 0;
  const verdictBox = h("section", { class: "card" }, h("p", { class: "loading" }, "Analisando as medições…"));
  const checksBox = h("div");
  const findingsBox = h("div", { class: "stack" });
  const quickBtn = h("button", { class: "btn btn-primary", type: "button" }, icon("refresh"), "Verificar agora");
  const quickBox = h("div", null, h("p", { class: "muted" },
    "Faz, neste momento, uma rajada de pings a cada destino, consultas de DNS, acesso aos serviços externos e um traceroute. Leva de 10 a 30 segundos e usa poucos kilobytes."));

  fill(root,
    pageHead("Diagnóstico", "Uma leitura das medições gravadas: o que saiu do normal, quando, onde o sintoma aparece e o que vale tentar. Quando os dados não permitem apontar a origem, isso é dito.",
      segmented(RANGES, range, (key) => { range = key; load(true); })),
    verdictBox,
    card("Verificações do período", null, checksBox),
    findingsBox,
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", null, "Verificação imediata"), quickBtn), quickBox));

  function render(d) {
    fill(verdictBox, h("div", { class: "verdict" }, verdictIcon(d.status),
      h("div", null, h("h2", null, d.headline),
        h("p", { class: "muted" }, "Análise de " + fmt.dateTime(d.from) + " a " + fmt.dateTime(d.to) + ", feita às " + fmt.clock(d.generated_ts, true) + "."),
        (d.notes || []).map((n) => h("p", { class: "muted", style: { marginTop: "6px" } }, n)))));
    verdictBox.classList.remove("is-stale");

    if (d.checks && d.checks.length) {
      fill(checksBox, h("div", { class: "checks" }, d.checks.map((c) => h("div", { class: "check" },
        statusIcon(c.status), h("div", null, c.name, c.detail ? h("span", { class: "sub" }, c.detail) : null), h("span", { class: "val" }, c.value)))));
    } else {
      fill(checksBox, h("p", { class: "empty" }, "As verificações aparecem depois de alguns minutos de monitoramento neste período."));
    }

    if (d.findings && d.findings.length) fill(findingsBox, d.findings.map(finding));
    else if (d.status === "ok") fill(findingsBox, h("section", { class: "card" }, h("p", { class: "empty" },
      h("strong", null, "Nenhum problema encontrado neste período."), "Latência, perda, jitter, DNS e serviços ficaram dentro dos limites configurados.")));
    else fill(findingsBox);
  }

  async function load(userAction) {
    const mine = ++seq;
    if (userAction) verdictBox.classList.add("is-stale");
    try {
      const d = await api.get("/api/diagnostics?range=" + range);
      if (mine === seq) render(d);
    } catch (err) {
      if (mine !== seq) return;
      verdictBox.classList.remove("is-stale");
      if (userAction) toastError(err, "Não foi possível gerar o diagnóstico");
    }
  }

  function renderQuick(q) {
    const names = q.names || {};
    const pingRows = Object.entries(q.ping || {}).map(([key, v]) => Object.assign({ key, name: (names[key] || {}).name || key }, v));
    const route = q.route || { hops: [] };
    const answered = route.hops.filter((x) => x.ip).length;
    fill(quickBox,
      h("p", { class: "muted" }, "Medido às " + fmt.clock(q.ts, true) + ", em " + fmt.num(q.duration_s, 1) + " s."),
      h("div", { class: "grid grid-2", style: { marginTop: "12px" } },
        h("div", null, h("h3", { class: "card-head" }, "Ping (rajada)"), table([
          { title: "Destino", cell: (r) => [r.name, h("span", { class: "sub" }, r.ip)] },
          { title: "Média", right: true, cell: (r) => fmt.ms(r.avg) },
          { title: "Mín. a máx.", right: true, cell: (r) => r.min == null ? fmt.DASH : fmt.msValue(r.min) + " a " + fmt.ms(r.max) },
          { title: "Jitter", right: true, cell: (r) => fmt.ms(r.jitter) },
          { title: "Perda", right: true, cell: (r) => fmt.pct(r.loss) + " (" + (r.sent - r.recv) + " de " + r.sent + ")" },
        ], pingRows, "Nenhum destino pôde ser testado.")),
        h("div", null, h("h3", { class: "card-head" }, "Rota até " + (route.target || "o destino")),
          route.error ? h("p", { class: "muted" }, route.error)
            : h("div", { class: "hops" }, route.hops.map((x) => h("div", { class: "hop" },
              h("span", { class: "faint" }, String(x.hop)), h("span", null, x.ip || h("span", { class: "na" }, "sem resposta")), h("span", null, fmt.ms(x.ms))))),
          route.error ? null : h("p", { class: "card-note" }, route.reached
            ? "O destino respondeu. " + answered + " de " + route.hops.length + " saltos se identificaram; saltos sem resposta são comuns e não indicam falha."
            : "O traceroute não chegou ao destino. Muitos roteadores não respondem a esse tipo de sonda, então isso, sozinho, não comprova um problema.")),
        h("div", null, h("h3", { class: "card-head" }, "DNS"), table([
          { title: "Resolvedor", cell: (r) => [r.name, h("span", { class: "sub" }, r.resolver)] },
          { title: "Tempo", right: true, cell: (r) => fmt.ms(r.ms) },
          { title: "Situação", cell: (r) => r.ok ? badge("good", "Respondeu") : badge("critical", r.error || "Falhou") },
        ], q.dns || [], "Nenhum resolvedor configurado.")),
        h("div", null, h("h3", { class: "card-head" }, "Serviços externos"), table([
          { title: "Serviço", cell: (r) => [r.name, h("span", { class: "sub" }, fmt.host(r.target))] },
          { title: "Tempo", right: true, cell: (r) => fmt.ms(r.ms) },
          { title: "Situação", cell: (r) => r.ok ? badge("good", "HTTP " + r.status) : badge("critical", r.error || "Sem resposta") },
        ], q.http || [], "Nenhum serviço configurado."))));
  }

  quickBtn.addEventListener("click", () => runAction(quickBtn, async () => {
    fill(quickBox, h("p", { class: "loading" }, "Medindo agora: ping, DNS, serviços e rota…"));
    try {
      renderQuick(await api.post("/api/diagnostics/check"));
    } catch (err) {
      fill(quickBox, h("p", { class: "muted" }, "A verificação não foi concluída."));
      throw err;
    }
  }, "A verificação imediata falhou"));

  const timer = setInterval(() => { if (document.visibilityState === "visible") load(false); }, 60000);
  load(true);
  return { destroy() { seq++; clearInterval(timer); } };
}
