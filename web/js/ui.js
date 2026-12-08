// Peças de interface compartilhadas pelas páginas.

import { h, icon, fill, append } from "./dom.js";
import * as fmt from "./fmt.js";
import { ApiError } from "./api.js";

export const CONNECTION = {
  online: { label: "Online", status: "good", icon: "good" },
  unstable: { label: "Instável", status: "warning", icon: "warning" },
  offline: { label: "Offline", status: "critical", icon: "critical" },
  paused: { label: "Pausado", status: null, icon: "pause" },
  unknown: { label: "Verificando", status: null, icon: "unknown" },
};

export const SEVERITY = {
  critical: { status: "critical", icon: "critical", label: "Crítico" },
  crit: { status: "critical", icon: "critical", label: "Crítico" },
  warning: { status: "warning", icon: "warning", label: "Atenção" },
  warn: { status: "warning", icon: "warning", label: "Atenção" },
  good: { status: "good", icon: "good", label: "Normal" },
  ok: { status: "good", icon: "good", label: "Normal" },
  info: { status: null, icon: "info", label: "Informação" },
  na: { status: null, icon: "unknown", label: "Sem dados" },
};

export const RANGES = [["15m", "15 min"], ["1h", "1 h"], ["24h", "24 h"], ["7d", "7 dias"], ["30d", "30 dias"]];

export function statusIcon(kind) {
  const info = SEVERITY[kind] || CONNECTION[kind] || SEVERITY.info;
  const svg = icon(info.icon, "icon status-icon");
  if (info.status) svg.setAttribute("data-status", info.status);
  return svg;
}

export function badge(kind, label) {
  const info = SEVERITY[kind] || SEVERITY.info;
  return h("span", { class: "badge", "data-status": info.status }, icon(info.icon), label || info.label);
}

export function na(textValue) { return h("span", { class: "na" }, textValue); }

export function pageHead(title, description, actions) {
  return h("header", { class: "page-head" },
    h("div", null, h("h1", null, title), description ? h("p", null, description) : null),
    actions ? h("div", { class: "page-actions" }, actions) : null);
}

export function card(title, hint, ...children) {
  return h("section", { class: "card" },
    title ? h("div", { class: "card-head" }, h("h2", null, title), hint ? h("span", { class: "hint" }, hint) : null) : null,
    children);
}

/** Seletor segmentado (período, janela). onChange recebe a chave escolhida. */
export function segmented(options, current, onChange, label) {
  const root = h("div", { class: "seg", role: "group", "aria-label": label || "Período" });
  const buttons = options.map(([key, text]) => h("button", { type: "button", "aria-pressed": String(key === current),
    onclick: () => {
      buttons.forEach((b) => b.setAttribute("aria-pressed", String(b === btn(key))));
      onChange(key);
    } }, text));
  const btn = (key) => buttons[options.findIndex((o) => o[0] === key)];
  return append(root, buttons);
}

export function eventItem(e) {
  return h("li", { class: "event" }, statusIcon(e.severity),
    h("div", null, h("strong", null, e.title), e.message ? h("p", null, e.message) : null),
    h("time", { datetime: new Date(e.ts).toISOString(), title: fmt.dateTime(e.ts, true) }, fmt.when(e.ts)));
}

// ------------------------------------------------------------------ avisos
export function toast({ title, message, severity = "info", timeout = 6000 }) {
  const host = document.getElementById("toasts");
  const el = h("div", { class: "toast", role: severity === "critical" ? "alert" : "status" },
    statusIcon(severity),
    h("div", null, h("strong", null, title), message ? h("p", null, message) : null),
    h("button", { type: "button", "aria-label": "Fechar aviso", onclick: () => el.remove() }, icon("close")));
  host.append(el);
  while (host.children.length > 4) host.firstChild.remove();
  if (timeout) setTimeout(() => el.remove(), timeout);
  return el;
}

export function toastError(err, title = "Não foi possível concluir") {
  const message = err instanceof ApiError ? err.message : String((err && err.message) || err);
  toast({ title, message, severity: "critical", timeout: 9000 });
}

/** Executa uma ação assíncrona de um botão: trava o botão, mostra o erro se houver. */
export async function runAction(button, action, errorTitle) {
  if (button.disabled) return undefined;
  button.disabled = true;
  button.classList.add("is-busy");
  try {
    return await action();
  } catch (err) {
    toastError(err, errorTitle);
    return undefined;
  } finally {
    button.disabled = false;
    button.classList.remove("is-busy");
  }
}

// ---------------------------------------------------------------- diálogos
function dialog(build) {
  return new Promise((resolve) => {
    const dlg = h("dialog", { class: "modal" });
    const close = (value) => { dlg.close(); dlg.remove(); resolve(value); };
    build(dlg, close);
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); close(null); });
    document.body.append(dlg);
    dlg.showModal();
  });
}

export function confirmDialog({ title, message, confirmLabel = "Confirmar", cancelLabel = "Cancelar", danger = false }) {
  return dialog((dlg, close) => {
    append(dlg, [h("h2", null, title), h("p", null, message),
      h("menu", null,
        h("button", { class: "btn", type: "button", onclick: () => close(false) }, cancelLabel),
        h("button", { class: "btn btn-primary" + (danger ? " btn-danger" : ""), type: "button", autofocus: true,
          onclick: () => close(true) }, confirmLabel))]);
  }).then((v) => v === true);
}

export function promptDialog({ title, message, label, value = "", placeholder = "", confirmLabel = "Salvar", maxLength = 60 }) {
  return dialog((dlg, close) => {
    const input = h("input", { class: "input", id: "dlg-input", type: "text", value, placeholder, maxlength: maxLength, autofocus: true });
    const form = h("form", { method: "dialog", onsubmit: (e) => { e.preventDefault(); close(input.value.trim()); } },
      h("h2", null, title), message ? h("p", null, message) : null,
      h("div", { class: "field" }, h("label", { for: "dlg-input" }, label), input),
      h("menu", null,
        h("button", { class: "btn", type: "button", onclick: () => close(null) }, "Cancelar"),
        h("button", { class: "btn btn-primary", type: "submit" }, confirmLabel)));
    dlg.append(form);
  });
}

/** Regiões sombreadas (testes de velocidade) a partir dos ciclos marcados. */
export function flaggedRegions(cycles, stepMs = 2500) {
  const regions = [];
  let start = null, last = null;
  for (const c of cycles) {
    if (c.flagged) {
      if (start === null) start = c.ts;
      last = c.ts;
    } else if (start !== null) {
      regions.push({ kind: "test", from: start - stepMs / 2, to: last + stepMs / 2 });
      start = null;
    }
  }
  if (start !== null) regions.push({ kind: "test", from: start - stepMs / 2, to: last + stepMs / 2 });
  return regions;
}

export function table(columns, rows, emptyText) {
  if (!rows.length) return h("p", { class: "empty" }, emptyText || "Nada para mostrar.");
  return h("div", { class: "table-wrap" }, h("table", { class: "data" },
    h("thead", null, h("tr", null, columns.map((c) => h("th", { class: c.right ? "r" : null, scope: "col" }, c.title)))),
    h("tbody", null, rows.map((row) => h("tr", null,
      columns.map((c) => h("td", { class: c.right ? "r" : null }, c.cell(row))))))));
}

