// Formatação pt-BR. Toda função devolve "—" quando o valor não existe:
// a interface nunca inventa um número.

export const DASH = "—";
const nf = (digits) => new Intl.NumberFormat("pt-BR", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const NF = [nf(0), nf(1), nf(2), nf(3)];

export function num(v, digits = 0) {
  if (v === null || v === undefined || Number.isNaN(v)) return DASH;
  return NF[Math.max(0, Math.min(3, digits))].format(v);
}

/** Casas decimais adequadas à grandeza: 3,4 · 12 · 349 */
function auto(v) {
  const a = Math.abs(v);
  return a < 10 ? 1 : 0;
}

export function msValue(v) { return v == null ? DASH : num(v, auto(v)); }
export function ms(v) { return v == null ? DASH : msValue(v) + " ms"; }
export function pct(v, digits = 1) { return v == null ? DASH : num(v, digits) + "%"; }
export function mbpsValue(v) { return v == null ? DASH : num(v, v < 10 ? 2 : v < 100 ? 1 : 0); }
export function mbps(v) { return v == null ? DASH : mbpsValue(v) + " Mbps"; }

export function rate(bps) {
  if (bps == null) return DASH;
  if (bps >= 1e9) return num(bps / 1e9, 2) + " Gbps";
  if (bps >= 1e6) return num(bps / 1e6, bps >= 1e8 ? 0 : 1) + " Mbps";
  if (bps >= 1e3) return num(bps / 1e3, 0) + " kbps";
  return num(bps, 0) + " bps";
}

export function bytes(n) {
  if (n == null) return DASH;
  if (n >= 1e9) return num(n / 1e9, 2) + " GB";
  if (n >= 1e6) return num(n / 1e6, n >= 1e8 ? 0 : 1) + " MB";
  if (n >= 1e3) return num(n / 1e3, 0) + " kB";
  return num(n, 0) + " B";
}

export function duration(seconds) {
  if (seconds == null) return DASH;
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return s + " s";
  const m = Math.floor(s / 60);
  if (m < 60) return m + " min" + (s % 60 && m < 10 ? " " + (s % 60) + " s" : "");
  const h = Math.floor(m / 60);
  if (h < 24) return h + " h" + (m % 60 ? " " + (m % 60) + " min" : "");
  const d = Math.floor(h / 24);
  return d + (d === 1 ? " dia" : " dias") + (h % 24 ? " " + (h % 24) + " h" : "");
}

export function ago(ts, now = Date.now()) {
  if (ts == null) return DASH;
  const s = (now - ts) / 1000;
  if (s < 5) return "agora";
  return "há " + duration(s);
}

const two = (n) => String(n).padStart(2, "0");
export function clock(ts, withSeconds = false) {
  if (ts == null) return DASH;
  const d = new Date(ts);
  return two(d.getHours()) + ":" + two(d.getMinutes()) + (withSeconds ? ":" + two(d.getSeconds()) : "");
}
export function day(ts) {
  if (ts == null) return DASH;
  const d = new Date(ts);
  return two(d.getDate()) + "/" + two(d.getMonth() + 1);
}
function sameDay(a, b) {
  const x = new Date(a), y = new Date(b);
  return x.getFullYear() === y.getFullYear() && x.getMonth() === y.getMonth() && x.getDate() === y.getDate();
}
/** "18:30" se for hoje, "07/12 18:30" se não. */
export function when(ts, withSeconds = false) {
  if (ts == null) return DASH;
  return sameDay(ts, Date.now()) ? clock(ts, withSeconds) : day(ts) + " " + clock(ts, withSeconds);
}
export function dateTime(ts, withSeconds = false) {
  if (ts == null) return DASH;
  return day(ts) + "/" + new Date(ts).getFullYear() + " " + clock(ts, withSeconds);
}
/** Para "próximo teste": "hoje às 23:10", "amanhã às 05:10", "12/12 às 05:10". */
export function upcoming(ts) {
  if (ts == null) return DASH;
  const now = Date.now();
  if (ts <= now) return "em instantes";
  if (sameDay(ts, now)) return "hoje às " + clock(ts);
  if (sameDay(ts, now + 86400000)) return "amanhã às " + clock(ts);
  return day(ts) + " às " + clock(ts);
}

export function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }
/** "Wi‑Fi (en0)" no macOS. No Windows o adaptador já se chama "Wi-Fi" ou "Ethernet": não repete o nome. */
export function ifaceLabel(net) {
  const kind = net.kind_label || "Rede";
  if (!net.interface) return kind;
  const same = net.interface.replace(/[\u2011-]/g, "").toLowerCase() === kind.replace(/[\u2011-]/g, "").toLowerCase();
  return same ? kind : kind + " (" + net.interface + ")";
}
export function host(url) {
  try { return new URL(url).host; } catch (e) { return url; }
}

/** Rótulo de eixo: usa as casas decimais que o passo entre as marcas exige. */
export function tick(v, step) {
  let digits = 0;
  if (step) while (digits < 3 && Math.abs(step * 10 ** digits - Math.round(step * 10 ** digits)) > 1e-9) digits++;
  return num(v, digits);
}
