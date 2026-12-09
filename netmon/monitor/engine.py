"""Motor de monitoramento: agenda os coletores e mantém o retrato atual da conexão.

Cada coletor roda em sua própria thread, com intervalo configurável:

  ping      leve, a cada poucos segundos — latência, jitter, perda, quedas
  tráfego   contadores da interface, a cada 2 s
  rede      rota, interface, DNS, Wi-Fi e IP público, a cada 15 s
  dns       tempo de resposta dos resolvedores, a cada 30 s
  serviços  disponibilidade HTTP de sites externos, a cada 60 s
  rotina    consolidação por minuto, retenção, agendamentos

Uma exceção em um coletor é registrada no log e o coletor segue no próximo
ciclo: falha de rede nunca derruba o aplicativo.
"""

import logging
import threading
import time
from typing import Callable, Dict, List, Optional

from .. import __version__, stats
from ..config import is_ipv4
from ..probes import dns as dns_probe
from ..probes import icmp
from ..probes.http import http_check
from ..probes.tcp import tcp_connect_any
from ..storage import GATEWAY, INTERNET, now_ms
from ..system import netinfo, osinfo, traffic, wifi
from .alerts import AlertManager, format_duration
from .connectivity import OFFLINE, ConnectivityTracker

log = logging.getLogger(__name__)

TCP_FALLBACK = [("1.1.1.1", 443), ("8.8.8.8", 443)]
PUBLIC_IP_REFRESH_S = 600
TRAFFIC_INTERVAL_S = 2.0
NETINFO_INTERVAL_S = 15.0
HOUSEKEEPING_INTERVAL_S = 20.0

SCOPE_TEXT = {
    "wan": "O roteador responde, mas nenhum servidor externo. A falha está depois do roteador "
           "(modem, link ou rede da operadora).",
    "lan": "Nem o roteador responde. A falha está na rede local: Wi-Fi, cabo ou o próprio roteador.",
    "link": "Este %s está sem rede (Wi-Fi desligado, fora de alcance ou cabo desconectado)." % osinfo.DEVICE,
    "unknown": "Nenhum servidor externo responde.",
}


def pinger_label(pinger) -> str:
    return getattr(pinger, "label", None) or ("ICMP nativo" if getattr(pinger, "native", False) else "/sbin/ping")


