// Configurações: tudo o que o backend valida em netmon/config.py, editável aqui.
// As alterações só valem depois de "Salvar alterações"; o backend revalida cada campo.

import { api } from "../api.js";
import { h, icon, fill, text } from "../dom.js";
import * as fmt from "../fmt.js";
import { pageHead, toast, toastError, runAction, confirmDialog, segmented } from "../ui.js";
import { applyTheme, currentTheme } from "../theme.js";
import { isWindows, speedEngines } from "../system.js";

const clone = (v) => JSON.parse(JSON.stringify(v));
const get = (obj, path) => path.split(".").reduce((o, k) => (o == null ? o : o[k]), obj);
function set(obj, path, value) {
  const keys = path.split(".");
  let o = obj;
  for (let i = 0; i < keys.length - 1; i++) o = o[keys[i]];
  o[keys[keys.length - 1]] = value;
}

const AUTO_INTERVALS = [[30, "30 minutos"], [60, "1 hora"], [120, "2 horas"], [180, "3 horas"], [360, "6 horas"], [720, "12 horas"], [1440, "24 horas"]];
const ALERT_TYPES = [["offline", "Queda de conexão"], ["online", "Retorno da conexão"], ["latency", "Latência alta"], ["loss", "Perda de pacotes"],
  ["jitter", "Jitter elevado"], ["dns", "Problemas de DNS"], ["speed", "Velocidade abaixo do plano"]];
let uid = 0;

