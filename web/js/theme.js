// Tema claro/escuro: a escolha fica no navegador (localStorage) e os gráficos são redesenhados.

import { refreshTheme } from "./charts.js";

const listeners = new Set();

export function currentTheme() {
  return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
}

export function applyTheme(theme, persist = true) {
  document.documentElement.setAttribute("data-theme", theme === "light" ? "light" : "dark");
  if (persist) { try { localStorage.setItem("netmon.theme", currentTheme()); } catch (err) { /* sem armazenamento */ } }
  refreshTheme();
  listeners.forEach((fn) => fn(currentTheme()));
}

export function onThemeChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
