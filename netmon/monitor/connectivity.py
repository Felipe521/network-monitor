"""Máquina de estados da conexão: Online, Instável e Offline.

Recebe o resultado de cada ciclo de ping e decide o estado, detecta quedas e
retornos e calcula latência, jitter e perda numa janela deslizante. É lógica
pura (sem rede nem relógio próprio), para poder ser testada com cenários.

Regras:
  * Offline só após N ciclos seguidos sem nenhuma resposta externa — um pacote
    perdido isolado não é uma queda.
  * Se o ICMP não responde mas o TCP conecta, há internet (ICMP bloqueado).
  * Um salto grande no relógio entre ciclos é tratado como pausa (computador suspenso),
    não como queda; depois dele há um período de carência para o Wi-Fi reassociar.
  * Um alvo que nunca responde enquanto os outros respondem é marcado como
    "sem resposta" e sai das médias, para não fabricar perda de pacotes.
  * Ciclos medidos enquanto o próprio monitor satura o link (teste de velocidade)
    continuam valendo para detectar queda, mas não entram na janela de qualidade:
    a latência sob carga que o teste provoca não é instabilidade da rede.
"""

from collections import deque
from typing import Deque, Dict, List, Optional, Tuple

from .. import stats
from ..storage import GATEWAY, INTERNET

ONLINE, UNSTABLE, OFFLINE, UNKNOWN = "online", "unstable", "offline", "unknown"


class Window:
    """Amostras (ts, rtt) dos últimos ``span_ms``."""

    def __init__(self) -> None:
        self.samples: Deque[Tuple[int, Optional[float]]] = deque()

    def add(self, ts: int, rtt: Optional[float], span_ms: int) -> None:
        self.samples.append((ts, rtt))
        cutoff = ts - span_ms
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()

    def clear(self) -> None:
        self.samples.clear()

    def stats(self) -> dict:
        rtts = [r for _, r in self.samples]
        ok = [r for r in rtts if r is not None]
        return {
            "last": rtts[-1] if rtts else None,
            "avg": stats.mean(ok),
            "min": min(ok) if ok else None,
            "max": max(ok) if ok else None,
            "jitter": stats.jitter(rtts),
            "loss": stats.loss_pct(len(rtts), len(ok)),
            "sent": len(rtts),
            "recv": len(ok),
        }


