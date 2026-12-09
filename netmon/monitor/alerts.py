"""Alertas com persistência mínima e intervalo de silêncio.

Um alerta de limite (latência, perda, jitter, DNS) só dispara quando a condição
se mantém por ``sustain_s`` — evita avisar por um pico isolado. Depois de
disparar, o mesmo tipo fica em silêncio por ``cooldown_min``; repetições nesse
período são registradas no histórico, mas não geram notificação.
Queda e retorno avisam na hora.
"""

import logging
import threading
from typing import Callable, Dict, Optional

log = logging.getLogger(__name__)

TITLES = {
    "offline": "Internet fora do ar",
    "online": "Conexão restabelecida",
    "latency": "Latência elevada",
    "loss": "Perda de pacotes",
    "jitter": "Jitter elevado",
    "dns": "Problema de DNS",
    "speed": "Velocidade abaixo do esperado",
}


def format_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 60:
        return "%d s" % seconds
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return "%d min %02d s" % (minutes, sec)
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return "%d h %02d min" % (hours, minutes)
    days, hours = divmod(hours, 24)
    return "%d d %02d h" % (days, hours)


class AlertManager:
    def __init__(self, settings, storage, bus, notifier: Optional[Callable[[str, str, bool], bool]] = None):
        self._settings = settings
        self._storage = storage
        self._bus = bus
        self._notifier = notifier
        self._lock = threading.Lock()
        self._pending_since: Dict[str, int] = {}   # condição verdadeira desde (ts)
        self._active: Dict[str, dict] = {}         # condições em alerta agora
        self._last_notified: Dict[str, int] = {}   # último aviso por tipo (ts)

    # ----------------------------------------------------------------- public
    @property
    def active(self) -> Dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._active.items()}

    def emit(self, ts: int, kind: str, severity: str, message: str, data: Optional[dict] = None,
             title: Optional[str] = None, force: bool = False) -> dict:
        """Registra o evento e, se o tipo estiver habilitado e fora do silêncio, notifica."""
        cfg = self._settings.get("alerts")
        enabled = cfg["enabled"] and cfg["types"].get(kind, True)
        cooldown_ms = cfg["cooldown_min"] * 60000
        with self._lock:
            last = self._last_notified.get(kind)
            in_cooldown = last is not None and ts - last < cooldown_ms and not force
            should_notify = enabled and not in_cooldown
            if should_notify:
                self._last_notified[kind] = ts
        title = title or TITLES.get(kind, kind)
        event_id = self._storage.add_event(ts, kind, severity, title, message, data, notified=should_notify)
        event = {"id": event_id, "ts": ts, "kind": kind, "severity": severity, "title": title,
                 "message": message, "data": data, "notified": should_notify}
        self._bus.publish("event", event)
        if should_notify:
            log.info("ALERTA [%s] %s — %s", severity, title, message)
            if cfg["macos_notifications"] and self._notifier is not None:
                threading.Thread(target=self._notifier, args=(title, message, cfg["sound"]),
                                 daemon=True, name="notify").start()
        else:
            log.info("Evento [%s] %s — %s%s", severity, title, message,
                     " (notificação silenciada)" if enabled else "")
        return event

    def info(self, ts: int, kind: str, title: str, message: str, data: Optional[dict] = None) -> None:
        """Evento informativo do histórico (sem notificação)."""
        event_id = self._storage.add_event(ts, kind, "info", title, message, data, notified=False)
        self._bus.publish("event", {"id": event_id, "ts": ts, "kind": kind, "severity": "info",
                                    "title": title, "message": message, "data": data, "notified": False})

    def condition(self, ts: int, kind: str, is_bad: bool, severity: str, message: str,
                  data: Optional[dict] = None, clear_message: Optional[str] = None,
                  sustain_s: Optional[float] = None) -> Optional[dict]:
        """Avalia uma condição contínua. Dispara ao persistir; registra quando normaliza."""
        if sustain_s is None:
            sustain_s = self._settings.get("alerts.sustain_s")
        with self._lock:
            active = self._active.get(kind)
            if is_bad:
                since = self._pending_since.setdefault(kind, ts)
                if active is not None:
                    active["last_ts"] = ts
                    active["message"] = message
                    return None
                if ts - since < sustain_s * 1000:
                    return None
                self._active[kind] = {"kind": kind, "since": since, "last_ts": ts,
                                      "severity": severity, "message": message}
            else:
                self._pending_since.pop(kind, None)
                if active is None:
                    return None
                del self._active[kind]
        if is_bad:
            return self.emit(ts, kind, severity, message, data)
        duration = format_duration((ts - active["since"]) / 1000.0)
        self.info(ts, kind + "_ok", "%s: normalizou" % TITLES.get(kind, kind),
                  clear_message or ("Voltou ao normal após %s." % duration),
                  {"since": active["since"], "duration_s": (ts - active["since"]) / 1000.0})
        return None

    def clear_all(self) -> None:
        """Esquece condições em andamento (ex.: monitoramento pausado ou computador suspenso)."""
        with self._lock:
            self._pending_since.clear()
            self._active.clear()