export function mount(root) {
  let saved = null, draft = null;
  const body = h("div", { class: "stack" }, h("p", { class: "loading" }, "Carregando as configurações…"));
  const dirtyText = h("span", null, "Há alterações não salvas.");
  const saveBtn = h("button", { class: "btn btn-primary", type: "button" }, "Salvar alterações");
  const discardBtn = h("button", { class: "btn", type: "button" }, "Descartar");
  const savebar = h("div", { class: "savebar", hidden: true }, dirtyText, h("div", { class: "page-actions" }, discardBtn, saveBtn));

  fill(root, pageHead("Configurações", "Intervalos, servidores de teste, limites de alerta e retenção do histórico. Os valores ficam gravados no banco local."), body, savebar);

  const changed = () => { savebar.hidden = JSON.stringify(draft) === JSON.stringify(saved); };

  // ---------------------------------------------------------------- campos
  function number(path, label, unit, help, opts = {}) {
    const id = "f" + (++uid);
    const input = h("input", { class: "input", id, type: "number", inputmode: "decimal", min: opts.min, max: opts.max, step: opts.step || 1,
      value: get(draft, path) == null ? "" : get(draft, path), placeholder: opts.optional ? "opcional" : null });
    input.addEventListener("input", () => {
      const raw = input.value.trim();
      set(draft, path, raw === "" ? (opts.optional ? null : get(saved, path)) : Number(raw));
      changed();
    });
    return h("div", { class: "field" }, h("label", { for: id }, label),
      h("div", { class: "with-unit" }, input, unit ? h("span", null, unit) : null), help ? h("span", { class: "help" }, help) : null);
  }

  function toggle(path, label, help, wide) {
    const input = h("input", { type: "checkbox", role: "switch", "aria-label": label, checked: !!get(draft, path) });
    input.addEventListener("change", () => { set(draft, path, input.checked); changed(); });
    return h("div", { class: "field" + (wide ? " is-wide" : "") }, h("label", { class: "toggle" }, input, h("span", null, label, help ? h("small", null, help) : null)));
  }

  function select(path, label, options, help, numeric) {
    const id = "f" + (++uid), current = get(draft, path);
    const opts = options.slice();
    if (!opts.some(([v]) => v === current)) opts.push([current, numeric ? fmt.duration(current * 60) : String(current)]);
    const el = h("select", { class: "input", id }, opts.map(([v, t]) => h("option", { value: String(v), selected: v === current }, t)));
    el.addEventListener("change", () => { set(draft, path, numeric ? Number(el.value) : el.value); changed(); });
    return h("div", { class: "field" }, h("label", { for: id }, label), el, help ? h("span", { class: "help" }, help) : null);
  }

  function lines(path, label, help) {
    const id = "f" + (++uid);
    const el = h("textarea", { class: "input", id, rows: 4, spellcheck: "false" });
    el.value = (get(draft, path) || []).join("\n");
    el.addEventListener("input", () => { set(draft, path, el.value.split("\n").map((s) => s.trim()).filter(Boolean)); changed(); });
    return h("div", { class: "field is-wide" }, h("label", { for: id }, label), el, help ? h("span", { class: "help" }, help) : null);
  }

  /** Lista de {name, <field>, enabled} com adicionar e remover. */
  function listEditor(path, label, field, placeholder, help, max) {
    const box = h("div", { class: "list-editor" });
    const addBtn = h("button", { class: "btn", type: "button", style: { alignSelf: "flex-start" } }, icon("plus"), "Adicionar");
    function renderRows() {
      const items = get(draft, path);
      fill(box, items.map((item, index) => {
        const name = h("input", { class: "input", type: "text", value: item.name || "", placeholder: "Nome", "aria-label": "Nome", maxlength: 40 });
        const value = h("input", { class: "input", type: "text", value: item[field] || "", placeholder, "aria-label": placeholder, spellcheck: "false" });
        const enabled = h("input", { type: "checkbox", role: "switch", checked: !!item.enabled, "aria-label": "Ativo" });
        name.addEventListener("input", () => { item.name = name.value; changed(); });
        value.addEventListener("input", () => { item[field] = value.value.trim(); changed(); });
        enabled.addEventListener("change", () => { item.enabled = enabled.checked; changed(); });
        return h("div", { class: "list-row" }, name, value, h("label", { class: "toggle", title: "Ativo" }, enabled),
          h("button", { class: "btn btn-quiet", type: "button", title: "Remover", "aria-label": "Remover " + (item.name || "item"),
            onclick: () => { items.splice(index, 1); renderRows(); changed(); } }, icon("trash")));
      }));
      addBtn.disabled = items.length >= max;
    }
    addBtn.addEventListener("click", () => { get(draft, path).push({ name: "", [field]: "", enabled: true }); renderRows(); changed(); });
    renderRows();
    return h("div", { class: "field is-wide" }, h("span", { class: "label" }, label), box, addBtn, help ? h("span", { class: "help" }, help) : null);
  }

  function section(title, description, ...fields) {
    return h("section", { class: "card form-section" }, h("header", null, h("h2", null, title), description ? h("p", null, description) : null),
      h("div", { class: "fields" }, fields));
  }

  // ---------------------------------------------------------------- páginas
  const systemBox = h("dl", { class: "facts" });
  const logBox = h("pre", { class: "log", hidden: true, tabindex: "0" });

  function renderForm() {
    uid = 0;
    const hasApple = speedEngines().includes("apple");
    const testBtn = h("button", { class: "btn", type: "button" }, icon("bell"), "Enviar notificação de teste");
    testBtn.addEventListener("click", () => runAction(testBtn, async () => {
      await api.post("/api/notifications/test");
      toast({ title: "Notificação enviada", message: isWindows()
        ? "Ela deve aparecer no canto da tela, em nome do “Windows PowerShell”. Se não aparecer, libere as notificações em Configurações › Sistema › Notificações."
        : "Ela deve aparecer no canto da tela, em nome do “Editor de Scripts”. Se não aparecer, libere as notificações dele nos Ajustes do Sistema.", severity: "good", timeout: 9000 });
    }, "A notificação não foi entregue"));

    const logBtn = h("button", { class: "btn", type: "button" }, icon("file"), "Ver o registro");
    logBtn.addEventListener("click", () => runAction(logBtn, async () => {
      const data = await api.get("/api/logs?lines=300");
      text(logBox, data.lines.join("\n") || "O registro está vazio.");
      logBox.hidden = false;
      logBox.scrollTop = logBox.scrollHeight;
    }));
    const resetBtn = h("button", { class: "btn", type: "button" }, "Restaurar os valores padrão");
    resetBtn.addEventListener("click", async () => {
      const yes = await confirmDialog({ title: "Restaurar as configurações?", message: "Todos os ajustes desta página voltam ao padrão. O histórico de medições não é apagado.", confirmLabel: "Restaurar", danger: true });
      if (!yes) return;
      runAction(resetBtn, async () => { const res = await api.post("/api/settings/reset"); apply(res.settings); toast({ title: "Configurações restauradas", severity: "good" }); });
    });
    const quitBtn = h("button", { class: "btn btn-danger", type: "button" }, icon("power"), "Encerrar o monitor");
    quitBtn.addEventListener("click", async () => {
      const yes = await confirmDialog({ title: "Encerrar o Network Monitor?", message: "As medições param e esta página deixa de atualizar. Para voltar, abra de novo o “Iniciar Network Monitor”.", confirmLabel: "Encerrar", danger: true });
      if (!yes) return;
      runAction(quitBtn, async () => { await api.post("/api/shutdown"); toast({ title: "Monitor encerrado", message: "O histórico ficou gravado. Você já pode fechar esta aba.", timeout: 0 }); });
    });

    fill(body,
      section("Monitoramento", "Verificações leves e contínuas: ping ao roteador e aos servidores de teste. Não medem banda.",
        toggle("monitor.autostart", "Começar a medir ao abrir o aplicativo", "Desligado, o monitor abre pausado.", true),
        number("monitor.ping_interval_s", "Intervalo entre medições", "segundos", "De 1 a 60. Intervalos curtos detectam oscilações rápidas.", { min: 1, max: 60 }),
        number("monitor.ping_timeout_ms", "Tempo limite do ping", "ms", "Sem resposta nesse tempo, o pacote conta como perdido.", { min: 200, max: 5000, step: 100 }),
        number("monitor.window_s", "Janela de cálculo", "segundos", "Período usado para média, jitter e perda mostrados ao vivo.", { min: 10, max: 600, step: 10 }),
        toggle("monitor.include_gateway", "Medir também o roteador", "Permite dizer se um problema está na rede local ou depois dela."),
        listEditor("monitor.ping_targets", "Servidores de teste (ping)", "host", "Endereço IP ou nome", "Use ao menos um. Três destinos independentes evitam confundir a falha de um servidor com a da sua internet.", 8)),
      section("DNS e serviços externos", "Verificações periódicas de resolução de nomes e de acesso a sites conhecidos.",
        number("monitor.dns_interval_s", "Intervalo do DNS", "segundos", null, { min: 5, max: 3600, step: 5 }),
        number("monitor.http_interval_s", "Intervalo dos serviços", "segundos", null, { min: 10, max: 3600, step: 10 }),
        lines("monitor.dns_hostnames", "Nomes consultados no DNS", "Um por linha. A cada verificação, um deles é consultado."),
        listEditor("monitor.dns_reference_resolvers", "Resolvedores de referência", "host", "IPv4 do resolvedor", "Servem de comparação com o DNS que o seu sistema usa. Até 4.", 4),
        listEditor("monitor.http_targets", "Serviços externos", "url", "https://…", "Endereços HTTPS acessados para confirmar que a internet funciona além do ping.", 8)),
      section("Limites", "A partir destes valores a conexão passa a ser tratada como instável e os alertas são avaliados.",
        number("thresholds.latency_warn_ms", "Latência alta", "ms", null, { min: 10, max: 5000, step: 5 }),
        number("thresholds.latency_crit_ms", "Latência crítica", "ms", null, { min: 20, max: 10000, step: 10 }),
        number("thresholds.jitter_warn_ms", "Jitter elevado", "ms", null, { min: 1, max: 2000 }),
        number("thresholds.loss_warn_pct", "Perda de pacotes", "%", null, { min: 0.1, max: 100, step: 0.1 }),
        number("thresholds.loss_crit_pct", "Perda crítica", "%", null, { min: 0.5, max: 100, step: 0.5 }),
        number("thresholds.dns_warn_ms", "DNS lento", "ms", null, { min: 10, max: 5000, step: 10 }),
        number("thresholds.offline_after_failures", "Falhas seguidas para considerar offline", "medições", "Um pacote perdido isolado não vira queda.", { min: 2, max: 30 })),
      section("Teste de velocidade", "Mede a banda com transferências reais. Cada teste usa centenas de megabytes; por isso roda separado e com menos frequência.",
        toggle("speedtest.auto_enabled", "Rodar testes automaticamente", null, true),
        select("speedtest.auto_interval_min", "Frequência", AUTO_INTERVALS, "Quanto mais rápido o link, mais dados cada teste usa (perto de 1 GB a 500 Mbps). A Cloudflare também limita cerca de 1 GB de download por hora por endereço; com intervalos curtos "
          + (hasApple ? "o monitor recorre ao motor da Apple." : "os testes deixam de rodar até a cota liberar."), true),
        hasApple
          ? select("speedtest.engine", "Motor preferido", [["cloudflare", "Cloudflare (com curva e jitter)"], ["apple", "Apple networkQuality"]], "Se o motor preferido falhar, o outro é usado e isso fica registrado no resultado.")
          : select("speedtest.engine", "Motor", [["cloudflare", "Cloudflare (com curva e jitter)"]], "O motor alternativo (networkQuality da Apple) só existe no macOS."),
        number("speedtest.duration_s", "Duração de cada fase", "segundos", "Vale para o motor Cloudflare.", { min: 4, max: 20 }),
        number("speedtest.connections", "Conexões paralelas", "", "Vale para o motor Cloudflare.", { min: 1, max: 8 }),
        number("speedtest.plan_download_mbps", "Download contratado", "Mbps", "Opcional. Usado para comparar os resultados com o plano.", { min: 0.1, max: 100000, step: "any", optional: true }),
        number("speedtest.plan_upload_mbps", "Upload contratado", "Mbps", "Opcional.", { min: 0.1, max: 100000, step: "any", optional: true }),
        number("speedtest.min_expected_pct", "Mínimo esperado do plano", "%", "Abaixo disso, o teste gera um alerta.", { min: 10, max: 100, step: 5 })),
      section("Alertas", "Um alerta só dispara depois que o problema persiste, e o mesmo alerta não se repete antes do intervalo mínimo.",
        toggle("alerts.enabled", "Gerar alertas", null),
        isWindows()
          ? toggle("alerts.macos_notifications", "Mostrar notificações do Windows", "Aparecem em nome do “Windows PowerShell”.")
          : toggle("alerts.macos_notifications", "Mostrar notificações do macOS", "Aparecem em nome do “Editor de Scripts”."),
        toggle("alerts.sound", "Tocar som nas notificações", null),
        number("alerts.sustain_s", "Persistência antes de alertar", "segundos", "Evita alertas por oscilações momentâneas.", { min: 0, max: 600, step: 5 }),
        number("alerts.cooldown_min", "Intervalo mínimo entre alertas iguais", "minutos", null, { min: 1, max: 1440 }),
        h("div", { class: "field is-wide" }, h("span", { class: "label" }, "Avisar sobre"),
          h("div", { class: "fields" }, ALERT_TYPES.map(([key, label]) => toggle("alerts.types." + key, label)))),
        h("div", { class: "field is-wide" }, testBtn)),
      section("Histórico", "O banco de dados fica em um arquivo local. Dados mais antigos que estes prazos são apagados automaticamente.",
        number("retention.raw_hours", "Amostras brutas", "horas", "Cada medição individual. Depois disso ficam só os resumos por minuto.", { min: 2, max: 168 }),
        number("retention.history_days", "Resumos, testes e eventos", "dias", null, { min: 1, max: 365 })),
      section("Aparência", "Vale só para este navegador.",
        h("div", { class: "field" }, h("span", { class: "label" }, "Tema"),
          segmented([["dark", "Escuro"], ["light", "Claro"]], currentTheme(), (key) => applyTheme(key), "Tema"))),
      section("Dispositivos", "Inventário da rede local.",
        toggle("devices.scan_on_start", "Buscar dispositivos ao abrir o aplicativo", null),
        number("devices.auto_scan_min", "Busca automática", "minutos", "Zero desliga a busca automática.", { min: 0, max: 1440, step: 5 })),
      h("section", { class: "card form-section" }, h("header", null, h("h2", null, "Aplicativo"), h("p", null, "Onde os dados ficam e como encerrar.")),
        h("div", { class: "stack" }, systemBox, h("div", { class: "page-actions" }, logBtn, resetBtn, quitBtn), logBox)));
    changed();
    loadSystem();
  }

  async function loadSystem() {
    try {
      const sys = await api.get("/api/system");
      const rows = sys.database.rows || {};
      fill(systemBox,
        [h("dt", null, "Versão"), h("dd", null, sys.version)],
        [h("dt", null, "Endereço local"), h("dd", null, sys.url)],
        [h("dt", null, "Pasta de dados"), h("dd", null, sys.data_dir)],
        [h("dt", null, "Banco de dados"), h("dd", null, fmt.bytes(sys.database.size_bytes),
          h("span", { class: "sub" }, fmt.num(rows.ping_samples || 0) + " amostras de ping, " + fmt.num(rows.ping_minute || 0) + " resumos por minuto, "
            + fmt.num(rows.speedtests || 0) + " testes de velocidade, " + fmt.num(rows.outages || 0) + " quedas"),
          sys.database.first_ts ? h("span", { class: "sub" }, "Histórico desde " + fmt.dateTime(sys.database.first_ts)) : null)],
        [h("dt", null, "Em execução desde"), h("dd", null, fmt.dateTime(sys.started_at))],
        [h("dt", null, "Arquivo de registro"), h("dd", null, sys.log_file)]);
    } catch (err) { /* informação secundária */ }
  }

  function apply(settings) {
    saved = clone(settings); draft = clone(settings);
    renderForm();
  }

  saveBtn.addEventListener("click", () => runAction(saveBtn, async () => {
    const res = await api.put("/api/settings", draft);
    saved = clone(res.settings); draft = clone(res.settings);
    renderForm();
    toast({ title: "Configurações salvas", message: "Os novos valores já estão em uso.", severity: "good", timeout: 4000 });
  }, "Não foi possível salvar"));
  discardBtn.addEventListener("click", () => { draft = clone(saved); renderForm(); });

  api.get("/api/settings").then((res) => apply(res.settings))
    .catch((err) => { fill(body, h("p", { class: "empty" }, h("strong", null, "Não foi possível carregar as configurações."), String(err.message || err))); toastError(err); });

  const beforeUnload = (e) => { if (!savebar.hidden) { e.preventDefault(); e.returnValue = ""; } };
  window.addEventListener("beforeunload", beforeUnload);
  return { destroy() { window.removeEventListener("beforeunload", beforeUnload); } };
}