class ConnectivityTracker:
    def __init__(self, gap_factor: float = 5.0, min_gap_s: float = 15.0, grace_s: float = 10.0):
        self.state = UNKNOWN
        self.state_since: Optional[int] = None
        self.windows: Dict[str, Window] = {}
        self._gap_factor = gap_factor
        self._min_gap_ms = int(min_gap_s * 1000)
        self._grace_ms = int(grace_s * 1000)
        self._last_ts: Optional[int] = None
        self._grace_until = 0
        self._fail_streak = 0
        self._first_fail_ts: Optional[int] = None
        self._gw_seen = 0
        self._gw_ok = 0
        self._no_link_cycles = 0
        self.outage_start: Optional[int] = None
        self.online_since: Optional[int] = None
        self.last_recovery: Optional[int] = None

    # ------------------------------------------------------------------ util
    def reset(self) -> None:
        """Esquece as janelas (ex.: monitoramento pausado e retomado)."""
        for w in self.windows.values():
            w.clear()
        self._fail_streak = 0
        self._first_fail_ts = None
        self._last_ts = None
        self.online_since = None
        self.state = UNKNOWN
        self.state_since = None

    def _window(self, key: str) -> Window:
        w = self.windows.get(key)
        if w is None:
            w = self.windows[key] = Window()
        return w

    def _scope(self, link_up: bool) -> str:
        """Onde a falha aparece, segundo o que foi observado durante ela."""
        if self._no_link_cycles and self._no_link_cycles >= self._fail_streak / 2.0:
            return "link"      # sem interface/rota: Wi-Fi desligado, cabo solto
        if not self._gw_seen:
            return "unknown"   # roteador não monitorado
        return "wan" if self._gw_ok / self._gw_seen >= 0.5 else "lan"

    # ---------------------------------------------------------------- update
    def update(self, ts: int, results: Dict[str, Optional[float]], thresholds: dict,
               interval_s: float, window_s: float, tcp_rtt: Optional[float] = None,
               link_up: bool = True, hold: bool = False) -> dict:
        """Processa um ciclo. ``results`` mapeia chave do alvo → rtt em ms ou None.

        ``hold`` indica um ciclo medido sob carga do próprio monitor: conta para a
        detecção de queda, mas fica fora das janelas de latência, jitter e perda.
        """
        transitions: List[dict] = []
        span_ms = int(window_s * 1000)
        gap_ms = max(self._min_gap_ms, int(interval_s * 1000 * self._gap_factor))

        if self._last_ts is not None and ts - self._last_ts > gap_ms:
            transitions.append({"type": "gap", "from": self._last_ts, "to": ts})
            if self.outage_start is not None:
                transitions.append({"type": "online", "start": self.outage_start, "end": self._last_ts,
                                    "scope": self._scope(link_up), "interrupted": True})
                self.outage_start = None
            for w in self.windows.values():
                w.clear()
            self._fail_streak = 0
            self._first_fail_ts = None
            self._grace_until = ts + self._grace_ms
            self.online_since = None
        self._last_ts = ts

        external = {k: v for k, v in results.items() if k != GATEWAY}
        answered = [v for v in external.values() if v is not None]
        via = None
        if answered:
            internet_rtt: Optional[float] = stats.median(answered)
            via = "icmp"
        elif tcp_rtt is not None:
            internet_rtt = tcp_rtt
            via = "tcp"
        else:
            internet_rtt = None
        reachable = internet_rtt is not None
        gw_ok = (results.get(GATEWAY) is not None) if GATEWAY in results else None

        if not hold:
            for key, rtt in results.items():
                self._window(key).add(ts, rtt, span_ms)
            self._window(INTERNET).add(ts, internet_rtt, span_ms)
        for key in list(self.windows):
            if key not in results and key != INTERNET:
                del self.windows[key]  # alvo removido das configurações

        in_grace = ts < self._grace_until
        if reachable:
            if self.outage_start is not None:
                transitions.append({"type": "online", "start": self.outage_start, "end": ts,
                                    "scope": self._scope(link_up), "interrupted": False})
                self.outage_start = None
                self.last_recovery = ts
                self.online_since = ts
            if self.online_since is None:
                self.online_since = ts
            self._fail_streak = 0
            self._first_fail_ts = None
        elif not in_grace:
            if self._fail_streak == 0:
                self._first_fail_ts = ts
                self._gw_seen = self._gw_ok = self._no_link_cycles = 0
            self._fail_streak += 1
            if not link_up:
                self._no_link_cycles += 1
            if gw_ok is not None:
                self._gw_seen += 1
                self._gw_ok += 1 if gw_ok else 0
            if self.outage_start is None and self._fail_streak >= int(thresholds.get("offline_after_failures", 3)):
                self.outage_start = self._first_fail_ts
                self.online_since = None
                transitions.append({"type": "offline", "start": self.outage_start,
                                    "scope": self._scope(link_up)})

        metrics = self._metrics(via)
        reasons: List[str] = []
        if self.outage_start is not None:
            state = OFFLINE
        elif not reachable and hold and self.state in (ONLINE, UNSTABLE):
            state = self.state      # um eco perdido sob carga do próprio teste não muda o estado
        elif not reachable:
            state = UNKNOWN if in_grace and self.state == UNKNOWN else UNSTABLE
            reasons.append("sem resposta neste ciclo")
        else:
            state = ONLINE
            if metrics["loss"] is not None and metrics["loss"] >= thresholds.get("loss_warn_pct", 2):
                reasons.append("perda de pacotes de %s%%" % stats.br(metrics["loss"]))
            if metrics["avg"] is not None and metrics["avg"] >= thresholds.get("latency_warn_ms", 100):
                reasons.append("latência média de %.0f ms" % metrics["avg"])
            if metrics["jitter"] is not None and metrics["jitter"] >= thresholds.get("jitter_warn_ms", 30):
                reasons.append("jitter de %.0f ms" % metrics["jitter"])
            if reasons:
                state = UNSTABLE
        if state != self.state:
            self.state = state
            self.state_since = ts

        score, quality_key, quality_label = stats.quality_score(
            metrics["avg"], metrics["jitter"], metrics["loss"], online=state != OFFLINE)
        targets = {}
        for key, window in self.windows.items():
            if key == INTERNET:
                continue
            s = window.stats()
            if key in results:
                s["last"] = results[key]    # o valor mais recente aparece mesmo em ciclos fora da janela
            s["unresponsive"] = key in metrics["unresponsive"]
            targets[key] = s
        return {
            "ts": ts, "state": state, "state_since": self.state_since, "reasons": reasons,
            "reachable": reachable, "via": via, "rtt": internet_rtt,
            "avg": metrics["avg"], "min": metrics["min"], "max": metrics["max"],
            "jitter": metrics["jitter"], "loss": metrics["loss"],
            "samples": metrics["samples"],
            "score": score, "quality": quality_key, "quality_label": quality_label,
            "gateway_ok": gw_ok, "fail_streak": self._fail_streak,
            "online_since": self.online_since, "outage_start": self.outage_start,
            "targets": targets, "transitions": transitions,
        }

    def _metrics(self, via: Optional[str]) -> dict:
        internet = self._window(INTERNET).stats()
        external = {k: w.stats() for k, w in self.windows.items() if k not in (INTERNET, GATEWAY)}
        responsive = {k: s for k, s in external.items() if s["recv"] > 0}
        unresponsive = set()
        if responsive:
            # Só considera "sem resposta" quem já teve chances suficientes de responder.
            unresponsive = {k for k, s in external.items() if s["recv"] == 0 and s["sent"] >= 5}
        jitters = [s["jitter"] for s in responsive.values() if s["jitter"] is not None]
        if responsive:
            loss: Optional[float] = stats.mean([s["loss"] for s in responsive.values() if s["loss"] is not None])
        elif internet["recv"] > 0:
            loss = None   # só o TCP responde: perda por ICMP não é mensurável
        else:
            loss = 100.0 if internet["sent"] else None
        return {
            "avg": internet["avg"], "min": internet["min"], "max": internet["max"],
            "jitter": stats.mean(jitters) if jitters else None,
            "loss": loss, "samples": internet["sent"], "unresponsive": unresponsive,
        }
