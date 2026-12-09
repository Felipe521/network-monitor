// Dispositivos conectados: inventário do que é visível na rede local.
// A busca só usa ping e a tabela ARP do próprio computador; não abre portas nem acessa os aparelhos.

import { store } from "../store.js";
import { api } from "../api.js";
import { h, icon, fill, text } from "../dom.js";
import * as fmt from "../fmt.js";
import { card, na, pageHead, table, toast, toastError, runAction, badge, confirmDialog, promptDialog } from "../ui.js";
import { device } from "../system.js";

const STATUS = {
  online: ["good", "Na rede"],
  arp: ["info", "Na rede, sem responder a ping"],
  offline: ["na", "Fora da rede"],
};
const roleName = (role) => (role === "self" ? "Este " + device() : role === "gateway" ? "Roteador" : null);

export function mount(root) {
  const off = [];
  const scanBtn = h("button", { class: "btn btn-primary", type: "button" }, icon("refresh"), h("span", null, "Buscar dispositivos"));
  const summaryEl = h("p", { class: "muted" });
  const listBox = h("div", null, h("p", { class: "loading" }, "Carregando o inventário…"));
  const ouiBox = h("div");

  fill(root,
    pageHead("Dispositivos conectados", "Inventário dos aparelhos visíveis na mesma rede local deste " + device() + ".", scanBtn),
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", null, "Inventário"), summaryEl), listBox),
    h("div", { class: "grid grid-2" },
      card("Identificação de fabricantes", null, ouiBox),
      card("O que esta busca faz, e o que não faz", null,
        h("p", { class: "muted" }, "Envia um ping a cada endereço da sua rede local e lê a tabela de vizinhos (ARP) deste " + device() + " para ver quem respondeu. O nome vem do DNS reverso do roteador ou do anúncio que o próprio aparelho faz na rede (mDNS)."),
        h("p", { class: "muted", style: { marginTop: "8px" } }, "Não abre portas, não se conecta aos aparelhos e não lê nada deles. Aparelhos que ignoram ping podem aparecer só como “na rede, sem responder a ping”, e aparelhos em modo de economia podem ficar de fora até acordarem."))));

  function renderSummary(sum) {
    scanBtn.disabled = !!sum.running;
    scanBtn.classList.toggle("is-busy", !!sum.running);
    text(scanBtn.querySelector("span"), sum.running ? "Buscando…" : "Buscar dispositivos");
    let line;
    if (sum.running) line = "Busca em andamento. Leva de 5 a 20 segundos.";
    else if (sum.error) line = "A última busca falhou: " + sum.error;
    else if (!sum.last_scan_ts) line = "Nenhuma busca feita nesta sessão.";
    else {
      line = fmt.plural(sum.present || 0, "aparelho na rede", "aparelhos na rede") + " (" + (sum.online || 0) + " respondendo a ping), "
        + (sum.total || 0) + " conhecidos. Última busca " + fmt.ago(sum.last_scan_ts)
        + (sum.duration_s ? ", em " + fmt.num(sum.duration_s, 1) + " s" : "") + (sum.network ? ", rede " + sum.network : "") + ".";
      if (sum.limited) line += " A rede é grande: só parte dos endereços foi verificada.";
    }
    text(summaryEl, line);
  }

  function renderList(items) {
    fill(listBox, table([
      { title: "Dispositivo", cell: (d) => [
        d.display_name || na("Sem nome"),
        roleName(d.role) && d.display_name !== roleName(d.role) ? [" ", h("span", { class: "tag" }, roleName(d.role))] : null,
        d.label && d.hostname && d.label !== d.hostname ? h("span", { class: "sub" }, "Nome na rede: " + d.hostname) : null,
        !d.current_network && d.network ? h("span", { class: "sub" }, "Visto em outra rede (" + d.network + ")") : null] },
      { title: "IP", cell: (d) => d.ip || fmt.DASH },
      { title: "MAC", cell: (d) => d.mac ? [d.mac, d.private_mac ? h("span", { class: "sub" }, "endereço privado (aleatório)") : null] : na("Indisponível") },
      { title: "Fabricante", cell: (d) => d.vendor || na(d.vendor_note || "Não identificado") },
      { title: "Situação", cell: (d) => badge((STATUS[d.status] || STATUS.offline)[0], (STATUS[d.status] || STATUS.offline)[1]) },
      { title: "Resposta", right: true, cell: (d) => d.status === "online" ? fmt.ms(d.rtt) : fmt.DASH },
      { title: "Visto por último", cell: (d) => d.last_seen ? [fmt.ago(d.last_seen), h("span", { class: "sub" }, "desde " + fmt.when(d.first_seen))] : fmt.DASH },
      { title: "", right: true, cell: (d) => h("div", { class: "row-actions" },
        h("button", { class: "btn btn-quiet", type: "button", title: "Dar um nome a este dispositivo", "aria-label": "Renomear " + (d.display_name || d.ip), onclick: () => rename(d) }, icon("edit")),
        d.role ? null : h("button", { class: "btn btn-quiet", type: "button", title: "Esquecer este dispositivo", "aria-label": "Esquecer " + (d.display_name || d.ip), onclick: () => forget(d) }, icon("trash"))) },
    ], items, "Nenhum dispositivo no inventário ainda. Clique em “Buscar dispositivos”."));
  }

  function renderOui(oui) {
    const downloadBtn = h("button", { class: "btn", type: "button" }, icon("down"), oui.installed ? "Atualizar a base" : "Baixar a base de fabricantes");
    downloadBtn.addEventListener("click", () => runAction(downloadBtn, async () => {
      const res = await api.post("/api/oui/download");
      toast({ title: "Base de fabricantes instalada", message: fmt.num(res.entries) + " prefixos. " + fmt.plural(res.devices_updated, "dispositivo identificado", "dispositivos identificados") + ".", severity: "good" });
      await load();
    }, "Não foi possível baixar a base"));
    fill(ouiBox,
      h("p", { class: "muted" }, oui.installed
        ? "Base instalada com " + fmt.num(oui.entries) + " prefixos, atualizada em " + fmt.dateTime(oui.updated_ts) + ". A identificação funciona sem internet."
        : "O fabricante é deduzido dos três primeiros bytes do endereço MAC, usando a lista pública da IEEE. A lista não vem instalada."),
      h("p", { class: "muted", style: { margin: "8px 0 12px" } },
        "O download (alguns megabytes) vem de standards-oui.ieee.org e só acontece quando você clica. Celulares e computadores recentes usam MAC privado, que não revela o fabricante."),
      downloadBtn);
  }

  async function load() {
    try {
      const data = await api.get("/api/devices");
      renderSummary(data.summary); renderList(data.items); renderOui(data.oui);
    } catch (err) {
      fill(listBox, h("p", { class: "empty" }, h("strong", null, "Não foi possível carregar o inventário."), String(err.message || err)));
    }
  }

  async function rename(d) {
    const value = await promptDialog({ title: "Nome do dispositivo", message: "O nome fica guardado só neste " + device() + ". Deixe em branco para voltar ao nome detectado.",
      label: "Nome", value: d.label || "", placeholder: d.hostname || "Ex.: TV da sala" });
    if (value === null) return;
    try { await api.put("/api/devices/" + d.id, { label: value }); await load(); } catch (err) { toastError(err); }
  }

  async function forget(d) {
    const yes = await confirmDialog({ title: "Esquecer este dispositivo?", message: (d.display_name || d.ip || "O dispositivo") + " sai do inventário. Se ainda estiver na rede, volta a aparecer na próxima busca.", confirmLabel: "Esquecer", danger: true });
    if (!yes) return;
    try { await api.del("/api/devices/" + d.id); await load(); } catch (err) { toastError(err); }
  }

  scanBtn.addEventListener("click", async () => {
    try { await api.post("/api/devices/scan"); } catch (err) { toastError(err, "A busca não pôde ser iniciada"); }
  });

  off.push(store.on("devices", (sum) => {
    renderSummary(Object.assign({}, store.state.devices, sum));
    if (!sum.running) load();
  }));
  renderSummary(store.state.devices || {});
  load();

  return { destroy() { off.forEach((fn) => fn()); } };
}