class Engine:
    def __init__(self, settings, storage, bus, notifier: Optional[Callable] = None, pinger=None):
        self.settings = settings
        self.storage = storage
        self.bus = bus
        self.alerts = AlertManager(settings, storage, bus, notifier)
        self.tracker = ConnectivityTracker()
        self.pinger = pinger or icmp.make_pinger()
        self.speedtest = None   # definidos por app.py
        self.scanner = None
        self.started_at = now_ms()

        self._stop = threading.Event()
        self._monitoring = threading.Event()
        self._threads: List[threading.Thread] = []
        self._lock = threading.RLock()

        self.netinfo: dict = {}
        self.wifi: Optional[dict] = None
        self.public: dict = {}
        self._public_ts = 0.0
        self._public_stale = True
        self._hw_ports: Optional[Dict[str, str]] = None
        self._hw_ports_ts = 0.0
        self._computer_name: Optional[str] = None
        self._resolved: Dict[str, Optional[str]] = {}
        self._wifi_minute = 0

        self._connection: dict = {"state": "unknown", "targets": {}}
        self._dns: dict = {"ts": None, "results": []}
        self._http: dict = {"ts": None, "results": []}
        self._traffic: dict = {"ts": None, "rx_bps": None, "tx_bps": None}
        self._traffic_prev = None
        self._traffic_acc = None
        self._dns_index = 0
        self._outage_id: Optional[int] = None
        self._outage_cache: dict = {}
        self._busy_until = 0          # ciclos até aqui ficam marcados como "sob teste de velocidade"
        self._busy = False
        self._last_purge = 0.0
        self._last_device_scan = time.monotonic()
        self._start_mono = time.monotonic()

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        closed = self.storage.close_dangling_outages()
        if closed:
            log.info("%d queda(s) em aberto de uma execução anterior foram encerradas.", closed)
        self.storage.aggregate_minutes()
        self._refresh_outage_cache()
        try:
            self._refresh_local()
        except Exception:
            log.exception("Falha ao ler a rede local na inicialização")
        if self.settings.get("monitor.autostart"):
            self._monitoring.set()
        self._spawn("ping", self._ping_cycle, lambda: self.settings.get("monitor.ping_interval_s"))
        self._spawn("trafego", self._traffic_cycle, lambda: TRAFFIC_INTERVAL_S)
        self._spawn("rede", self._netinfo_cycle, lambda: NETINFO_INTERVAL_S, needs_monitoring=False)
        self._spawn("dns", self._dns_cycle, lambda: self.settings.get("monitor.dns_interval_s"), initial_delay=3)
        self._spawn("servicos", self._http_cycle, lambda: self.settings.get("monitor.http_interval_s"),
                    initial_delay=5)
        self._spawn("rotina", self._housekeeping, lambda: HOUSEKEEPING_INTERVAL_S, initial_delay=10,
                    needs_monitoring=False)
        log.info("Monitoramento %s (ping %s, intervalo %ss).",
                 "iniciado" if self._monitoring.is_set() else "em pausa (início automático desligado)",
                 pinger_label(self.pinger),
                 self.settings.get("monitor.ping_interval_s"))

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        self._monitoring.clear()
        if self.speedtest is not None:
            self.speedtest.cancel()
        for t in self._threads:
            t.join(4.0)
        ts = now_ms()
        if self._outage_id is not None:
            self.storage.close_outage(self._outage_id, ts,
                                      detail="Monitoramento encerrado durante a queda; fim registrado no encerramento.")
            self._outage_id = None
        self._flush_traffic(force=True)
        try:
            self.storage.aggregate_minutes()
        except Exception:
            log.exception("Falha na consolidação final")
        self.pinger.close()
        log.info("Monitoramento encerrado.")

    @property
    def monitoring(self) -> bool:
        return self._monitoring.is_set()

    def set_monitoring(self, active: bool) -> None:
        ts = now_ms()
        if active and not self._monitoring.is_set():
            self.tracker.reset()
            self._monitoring.set()
            self.alerts.info(ts, "monitor", "Monitoramento retomado", "A coleta em tempo real foi retomada.")
            log.info("Monitoramento retomado pelo usuário.")
        elif not active and self._monitoring.is_set():
            self._monitoring.clear()
            if self._outage_id is not None:
                self.storage.close_outage(self._outage_id, ts, detail="Monitoramento pausado durante a queda.")
                self._outage_id = None
                self.tracker.outage_start = None
            self.tracker.reset()
            self.alerts.clear_all()
            with self._lock:
                self._connection = {"state": "paused", "targets": {}}
            self.alerts.info(ts, "monitor", "Monitoramento pausado",
                             "A coleta foi pausada manualmente. O período sem coleta não conta como queda.")
            log.info("Monitoramento pausado pelo usuário.")
        self.bus.publish("monitor", {"monitoring": self._monitoring.is_set()})

    def _spawn(self, name: str, fn: Callable[[], None], interval: Callable[[], float],
               initial_delay: float = 0.0, needs_monitoring: bool = True) -> None:
        def run() -> None:
            if initial_delay and self._stop.wait(initial_delay):
                return
            next_at = time.monotonic()
            while not self._stop.is_set():
                if needs_monitoring and not self._monitoring.is_set():
                    self._stop.wait(0.5)
                    next_at = time.monotonic()
                    continue
                try:
                    fn()
                except Exception:
                    log.exception("Falha no coletor “%s” (segue no próximo ciclo)", name)
                try:
                    step = max(0.2, float(interval()))
                except Exception:
                    step = 5.0
                next_at += step
                delay = next_at - time.monotonic()
                if delay < 0:          # ciclo atrasou (ou o computador dormiu): não tenta compensar
                    next_at = time.monotonic()
                    delay = 0.0
                self._stop.wait(delay)

        thread = threading.Thread(target=run, name="netmon-" + name, daemon=True)
        thread.start()
        self._threads.append(thread)

    # ------------------------------------------------------------------ ping
    def mark_busy(self, active: bool) -> None:
        """Chamado pelo teste de velocidade: ciclos nesse período não geram alerta nem diagnóstico."""
        self._busy = active
        if not active:
            self._busy_until = now_ms() + 5000

    def target_names(self) -> Dict[str, dict]:
        cfg = self.settings.get("monitor")
        names: Dict[str, dict] = {}
        if cfg["include_gateway"] and self.netinfo.get("gateway"):
            names[GATEWAY] = {"name": "Roteador", "host": self.netinfo.get("gateway"), "role": "gateway"}
        for t in cfg["ping_targets"]:
            if t["enabled"]:
                names[t["host"]] = {"name": t["name"], "host": t["host"], "role": "external"}
        return names

    def _ping_cycle(self) -> None:
        cfg = self.settings.get("monitor")
        thresholds = self.settings.get("thresholds")
        interval = cfg["ping_interval_s"]
        timeout = min(cfg["ping_timeout_ms"] / 1000.0, max(0.2, interval - 0.1))
        info = self.netinfo
        link_up = bool(info.get("interface") and info.get("local_ip"))

        targets: Dict[str, Optional[str]] = {}
        gateway = info.get("gateway")
        if cfg["include_gateway"] and gateway and is_ipv4(gateway):
            targets[GATEWAY] = gateway
        for t in cfg["ping_targets"]:
            if t["enabled"]:
                host = t["host"]
                targets[host] = host if is_ipv4(host) else self._resolved.get(host)

        if info.get("kind") == "wifi" and GATEWAY in targets:
            # Em Wi-Fi o rádio do computador "cochila" entre pacotes para poupar energia, e acordá-lo soma
            # ~5 ms (e jitter) a uma sonda isolada. Um eco de aquecimento, descartado, acorda o rádio
            # antes da medição — é assim que tráfego contínuo (chamadas, jogos) enxerga a rede.
            self.pinger.ping_many([targets[GATEWAY]], timeout=0.15)

        ts = now_ms()
        ips = [ip for ip in targets.values() if ip]
        replies = self.pinger.ping_many(ips, timeout=timeout) if ips else {}
        results = {key: (replies.get(ip) if ip else None) for key, ip in targets.items()}

        tcp_rtt = None
        if link_up and not any(v is not None for k, v in results.items() if k != GATEWAY):
            tcp_rtt = tcp_connect_any(TCP_FALLBACK, timeout=min(1.0, timeout))

        flagged = self._busy or ts < self._busy_until
        summary = self.tracker.update(ts, results, thresholds, interval, cfg["window_s"],
                                      tcp_rtt=tcp_rtt, link_up=link_up, hold=flagged)
        row = dict(results)
        row[INTERNET] = summary["rtt"]
        self.storage.add_ping_cycle(ts, row, 1 if flagged else 0)

        transitions = summary.pop("transitions")
        self._handle_transitions(ts, transitions)
        window_ms = cfg["window_s"] * 1000
        settled = self.tracker.last_recovery is None or ts - self.tracker.last_recovery > window_ms
        if summary["reachable"] and summary["state"] != OFFLINE and not flagged and settled:
            self._evaluate_alerts(ts, summary, thresholds, cfg["window_s"])

        summary["flagged"] = flagged
        with self._lock:
            self._connection = summary
        self.bus.publish("tick", self._tick_payload(summary))

    @staticmethod
    def _tick_payload(summary: dict) -> dict:
        def rnd(v):
            return None if v is None else round(v, 2)

        return {
            "ts": summary["ts"], "state": summary["state"], "state_since": summary["state_since"],
            "reasons": summary["reasons"], "via": summary["via"], "flagged": summary.get("flagged", False),
            "rtt": rnd(summary["rtt"]), "avg": rnd(summary["avg"]), "min": rnd(summary["min"]),
            "max": rnd(summary["max"]), "jitter": rnd(summary["jitter"]), "loss": rnd(summary["loss"]),
            "score": summary["score"], "quality": summary["quality"], "quality_label": summary["quality_label"],
            "gateway_ok": summary["gateway_ok"], "online_since": summary["online_since"],
            "outage_start": summary["outage_start"],
            "targets": {k: {"rtt": rnd(v["last"]), "avg": rnd(v["avg"]), "min": rnd(v["min"]),
                            "max": rnd(v["max"]), "jitter": rnd(v["jitter"]), "loss": rnd(v["loss"]),
                            "sent": v["sent"], "recv": v["recv"], "unresponsive": v["unresponsive"]}
                        for k, v in summary["targets"].items()},
        }

    def _handle_transitions(self, ts: int, transitions: List[dict]) -> None:
        for tr in transitions:
            if tr["type"] == "offline":
                scope = tr["scope"]
                self._outage_id = self.storage.open_outage(tr["start"], scope, SCOPE_TEXT[scope])
                self.alerts.emit(ts, "offline", "critical", SCOPE_TEXT[scope],
                                 {"scope": scope, "start": tr["start"]})
                self._refresh_outage_cache()
            elif tr["type"] == "online":
                duration = (tr["end"] - tr["start"]) / 1000.0
                if self._outage_id is not None:
                    detail = SCOPE_TEXT[tr["scope"]]
                    if tr.get("interrupted"):
                        detail += " O monitoramento foi interrompido durante a queda; o fim é o último instante medido."
                    self.storage.close_outage(self._outage_id, tr["end"], tr["scope"], detail)
                    self._outage_id = None
                if tr.get("interrupted"):
                    self.alerts.info(ts, "outage_interrupted", "Queda com fim indeterminado",
                                     "O monitoramento parou durante uma queda (%s suspenso?). "
                                     "Duração medida até a pausa: %s." % (osinfo.DEVICE, format_duration(duration)))
                else:
                    self.alerts.emit(ts, "online", "good",
                                     "A conexão voltou após %s fora do ar." % format_duration(duration),
                                     {"start": tr["start"], "end": tr["end"], "duration_s": duration,
                                      "scope": tr["scope"]}, force=True)
                self._public_stale = True
                self._refresh_outage_cache()
            elif tr["type"] == "gap":
                self.alerts.clear_all()
                pause = (tr["to"] - tr["from"]) / 1000.0
                self.alerts.info(ts, "gap", "Coleta retomada após pausa",
                                 "Sem medições por %s (%s suspenso ou sobrecarregado). "
                                 "Esse intervalo aparece como lacuna e não conta como queda."
                                 % (format_duration(pause), osinfo.DEVICE), {"from": tr["from"], "to": tr["to"]})
                self._public_stale = True

    def _evaluate_alerts(self, ts: int, summary: dict, th: dict, window_s: int) -> None:
        gw = summary["targets"].get(GATEWAY)
        gw_note = ""
        if gw and gw["avg"] is not None:
            gw_note = " Roteador: %.0f ms." % gw["avg"]
        avg = summary["avg"]
        if avg is not None:
            bad = avg >= th["latency_warn_ms"]
            self.alerts.condition(
                ts, "latency", bad, "critical" if avg >= th["latency_crit_ms"] else "warning",
                "Latência média de %.0f ms nos últimos %d s (limite: %d ms).%s"
                % (avg, window_s, th["latency_warn_ms"], gw_note),
                {"value": round(avg, 1), "threshold": th["latency_warn_ms"]})
        loss = summary["loss"]
        if loss is not None:
            bad = loss >= th["loss_warn_pct"]
            gw_loss = ""
            if gw and gw["loss"] is not None:
                gw_loss = " Perda até o roteador: %s%%." % stats.br(gw["loss"])
            self.alerts.condition(
                ts, "loss", bad, "critical" if loss >= th["loss_crit_pct"] else "warning",
                "Perda de %s%% dos pacotes nos últimos %d s (limite: %s%%).%s"
                % (stats.br(loss), window_s, stats.br_g(th["loss_warn_pct"]), gw_loss),
                {"value": round(loss, 2), "threshold": th["loss_warn_pct"]})
        jit = summary["jitter"]
        if jit is not None:
            self.alerts.condition(
                ts, "jitter", jit >= th["jitter_warn_ms"], "warning",
                "Jitter de %.0f ms nos últimos %d s (limite: %d ms)." % (jit, window_s, th["jitter_warn_ms"]),
                {"value": round(jit, 1), "threshold": th["jitter_warn_ms"]})

    # ------------------------------------------------------------------- dns
    def _resolve(self, host: str) -> Optional[str]:
        """Resolve um nome para IPv4 pelos resolvedores do sistema, com tempo limite curto."""
        for server in (self.netinfo.get("dns") or [])[:2] + ["1.1.1.1"]:
            res = dns_probe.query(server, host, "A", timeout=1.5)
            for rtype, value in res["answers"]:
                if rtype == "A":
                    return value
        return None

    def _dns_cycle(self) -> None:
        if self.tracker.state == OFFLINE:
            return   # sem internet, a falha de DNS seria só consequência da queda
        cfg = self.settings.get("monitor")
        hostnames = cfg["dns_hostnames"]
        hostname = hostnames[self._dns_index % len(hostnames)]
        self._dns_index += 1
        resolvers = [("system", s, "DNS do sistema") for s in (self.netinfo.get("dns") or [])[:3]]
        resolvers += [("reference", r["host"], r["name"]) for r in cfg["dns_reference_resolvers"] if r["enabled"]]
        ts = now_ms()
        results = []
        for kind, server, name in resolvers:
            res = dns_probe.query(server, hostname, "A", timeout=2.0)
            results.append({"resolver": server, "name": name, "kind": kind, "hostname": hostname,
                            "ms": res["ms"], "ok": res["ok"], "error": res["error"]})
        if self.tracker.state == OFFLINE or self._stop.is_set():
            return
        if results:
            self.storage.add_dns(ts, results)
        with self._lock:
            self._dns = {"ts": ts, "results": results}
        self.bus.publish("dns", self._dns)
        self._evaluate_dns(ts, results)

    def _evaluate_dns(self, ts: int, results: List[dict]) -> None:
        system = [r for r in results if r["kind"] == "system"]
        if not self._connection.get("reachable"):
            return
        th = self.settings.get("thresholds")
        interval = self.settings.get("monitor.dns_interval_s")
        sustain = max(self.settings.get("alerts.sustain_s"), interval * 0.9)  # exige 2 rodadas seguidas
        if not system:
            self.alerts.condition(ts, "dns", True, "warning",
                                  "Nenhum servidor DNS configurado no sistema.", sustain_s=sustain)
            return
        failed = [r for r in system if not r["ok"]]
        times = [r["ms"] for r in system if r["ok"] and r["ms"] is not None]
        if len(failed) == len(system):
            reference_ok = any(r["ok"] for r in results if r["kind"] == "reference")
            hint = (" Os resolvedores públicos de referência responderam, então a internet funciona "
                    "e a falha é do DNS em uso." if reference_ok else "")
            self.alerts.condition(ts, "dns", True, "critical",
                                  "O DNS do sistema (%s) não respondeu: %s.%s"
                                  % (", ".join(r["resolver"].split("%")[0] for r in system),
                                     failed[0]["error"], hint),
                                  {"resolvers": [r["resolver"] for r in system]}, sustain_s=sustain)
        elif times and min(times) >= th["dns_warn_ms"]:
            self.alerts.condition(ts, "dns", True, "warning",
                                  "O DNS do sistema levou %.0f ms para responder (limite: %d ms)."
                                  % (min(times), th["dns_warn_ms"]),
                                  {"value": round(min(times), 1), "threshold": th["dns_warn_ms"]},
                                  sustain_s=sustain)
        else:
            self.alerts.condition(ts, "dns", False, "info", "", sustain_s=sustain)

    # ------------------------------------------------------------------ http
    def _http_cycle(self) -> None:
        if self.tracker.state == OFFLINE:
            return
        targets = [t for t in self.settings.get("monitor.http_targets") if t["enabled"]]
        if not targets:
            with self._lock:
                self._http = {"ts": now_ms(), "results": []}
            return
        ts = now_ms()
        results: List[Optional[dict]] = [None] * len(targets)

        def check(i: int, target: dict) -> None:
            res = http_check(target["url"], timeout=6.0)
            results[i] = {"target": target["url"], "name": target["name"], "ms": res["ms"],
                          "status": res["status"], "ok": res["ok"], "error": res["error"]}

        threads = [threading.Thread(target=check, args=(i, t), daemon=True) for i, t in enumerate(targets)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10.0)
        done = [r for r in results if r is not None]
        if self.tracker.state == OFFLINE or self._stop.is_set():
            return
        if done:
            self.storage.add_http(ts, done)
        with self._lock:
            self._http = {"ts": ts, "results": done}
        self.bus.publish("http", self._http)

    # --------------------------------------------------------------- netinfo
    def _refresh_local(self) -> None:
        mono = time.monotonic()
        if self._hw_ports is None or mono - self._hw_ports_ts > 600:
            self._hw_ports = netinfo.read_hardware_ports()
            self._hw_ports_ts = mono
            self._computer_name = netinfo.computer_name()
        info = netinfo.collect(self._hw_ports)
        info["hostname"] = self._computer_name
        current_wifi = wifi.read_wifi(info) if info.get("kind") == "wifi" else None
        previous = self.netinfo
        with self._lock:
            self.netinfo = info
            self.wifi = current_wifi
        if previous:
            changes = []
            if previous.get("interface") != info.get("interface"):
                changes.append("interface %s → %s" % (previous.get("interface") or "nenhuma",
                                                      info.get("interface") or "nenhuma"))
            if previous.get("local_ip") != info.get("local_ip"):
                changes.append("IP local %s → %s" % (previous.get("local_ip") or "nenhum",
                                                     info.get("local_ip") or "nenhum"))
            if previous.get("gateway") != info.get("gateway"):
                changes.append("roteador %s → %s" % (previous.get("gateway") or "nenhum",
                                                     info.get("gateway") or "nenhum"))
            if changes:
                self._public_stale = True
                self._resolved.clear()
                self.alerts.info(now_ms(), "network_change", "Rede local alterada", "; ".join(changes) + ".")
                log.info("Rede local alterada: %s", "; ".join(changes))
        if current_wifi and current_wifi.get("rssi") is not None:
            minute = now_ms() // 60000 * 60000
            if minute != self._wifi_minute:
                self._wifi_minute = minute
                self.storage.add_wifi(minute, current_wifi["rssi"], current_wifi.get("noise"),
                                      current_wifi.get("tx_rate"), current_wifi.get("channel"))

    def _refresh_public(self) -> None:
        mono = time.monotonic()
        if self.tracker.state == OFFLINE or not self.netinfo.get("local_ip"):
            return
        if not self._public_stale and mono - self._public_ts < PUBLIC_IP_REFRESH_S:
            return
        dns_servers = [s for s in (self.netinfo.get("dns") or []) if is_ipv4(s)]
        result = netinfo.fetch_public_ip(reverse_dns_server=dns_servers[0] if dns_servers else "1.1.1.1")
        self._public_ts = mono
        if not result["ipv4"] and not result["ipv6"]:
            self._public_stale = True   # tenta de novo no próximo ciclo
            self._public_ts = mono - PUBLIC_IP_REFRESH_S + 60
            return
        self._public_stale = False
        previous = self.public
        result["ts"] = now_ms()
        with self._lock:
            self.public = result
        if previous.get("ipv4") and result["ipv4"] and previous["ipv4"] != result["ipv4"]:
            self.alerts.info(now_ms(), "public_ip", "IP público alterado",
                             "O IPv4 público mudou de %s para %s." % (previous["ipv4"], result["ipv4"]))

    def _netinfo_cycle(self) -> None:
        self._refresh_local()
        for t in self.settings.get("monitor.ping_targets"):
            host = t["host"]
            if t["enabled"] and not is_ipv4(host) and not self._resolved.get(host):
                self._resolved[host] = self._resolve(host)
        if self._monitoring.is_set():
            try:
                self._refresh_public()
            except Exception:
                log.exception("Falha ao consultar o IP público")
        self.bus.publish("netinfo", {"netinfo": self.netinfo, "wifi": self.wifi, "public": self.public})

    # --------------------------------------------------------------- traffic
    def _traffic_cycle(self) -> None:
        iface = self.netinfo.get("interface")
        if not iface:
            self._traffic_prev = None
            return
        counters = traffic.read_counters(iface)
        mono = time.monotonic()
        ts = now_ms()
        if counters is None:
            self._traffic_prev = None
            return
        prev = self._traffic_prev
        self._traffic_prev = (iface, counters, mono)
        if prev is None or prev[0] != iface:
            return
        dt = mono - prev[2]
        rx = traffic.delta(prev[1][0], counters[0])
        tx = traffic.delta(prev[1][1], counters[1])
        if rx is None or tx is None or dt <= 0 or dt > 30:
            return   # contador reiniciou ou houve pausa longa: descarta esta leitura
        sample = {"ts": ts, "rx_bps": round(rx * 8 / dt), "tx_bps": round(tx * 8 / dt), "iface": iface}
        with self._lock:
            self._traffic = sample
        self.bus.publish("traffic", sample)
        minute = ts // 60000 * 60000
        acc = self._traffic_acc
        if acc is None or acc["minute"] != minute or acc["iface"] != iface:
            self._flush_traffic()
            acc = self._traffic_acc = {"minute": minute, "iface": iface, "rx": 0, "tx": 0, "seconds": 0.0}
        acc["rx"] += rx
        acc["tx"] += tx
        acc["seconds"] += dt

    def _flush_traffic(self, force: bool = False) -> None:
        acc = self._traffic_acc
        if acc and acc["seconds"] > 0:
            self.storage.add_traffic_minute(acc["minute"], acc["iface"], acc["rx"], acc["tx"], acc["seconds"])
        if force:
            self._traffic_acc = None

    # ---------------------------------------------------------- housekeeping
    def _refresh_outage_cache(self) -> None:
        now = now_ms()
        day = self.storage.outages(now - 86400000, limit=5000)
        week = self.storage.outages(now - 7 * 86400000, limit=5000)
        total = self.storage.query("SELECT COUNT(*) AS n FROM outages")[0]["n"]
        last = self.storage.query(
            "SELECT * FROM outages WHERE end_ts IS NOT NULL ORDER BY end_ts DESC LIMIT 1")
        with self._lock:
            self._outage_cache = {
                "count_24h": len(day), "count_7d": len(week), "count_total": total,
                "last": dict(last[0]) if last else None,
            }

    def _housekeeping(self) -> None:
        self.storage.aggregate_minutes()
        self._flush_traffic()
        mono = time.monotonic()
        if mono - self._last_purge > 3600:
            self._last_purge = mono
            retention = self.settings.get("retention")
            removed = self.storage.purge(retention["raw_hours"], retention["history_days"])
            total = sum(removed.values())
            if total:
                log.info("Retenção: %d registros antigos removidos.", total)
        self._refresh_outage_cache()
        if not self._monitoring.is_set():
            return
        if self.speedtest is not None:
            self.speedtest.maybe_run_auto(uptime_s=mono - self._start_mono)
        if self.scanner is not None and not (self.speedtest is not None and self.speedtest.running):
            cfg = self.settings.get("devices")
            if cfg["scan_on_start"] and not self.scanner.last_scan_ts and mono - self._start_mono > 8:
                self.scanner.start()
            elif cfg["auto_scan_min"] and mono - self._last_device_scan > cfg["auto_scan_min"] * 60:
                self._last_device_scan = mono
                self.scanner.start()

    # ---------------------------------------------------------------- output
    def snapshot(self) -> dict:
        now = now_ms()
        with self._lock:
            conn = dict(self._connection)
            conn.pop("transitions", None)
            if "ts" in conn:
                conn = self._tick_payload(conn)
            outage = dict(self._outage_cache)
            state = {
                "now": now,
                "app": {"version": __version__, "started_at": self.started_at,
                        "monitoring": self._monitoring.is_set(),
                        "pinger": pinger_label(self.pinger), "os": osinfo.OS_ID, "os_name": osinfo.OS_NAME,
                        "device": osinfo.DEVICE},
                "connection": conn,
                "outages": outage,
                "targets": self.target_names(),
                "netinfo": self.netinfo, "wifi": self.wifi, "public": self.public,
                "dns": self._dns, "http": self._http, "traffic": self._traffic,
                "alerts": {"active": self.alerts.active},
                "thresholds": self.settings.get("thresholds"),
            }
        if self.speedtest is not None:
            state["speedtest"] = self.speedtest.status()
        if self.scanner is not None:
            state["devices"] = self.scanner.summary()
        return state
