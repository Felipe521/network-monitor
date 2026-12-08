// Casca da aplicação: navegação entre as páginas, estado no menu lateral, tema e avisos.

import { store } from "./store.js";
import { api } from "./api.js";
import { h, icon, fill, text, setIcon } from "./dom.js";
import * as fmt from "./fmt.js";
import { CONNECTION, toast, toastError, runAction } from "./ui.js";
import { applyTheme, currentTheme, onThemeChange } from "./theme.js";
import * as dashboard from "./pages/dashboard.js";
import * as speed from "./pages/speed.js";
import * as live from "./pages/live.js";
import * as devices from "./pages/devices.js";
import * as history from "./pages/history.js";
import * as diagnostics from "./pages/diagnostics.js";
import * as settings from "./pages/settings.js";

const ROUTES = {
  "": { key: "dashboard", title: "Dashboard", page: dashboard },
  "velocidade": { key: "velocidade", title: "Velocidade da internet", page: speed },
  "tempo-real": { key: "tempo-real", title: "Monitoramento em tempo real", page: live },
  "dispositivos": { key: "dispositivos", title: "Dispositivos conectados", page: devices },
  "historico": { key: "historico", title: "Histórico e relatórios", page: history },
  "diagnostico": { key: "diagnostico", title: "Diagnóstico", page: diagnostics },
  "configuracoes": { key: "configuracoes", title: "Configurações", page: settings },
};

const pageEl = document.getElementById("page");
const mainEl = document.getElementById("main");
let current = null;

function route() {
  const path = location.hash.replace(/^#\/?/, "").split("?")[0];
  const entry = ROUTES[path] || ROUTES[""];
  if (current) {
    try { current.destroy(); } catch (err) { console.error(err); }
    current = null;
  }
  fill(pageEl);
  document.title = entry.title + " — Network Monitor";
  for (const a of document.querySelectorAll("#nav a")) {
    if (a.dataset.route === entry.key) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  try {
    current = entry.page.mount(pageEl) || { destroy() {} };
  } catch (err) {
    console.error(err);
    fill(pageEl, h("p", { class: "empty" }, h("strong", null, "Esta página não pôde ser aberta."), String(err.message || err)));
  }
  window.scrollTo(0, 0);
}

// ------------------------------------------------------------ menu lateral
const sideStatus = document.getElementById("side-status");
const sideLabel = document.getElementById("side-status-label");
const sideDetail = document.getElementById("side-status-detail");
const sideIcon = sideStatus.querySelector("svg");

export function connectionSummary(state) {
  const c = (state && state.connection) || {};
  const key = CONNECTION[c.state] ? c.state : "unknown";
  let detail = "Aguardando a primeira medição";
  if (key === "online") detail = c.online_since ? "há " + fmt.duration((Date.now() - c.online_since) / 1000) : "Conectado";
  else if (key === "unstable") detail = (c.reasons || []).join(", ") || "Oscilando";
  else if (key === "offline") detail = c.outage_start ? "há " + fmt.duration((Date.now() - c.outage_start) / 1000) : "Sem internet";
  else if (key === "paused") detail = "Nenhuma medição em andamento";
  return { key, info: CONNECTION[key], detail };
}

function updateSide() {
  const state = store.state;
  if (!state) return;
  const s = connectionSummary(state);
  text(sideLabel, s.info.label);
  text(sideDetail, s.detail);
  setIcon(sideIcon, s.info.icon);
  if (s.info.status) sideIcon.setAttribute("data-status", s.info.status); else sideIcon.removeAttribute("data-status");
  sideStatus.title = s.info.label + " — " + s.detail;

  const info = state.netinfo || {};
  text(document.getElementById("brand-sub"),
    info.interface ? (info.kind_label || info.interface) + (info.local_ip ? ", " + info.local_ip : "") : "Sem rede ativa");

  const monitoring = state.app && state.app.monitoring;
  const btn = document.getElementById("btn-monitor");
  btn.setAttribute("aria-pressed", String(!!monitoring));
  setIcon(btn.querySelector("svg"), monitoring ? "pause" : "play");
  text(btn.querySelector("span"), monitoring ? "Pausar monitoramento" : "Retomar monitoramento");
  btn.title = monitoring ? "Pausar monitoramento" : "Retomar monitoramento";
}

document.getElementById("btn-monitor").addEventListener("click", (e) => {
  const active = !(store.state && store.state.app.monitoring);
  runAction(e.currentTarget, async () => {
    await api.post("/api/monitor", { active });
    toast({ title: active ? "Monitoramento retomado" : "Monitoramento pausado",
      message: active ? "As medições voltaram a ser feitas." : "Nenhuma medição será feita até você retomar.", timeout: 4000 });
  });
});

// -------------------------------------------------------------------- tema
const themeBtn = document.getElementById("btn-theme");
function syncThemeButton(theme) {
  setIcon(themeBtn.querySelector("svg"), theme === "dark" ? "sun" : "moon");
  text(themeBtn.querySelector("span"), theme === "dark" ? "Tema claro" : "Tema escuro");
  themeBtn.title = theme === "dark" ? "Mudar para o tema claro" : "Mudar para o tema escuro";
}
onThemeChange(syncThemeButton);
themeBtn.addEventListener("click", () => applyTheme(currentTheme() === "dark" ? "light" : "dark"));
syncThemeButton(currentTheme());

// impressão do relatório: sempre em fundo claro
let themeBeforePrint = null;
window.addEventListener("beforeprint", () => { themeBeforePrint = currentTheme(); if (themeBeforePrint !== "light") applyTheme("light", false); });
window.addEventListener("afterprint", () => { if (themeBeforePrint && themeBeforePrint !== "light") applyTheme(themeBeforePrint, false); themeBeforePrint = null; });

// ------------------------------------------------------- avisos e conexão
const banner = document.getElementById("banner");
store.on("backend", (value) => {
  if (value === "lost") {
    banner.setAttribute("data-status", "critical");
    fill(banner, icon("critical"), h("div", null,
      h("strong", null, "Sem contato com o monitor. "),
      "Os números na tela pararam às " + fmt.clock(Date.now(), true) + ". Se você o encerrou, abra de novo o “Iniciar Network Monitor”; a página se reconecta sozinha."));
    banner.hidden = false;
  } else if (value === "ok") {
    banner.hidden = true;
  }
});

store.on("event", (e) => {
  if (e.severity === "info" && e.kind !== "gap") return;
  toast({ title: e.title, message: e.message, severity: e.severity, timeout: e.severity === "critical" ? 12000 : 7000 });
});
store.on("state", updateSide);
store.on("tick", updateSide);
store.on("netinfo", updateSide);
setInterval(updateSide, 5000);

// ------------------------------------------------------------------ início
async function start() {
  fill(pageEl, h("p", { class: "loading" }, "Carregando as medições…"));
  try {
    await store.init();
  } catch (err) {
    fill(pageEl, h("div", { class: "empty" },
      h("strong", null, "O monitor não respondeu."), h("p", null, String(err.message || err)),
      h("p", { style: { marginTop: "12px" } }, h("button", { class: "btn", type: "button", onclick: start }, icon("refresh"), "Tentar de novo"))));
    return;
  }
  updateSide();
  window.addEventListener("hashchange", route);
  route();
}
start();
