// Estado da aplicação no navegador: um retrato (/api/state) mantido em dia pelo
// fluxo de eventos do backend (SSE), mais as amostras recentes para os gráficos ao vivo.

import { api } from "./api.js";

const LIVE_SPAN_MS = 15 * 60 * 1000;
const subscribers = new Map();

export const store = {
  state: null,
  live: [],        // ciclos de ping: {ts, rtt: {alvo: ms|null, "@internet": ms|null}, flagged}
  traffic: [],     // {ts, rx_bps, tx_bps}
  backend: "connecting",   // connecting | ok | lost

  on(event, callback) {
    if (!subscribers.has(event)) subscribers.set(event, new Set());
    subscribers.get(event).add(callback);
    return () => subscribers.get(event).delete(callback);
  },

  emit(event, data) {
    const set = subscribers.get(event);
    if (!set) return;
    for (const callback of [...set]) {
      try { callback(data); } catch (err) { console.error("Erro ao tratar “" + event + "”:", err); }
    }
  },

  async refresh() {
    this.state = await api.get("/api/state");
    this.emit("state", this.state);
    return this.state;
  },

  async loadLive() {
    const data = await api.get("/api/live?seconds=" + LIVE_SPAN_MS / 1000);
    this.live = data.cycles || [];
    this.emit("live", this.live);
  },

  async init() {
    await this.refresh();
    await this.loadLive();
    this.setBackend("ok");
    connect();
  },

  setBackend(value) {
    if (this.backend === value) return;
    this.backend = value;
    this.emit("backend", value);
  },
};

function trim(list) {
  const cutoff = Date.now() - LIVE_SPAN_MS - 5000;
  let drop = 0;
  while (drop < list.length && list[drop].ts < cutoff) drop++;
  if (drop) list.splice(0, drop);
}

let refreshTimer = null;
function refreshSoon(delay = 150) {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => store.refresh().catch(() => {}), delay);
}

function connect() {
  const source = new EventSource("/api/stream");
  let everOpened = false;
  const on = (name, handler) => source.addEventListener(name, (e) => {
    let data;
    try { data = JSON.parse(e.data); } catch (err) { return; }
    if (!store.state) return;
    handler(data);
    store.emit(name, data);
  });

  source.addEventListener("hello", () => {
    if (everOpened) {           // reconexão: o que aconteceu no intervalo vem do retrato completo
      store.refresh().then(() => store.loadLive()).catch(() => {});
    }
    everOpened = true;
    store.setBackend("ok");
  });
  source.onerror = () => store.setBackend("lost");

  on("tick", (tick) => {
    store.state.connection = tick;
    store.state.now = Date.now();
    const rtt = { "@internet": tick.rtt };
    for (const [key, value] of Object.entries(tick.targets || {})) rtt[key] = value.rtt;
    store.live.push({ ts: tick.ts, rtt, flagged: !!tick.flagged });
    trim(store.live);
  });
  on("traffic", (sample) => {
    store.state.traffic = sample;
    store.traffic.push(sample);
    trim(store.traffic);
  });
  on("netinfo", (data) => Object.assign(store.state, data));
  on("dns", (data) => { store.state.dns = data; });
  on("http", (data) => { store.state.http = data; });
  on("speedtest", (data) => {
    const st = store.state.speedtest || (store.state.speedtest = {});
    st.running = !!data.running;
    st.progress = data.running ? (data.progress || {}) : {};
    if (!data.running) refreshSoon();
  });
  on("devices", (data) => { store.state.devices = Object.assign({}, store.state.devices, data); });
  on("event", () => refreshSoon());
  on("monitor", (data) => {
    store.state.app.monitoring = data.monitoring;
    if (!data.monitoring) store.state.connection = { state: "paused", targets: {} };
    refreshSoon(400);
  });
  on("settings", () => refreshSoon());
}
