// Aplica o tema salvo antes da primeira pintura (arquivo separado: a política de
// segurança da página não permite scripts embutidos no HTML).
(function () {
  var theme = "dark";
  try { theme = localStorage.getItem("netmon.theme") || "dark"; } catch (e) { /* armazenamento indisponível */ }
  document.documentElement.setAttribute("data-theme", theme === "light" ? "light" : "dark");
})();
